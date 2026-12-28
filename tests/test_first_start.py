"""
The first start, for real, in a copy of the project without .env: ErrorEngine writes the settings it cannot work
without, asks for the password in a terminal and answers this computer only. And start.sh, which prepares Python.
"""
import os
import re
import select
import socket
import subprocess
import sys
from zoneinfo import ZoneInfo

import pytest
import requests
from cryptography.fernet import Fernet
from dotenv import dotenv_values

from tests.helpers import project_copy, start

PASSWORD = 'a long password'
NEW_SETTINGS = ('ERRORENGINE_PASSWORD_HASH', 'ERRORENGINE_ENCRYPTION_KEY', 'TIMEZONE')


@pytest.fixture
def new_installation(tmp_path):
    """A copy of the project, its port and the environment, where nothing but the port is set."""
    project, port, env = project_copy(tmp_path)
    env = {name: value for name, value in env.items() if name in ('PATH', 'SYSTEMROOT', 'ERRORENGINE_PORT')}
    return project, port, env


@pytest.fixture
def terminal():
    """A terminal: the end where the test types and reads, and the one for the command. Not on Windows."""
    pty = pytest.importorskip('pty')
    ends = pty.openpty()
    yield ends
    for end in ends:
        os.close(end)


def log_of(project) -> str:
    return (project / 'logs' / 'errorengine.log').read_text(encoding='utf-8')


def answer(terminal, question, text) -> str:
    """Types an answer once the question shows; returns what was written up to it."""
    written = ''
    while question not in written:
        assert select.select([terminal], [], [], 60)[0], written
        written += os.read(terminal, 1000).decode()
    os.write(terminal, f'{text}\n'.encode())
    return written


def test_it_writes_its_settings_asks_for_the_password_and_signs_in_with_it(new_installation, terminal):
    project, port, env = new_installation
    terminal, other_end = terminal
    server = subprocess.Popen([sys.executable, 'serve.py', '--ask-password'], cwd=project, env=env,
                              stdin=other_end, stdout=other_end, stderr=other_end, start_new_session=True)
    try:
        assert 'the user admin' in answer(terminal, 'Password: ', 'short')
        assert 'fewer than 8 characters' in answer(terminal, 'Password: ', PASSWORD)
        answer(terminal, 'Again: ', 'another password')
        assert 'different' in answer(terminal, 'Password: ', PASSWORD)
        answer(terminal, 'Again: ', PASSWORD)
        answer(terminal, f'Ready: open http://127.0.0.1:{port}', '')
        browser = requests.Session()
        page = browser.get(f'http://127.0.0.1:{port}/login', timeout=30).text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        browser.post(f'http://127.0.0.1:{port}/login', timeout=30,
                     data={'username': 'admin', 'password': PASSWORD, 'csrf_token': token})
        assert browser.get(f'http://127.0.0.1:{port}/settings', timeout=30, allow_redirects=False).status_code == 200
    finally:
        server.kill()
        server.wait()

    # .env.example with the three settings filled in, for its account only
    saved = dotenv_values(project / '.env')
    Fernet(saved['ERRORENGINE_ENCRYPTION_KEY'])
    ZoneInfo(saved['TIMEZONE'])
    example = (project / '.env.example').read_text(encoding='utf-8')
    for name in NEW_SETTINGS:
        example = example.replace(f'{name}=\n', f'{name}={saved[name]}\n')
    assert (project / '.env').read_text(encoding='utf-8') == example
    assert (project / '.env').stat().st_mode & 0o077 == 0
    assert not [secret for secret in (PASSWORD, saved['ERRORENGINE_ENCRYPTION_KEY']) if secret in log_of(project)]

    # A second start finds everything
    first_log = log_of(project)
    server = start(project, port, env, ('serve.py', '--ask-password'))
    server.kill()
    server.wait()
    assert (project / '.env').read_text(encoding='utf-8') == example
    assert 'errorengine.first_start' in first_log and 'errorengine.first_start' not in log_of(project)[len(first_log):]


@pytest.mark.parametrize('command, nobody_there', [
    (['serve.py'], False),   # a service, whose terminal nobody looks at
    (['serve.py', '--ask-password'], True)])
