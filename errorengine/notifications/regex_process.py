"""
Runs the regular expressions of the routing rules in a process of their own. Some of them would take years on a few
dozen characters, and Python can neither stop one nor let the other threads work in the meantime: whoever writes in a
source could stop ErrorEngine. The process ends by itself when an expression takes too long, and when ErrorEngine ends.
"""
import atexit
import json
import re
import subprocess
import sys
import threading

# One line in, one line out. The watchdog of faulthandler is a thread in C: it can end the process while re is busy
WORKER = """
import faulthandler, json, re, sys
for line in sys.stdin:
    seconds, pattern, flags, text = json.loads(line)
    faulthandler.dump_traceback_later(seconds, exit=True)
    found = re.search(pattern, text, flags) is not None
    faulthandler.cancel_dump_traceback_later()
    print(json.dumps(found), flush=True)
"""

_lock = threading.Lock()
_process = None


def _start():
    return subprocess.Popen(
        [sys.executable, '-I', '-c', WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding='ascii', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


@atexit.register
def stop():
    """Ends the process, if there is one, and closes its pipes. The next expression starts another."""
    global _process
    if _process is not None:
        _process.kill()
        _process.communicate()
        _process = None


def found(pattern: str, text: str, ignore_case: bool, seconds: float) -> bool:
    """Whether the expression, which must be valid, is found in the text; TimeoutError after this many seconds."""
    global _process
    flags = int(re.IGNORECASE if ignore_case else 0)
    with _lock:
        if _process is None or _process.poll() is not None:
            stop()
            _process = _start()
        _process.stdin.write(json.dumps([seconds, pattern, flags, text]) + '\n')
        _process.stdin.flush()
        answer = _process.stdout.readline()
        if not answer:
            stop()
            raise TimeoutError(f'no answer within {seconds:g} seconds')
        return json.loads(answer)
