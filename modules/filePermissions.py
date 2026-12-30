# Makes private files readable and writable by their owner only (0600) on Mac and Linux.
# This module has no import side effects so it can be tested without loading globals.py.
import os
import platform
import stat


def make_private(paths, osName=None):
    """Set each existing file to 0600 unless it already is. Does nothing on Windows.

    Never raises. Returns a list of (path, error) for files that could not be changed."""
    if osName is None:
        osName = platform.system()
    failures = []
    if osName == 'Windows':
        return failures
    for path in paths:
        try:
            if os.path.isfile(path) and stat.S_IMODE(os.stat(path).st_mode) != 0o600:
                os.chmod(path, 0o600)
        except Exception as err:
            failures.append((path, err))
    return failures
