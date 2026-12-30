"""Native app control for macOS and Windows.

Every platform exposes the same functions, so osc2ascript doesn't build AppleScript or PowerShell:

    is_installed(app)  is_running(app)  activate(app)  show(app)
    maximize(app)      minimize(app)    hide(app)      quit(app, on_error=None)

Each function raises AppControlError with a message for the user when it can't do what was asked.
App names are matched the way the old scripts matched them: on macOS by app name through Launch Services
(so apps are found wherever they're installed), on Windows by process name with or without ".exe".

Names that don't match an app exactly can be matched to the closest app on the machine. The first time,
the action fails with a suggestion ("Did you mean Spotify?"), which goes into ``suggestionQueue`` for the
MQConduit window. Once the user accepts it, the match is saved in the app-matches file (see
``set_alias_file``) and used from then on.

Platform modules (pyobjc on macOS, psutil, ctypes and winreg on Windows) are imported on first use, so this
file imports cleanly anywhere, including in tests.
"""

import difflib
import json
import ntpath
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections import deque


class AppControlError(Exception):
    pass


class LaunchNotFound(AppControlError):
    """Windows couldn't find the program to start."""


class AppNotFound(AppControlError):
    """No app by that name. ``suggestion`` is the closest match on this machine, or None."""

    def __init__(self, requested, suggestion=None):
        self.requested = requested
        self.suggestion = suggestion
        message = f'App not found: {requested}'
        if suggestion:
            message += f' (did you mean {suggestion["name"]}?)'
        super().__init__(message)


# Waits between an action and the app reaching the new state. They're polled, so they only cost time when
# the app is slow.
SHOW_TIMEOUT = 1.0
LAUNCH_WINDOW_TIMEOUT = 5.0
# activate/hide on Windows for an app that isn't running: the longest to wait for its main window (Wireless
# Workbench shows it 20+ s after its splash screen), and for how long after minimizing a window to minimize it
# again if the app shows it again itself.
LAUNCH_HIDE_TIMEOUT = 60.0
LAUNCH_HIDE_SETTLE = 2.0
QUIT_TIMEOUT = 5.0
BUTTON_RELEASE_TIMEOUT = 3.0
POLL = .025


def _wait(condition, timeout, poll=POLL):
    """Poll ``condition`` until it's true or ``timeout`` runs out. Returns its last result."""
    deadline = time.monotonic() + timeout
    while True:
        result = condition()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(poll)


# --------------------------------------------------------------------------------------------- macOS

