"""Importing this puts every temporary folder this process and its children make inside one folder, removed at exit."""
import atexit
import contextlib
import os
import shutil
import stat
import tempfile


def remove(folder: str) -> None:
    def writable(delete, path, _):
        """Windows refuses to delete the read-only files git keeps in .git."""
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE)
            delete(path)
    shutil.rmtree(folder, onerror=writable)


tempfile.tempdir = tempfile.mkdtemp(prefix="script-tests-")
os.environ.update(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), tempfile.tempdir))
atexit.register(remove, tempfile.tempdir)
