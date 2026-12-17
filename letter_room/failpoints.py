"""Named places where the crash tests can kill the worker, right after something committed.

    crash_here("read_letter:after_save")

Does nothing unless the worker was started with FAILPOINT_FILE, which only the tests set.
A test writes one failpoint name into that file. The first worker to reach that point
deletes the file and SIGKILLs itself, so it fires exactly once: the restarted worker, and
the replay that follows, run straight through. Deterministic, unlike killing on a timer.
"""

import logging
import os
import signal
from pathlib import Path

log = logging.getLogger("letter_room.failpoints")

ENV = "FAILPOINT_FILE"


def arm(path: Path, name: str) -> None:
    """Used by tests: the next worker to reach `name` dies there."""
    path.write_text(name)


def crash_here(name: str) -> None:
    path = os.environ.get(ENV)
    if not path:
        return
    try:
        armed = Path(path).read_text().strip()
    except FileNotFoundError:
        return
    if armed != name:
        return
    try:
        os.remove(path)  # claim it; whoever loses the race carries on
    except FileNotFoundError:
        return
    log.warning("failpoint %s: killing this worker", name)
    os.kill(os.getpid(), signal.SIGKILL)
