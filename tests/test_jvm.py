"""
Java for the IBM i driver (jvm.py): which one of the computer it starts, what it says when there is none, and its
start, once for the whole process. The Javas are folders with the files an installer leaves.
"""
import sys
import threading
import time
import types

import pytest

from errorengine.sources.db_drivers import jvm


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """A computer without Java, with jt400.jar in its place; computer.java(...) installs one."""
    (tmp_path / 'installed').mkdir()
    (tmp_path / 'jt400.jar').touch()
    jpype = types.ModuleType('jpype')
    jpype.found, jpype.started = None, []

    def default_path():
        if not jpype.found:
            raise ValueError('No JVM shared library file found')
        return str(jpype.found)

    def start_jvm(library, classpath):
        assert not jpype.started, 'Java is started once'
        time.sleep(0.05)
        jpype.started.append((library, classpath))
    jpype.getDefaultJVMPath, jpype.startJVM = default_path, start_jvm
    jpype.isJVMStarted = lambda: bool(jpype.started)

    def install(folder, version):
        library = tmp_path / folder / jvm.LIBRARY
        library.parent.mkdir(parents=True)
        library.touch()
        if version:
            (tmp_path / folder / 'release').write_text(f'IMPLEMENTOR="Someone"\nJAVA_VERSION="{version}"\n')
        return library
    jpype.java = install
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
    """What JPype finds, then the PATH, then the installed ones; a Java 8, there for other programs, is passed over."""
    assert jvm.needs() == ['Java 11 or later']
    with pytest.raises(RuntimeError, match='Java was not found. IBM i needs Java 11 or later: install it'):
        jvm.find_java()

    computer.found = old = computer.java('installed/jre1.8.0_401', '1.8.0_401')
    computer.java('installed/very-old', None)
    with pytest.raises(RuntimeError, match='The Java found is too old: .*jre1.8.0_401'):
        jvm.find_java()

    # Found without a restart, as soon as it is there; of two, the newest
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
    assert jvm.find_java() == computer.found != old


def test_the_folder_in_the_settings_comes_before_every_other(computer, tmp_path, monkeypatch):
    computer.java('installed/jre-21', '21')
    chosen = computer.java('chosen', '11.0.1')
    monkeypatch.setenv('ERRORENGINE_JAVA_HOME', str(tmp_path / 'chosen'))
    # JPype looks there first (JAVA_HOME)
    computer.getDefaultJVMPath = lambda: str(chosen) if jvm.os.environ['JAVA_HOME'] == str(tmp_path / 'chosen') else ''
    assert jvm.find_java() == chosen
    # A folder without Java is said, not passed over
    computer.getDefaultJVMPath = lambda: str(tmp_path / 'installed' / 'jre-21' / jvm.LIBRARY)
    with pytest.raises(RuntimeError, match='There is no Java in .*chosen, the folder in ERRORENGINE_JAVA_HOME'):
        jvm.find_java()


def test_what_the_driver_needs(computer, monkeypatch):
    from errorengine.sources.db_drivers.ibmi import IBMiDriver
    monkeypatch.setattr(IBMiDriver, 'installed', classmethod(lambda cls: False))
    assert [need.split('==')[0] for need in IBMiDriver.needs()] == ['JPype1']
    monkeypatch.setattr(IBMiDriver, 'installed', classmethod(lambda cls: True))
    jvm.JT400_JAR.unlink()
    assert IBMiDriver.needs() == ['Java 11 or later', 'lib/jt400.jar']
    with pytest.raises(FileNotFoundError, match=r'jt400.jar not found at .*\nDownload it from https://repo1.maven.org'):
        jvm.ensure_started()


def test_java_starts_once_with_threads_in_parallel(computer):
    library = computer.java('installed/jre-21', '21')
    errors, barrier = [], threading.Barrier(4)

    def worker():
        barrier.wait()
        try:
            jvm.ensure_started()
        except BaseException as e:
            errors.append(e)
    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and computer.started == [(str(library), [str(jvm.JT400_JAR)])]


def test_a_java_that_does_not_start_says_why_at_every_check(computer):
    """A JVM does not start twice in a process: the checks after the first said only "No module named 'java'"."""
    computer.java('installed/jre-21', '21')
    starts = []

    def refused(*args, **kwargs):
        starts.append(True)
        raise RuntimeError('Java version too old. Java 9 or later is required')
    computer.startJVM = refused
    for _ in range(3):
        with pytest.raises(RuntimeError, match=r'^Java did not start, from .*: Java version too old\. Java 9 or later '
                                               r'is required\. IBM i needs Java 11 or later .*restart ErrorEngine'):
            jvm.ensure_started()
    assert starts == [True] and jvm.needs() == ['a restart, because Java did not start']