class MacApps:
    """macOS through NSWorkspace and NSRunningApplication: no osascript processes and no Automation prompts.

    An app is either a name ("Spotify"), found through Launch Services wherever it's installed, or a record
    from the matches file: {'name': ...} for a suggested match, plus 'path' for an app the user picked."""

    APP_FOLDERS = ('/Applications', '/Applications/Utilities', '/System/Applications',
                   '/System/Applications/Utilities', '~/Applications')

    def __init__(self):
        self._bundle_ids = {}

    @staticmethod
    def _appkit():
        import AppKit
        return AppKit

    @staticmethod
    def label(app):
        return app['name'] if isinstance(app, dict) else app

    @staticmethod
    def _path(app):
        return app.get('path') if isinstance(app, dict) else None

    def _app_path(self, app):
        """The app bundle's path: the picked path, or Launch Services' answer for the name."""
        return self._path(app) or self._appkit().NSWorkspace.sharedWorkspace().fullPathForApplication_(self.label(app))

    def _bundle_id(self, app):
        key = self._path(app) or self.label(app)
        bundle_id = self._bundle_ids.get(key)
        if bundle_id is None:
            path = self._app_path(app)
            bundle = self._appkit().NSBundle.bundleWithPath_(path) if path else None
            bundle_id = bundle.bundleIdentifier() if bundle else None
            if bundle_id:
                self._bundle_ids[key] = bundle_id
        return bundle_id

    def running_app(self, app):
        """The NSRunningApplication for an app, or None if it isn't running.
        Looked up by bundle id, because process names can differ (LiveProfessor.app runs as "Professor").
        runningApplicationsWithBundleIdentifier_ queries Launch Services each time, so it's current even
        though the backend has no run loop (unlike NSWorkspace.runningApplications)."""
        bundle_id = self._bundle_id(app)
        if not bundle_id:
            return None
        running = self._appkit().NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)
        return running[0] if running else None

    def is_installed(self, app):
        """True if the app can be found: a picked path that still exists, or a name Launch Services knows.
        An unknown name used to make osascript show a "Where is <App>?" chooser, so check this first."""
        path = self._path(app)
        if path:
            return os.path.isdir(path)
        try:
            return bool(self._appkit().NSWorkspace.sharedWorkspace().fullPathForApplication_(self.label(app)))
        except Exception:
            return False

    def candidates(self):
        """Apps in the usual folders, plus one level of subfolders (vendor folders like /Applications/Adobe ...)."""
        found = {}
        for folder in self.APP_FOLDERS:
            folder = os.path.expanduser(folder)
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for entry in entries:
                if entry.name.endswith('.app'):
                    found.setdefault(entry.name[:-4].lower(), {'name': entry.name[:-4]})
                elif entry.is_dir() and not entry.name.startswith('.'):
                    try:
                        for sub in os.scandir(entry.path):
                            if sub.name.endswith('.app'):
                                found.setdefault(sub.name[:-4].lower(), {'name': sub.name[:-4]})
                    except OSError:
                        pass
        return list(found.values())

    def find_exact(self, app):
        return {'name': app} if self.is_installed(app) else None

    @staticmethod
    def record_from_path(path):
        """A matches-file record for an app the user picked."""
        path = os.path.normpath(path)
        if not path.endswith('.app') or not os.path.isdir(path):
            raise AppControlError(f'Not an app: {path}')
        return {'name': os.path.basename(path)[:-4], 'path': path}

    def is_running(self, app):
        if self._bundle_id(app):
            return self.running_app(app) is not None
        # No bundle found by that name: fall back to the process name.
        import psutil
        name = self.label(app)
        return any((proc.info.get('name') or '') == name for proc in psutil.process_iter(['name']))

    def _require(self, app):
        name = self.label(app)
        if not self._path(app) and ('/' in name or '..' in name):
            raise AppControlError(f'Invalid app name: {name}')
        if not self.is_installed(app):
            raise AppControlError(f'App not found: {self._path(app) or name}')

    def _require_running(self, app):
        self._require(app)
        running = self.running_app(app)
        if running is None:
            raise AppControlError(f'{self.label(app)} is not running')
        return running

    def _open(self, app):
        """Launch (or bring forward) through Launch Services, the same as double-clicking the app."""
        target = self._path(app) or self.label(app)
        result = subprocess.run(['open', '-a', target], capture_output=True, text=True, errors='replace', check=False)
        if result.returncode != 0:
            message = (result.stderr or '').strip().splitlines()
            raise AppControlError(f'Could not open {self.label(app)}: {message[0] if message else f"exit code {result.returncode}"}')

    def activate(self, app, hide=False):
        """Bring the app to the front, launching it if needed. (Hiding afterwards is done by the caller.)"""
        self._require(app)
        running = self.running_app(app)
        if running is None:
            self._open(app)
            # Wait for it to register, so a following keystroke or click has an app to go to.
            _wait(lambda: self.running_app(app) is not None, LAUNCH_WINDOW_TIMEOUT)
            return
        AppKit = self._appkit()
        options = AppKit.NSApplicationActivateAllWindows | getattr(AppKit, 'NSApplicationActivateIgnoringOtherApps', 0)
        # Since macOS 14 the system can refuse activation requested by a background app. open -a always works,
        # so it's the fallback.
        if not running.activateWithOptions_(options):
            self._open(app)

    show = activate

    def maximize(self, app):
        # Filling the screen on macOS needs the Accessibility code in osc2ascript (macFillScreen).
        raise AppControlError('maximize is handled by the click_on action on macOS')

    def hide(self, app):
        running = self._require_running(app)
        # hide() returns NO even when the app does hide (seen with TextEdit, macOS 27), and the object's isHidden
        # only updates through a run loop the backend doesn't have. So judge by a fresh lookup instead.
        if running.hide():
            return

        def hidden():
            current = self.running_app(app)
            return current is None or current.isHidden()

        if not _wait(hidden, SHOW_TIMEOUT):
            raise AppControlError(f'Could not hide {self.label(app)}')

    minimize = hide

    # -- which app is in front, or under a point (used by the permission check)

    @staticmethod
    def _window_list():
        """The on-screen windows, front to back, from the window server."""
        import Quartz
        return Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []

    def _owner(self, pid):
        """(name, is_regular_app) for a process id, or None. The Dock, menu bar and other system processes are not
        regular apps."""
        running = self._appkit().NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if running is None or not running.localizedName():
            return None
        return str(running.localizedName()), running.activationPolicy() == 0

    def front_app(self):
        """(name, process id) of the app owning the front normal window, or None if it can't be told.
        Layer 0 only: layers above it are the menu bar, Dock and floating panels. Thin strips (under 100 points) are
        skipped, as macCGFrontWindow does."""
        for info in self._window_list():
            bounds = info.get('kCGWindowBounds') or {}
            if info.get('kCGWindowLayer') == 0 and info.get('kCGWindowAlpha') and bounds.get('Width', 0) >= 100 and bounds.get('Height', 0) >= 100:
                pid = info.get('kCGWindowOwnerPID')
                owner = self._owner(pid)
                return (owner[0], pid) if owner and owner[1] else None
        return None

    def app_at_point(self, x, y):
        """(name, process id) of the app whose window is at screen point x, y (the same top-left coordinates
        pyautogui clicks in), or None. A point on the menu bar, Dock or another system layer gives None, so a
        click there is never counted as a click in some app."""
        for info in self._window_list():
            bounds = info.get('kCGWindowBounds') or {}
            layer = info.get('kCGWindowLayer')
            if not info.get('kCGWindowAlpha') or layer is None or layer < 0:
                continue
            left, top = bounds.get('X', 0), bounds.get('Y', 0)
            width, height = bounds.get('Width', 0), bounds.get('Height', 0)
            if not (left <= x < left + width and top <= y < top + height):
                continue
            if layer == 0 and (width < 20 or height < 20):
                continue
            pid = info.get('kCGWindowOwnerPID')
            owner = self._owner(pid)
            return (owner[0], pid) if owner and owner[1] else None
        return None

    def bring_forward(self, pid):
        """Bring the process with this id to the front. Returns whether macOS accepted the request."""
        AppKit = self._appkit()
        running = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if running is None:
            return False
        options = AppKit.NSApplicationActivateAllWindows | getattr(AppKit, 'NSApplicationActivateIgnoringOtherApps', 0)
        return bool(running.activateWithOptions_(options))

    def quit(self, app, on_error=None):
        """Ask the app to quit, the same as choosing Quit from its menu, so it can save or ask about unsaved work.

        Returns at once; a background thread checks the result. terminate() returns YES even when the app then
        holds the quit for a save prompt, so if the app is still running after QUIT_TIMEOUT, on_error is told
        it may be asking to save. The app is left alone either way."""
        running = self._require_running(app)
        if not running.terminate():
            raise AppControlError(f'{self.label(app)} did not accept the quit request')
        threading.Thread(target=self._finish_quit, args=(app, on_error), daemon=True).start()

    def _finish_quit(self, app, on_error):
        report = on_error or (lambda message: None)
        try:
            if not _wait(lambda: self.running_app(app) is None, QUIT_TIMEOUT, poll=.1):
                report(f'{self.label(app)} is still open after the quit request; it may be asking to save')
        except Exception as err:
            report(f'Quit error: {err}')


