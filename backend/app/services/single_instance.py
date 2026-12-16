"""Cross-platform single-instance lock for process-local job state."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO


@dataclass
class _HeldLock:
    file: BinaryIO
    count: int


_HELD: dict[str, _HeldLock] = {}


class SingleInstanceLock:
    """Hold an exclusive lock on a data-directory file.

    The lock complements the deployment's ``--workers 1`` setting: a second
    Uvicorn process cannot start a job manager against the same data directory.
    Multiple app instances in the same test process share the lock by reference
    count; separate processes still contend for the OS-level lock.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._key = str(path.resolve())
        self._file: BinaryIO | None = None

    @property
    def acquired(self) -> bool:
        return self._key in _HELD

    def acquire(self) -> None:
        held = _HELD.get(self._key)
        if held is not None:
            held.count += 1
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                if file.read(1) == b"":
                    file.write(b"\0")
                    file.flush()
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            file.close()
            raise RuntimeError(
                "TubeMax requires exactly one worker for one data directory; "
                "another process already owns the job-state lock."
            ) from exc
        _HELD[self._key] = _HeldLock(file=file, count=1)
        self._file = file

    def release(self) -> None:
        held = _HELD.get(self._key)
        if held is None:
            return
        held.count -= 1
        if held.count > 0:
            return
        _HELD.pop(self._key, None)
        file = held.file
        try:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            file.close()
            if self._file is file:
                self._file = None
