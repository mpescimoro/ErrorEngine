"""
Java for the IBM i driver: which one of this computer to start, and its start, once for the whole process.
"""
import logging
import os
import re
import shutil
import sys
import threading
from pathlib import Path

from errorengine import JT400_JAR

logger = logging.getLogger(__name__)

MIN_VERSION = 11
JT400_URL = 'https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar'

# The library that starts Java, inside its folder, and where the installers put that folder. JPype alone misses most
# of those on Windows: it looks at JAVA_HOME, which they leave to who installs, and at a registry key of old ones
if sys.platform == 'win32':
    LIBRARY = Path('bin/server/jvm.dll')
    INSTALLED = Path(os.environ.get('ProgramFiles') or 'C:/Program Files'), '*/*[0-9]*'
else:
    LIBRARY = Path('lib/server/libjvm.so')
    INSTALLED = Path('/usr/lib/jvm'), '*'

_started = False
# Queries run in parallel: only one thread may start Java, the others wait for it
_lock = threading.Lock()
# Why Java did not start: it does not start twice in a process, so every check says why until a restart
_failure = None


def ensure_started():
    """Starts Java if it is not running yet (once, even with threads in parallel)."""
    if _started:
        return
    with _lock:
        if not _started:
            _start()


def _start():
    global _started, _failure
    import jpype

    if _failure:
        raise RuntimeError(_failure)
    if not jpype.isJVMStarted():
        if not JT400_JAR.exists():
            raise FileNotFoundError(f"jt400.jar not found at {JT400_JAR}\nDownload it from {JT400_URL} and save it "
                                    "there with that name (docs/ibmi-driver.md)")
        library = find_java()
        try:
            jpype.startJVM(str(library), classpath=[str(JT400_JAR)])
        except Exception as e:
            _failure = (f"Java did not start, from {library}: {str(e).rstrip('.')}. IBM i needs Java {MIN_VERSION} or "
                        "later (docs/ibmi-driver.md); restart ErrorEngine once it is fixed")
            raise RuntimeError(_failure) from e
        logger.info(f"Java {version(library) or ''} started for IBM i, from {library}")
    import jpype.imports  # Enables Java imports
    _started = True


def find_java() -> Path:
    """The library of the Java to start: the one of ERRORENGINE_JAVA_HOME, or the first new enough of this computer."""
    given = os.environ.get('ERRORENGINE_JAVA_HOME')
    if given:
        os.environ['JAVA_HOME'] = given   # where JPype looks first
        library = _found_by_jpype()
        if library is None or Path(given).resolve() not in library.resolve().parents:
            raise RuntimeError(f"There is no Java in {given}, the folder in ERRORENGINE_JAVA_HOME (.env): it is the "
                               "one that contains bin")
        return library
    old = None
    for library in _candidates():
        if library is None or not library.is_file():
            continue
        if version(library) >= MIN_VERSION:
            return library
        old = old or library
    if old:
        raise RuntimeError(f"The Java found is too old: {old}. IBM i needs Java {MIN_VERSION} or later: install it "
                           "and try again (docs/ibmi-driver.md)")
    raise RuntimeError(f"Java was not found. IBM i needs Java {MIN_VERSION} or later: install it and try again "
                       "(docs/ibmi-driver.md)")


def _candidates():
    """What JPype finds (JAVA_HOME, then the usual places), the Java in the PATH, the installed ones, newest first."""
    yield _found_by_jpype()
    in_path = shutil.which('java')
    if in_path:
        yield Path(in_path).resolve().parent.parent / LIBRARY
    folder, names = INSTALLED
    yield from sorted(folder.glob(f'{names}/{LIBRARY.as_posix()}'), key=version, reverse=True)


def _found_by_jpype():
    import jpype
    try:
        return Path(jpype.getDefaultJVMPath())
    except ValueError:   # none, or one that this Python cannot start
        return None


def version(library: Path) -> int:
    """The version of the Java this library is part of, as 21; 1 or 0 for the old ones ("1.8.0", or not said)."""
    for folder in library.parents[:4]:
        try:
            text = (folder / 'release').read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        found = re.search(r'^JAVA_VERSION="(\d+)', text, re.M)
        return int(found.group(1)) if found else 0
    return 0


def needs() -> list:
    """What IBM i still needs on this computer, for the pages."""
    if _started:
        return []
    if _failure:
        return ['a restart, because Java did not start']
    missing = []
    try:
        find_java()
    except RuntimeError:
        missing.append(f'Java {MIN_VERSION} or later')
    if not JT400_JAR.exists():
        missing.append('lib/jt400.jar')
    return missing