# ------------------------------------------------------------------------------------------- Windows

SW_HIDE, SW_SHOWNORMAL, SW_MAXIMIZE, SW_SHOW, SW_MINIMIZE, SW_SHOWMINNOACTIVE, SW_RESTORE = 0, 1, 3, 5, 6, 7, 9
GW_OWNER = 4
GA_ROOT = 2
GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CAPTION = 0x00C00000
WS_EX_TOOLWINDOW = 0x00000080
VK_LBUTTON, VK_RBUTTON, VK_MBUTTON = 0x01, 0x02, 0x04
WM_CLOSE = 0x0010
ERROR_ACCESS_DENIED = 5
INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001


def _mouse_input_type():
    """ctypes INPUT for SendInput, mouse variant only. The union is sized for MOUSEINPUT, its largest
    member, so sizeof(INPUT) matches what Windows expects."""
    import ctypes

    # Fixed-size types on purpose: Windows LONG and DWORD are always 4 bytes, but wintypes.LONG and
    # wintypes.DWORD are 8 bytes on a 64-bit Mac, which would give the wrong layout there.
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [('dx', ctypes.c_int32), ('dy', ctypes.c_int32), ('mouseData', ctypes.c_uint32),
                    ('dwFlags', ctypes.c_uint32), ('time', ctypes.c_uint32), ('dwExtraInfo', ctypes.c_size_t)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [('mi', MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [('type', ctypes.c_uint32), ('u', _INPUTUNION)]

    return INPUT


class WindowsApps:
    """Windows through user32 (ctypes) and psutil: no PowerShell processes and no C# compile per action."""

    def __init__(self):
        self._user32 = None

    # -- Win32 plumbing

    def user32(self):
        """user32 with argument and return types declared, so 64-bit window handles aren't truncated."""
        if self._user32 is None:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.WinDLL('user32', use_last_error=True)
            signatures = {
                'EnumWindows': ([ctypes.c_void_p, wintypes.LPARAM], wintypes.BOOL),
                'GetWindowThreadProcessId': ([wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
                'IsWindowVisible': ([wintypes.HWND], wintypes.BOOL),
                'IsWindow': ([wintypes.HWND], wintypes.BOOL),
                'IsIconic': ([wintypes.HWND], wintypes.BOOL),
                'IsZoomed': ([wintypes.HWND], wintypes.BOOL),
                'GetWindow': ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
                'ShowWindowAsync': ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
                'SetForegroundWindow': ([wintypes.HWND], wintypes.BOOL),
                'GetForegroundWindow': ([], wintypes.HWND),
                'PostMessageW': ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
                'SendInput': ([wintypes.UINT, ctypes.c_void_p, ctypes.c_int], wintypes.UINT),
                'WindowFromPoint': ([wintypes.POINT], wintypes.HWND),
                'GetAncestor': ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
                'GetAsyncKeyState': ([ctypes.c_int], ctypes.c_short),
                'GetWindowLongPtrW': ([wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t),
            }
            for name, (argtypes, restype) in signatures.items():
                func = getattr(user32, name)
                func.argtypes = argtypes
                func.restype = restype
            self._user32 = user32
        return self._user32

    @staticmethod
    def _names(app):
        app = app.lower()
        return {app, app if app.endswith('.exe') else f'{app}.exe'}

    @staticmethod
    def label(app):
        """Name to show the user: the requested name, or a matched app's display name."""
        return app['name'] if isinstance(app, dict) else app

    @staticmethod
    def process_name(app):
        """Process name to look for. A matched app can run under a different name (Live Professor -> Professor.exe)."""
        if isinstance(app, dict):
            return app.get('process') or app['name']
        return app

    @staticmethod
    def launch_target(app):
        """What to start: a matched app's shortcut or program path, or the name for Windows to look up."""
        if isinstance(app, dict):
            return app.get('launch') or app['name']
        return app

    def pids(self, app):
        import psutil
        names = self._names(self.process_name(app))
        return {proc.pid for proc in psutil.process_iter(['name']) if (proc.info.get('name') or '').lower() in names}

    def windows(self, app, pids=None):
        """Visible, unowned top-level windows of the app's processes, front to back. This is what
        PowerShell's MainWindowHandle picks from."""
        import ctypes
        from ctypes import wintypes
        pids = self.pids(app) if pids is None else pids
        if not pids:
            return []
        user32 = self.user32()
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids and user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, GW_OWNER):
                found.append(hwnd)
            return True

        user32.EnumWindows(visit, 0)
        return found

    def main_window(self, app):
        windows = self.windows(app)
        return windows[0] if windows else None

    def _send_dummy_input(self):
        """Send a mouse move of zero distance. Windows counts it as input from this process, which is what
        it requires before letting a background process change the foreground window. A synthetic Alt press
        does the same but leaves the app in menu/KeyTip mode (Notepad, Office), so the next keystroke is
        taken as a menu shortcut."""
        import ctypes
        INPUT = _mouse_input_type()
        event = INPUT(type=INPUT_MOUSE)
        event.u.mi.dwFlags = MOUSEEVENTF_MOVE
        self.user32().SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))

    def _bring_to_front(self, hwnd):
        """SetForegroundWindow, with the usual workaround for Windows refusing it to background processes:
        a synthetic input event first (see _send_dummy_input), then try again."""
        user32 = self.user32()
        if user32.SetForegroundWindow(hwnd) and user32.GetForegroundWindow() == hwnd:
            return True
        self._send_dummy_input()
        user32.SetForegroundWindow(hwnd)
        return bool(_wait(lambda: user32.GetForegroundWindow() == hwnd, SHOW_TIMEOUT))

    def _require_window(self, app):
        if not self.pids(app):
            raise AppControlError(f'{self.label(app)} is not running')
        hwnd = self.main_window(app)
        if not hwnd:
            raise AppControlError(f'No window found for {self.label(app)}')
        return hwnd

    # -- finding apps by name

    @staticmethod
    def _start_menu_folders():
        return [os.path.join(os.environ.get(var, ''), r'Microsoft\Windows\Start Menu\Programs')
                for var in ('ProgramData', 'APPDATA') if os.environ.get(var)]

    @staticmethod
    def _app_paths():
        """Programs registered under App Paths: {exe stem: full path}."""
        import winreg
        found = {}
        key_path = r'Software\Microsoft\Windows\CurrentVersion\App Paths'
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, key_path) as key:
                    for i in range(winreg.QueryInfoKey(key)[0]):
                        exe = winreg.EnumKey(key, i)
                        try:
                            with winreg.OpenKey(key, exe) as sub:
                                path = winreg.QueryValue(sub, None)
                        except OSError:
                            continue
                        if exe.lower().endswith('.exe') and path:
                            found.setdefault(exe[:-4], path.strip('"'))
            except OSError:
                continue
        return found

    def candidates(self):
        """Apps that can be matched by name: Start Menu shortcuts, App Paths programs, and running programs
        with a window. Each is {'name', 'launch', 'process'}."""
        found = {}

        def add(name, launch, process):
            if name and name.lower() not in found:
                found[name.lower()] = {'name': name, 'launch': launch, 'process': process}

        for folder in self._start_menu_folders():
            for root, _dirs, files in os.walk(folder):
                for file in files:
                    if not file.lower().endswith('.lnk'):
                        continue
                    name = file[:-4]
                    if re.search(r'\b(uninstall|readme|help|website|documentation)\b', name, re.I):
                        continue
                    path = os.path.join(root, file)
                    target = read_shortcut_target(path)
                    process = ntpath.basename(target)[:-4] if target and target.lower().endswith('.exe') else None
                    add(name, path, process)
        try:
            for stem, path in self._app_paths().items():
                add(stem, path, stem)
        except Exception:
            pass
        try:
            import psutil
            with_windows = self._pids_with_windows()
            for proc in psutil.process_iter(['pid', 'name', 'exe']):
                name = proc.info.get('name') or ''
                if proc.info['pid'] in with_windows and name.lower().endswith('.exe') and proc.info.get('exe'):
                    add(name[:-4], proc.info['exe'], name[:-4])
        except Exception:
            pass
        return list(found.values())

    def _pids_with_windows(self):
        """Processes that have a visible, unowned top-level window (apps, not background services)."""
        import ctypes
        from ctypes import wintypes
        user32 = self.user32()
        pids = set()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _):
            if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, GW_OWNER):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pids.add(pid.value)
            return True

        user32.EnumWindows(visit, 0)
        return pids

    def find_exact(self, app):
        """The app for a name, matched exactly (ignoring case and ".exe"): a running program, a Start Menu
        shortcut, an App Paths program, or a program on PATH. None if nothing has that name."""
        if self.pids(app):
            return {'name': app, 'launch': app, 'process': app}
        wanted = app.lower()[:-4] if app.lower().endswith('.exe') else app.lower()
        for candidate in candidates_cached(self):
            if candidate['name'].lower() == wanted:
                return candidate
        if shutil.which(app):
            return {'name': app, 'launch': app, 'process': app}
        return None

    @staticmethod
    def record_from_path(path):
        """A matches-file record for a program (.exe) or shortcut (.lnk) the user picked."""
        path = os.path.normpath(path)
        lower = path.lower()
        if not os.path.isfile(path) or not lower.endswith(('.exe', '.lnk')):
            raise AppControlError(f'Not a program or shortcut: {path}')
        name = os.path.basename(path)[:-4]
        if lower.endswith('.exe'):
            return {'name': name, 'launch': path, 'process': name}
        target = read_shortcut_target(path)
        process = ntpath.basename(target)[:-4] if target and target.lower().endswith('.exe') else None
        return {'name': name, 'launch': path, 'process': process}

    # -- public API

    def is_installed(self, app):
        # Windows resolves launch names (App Paths, PATH) only when starting, so there's nothing to check ahead.
        return True

    def is_running(self, app):
        return bool(self.pids(app))

    def show(self, app):
        """Bring the app's main window to the front. A minimized window is restored first; SW_SHOW alone
        would leave it minimized."""
        hwnd = self._require_window(app)
        user32 = self.user32()
        user32.ShowWindowAsync(hwnd, SW_RESTORE if user32.IsIconic(hwnd) else SW_SHOW)
        if not self._bring_to_front(hwnd):
            raise AppControlError(f'Windows did not let {self.label(app)} come to the front')

    def mouse_button_held(self):
        user32 = self.user32()
        return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (VK_LBUTTON, VK_RBUTTON, VK_MBUTTON))

    def wait_for_mouse_release(self, timeout=None):
        """Wait until no mouse button is held. While one is, Windows sends all mouse input to the window it was
        pressed in, so a click sent then goes there instead of to the app (for example when the action came from
        a button pressed in the Companion page in a browser on this computer)."""
        timeout = BUTTON_RELEASE_TIMEOUT if timeout is None else timeout
        if not _wait(lambda: not self.mouse_button_held(), timeout):
            raise AppControlError('A mouse button is still held down; click skipped')

    def pid_at(self, x, y):
        """Process id of the top-level window at screen point x, y (0 if there is none)."""
        import ctypes
        from ctypes import wintypes
        user32 = self.user32()
        root = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(int(x), int(y))), GA_ROOT)
        if not root:
            return 0
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
        return pid.value

    def _window_app(self, hwnd):
        """(process name without .exe, window handle) for the top-level window that contains hwnd, or None."""
        import ctypes
        from ctypes import wintypes
        user32 = self.user32()
        root = user32.GetAncestor(hwnd, GA_ROOT) if hwnd else None
        if not root:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
        import psutil
        name = psutil.Process(pid.value).name()
        if name.lower().endswith('.exe'):
            name = name[:-4]
        return (name, int(root)) if name else None

    def front_app(self):
        """(name, window handle) of the foreground window, or None."""
        return self._window_app(self.user32().GetForegroundWindow())

    def app_at_point(self, x, y):
        """(name, window handle) of the top-level window at screen point x, y, or None."""
        from ctypes import wintypes
        user32 = self.user32()
        return self._window_app(user32.WindowFromPoint(wintypes.POINT(int(x), int(y))))

    def bring_forward(self, hwnd):
        """Bring the window with this handle to the front (restoring it if minimized). Returns whether it worked."""
        user32 = self.user32()
        if not hwnd or not user32.IsWindow(hwnd):
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindowAsync(hwnd, SW_RESTORE)
        return self._bring_to_front(hwnd)

    def maximize(self, app, point=None):
        """Maximize the app's main window and bring it to the front. With point (x, y), also wait until the
        app's window is the one at that point, so a click sent next lands on it."""
        hwnd = self._require_window(app)
        user32 = self.user32()
        user32.ShowWindowAsync(hwnd, SW_MAXIMIZE)
        # ShowWindowAsync returns before the window changes; wait so a click lands on the maximized layout.
        if not _wait(lambda: user32.IsZoomed(hwnd), SHOW_TIMEOUT):
            raise AppControlError(f'{self.label(app)} did not maximize')
        self._bring_to_front(hwnd)
        if point is not None:
            # Windows reports the window maximized and in front a few milliseconds before it is on top on screen,
            # and a click in that gap goes to whatever was there before.
            pids = self.pids(app)
            if not _wait(lambda: self.pid_at(*point) in pids, SHOW_TIMEOUT, poll=.005):
                raise AppControlError(f'{self.label(app)} is not the window at {point[0]}, {point[1]}; click skipped')

    def minimize(self, app):
        if not self.pids(app):
            raise AppControlError(f'{self.label(app)} is not running')
        user32 = self.user32()
        for hwnd in self.windows(app):
            user32.ShowWindowAsync(hwnd, SW_MINIMIZE)

    hide = minimize

    def activate(self, app, hide=False, on_error=None):
        """Start the app if it isn't running, otherwise bring it forward. With hide, minimize it instead.

        An app started with hide is asked to start minimized, and is then watched in the background (see
        _keep_launch_minimized), since many apps ignore that request or show a splash screen first."""
        if not self.pids(app):
            try:
                # ShellExecute, the same lookup Start-Process used. show_cmd is what the app gets for its first window.
                os.startfile(self.launch_target(app), show_cmd=SW_SHOWMINNOACTIVE if hide else SW_SHOWNORMAL)
            except FileNotFoundError as err:
                raise LaunchNotFound(f'Could not start {self.label(app)}: {err.strerror or err}')
            except OSError as err:
                raise AppControlError(f'Could not start {self.label(app)}: {err.strerror or err}')
            if hide:
                threading.Thread(target=self._keep_launch_minimized, args=(app, on_error), daemon=True).start()
            return
        if hide:
            self.minimize(app)
        else:
            self.show(app)

    def is_main_window(self, hwnd):
        """Whether a window looks like an app's main window rather than a splash screen: it has a title bar and
        isn't a tool window, so it gets a taskbar button. (windows() already leaves out owned windows.)"""
        user32 = self.user32()
        style = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
        ex_style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        return (style & WS_CAPTION) == WS_CAPTION and not ex_style & WS_EX_TOOLWINDOW

    def _keep_launch_minimized(self, app, on_error=None, timeout=None, settle=None, poll=.05):
        """Minimize the just-started app's windows until its main window has appeared and stayed minimized.

        Splash screens are minimized too, but don't end the watch, since some apps (Wireless Workbench) show
        their main window long after the splash. Each window is minimized when it first appears, and again only
        within settle seconds of that, which covers an app restoring its saved placement. The watch ends settle
        seconds after the main window is minimized, so windows the user opens later are left alone. If no main
        window appears within timeout, the watch gives up."""
        timeout = LAUNCH_HIDE_TIMEOUT if timeout is None else timeout
        settle = LAUNCH_HIDE_SETTLE if settle is None else settle
        report = on_error or (lambda message: None)
        try:
            user32 = self.user32()
            deadline = time.monotonic() + timeout
            first_minimized = {}  # window handle -> when it was first minimized
            main_minimized_at = None
            while time.monotonic() < deadline:
                now = time.monotonic()
                for hwnd in self.windows(app):
                    if user32.IsIconic(hwnd):
                        first = first_minimized.get(hwnd, now)  # already minimized: started minimized as asked
                    else:
                        first = first_minimized.setdefault(hwnd, now)
                        if now - first <= settle:
                            user32.ShowWindowAsync(hwnd, SW_MINIMIZE)
                    if main_minimized_at is None and self.is_main_window(hwnd):
                        main_minimized_at = first
                if main_minimized_at is not None and now - main_minimized_at > settle:
                    return
                time.sleep(poll)
            if not first_minimized and not self.windows(app):
                report(f'{self.label(app)} started but no window appeared to minimize')
        except Exception as err:
            report(f'App action error: {err}')

    def quit(self, app, on_error=None):
        """Close the app the way its close button does (WM_CLOSE), so it can save or ask about unsaved work.

        Returns at once; a background thread checks the result. If the app is still running after
        QUIT_TIMEOUT and still has a window open, it's probably asking about unsaved work and is left alone.
        If it has no windows left, it went to the notification area (tray) instead of quitting, so the process
        is ended, the same as the old Stop-Process."""
        pids = self.pids(app)
        if not pids:
            raise AppControlError(f'{self.label(app)} is not running')
        results = [self._post_close(hwnd) for hwnd in self.windows(app, pids)]
        if results and all(error == ERROR_ACCESS_DENIED for error in results):
            # User Interface Privilege Isolation: a normal process can't send messages to an elevated one's windows.
            raise AppControlError(f"{self.label(app)} is running as administrator, so Windows won't let MQConduit "
                                  f"close it. Run MQConduit as administrator to control it.")
        threading.Thread(target=self._finish_quit, args=(app, on_error), daemon=True).start()

    def _post_close(self, hwnd):
        """Send WM_CLOSE to a window. Returns 0 if it was sent, otherwise the Windows error code."""
        import ctypes
        if self.user32().PostMessageW(hwnd, WM_CLOSE, 0, 0):
            return 0
        return ctypes.get_last_error() or -1

    def _finish_quit(self, app, on_error):
        report = on_error or (lambda message: None)
        try:
            if _wait(lambda: not self.pids(app), QUIT_TIMEOUT, poll=.1):
                return
            if self.windows(app):
                report(f'{self.label(app)} is still open after the quit request; it may be asking to save')
                return
            import psutil
            for pid in self.pids(app):
                try:
                    psutil.Process(pid).terminate()
                except psutil.Error:
                    pass
        except Exception as err:
            report(f'Quit error: {err}')


