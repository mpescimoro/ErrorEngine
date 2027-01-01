"""
The first start, for real, in a copy of the project without .env. ErrorEngine writes the settings it cannot work
without, asks for the password in a terminal and answers only on this computer. Also start.sh, which prepares Python.
"""
import os
import re
import select
import socket
import subprocess
import sys

import pytest
import requests
from cryptography.fernet import Fernet
from dotenv import dotenv_values
from werkzeug.security import check_password_hash

from errorengine import ROOT, first_start
from tests.helpers import project_copy, start

PASSWORD = 'a long password'
NEW_SETTINGS = ('ERRORENGINE_PASSWORD_HASH', 'ERRORENGINE_ENCRYPTION_KEY', 'TIMEZONE')
NOT_ON_WINDOWS = pytest.mark.skipif(sys.platform == 'win32', reason='start.sh is for Linux and macOS')


@pytest.fixture
def new_installation(tmp_path):
    """A copy of the project, its port, and an environment in which only the port is set."""
    project, port, env = project_copy(tmp_path)
    return project, port, {name: env[name] for name in ('PATH', 'SYSTEMROOT', 'ERRORENGINE_PORT') if name in env}


@pytest.fixture
def terminal():
    """A terminal: the end where the test types and reads, and the end for the command. Not on Windows."""
    pty = pytest.importorskip('pty')
    ends = pty.openpty()
    yield ends
    for end in ends:
        os.close(end)


def log_of(project) -> str:
    return (project / 'logs' / 'errorengine.log').read_text(encoding='utf-8')


def in_terminal(terminal, project, env, *options):
    """serve.py with these options, started with someone at the terminal."""
    return subprocess.Popen([sys.executable, 'serve.py', '--ask-password', *options], cwd=project, env=env,
                            stdin=terminal[1], stdout=terminal[1], stderr=terminal[1], start_new_session=True)


def answer(terminal, question, text='') -> str:
    """Types an answer when the question shows; returns what was written until then."""
    written = ''
    while question not in written:
        assert select.select([terminal[0]], [], [], 60)[0], written
        written += os.read(terminal[0], 1000).decode()
    os.write(terminal[0], f'{text}\n'.encode())
    return written


def run(project, env, *options):
    """Runs serve.py with these options, which does one thing and stops; returns its exit code and what it wrote."""
    result = subprocess.run([sys.executable, 'serve.py', *options], cwd=project, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=60)
    assert 'Traceback' not in result.stderr, result.stderr
    return result.returncode, result.stderr


def test_it_writes_its_settings_asks_for_the_password_and_signs_in_with_it(new_installation, terminal):
    project, port, env = new_installation
    server = in_terminal(terminal, project, env)
    try:
        assert 'the user admin' in answer(terminal, 'Password: ', '1234567')
        assert 'fewer than 8 characters' in answer(terminal, 'Password: ', PASSWORD)
        answer(terminal, 'Again: ', 'another password')
        assert 'different' in answer(terminal, 'Password: ', PASSWORD)
        answer(terminal, 'Again: ', PASSWORD)
        answer(terminal, f'Ready: open http://127.0.0.1:{port}')
        browser, address = requests.Session(), f'http://127.0.0.1:{port}'
        token = re.search(r'name="csrf_token" value="([^"]+)"', browser.get(f'{address}/login', timeout=30).text)[1]
        browser.post(f'{address}/login', timeout=30,
                     data={'username': 'admin', 'password': PASSWORD, 'csrf_token': token})
        assert browser.get(f'{address}/settings', timeout=30, allow_redirects=False).status_code == 200
    finally:
        server.kill()
        server.wait()
    # .env.example with the three settings filled in, readable only by its owner
    saved = dotenv_values(project / '.env')
    Fernet(saved['ERRORENGINE_ENCRYPTION_KEY'])
    example = (project / '.env.example').read_text(encoding='utf-8')
    for name in NEW_SETTINGS:
        assert saved[name]
        example = example.replace(f'{name}=\n', f'{name}={saved[name]}\n')
    assert (project / '.env').read_text(encoding='utf-8') == example
    assert (project / '.env').stat().st_mode & 0o077 == 0
    assert PASSWORD not in log_of(project) and saved['ERRORENGINE_ENCRYPTION_KEY'] not in log_of(project)


