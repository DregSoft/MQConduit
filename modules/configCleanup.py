# Removes the old wake settings from the config file.
# This module has no import side effects so it can be tested without loading globals.py.
import json
import os
import tempfile

REMOVED_SETTINGS = ('WAKE', 'PASWD', 'WAKE_LEVEL', 'WAKE_PASWD')


def save_config_safely(config, path):
    """Write the config to a temporary file in the same folder, then swap it in with os.replace."""
    folder = os.path.dirname(os.path.abspath(path))
    fd, temp_path = tempfile.mkstemp(prefix='.config-', suffix='.tmp', dir=folder)
    try:
        with os.fdopen(fd, 'w') as temp_file:
            json.dump(config, temp_file, indent=4)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        # keep the original file's permissions (mkstemp makes the file private by default)
        try:
            os.chmod(temp_path, os.stat(path).st_mode & 0o7777)
        except FileNotFoundError:
            pass
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def remove_wake_settings(config, path):
    """Delete the wake settings from the dict. Save the file only if any were there. Returns True if it saved."""
    found = [key for key in REMOVED_SETTINGS if key in config]
    if not found:
        return False
    for key in found:
        del config[key]
    save_config_safely(config, path)
    return True