# ------------------------------------------------------------------------------- Windows shortcuts

def read_shortcut_target(path):
    """The program a Windows shortcut (.lnk) points to, read from its LinkInfo block (MS-SHLLINK), or None.
    Shortcuts to Store apps or URLs have no local path and return None."""
    try:
        with open(path, 'rb') as f:
            data = f.read(64 * 1024)
        if len(data) < 0x4C or struct.unpack_from('<I', data, 0)[0] != 0x4C:
            return None
        flags = struct.unpack_from('<I', data, 0x14)[0]
        pos = 0x4C
        if flags & 0x1:  # HasLinkTargetIDList
            pos += 2 + struct.unpack_from('<H', data, pos)[0]
        if not flags & 0x2:  # HasLinkInfo
            return None
        info = pos
        header_size, info_flags = struct.unpack_from('<II', data, info + 4)
        if not info_flags & 0x1:  # VolumeIDAndLocalBasePath
            return None
        base_offset, _, suffix_offset = struct.unpack_from('<III', data, info + 16)

        def ansi(offset):
            end = data.index(b'\0', offset)
            return data[offset:end].decode('mbcs' if sys.platform == 'win32' else 'latin-1')

        def unicode(offset):
            end = offset
            while data[end:end + 2] != b'\0\0':
                end += 2
            return data[offset:end].decode('utf-16-le')

        if header_size >= 0x24:  # Unicode offsets present
            base_offset_u, suffix_offset_u = struct.unpack_from('<II', data, info + 28)
            base, suffix = unicode(info + base_offset_u), unicode(info + suffix_offset_u)
        else:
            base, suffix = ansi(info + base_offset), ansi(info + suffix_offset)
        return base + suffix
    except (OSError, ValueError, struct.error, UnicodeDecodeError):
        return None


