"""
Java for the IBM i driver (jvm.py): which Java of the computer it chooses, what it says when there is none, and its
start, once for the whole process. Here a Java is a folder with the files that an installer leaves.
"""
import sys
import time
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

from errorengine.sources.db_drivers import jvm
from errorengine.sources.db_drivers.ibmi import IBMiDriver


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """A computer without Java, with jt400.jar in its place; computer.java(folder, version) installs a Java."""
    (tmp_path / 'jt400.jar').touch()
    jpype = types.ModuleType('jpype')
    jpype.found, jpype.started = None, []   # what JPype finds by itself, and the starts

    def start_jvm(library, classpath):
        time.sleep(0.05)
        jpype.started.append((library, classpath))

    def install(folder, version):
        library = tmp_path / folder / jvm.LIBRARY
        library.parent.mkdir(parents=True)
        library.touch()
        if version:
            (tmp_path / folder / 'release').write_text(f'IMPLEMENTOR="Someone"\nJAVA_VERSION="{version}"\n')
        return library
    jpype.getDefaultJVMPath = lambda: str(jpype.found or int('No JVM found'))   # ValueError
    jpype.isJVMStarted = lambda: bool(jpype.started)
    jpype.startJVM, jpype.java = start_jvm, install
    monkeypatch.setitem(sys.modules, 'jpype', jpype)
    monkeypatch.setitem(sys.modules, 'jpype.imports', types.ModuleType('jpype.imports'))
    monkeypatch.setattr(jvm, 'INSTALLED', (tmp_path / 'installed', '*'))
    monkeypatch.setattr(jvm, 'JT400_JAR', tmp_path / 'jt400.jar')
    monkeypatch.setattr(jvm, '_started', False)
    monkeypatch.setattr(jvm, '_failure', None)
    monkeypatch.setenv('PATH', str(tmp_path / 'nothing'))
    monkeypatch.setenv('JAVA_HOME', '')
    monkeypatch.delenv('ERRORENGINE_JAVA_HOME', raising=False)
    return jpype


def test_the_first_java_new_enough_in_the_order_of_where_it_looks(computer, tmp_path, monkeypatch):
    """What JPype finds, then the PATH, then the installed ones. A Java 8, there for other programs, is passed over."""
    with pytest.raises(RuntimeError, match='Java was not found. IBM i needs Java 11 or later: install it'):
        jvm.find_java()
    computer.found = computer.java('installed/jre1.8.0_401', '1.8.0_401')
    computer.java('installed/very-old', None)
    with pytest.raises(RuntimeError, match='The Java found is too old: .*jre1.8.0_401'):
        jvm.find_java()
    # Found as soon as it is there, without a restart; of two, the newest
    computer.java('installed/jdk-17.0.9', '17.0.9')
    newest = computer.java('installed/jre-21.0.5', '21.0.5')
    assert jvm.find_java() == newest and jvm.needs() == []
    in_path = computer.java('elsewhere/jdk-11', '11.0.2')
    program = tmp_path / 'elsewhere' / 'jdk-11' / 'bin' / ('java.exe' if sys.platform == 'win32' else 'java')
    program.parent.mkdir(exist_ok=True)
    program.touch(mode=0o755)
    monkeypatch.setenv('PATH', str(program.parent))
    assert jvm.find_java() == in_path
    computer.found = computer.java('usual/java-11', '11')
    assert jvm.find_java() == computer.found


def test_the_folder_in_the_settings_comes_before_every_other(computer, tmp_path, monkeypatch):
    other, chosen = computer.java('installed/jre-21', '21'), computer.java('chosen', '11.0.1')
    folder = str(tmp_path / 'chosen')
    monkeypatch.setenv('ERRORENGINE_JAVA_HOME', folder)
    # JPype looks in JAVA_HOME first
    computer.getDefaultJVMPath = lambda: str(chosen if jvm.os.environ['JAVA_HOME'] == folder else other)
    assert jvm.find_java() == chosen
    # A folder without Java is an error: it is not passed over
    computer.getDefaultJVMPath = lambda: str(other)
    with pytest.raises(RuntimeError, match='There is no Java in .*chosen, the folder in ERRORENGINE_JAVA_HOME'):
        jvm.find_java()


def test_what_the_driver_needs(computer, monkeypatch):
    monkeypatch.setattr(IBMiDriver, 'library', 'not_installed_here')
    assert [need.split('==')[0] for need in IBMiDriver.needs()] == ['JPype1']
    monkeypatch.setattr(IBMiDriver, 'library', '')
    jvm.JT400_JAR.unlink()
    assert IBMiDriver.needs() == ['Java 11 or later', 'lib/jt400.jar']
    with pytest.raises(FileNotFoundError, match=r'jt400.jar not found at .*\nDownload it from https://repo1.maven.org'):
        jvm.ensure_started()


def test_java_starts_once_with_threads_in_parallel(computer):
    library = computer.java('installed/jre-21', '21')
    with ThreadPoolExecutor(4) as pool:
        for started in [pool.submit(jvm.ensure_started) for _ in range(4)]:
            started.result()
    assert computer.started == [(str(library), [str(jvm.JT400_JAR)])]


def test_a_java_that_does_not_start_says_why_at_every_check(computer):
    """
    Java does not start twice in a process: the checks after the first one would only say "No module named 'java'".
    """
    computer.java('installed/jre-21', '21')
    starts = []
    computer.startJVM = lambda *args, **kwargs: starts.append(1) or int('too old')
    for _ in range(3):
        with pytest.raises(RuntimeError, match=r"^Java did not start, from .*'too old'. IBM i .*restart ErrorEngine"):
            jvm.ensure_started()
    assert starts == [1] and jvm.needs() == ['a restart, because Java did not start']