@pytest.mark.parametrize('options, anybody', [([], True), (['--ask-password'], False)])
def test_a_service_starts_without_a_password_and_says_how_to_set_one(new_installation, terminal, options, anybody):
    """There may be a terminal, but nobody looks at it."""
    project, port, env = new_installation
    # A .env written by hand: what is in it stays
    mine = 'TIMEZONE=Asia/Tokyo\n# mine\nMAX_ROWS=5'
    (project / '.env').write_text(f'ERRORENGINE_ENCRYPTION_KEY=\n{mine}', encoding='utf-8')
    server = start(project, port, env, ['serve.py', *options], stdin=terminal[1] if anybody else subprocess.DEVNULL)
    try:
        page = requests.get(f'http://127.0.0.1:{port}/login', timeout=30).text
    finally:
        server.kill()
        server.wait()
    assert 'There is no password yet' in page and 'serve.py --set-password' in page
    key = dotenv_values(project / '.env')['ERRORENGINE_ENCRYPTION_KEY']
    assert key and (project / '.env').read_text(encoding='utf-8') == f'ERRORENGINE_ENCRYPTION_KEY={key}\n{mine}'


def test_a_new_password(new_installation, terminal):
    """In a new installation, where it is the first command with Docker, and then in place of the one there."""
    project, port, env = new_installation

    def saved():
        return dotenv_values(project / '.env')['ERRORENGINE_PASSWORD_HASH']
    for password in (PASSWORD, 'another password'):
        command = in_terminal(terminal, project, env, '--set-password')
        answer(terminal, 'Password: ', password)
        answer(terminal, 'Again: ', password)
        answer(terminal, 'uses it from its next start')
        assert command.wait(30) == 0 and check_password_hash(saved(), password)
    assert not (project / 'instance').exists()   # it did not start
    # Without a terminal nobody can type it, and one set in the environment wins over .env
    code, said = run(project, env, '--set-password')
    assert code == 1 and 'so it needs a terminal' in said and check_password_hash(saved(), password)


def test_a_new_key_goes_before_the_old_one(new_installation):
    """The first one encrypts, and the others still read what is there. Without an old one, it writes the first."""
    project, port, env = new_installation

    def saved():
        return dotenv_values(project / '.env', encoding='utf-8-sig')['ERRORENGINE_ENCRYPTION_KEY'].split(',')
    assert run(project, env, '--change-key')[0] == 0 and len(saved()) == 1
    old = Fernet.generate_key().decode()
    # As saved by Notepad: its first characters are not part of the first name
    (project / '.env').write_text(f'ERRORENGINE_ENCRYPTION_KEY={old}\nMAX_ROWS=5\n', encoding='utf-8-sig')
    code, said = run(project, env, '--change-key')
    keys = saved()
    assert code == 0 and len(keys) == 2 and keys[1] == old != keys[0] and Fernet(keys[0]) and keys[0] not in said
    assert dotenv_values(project / '.env')['MAX_ROWS'] == '5'
    # The one in the environment wins over .env: a new one there would change nothing
    code, said = run(project, dict(env, ERRORENGINE_ENCRYPTION_KEY=Fernet.generate_key().decode()), '--change-key')
    assert code == 1 and 'ERRORENGINE_ENCRYPTION_KEY is set in the environment' in said and saved() == keys


@pytest.mark.parametrize('elsewhere', [False, True])
def test_a_database_that_lost_its_key_does_not_get_a_new_one(new_installation, tmp_path, elsewhere):
    """
    A new one could not read the passwords saved with the old one: ErrorEngine stops before it touches the database.
    """
    project, port, env = new_installation
    database = (tmp_path / 'data' if elsewhere else project / 'instance') / 'errorengine.db'
    database.parent.mkdir()
    database.touch()
    if elsewhere:
        env['DATABASE_URL'] = f'sqlite:///{database.as_posix()}'
    code, said = run(project, env)
    assert code == 1 and 'ERRORENGINE_ENCRYPTION_KEY is missing' in said
    assert not (project / '.env').exists() and database.stat().st_size == 0