# -------------------------------------------------------------------------------------- name matching

CANDIDATE_CACHE_SECONDS = 60
MATCH_THRESHOLD = .6
_candidate_cache = {'at': 0.0, 'items': [], 'owner': None}


def candidates_cached(impl):
    """The backend's app list, reused for a minute so repeated misses don't rescan the disk."""
    now = time.monotonic()
    if _candidate_cache['owner'] is not impl or now - _candidate_cache['at'] > CANDIDATE_CACHE_SECONDS:
        try:
            items = impl.candidates()
        except Exception:
            items = []
        _candidate_cache.update(at=now, items=items, owner=impl)
    return _candidate_cache['items']


def _normalize(name):
    name = name.lower()
    for ending in ('.app', '.exe', '.lnk'):
        if name.endswith(ending):
            name = name[:-len(ending)]
    return re.sub(r'[^a-z0-9]', '', name)


def match_score(requested, name):
    """How alike two app names are, from 0 to 1. A name that starts with, or contains, the other ("Live Pro"
    and "Live Professor") scores at least 0.85."""
    a, b = _normalize(requested), _normalize(name)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    score = difflib.SequenceMatcher(None, a, b).ratio()
    if len(a) >= 3 and (b.startswith(a) or a.startswith(b) or a in b):
        score = max(score, .85)
    return score


