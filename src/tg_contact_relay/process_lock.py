"""One local process per SQLite instance, on Windows and Unix."""
from pathlib import Path


class ProcessLock:
    def __init__(self, path: str | Path):
        self.path = Path(str(path) + ".lock")
        self.file = None
        self.acquired = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+b")
        try:
            self.file.seek(0)
            if not self.file.read(1):
                self.file.write(b"0")
                self.file.flush()
            self.file.seek(0)
            import os
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            raise RuntimeError("Another relay process owns this database") from None
        self.acquired = True
        return self

    def __exit__(self, *_):
        if self.file:
            self.file.close()
        self.file = None
        self.acquired = False