@NOT_ON_WINDOWS
def test_in_a_container_or_where_the_time_zone_is_not_known(tmp_path, monkeypatch):
    """In Docker .env is a link to the one in the volume, and it stays a link. The time zone is UTC."""
    for name in NEW_SETTINGS:
        monkeypatch.setenv(name, '')
    monkeypatch.setenv('DATABASE_URL', f"sqlite:///{(tmp_path / 'ee.db').as_posix()}")
    monkeypatch.setattr(first_start, 'ENV_FILE', tmp_path / '.env')
    monkeypatch.setattr(first_start.tzlocal, 'get_localzone_name', lambda: 1 / 0)
    (tmp_path / 'data').mkdir()
    (tmp_path / '.env').symlink_to(tmp_path / 'data' / '.env')
    first_start.complete_settings(ask_password=False)
    assert (tmp_path / '.env').is_symlink() and dotenv_values(tmp_path / 'data' / '.env')['TIMEZONE'] == 'UTC'


@pytest.mark.skipif(sys.platform == 'darwin', reason='macOS has no 127.0.0.2, here in the place of another computer')
def test_only_this_computer_reaches_it_unless_the_settings_say_otherwise(new_installation):
    project, port, env = new_installation
    for settings, options, others, says in (
            ({}, [], False, f'Ready: open http://127.0.0.1:{port}. Only this computer can reach it'),
            ({'ERRORENGINE_HOST': '0.0.0.0'}, [], True, 'Listening on 0.0.0.0 without HTTPS'),
            ({'ERRORENGINE_HTTPS': 'true'}, [], False, 'open ErrorEngine at the https:// address of its reverse proxy'),
            # Here the ports that Docker publishes decide: no advice to listen on 127.0.0.1, where nobody could reach it
            ({}, ['--in-container'], True, f'Ready on port {port} of the container')):
        server = start(project, port, dict(env, **settings), ['serve.py', *options])
        try:
            requests.get(f'http://127.0.0.1:{port}/api/health', timeout=30)   # the start is over
            with socket.socket() as other:
                other.settimeout(5)
                assert (other.connect_ex(('127.0.0.2', port)) == 0) is others
        finally:
            server.kill()
            server.wait()
        assert says in log_of(project)
        (project / 'logs' / 'errorengine.log').unlink()


# What start.sh asks of python3 (its version, a virtual environment), and of the Python in it (the packages, serve.py)
READY = '[ "$1" = -c ] && exit 0; mkdir -p venv/bin; '
PYTHON = READY + 'printf "#!/bin/sh\\n{}" > venv/bin/python; chmod +x venv/bin/python'
RUNS = PYTHON.format('echo ran \\$# \\$*')


@NOT_ON_WINDOWS
@pytest.mark.parametrize('python3, drivers, code, says', [
    ('exit 1', '', 1, 'needs Python 3.11+'), (READY + 'echo no ensurepip; exit 1', '', 1, 'no ensurepip'),
    (PYTHON.format('echo no network; exit 1'), '', 1, 'no network\n[ERROR] The dependencies are not all installed'),
    (RUNS, 'requirements-drivers.txt', 0, 'ran 4 serve.py --ask-password --backup my copy.db\n'),
    (RUNS, 'requirements-override.txt', 0, 'install -r requirements.txt -r requirements-override.txt')])
def test_start_sh_prepares_python_or_says_what_is_missing(new_installation, tmp_path, python3, drivers, code, says):
    """From another folder, with a python3 of its own. A virtual environment left half made is not kept."""
    project, port, env = new_installation
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'bin' / 'python3').write_text(f'#!/bin/sh\n{python3}\n', encoding='utf-8')
    (tmp_path / 'bin' / 'python3').chmod(0o755)
    if drivers:
        (project / drivers).touch()
    result = subprocess.run(['bash', str(project / 'start.sh'), '--backup', 'my copy.db'], cwd=tmp_path, timeout=60,
                            capture_output=True, text=True, env=dict(env, PATH=f"{tmp_path / 'bin'}:{env['PATH']}"))
    assert result.returncode == code and says in result.stdout, result.stdout + result.stderr
    assert (project / 'venv').exists() is ('venv/bin/python;' in python3) and not (tmp_path / 'venv').exists()


def test_start_bat_does_the_same():
    """It runs only on Windows: here, only the lines that choose the files to install and pass the options."""
    script = (ROOT / 'start.bat').read_text(encoding='utf-8')
    assert ('set DRIVERS=requirements-drivers.txt\n'
            'if exist requirements-override.txt set DRIVERS=requirements-override.txt\n') in script
    assert '-m pip install -r requirements.txt -r %DRIVERS% ' in script
    assert 'python.exe serve.py --ask-password %*\nif not "%~1"=="" exit /b %errorlevel%\n' in script