def closest_match(requested, candidates, threshold=MATCH_THRESHOLD):
    """The candidate whose name is most like ``requested``, or None if none scores at least ``threshold``."""
    best, best_score = None, threshold
    for candidate in candidates:
        score = match_score(requested, candidate['name'])
        if score > best_score or (score == best_score and best is None):
            best, best_score = candidate, score
    return best


# ------------------------------------------------------------------------------------- saved matches

class AliasStore:
    """Accepted matches, saved as JSON on this machine: {requested name: app record}. Names are compared
    without regard to case."""

    def __init__(self, path=None):
        self.path = path
        self._lock = threading.Lock()
        self._aliases = None

    def _load(self):
        if self._aliases is None:
            self._aliases = {}
            if self.path and os.path.isfile(self.path):
                try:
                    with open(self.path, encoding='utf-8') as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        self._aliases = {k: v for k, v in data.items() if isinstance(v, dict) and v.get('name')}
                except (OSError, ValueError):
                    pass
        return self._aliases

    def _save(self):
        if not self.path:
            return
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = f'{self.path}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self._aliases, f, indent=2, sort_keys=True)
        os.replace(tmp, self.path)

    def get(self, requested):
        with self._lock:
            aliases = self._load()
            for key, value in aliases.items():
                if key.lower() == requested.lower():
                    return value
        return None

    def all(self):
        with self._lock:
            return dict(self._load())

    def set(self, requested, record):
        with self._lock:
            aliases = self._load()
            for key in [k for k in aliases if k.lower() == requested.lower()]:
                del aliases[key]
            aliases[requested] = record
            self._save()

    def remove(self, requested):
        with self._lock:
            aliases = self._load()
            keys = [k for k in aliases if k.lower() == requested.lower()]
            for key in keys:
                del aliases[key]
            if keys:
                self._save()
            return bool(keys)


