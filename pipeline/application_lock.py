import os

from pathlib import Path


class ApplicationLock:

    def __init__(self, lock_path):

        self.lock_path = Path(lock_path)

        self.lock_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.handle = None

    def acquire(self):

        if self.handle is not None:
            return True

        handle = self.lock_path.open("a+b")

        try:

            handle.seek(0, os.SEEK_END)

            if handle.tell() == 0:

                handle.write(b"\0")

                handle.flush()

            handle.seek(0)

            if os.name == "nt":

                import msvcrt

                msvcrt.locking(
                    handle.fileno(),
                    msvcrt.LK_NBLCK,
                    1
                )

            else:

                import fcntl

                fcntl.flock(
                    handle.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB
                )

        except OSError:

            handle.close()

            return False

        self.handle = handle

        return True

    def release(self):

        if self.handle is None:
            return

        try:

            self.handle.seek(0)

            if os.name == "nt":

                import msvcrt

                msvcrt.locking(
                    self.handle.fileno(),
                    msvcrt.LK_UNLCK,
                    1
                )

            else:

                import fcntl

                fcntl.flock(
                    self.handle.fileno(),
                    fcntl.LOCK_UN
                )

        finally:

            self.handle.close()

            self.handle = None

    def __enter__(self):

        if not self.acquire():

            raise RuntimeError(
                "Another ClipForge orchestrator is running."
            )

        return self

    def __exit__(
        self,
        exc_type,
        exc_value,
        traceback
    ):

        self.release()