def test_a_service_starts_without_a_password_and_says_how_to_set_one(new_installation, terminal, command, nobody_there):
    project, port, env = new_installation
    # A .env written by hand: what is in it stays
    (project / '.env').write_text('ERRORENGINE_ENCRYPTION_KEY=\nTIMEZONE=Asia/Tokyo\n# mine\nMAX_ROWS=5',
                                  encoding='utf-8')
    server = start(project, port, env, command, stdin=subprocess.DEVNULL if nobody_there else terminal[1])
    try:
        page = requests.get(f'http://127.0.0.1:{port}/login', timeout=30).text
    finally:
        server.kill()
        server.wait()
    assert 'There is no password yet' in page and 'start.bat or start.sh' in page
    assert 'Until then nobody can sign in' in log_of(project)
    key = dotenv_values(project / '.env')['ERRORENGINE_ENCRYPTION_KEY']
    assert (project / '.env').read_text(encoding='utf-8') == (
        f'ERRORENGINE_ENCRYPTION_KEY={key}\nTIMEZONE=Asia/Tokyo\n# mine\nMAX_ROWS=5')


@pytest.mark.parametrize('elsewhere', [False, True])
def test_a_database_that_lost_its_key_does_not_get_a_new_one(new_installation, tmp_path, elsewhere):
    """
    A new key could not read the passwords saved with the old one: ErrorEngine stops, before it touches the database, in
    instance/ or where DATABASE_URL says.
    """
    project, port, env = new_installation
    database = (tmp_path / 'data' if elsewhere else project / 'instance') / 'errorengine.db'
    database.parent.mkdir()
    database.touch()
    if elsewhere:
        env['DATABASE_URL'] = f'sqlite:///{database.as_posix()}'
    result = subprocess.run([sys.executable, 'serve.py'], cwd=project, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 1 and 'ERRORENGINE_ENCRYPTION_KEY is missing' in result.stderr
    assert 'Database' not in result.stderr and 'Traceback' not in result.stderr, result.stderr
    assert not (project / '.env').exists() and database.stat().st_size == 0


@pytest.mark.skipif(sys.platform == 'darwin', reason='macOS has no 127.0.0.2, here in the place of another computer')
def test_only_this_computer_reaches_it_unless_the_settings_say_otherwise(new_installation):
    project, port, env = new_installation
    reached = []
    for settings in ({}, {'ERRORENGINE_HOST': '0.0.0.0'}, {'ERRORENGINE_HTTPS': 'true'}):
        server = start(project, port, dict(env, **settings))
        try:
            requests.get(f'http://127.0.0.1:{port}/api/health', timeout=30)   # the start is over
            with socket.socket() as other:
                other.settimeout(5)
                reached.append(other.connect_ex(('127.0.0.2', port)) == 0)
        finally:
            server.kill()
            server.wait()
    assert reached == [False, True, False]
    local, open_to_all, proxied = [line for line in log_of(project).splitlines() if ' Ready' in line]
    assert f'open http://127.0.0.1:{port}. Only this computer reaches it' in local
    assert f'open http://127.0.0.1:{port}, or from the other computers' in open_to_all
    assert 'open ErrorEngine at the https:// address of its reverse proxy' in proxied
    assert log_of(project).count('Listening on 0.0.0.0 without HTTPS') == 1


# The steps of start.sh that ask python3: its version, the virtual environment, the packages, serve.py
READY = '[ "$1" = -c ] && exit 0; mkdir -p venv/bin; '


@pytest.mark.skipif(sys.platform == 'win32', reason='start.sh is for Linux and macOS')
@pytest.mark.parametrize('python3, code, says, venv', [
    ('exit 1', 1, 'needs Python 3.11+', False),
    (READY + 'echo no ensurepip; exit 1', 1, 'no ensurepip', False),
    (READY + 'printf "#!/bin/sh\\necho no network; exit 1" > venv/bin/python; chmod +x venv/bin/python', 1,
     'no network\n[ERROR] The dependencies are not all installed', True),
    (READY + 'printf "#!/bin/sh\\necho ran \\$*" > venv/bin/python; chmod +x venv/bin/python', 0,
     '--disable-pip-version-check\nran serve.py --ask-password\n', True),
])
def test_start_sh_prepares_python_or_says_what_is_missing(new_installation, tmp_path, python3, code, says, venv):
    """From another folder, with a python3 of its own; a virtual environment left half made is not kept."""
    project, port, env = new_installation
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'bin' / 'python3').write_text(f'#!/bin/sh\n{python3}\n', encoding='utf-8')
    (tmp_path / 'bin' / 'python3').chmod(0o755)
    result = subprocess.run(['bash', str(project / 'start.sh')], cwd=tmp_path, capture_output=True, text=True,
                            env=dict(env, PATH=f"{tmp_path / 'bin'}:{env['PATH']}"), timeout=60)
    assert result.returncode == code and says in result.stdout, result.stdout + result.stderr
    assert (project / 'venv').exists() is venv and not (tmp_path / 'venv').exists()