aliases = AliasStore()
# Suggestions waiting for the user: {'requested': name, 'suggestion': app record}. The backend shows them.
suggestionQueue = deque()
# The last suggestion for each requested name, so accepting it saves exactly what was suggested.
_suggested = {}
# The action that failed for each requested name, so it can run once the user picks the app:
# {name.lower(): (address, source, time.monotonic())}. Older than PENDING_ACTION_TTL, it's dropped instead of run.
_pending_actions = {}
PENDING_ACTION_TTL = 300.0
# The address of the action running on this thread, set by the action dispatcher.
_current_action = threading.local()


def set_current_action(address, source=None):
    """Record the action this thread is running, and who sent it (None when it's done), so an app that isn't
    found can keep it."""
    _current_action.address = address
    _current_action.source = source


def take_pending_action(requested):
    """The (address, source) of the action that failed for ``requested``, removed so it runs only once. None if
    there isn't one or it's older than PENDING_ACTION_TTL."""
    pending = _pending_actions.pop(requested.lower(), None)
    if pending is None or time.monotonic() - pending[2] > PENDING_ACTION_TTL:
        return None
    return pending[0], pending[1]


def drop_pending_action(requested):
    _pending_actions.pop(requested.lower(), None)


def set_alias_file(path):
    """Where accepted matches are saved (and read from)."""
    global aliases
    aliases = AliasStore(path)


def accept_match(requested):
    """Save the suggestion made for ``requested``. Returns the saved record, or None if there wasn't one."""
    record = _suggested.pop(requested.lower(), None)
    if record:
        aliases.set(requested, record)
    return record


def choose_match(requested, path):
    """Save an app the user picked on disk as the match for ``requested``. Returns the saved record."""
    impl = backend()
    if impl is None:
        raise AppControlError(f'App control is not supported on {sys.platform}')
    record = impl.record_from_path(path)
    aliases.set(requested, record)
    _suggested.pop(requested.lower(), None)
    return record


def remove_alias(requested):
    return aliases.remove(requested)


# ------------------------------------------------------------------------------------------- dispatch

_backend = None


def backend():
    """The app-control backend for this platform, or None where there isn't one (Linux)."""
    global _backend
    if _backend is None:
        if sys.platform == 'darwin':
            _backend = MacApps()
        elif sys.platform == 'win32':
            _backend = WindowsApps()
    return _backend


def resolve(app, impl=None):
    """The app to act on for a requested name: a saved match, then an exact match. Raises AppNotFound,
    with the closest app as a suggestion, if neither exists. Windows names that can't be found here are
    still handed to Windows to launch, unless there's a suggestion, since Windows knows some apps by names
    that aren't listed anywhere this can read."""
    impl = impl or backend()
    saved = aliases.get(app)
    if saved:
        return saved
    found = impl.find_exact(app)
    if found:
        return found
    suggestion = closest_match(app, candidates_cached(impl))
    if suggestion is None and isinstance(impl, WindowsApps):
        return app
    raise _not_found(app, suggestion)


def _not_found(app, suggestion=None):
    """An AppNotFound for ``app``, queued for the MQConduit window: with a suggestion to accept, or (when
    nothing is close) just the choice to pick the app on disk."""
    if suggestion is not None:
        _suggested[app.lower()] = suggestion
    address = getattr(_current_action, 'address', None)
    if address:
        _pending_actions[app.lower()] = (address, getattr(_current_action, 'source', None), time.monotonic())
    suggestionQueue.append({'requested': app, 'suggestion': suggestion})
    return AppNotFound(app, suggestion)


def _call(name, app, *args, **kwargs):
    impl = backend()
    if impl is None:
        raise AppControlError(f'App control is not supported on {sys.platform}')
    target = resolve(app, impl)
    try:
        return getattr(impl, name)(target, *args, **kwargs)
    except LaunchNotFound:
        # Windows couldn't find a name nothing here matched either: offer to pick the app.
        raise _not_found(app)


def is_installed(app):
    impl = backend()
    if impl is None:
        raise AppControlError(f'App control is not supported on {sys.platform}')
    return bool(aliases.get(app) or impl.find_exact(app))


def is_running(app):
    """Whether the app is running. Unknown names are not running; no suggestion is made, since status checks
    run often and in the background."""
    impl = backend()
    if impl is None:
        raise AppControlError(f'App control is not supported on {sys.platform}')
    target = aliases.get(app)
    if target is None and isinstance(impl, WindowsApps):
        # A Start Menu name can run under a different program name ("Google Chrome" is chrome.exe), which only
        # the exact match records. Its app list is cached, so the frequent status checks stay cheap.
        target = impl.find_exact(app)
    return impl.is_running(target or app)


def _ask_backend(name, *args):
    """Call a front-app helper on this platform's backend. None on Linux or on any failure."""
    impl = backend()
    if impl is None:
        return None
    try:
        return getattr(impl, name)(*args)
    except Exception:
        return None


def front_app():
    """(name, token) of the app in front, or None if it can't be told."""
    return _ask_backend('front_app')


def app_at_point(x, y):
    """(name, token) of the app whose window is at screen point x, y, or None."""
    return _ask_backend('app_at_point', x, y)


def bring_forward(token):
    """Bring the app (or window) a front_app() or app_at_point() token stands for to the front. True if it worked."""
    return bool(_ask_backend('bring_forward', token))


def activate(app, **kwargs): return _call('activate', app, **kwargs)
def show(app): return _call('show', app)
def maximize(app, **kwargs): return _call('maximize', app, **kwargs)


def wait_for_mouse_release():
    """Windows only: wait until no mouse button is held, so a click isn't captured by another window.
    Does nothing on other platforms."""
    impl = backend()
    if isinstance(impl, WindowsApps):
        impl.wait_for_mouse_release()
def minimize(app): return _call('minimize', app)
def hide(app): return _call('hide', app)
def quit(app, on_error=None): return _call('quit', app, on_error=on_error)
