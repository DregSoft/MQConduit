#!./venv/bin/python3
# control computer with OSC via Applescript or Powerscript depending on platform

import os
import sys
import shutil
import time
import json
import pyautogui
import getpass
import subprocess
import platform
import threading
import socket
import traceback
import contextlib

from collections import deque
from pythonosc.dispatcher import Dispatcher
from pythonosc.osc_message_builder import OscMessageBuilder
from pythonosc.osc_server import BlockingOSCUDPServer
from globals import *
from modules.crypto import SessionStore, ConnectStore
from modules import appControl
from modules import permissions

oscRunning = False
oscGeneration = 0
oscSessions = SessionStore()
oscConnections = ConnectStore()
oscQueue = deque()
commandQueue = deque()

oscQueue = deque()
commandQueue = deque()
helpQueue = deque()


def loadNamedCoords():
    try:
        with open(configCLASS.named_coords_file, 'r') as coords_file:
            return json.load(coords_file)
    except FileNotFoundError:
        # The default file only exists once ClickPoint has saved one, so only a chosen file can be missing.
        if configCLASS.named_coords_file != os.path.join(path2Coords, 'namedCoords.json'):
            errorQueue.append(f'Named coordinates file not found: {configCLASS.named_coords_file}')

# can this move to globals somehow?
# loads the config file (creating it from the template if missing)
def open_config():
    global config
    try:
        # check if the config file exists, if so do stuff
        if os.path.exists(configPath):
            f = open(f'{configPath}', 'r')
            config = json.loads(f.read())
            f.close()
            return config
        # if config file not found, make it
        else:
            ## copy template file and rename, mkdir as needed
            if not os.path.exists(configPath):
                os.mkdir(path2config)
            shutil.copyfile(f'{appDir}/{configFile}', f'{configPath}')
            errorQueue.append(f'Config file not found, created config file in {path2config}')
            open_config()
    except FileNotFoundError as err:
        print(err)
        errorQueue.append(f'Could not open config file in {path2config}')

open_config()
# Accepted app-name matches ("Spotfy" -> Spotify), saved on this machine next to the config file.
appControl.set_alias_file(os.path.join(path2config, 'app_aliases.json'))

namedCoords = loadNamedCoords()
namedCoordsByName = {}
if namedCoords:
    for item in namedCoords:
        namedCoordsByName.setdefault(item['name'], item['coords'])


def reloadNamedCoords():
    global namedCoords, namedCoordsByName
    coords = loadNamedCoords()
    if coords is None:
        return None
    coords_by_name = {}
    for item in coords:
        coords_by_name.setdefault(item['name'], item['coords'])
    namedCoords = coords
    namedCoordsByName = coords_by_name
    return len(coords)

try:
    osc_ip = config['OSC_IP']
    osc_port = config['OSC_PORT']
except NameError as err:
    errorQueue.append(f'Problem loading config {err}')
except Exception as err:
    errorQueue.append(f'Problem opening config, trying again {configFile}')
    open_config()

#####////////////////###########

def loggedOSCAddress(address):
    """The address as it may be shown or published: an old /wakeup password and typed text are hidden. The parser
    ignores the first '/' part, so the destination is parts[1] and an app form is parts[1:4]."""
    parts = address.split('/')
    if len(parts) > 2 and parts[1] == 'wakeup':
        return '/wakeup'
    if len(parts) > 2 and parts[1] == 'string':
        return '/'.join(parts[:2] + ['[hidden]'])
    if len(parts) > 4 and parts[1] == 'app' and parts[3] == 'string':
        return '/'.join(parts[:4] + ['[hidden]'])
    return address

def osc_handler(address, *args, log_received=True, source=None):
    """Log an incoming action and run it. `source` is ('OSC', ip), ('API', ip) or ('MQTT', None); with none given the
    permission check treats the sender as unknown. Returns the permission Decision when the action did not run now."""
    logged_address = loggedOSCAddress(address)
    if log_received:
        oscQueue.append(f'Incoming OSC:\n{logged_address}')
        print(f'Incoming OSC:\n{logged_address}')
    pubQueue.append(['return', logged_address])
    return parseIncomingOSC(address, *args, source=source)

def oscPassword():
    return passwordVault.read(configCLASS.osc_paswd)

def authenticateOSC(address, args, peer=None):
    # Returns None when the packet is accepted, otherwise the reason sent back with /auth-error.
    if not configCLASS.osc_paswd:
        return None
    try:
        password = oscPassword()
    except Exception:
        errorQueue.append('Could not validate OSC password')
        return 'signature'
    signed = len(args) == 3 and all(isinstance(value, str) for value in args)
    if not signed and peer and oscConnections.allows(password, peer):
        return None  # QLab style: this address sent /connect with the right password
    if not signed:
        # 'session' tells the client to handshake and sign; it covers clients that cached "no password".
        errorQueue.append('Rejected OSC packet: missing request signature')
        return 'session'
    session_id, counter, signature = args
    reason = oscSessions.reject_reason(password, session_id, counter, signature, 'OSC', address)
    if reason == 'signature':
        errorQueue.append('Rejected OSC packet: invalid request signature')
    elif reason == 'replay':
        errorQueue.append('Rejected OSC packet: replayed request')
    return reason

_oscReplySocket = threading.local()

class ReplyingOSCUDPServer(BlockingOSCUDPServer):
    """OSC listener that lets handlers reply from the socket the request arrived on.

    Replies then come from the listener's own address and port (e.g. 192.168.3.107:8000).
    Clients behind NAT, Docker or a stateful firewall drop replies from any other port."""

    def finish_request(self, request, client_address):
        _oscReplySocket.sock = request[1]
        try:
            super().finish_request(request, client_address)
        finally:
            _oscReplySocket.sock = None

def sendOSCReply(client_address, address, args=()):
    try:
        message = OscMessageBuilder(address=address)
        for arg in args:
            message.add_arg(arg)
        listener_socket = getattr(_oscReplySocket, 'sock', None)
        if listener_socket is not None:
            listener_socket.sendto(message.build().dgram, client_address)
            return
        family, kind, protocol, _, target = socket.getaddrinfo(
            client_address[0], client_address[1], type=socket.SOCK_DGRAM
        )[0]
        with socket.socket(family, kind, protocol) as reply_socket:
            reply_socket.sendto(message.build().dgram, target)
    except OSError as err:
        errorQueue.append(f'Could not send OSC reply: {err}')

def osc_server_handler(client_address, address, *args):
    reason = authenticateOSC(address, args, client_address[0])
    if reason:
        sendOSCReply(client_address, '/auth-error', [reason])
        return
    notePeer('OSC', client_address[0])
    try:
        osc_handler(address, source=('OSC', client_address[0]))
    except Exception:
        pass  # already reported by parseIncomingOSC

#### permissions (see modules/permissions.py)
_permissionManager = None
_permissionLock = threading.Lock()
actionListeners = []   # callables (hold_id, state, error): state is allowed, blocked, dropped, done or failed

def notifyAction(hold_id, state, error=None):
    """Tell whoever is waiting (the API) what happened to a held action."""
    for listener in list(actionListeners):
        try:
            listener(hold_id, state, error)
        except Exception:
            pass

def onPermissionEvent(event):
    if event.get('id') is not None and event.get('kind') in ('allowed', 'blocked', 'dropped'):
        notifyAction(event['id'], event['kind'])

def permissionsManager():
    """The one permission manager, made the first time it is needed. The context looks things up when asked, because
    the saved app matches and named coordinates are replaced while the app runs."""
    global _permissionManager
    with _permissionLock:
        if _permissionManager is None:
            context = permissions.Context(
                osName, isNamedKey,
                lambda name: namedCoordsByName.get(name),
                lambda requested: appControl.aliases.get(requested))
            own = ('MQConduit',) if getattr(sys, 'frozen', False) else ('MQConduit', 'Electron')
            store = permissions.RuleStore(os.path.join(path2config, 'permissions.json'))
            manager = permissions.Permissions(store, context, own_apps=own)
            manager.add_listener(onPermissionEvent)
            _permissionManager = manager
        return _permissionManager

def decideIncoming(address, source):
    """Ask the permission manager about an action. Any failure blocks it."""
    try:
        return permissionsManager().decide(address, source, front_app=appControl.front_app,
                                           app_at_point=appControl.app_at_point)
    except Exception as err:
        errorQueue.append(f'Permission check failed, so the action was blocked: {type(err).__name__}')
        return permissions.Decision('blocked', 'permission check failed', None, '')

def noteOwnInput():
    # With no manager yet nothing can be waiting for an answer, so there is nothing to protect.
    if _permissionManager is not None:
        _permissionManager.note_own_input()

@contextlib.contextmanager
def ownInput():
    """Mark MQConduit's own click, key press or typing, before and after (even if it raises), so a prompt cannot be
    answered by it."""
    noteOwnInput()
    try:
        yield
    finally:
        noteOwnInput()

# After an action is allowed the prompt has taken focus, so the app that should get it is brought forward again.
CONFIRM_TIMEOUT = 1.5
CONFIRM_POLL = .05

def confirmTarget(item, manager):
    """Bring the app recorded for a held key, text or click forward and check it is the one in front (or at the
    click point), the 30 seconds are not up, and it still is just before acting. True if the action may go ahead."""
    if item.app_kind == 'front':
        read = appControl.front_app
    else:
        read = lambda: appControl.app_at_point(*item.point)

    def same():
        found = read()
        return bool(found) and found[1] == item.token

    appControl.bring_forward(item.token)
    deadline = time.monotonic() + CONFIRM_TIMEOUT
    while not same():
        if time.monotonic() >= deadline:
            return manager.drop(item, 'the app could not be confirmed')
        time.sleep(CONFIRM_POLL)
    if not manager.check_fresh(item):
        return False
    return same() or manager.drop(item, 'the app changed')

def runReleased(item):
    """Run one action the person allowed. Plain keys, text and clicks go only to the app recorded when they arrived
    (anything that cannot be confirmed is dropped). App-form actions, scripts and app actions need no check."""
    manager = permissionsManager()
    if permissions.needs_confirmed_target(item.type, item.app_kind):
        if item.token is None:
            return manager.drop(item, 'the app was not known')
        if not confirmTarget(item, manager):
            return False
    elif not manager.check_fresh(item):
        return False
    try:
        parseIncomingOSC(item.address, source=item.source, checked=True)
    except Exception as err:
        notifyAction(item.id, 'failed', str(err))
        return False
    notifyAction(item.id, 'done')
    return True

def processReleased():
    """Handle the next released action, if there is one. Returns True if there was."""
    item = permissionsManager().next_released()
    if item is None:
        return False
    try:
        runReleased(item)
    except Exception as err:
        errorQueue.append(f'Permission worker error: {type(err).__name__}')
    return True

_workerStop = threading.Event()
_workerThread = None

def _workerLoop():
    while not _workerStop.is_set():
        try:
            busy = processReleased()
        except Exception as err:
            errorQueue.append(f'Permission worker error: {type(err).__name__}')
            busy = False
        if not busy:
            _workerStop.wait(.1)

def startPermissions():
    """Start the timer and the worker that runs allowed actions one at a time, in order. Without this (running
    osc2ascript.py on its own, with no window) nothing can be answered, so every action that needs asking is
    dropped after 30 seconds and none runs."""
    global _workerThread
    permissionsManager().start()
    if _workerThread is None or not _workerThread.is_alive():
        _workerStop.clear()
        _workerThread = threading.Thread(target=_workerLoop, daemon=True)
        _workerThread.start()

def stopPermissions():
    _workerStop.set()
    if _permissionManager is not None:
        _permissionManager.stop()

def parseIncomingOSC(address, *args, source=None, checked=False):
    # Report any failure as a backend error, then re-raise so callers (the API's 500 reply) still see it.
    # The address is recorded so that if the app isn't found, the action can run once the user picks the app.
    # An action that was not already approved (checked) is first put to the permission check, and only a 'run'
    # result goes on. Otherwise the Decision is returned and nothing runs.
    if not checked:
        decision = decideIncoming(address, source)
        if decision.result != 'run':
            return decision
    appControl.set_current_action(address, source)
    try:
        addr = address.split('/')
        addr.pop(0)
        destination = addr[0]
        addr.pop(0)
        processIncomingOSC(destination, addr)
    except Exception as err:
        traceback.print_exc()
        errorQueue.append(f'Action failed ({loggedOSCAddress(address)}): {type(err).__name__}: {err}')
        raise
    finally:
        appControl.set_current_action(None)
    return None

def processIncomingOSC(destination, args):
    if destination == 'system':
        processSystem(args)
    elif destination == 'app':
        processApp(args)
    elif destination == 'keystroke':
        processKeystroke(args)
    elif destination == 'mouse':
        processMouse(args)
    elif destination == 'string':
        processString(args)
    elif destination == 'script':
        processScript(args)
    elif destination == 'wakeup':
        # Removed feature. Never include args: they may hold a password.
        errorQueue.append('/wakeup has been removed from MQConduit')
    elif destination == 'help':
        helpQueue.append(True)
    else: pass

#### system commands
def processSystem(args):
    #print(f'System: {args}')
    commandQueue.append('System action to be executed')
    pass


def winUser32():
    """user32 with argument and return types declared, so 64-bit window handles are not truncated to int."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.GetWindowPlacement.restype = wintypes.BOOL
    user32.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.SetWindowPlacement.restype = wintypes.BOOL
    return user32

def winMainWindow(app):
    """Handle of the app's main window: the first visible, unowned top-level window (in z-order) of a process
    named <app> or <app>.exe."""
    return appControl.backend().main_window(app)

def winPlacementRestorer(app):
    """Save the app's window placement (normal position and size, and whether it was minimized or maximized) and return
    a function that puts it back, or None if the window is not found or was already maximized."""
    try:
        import ctypes
        from ctypes import wintypes
        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [('length', wintypes.UINT), ('flags', wintypes.UINT), ('showCmd', wintypes.UINT),
                        ('ptMinPosition', wintypes.POINT), ('ptMaxPosition', wintypes.POINT), ('rcNormalPosition', wintypes.RECT)]
        user32 = winUser32()
        hwnd = winMainWindow(app)
        if not hwnd:
            return None
        placement = WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(WINDOWPLACEMENT)
        if not user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
            return None
        if placement.showCmd == 3:  # SW_SHOWMAXIMIZED: maximizing changes nothing to undo
            return None
        def restore():
            if not user32.SetWindowPlacement(hwnd, ctypes.byref(placement)):
                errorQueue.append(f'Window restore error: could not restore {app}')
        return restore
    except Exception as err:
        errorQueue.append(f'Window restore error: {err}')
        return None

def runMacCommand(cmd, label):
    """Run a macOS command, report a non-zero exit or stderr output as a backend error. Returns True on success."""
    try:
        result = subprocess.run(cmd, stdout=sys.stdout, stderr=subprocess.PIPE, text=True, errors='replace', check=False)
    except Exception as err:
        errorQueue.append(f'{label} error: {err}')
        return False
    stderr_text = (result.stderr or '').strip()
    if stderr_text:
        # Keep the full error in the backend log.
        print(stderr_text, file=sys.stderr, flush=True)
    if result.returncode != 0:
        first_line = stderr_text.splitlines()[0].strip() if stderr_text else f'exited with code {result.returncode}'
        errorQueue.append(f'{label} error: {first_line}')
        return False
    return True

# macOS window control through the Accessibility API, in process. Each query takes milliseconds, against ~0.4 s for
# an osascript/System Events round trip, so waits can poll tightly instead of sleeping for fixed times.
def macAX():
    """Import the Accessibility and AppKit bindings on first use (pyobjc, already a pyautogui dependency on macOS)."""
    import ApplicationServices
    import AppKit
    return ApplicationServices, AppKit

def macRunningApp(app):
    """Return the NSRunningApplication for an app name (e.g. "LiveProfessor"), or None if it is not running."""
    return appControl.backend().running_app(app)

def macCGFrontWindow():
    """(pid, (x, y, w, h)) of the frontmost on-screen normal-layer window, from the window server's front-to-back list.
    Live and Space-aware, unlike NSWorkspace.frontmostApplication (only refreshed by a run loop, which the backend does
    not run) and the Accessibility focused-app query (can fail with kAXErrorCannotComplete). Floating plugin windows
    (layer 3) and thin strips such as a full screen Space's menu bar backing are skipped."""
    import Quartz
    windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []
    for info in windows:
        bounds = info.get('kCGWindowBounds') or {}
        if info.get('kCGWindowLayer') == 0 and info.get('kCGWindowAlpha') and bounds.get('Width', 0) >= 100 and bounds.get('Height', 0) >= 100:
            return info.get('kCGWindowOwnerPID'), (bounds.get('X', 0), bounds.get('Y', 0), bounds.get('Width', 0), bounds.get('Height', 0))
    return None, None

def macAXValue(element, attribute):
    AS, _ = macAX()
    err, value = AS.AXUIElementCopyAttributeValue(element, attribute, None)
    return value if err == 0 else None

def macAXSettable(element, attribute):
    AS, _ = macAX()
    err, settable = AS.AXUIElementIsAttributeSettable(element, attribute, None)
    return err == 0 and bool(settable)

def macScreenFrames():
    """Return (frame, visible_frame) per display as (x, y, w, h) in top-left global coordinates, matching AX positions."""
    _, AppKit = macAX()
    screens = AppKit.NSScreen.screens()
    if not screens:
        return []
    primary_height = screens[0].frame().size.height
    def topLeft(rect):
        return (rect.origin.x, primary_height - (rect.origin.y + rect.size.height), rect.size.width, rect.size.height)
    return [(topLeft(screen.frame()), topLeft(screen.visibleFrame())) for screen in screens]

def macWindowFrame(window):
    AS, _ = macAX()
    position = macAXValue(window, 'AXPosition')
    size = macAXValue(window, 'AXSize')
    if position is None or size is None:
        return None
    _, point = AS.AXValueGetValue(position, AS.kAXValueCGPointType, None)
    _, extent = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
    return (point.x, point.y, extent.width, extent.height)

def macMainWindow(ax_app):
    """The app's largest window. Plugin and palette windows can sit in front of the main window and some apps
    (Live Professor) do not report AXMain, so the first window and AXMain are not reliable."""
    best, best_area = None, -1
    for window in macAXValue(ax_app, 'AXWindows') or []:
        # Skip transition overlays: entering full screen briefly shows an untitled AXUnknown window over the display.
        if macAXValue(window, 'AXSubrole') != 'AXStandardWindow':
            continue
        frame = macWindowFrame(window)
        if frame and frame[2] * frame[3] > best_area:
            best, best_area = window, frame[2] * frame[3]
    return best

def macWindowFillsScreen(window, tolerance=2):
    """True if the window is in full screen or covers a display's full or visible (below the menu bar) area.
    Live Professor's own Full Screen fills the visible area."""
    if window is None:
        return False
    if macAXValue(window, 'AXFullScreen'):
        return True
    frame = macWindowFrame(window)
    return frame is not None and macFrameFillsScreen(frame, tolerance)

def macFullScreenMenuItem(ax_app):
    """The app's own enabled "Full Screen" / "Enter Full Screen" item in its View or Window menu, or None."""
    for menu_title in ('View', 'Window'):
        for bar_item in macAXValue(macAXValue(ax_app, 'AXMenuBar'), 'AXChildren') or []:
            if macAXValue(bar_item, 'AXTitle') != menu_title:
                continue
            for menu in macAXValue(bar_item, 'AXChildren') or []:
                for item in macAXValue(menu, 'AXChildren') or []:
                    if macAXValue(item, 'AXTitle') in ('Enter Full Screen', 'Full Screen') and macAXValue(item, 'AXEnabled'):
                        return item
    return None

def macFrameFillsScreen(frame, tolerance=2):
    """True if (x, y, w, h) covers a display's full or visible (below the menu bar, above the Dock) area."""
    for screen in macScreenFrames():
        for target in screen:
            if all(abs(a - b) <= tolerance for a, b in zip(frame, target)):
                return True
    return False

def macFrontAXWindow(ax_app, pid, tolerance=2):
    """The app's Accessibility window that is in front, matched to the window server by frame, or None while another
    app is in front or macOS is still switching Spaces. Mid-switch the Accessibility API can list only some of the
    app's windows (Live Professor: just its plugin windows), so the app's largest listed window is not reliable then."""
    front_pid, frame = macCGFrontWindow()
    if front_pid != pid:
        return None
    for window in macAXValue(ax_app, 'AXWindows') or []:
        # Skip transition overlays: entering full screen briefly shows an untitled AXUnknown window over the display.
        if macAXValue(window, 'AXSubrole') != 'AXStandardWindow':
            continue
        window_frame = macWindowFrame(window)
        if window_frame and all(abs(a - b) <= tolerance for a, b in zip(window_frame, frame)):
            return window
    return None

def macWaitFrontWindow(ax_app, pid, settle, timeout=2.5):
    """After activating an app, wait until its window is in front and readable and return it. `settle` is how long it
    must stay matched, letting a Space switch animation finish; 0 when the app was already in front. Falls back to
    the app's largest window if no match appears (e.g. a front window that is not a standard window)."""
    deadline = time.time() + timeout
    matched_since = None
    while time.time() < deadline:
        window = macFrontAXWindow(ax_app, pid)
        if window is not None:
            matched_since = matched_since or time.time()
            if time.time() - matched_since >= settle:
                return window
        else:
            matched_since = None
        time.sleep(.025)
    return macMainWindow(ax_app)

def macWaitForFill(ax_app, pid, stable=.15, timeout=3.0):
    """Poll until the app's front window has filled a screen continuously for `stable` seconds. Live Professor reaches
    its full screen frame within ~40 ms, then hides the window behind a transition overlay for ~0.5 s before it is
    clickable, so a single matching sample is not enough."""
    deadline = time.time() + timeout
    filled_since = None
    while time.time() < deadline:
        if macWindowFillsScreen(macFrontAXWindow(ax_app, pid)):
            filled_since = filled_since or time.time()
            if time.time() - filled_since >= stable:
                return True
        else:
            filled_since = None
        time.sleep(.025)
    return False

def macWaitForUnfill(ax_app, pid, stable=.15, timeout=3.0):
    """Poll until the app's front window is back to a size that does not fill the screen, after leaving full screen.
    Waiting keeps the next action from running into the transition."""
    deadline = time.time() + timeout
    since = None
    while time.time() < deadline:
        window = macFrontAXWindow(ax_app, pid)
        if window is not None and not macWindowFillsScreen(window):
            since = since or time.time()
            if time.time() - since >= stable:
                return True
        else:
            since = None
        time.sleep(.025)
    return False

def macAppIsFront(app):
    """Whether the app's window is in front now. Read before activating so a click on the app already in front skips
    the Space switch settle time."""
    try:
        running = macRunningApp(app)
        return bool(running) and macCGFrontWindow()[0] == running.processIdentifier()
    except Exception:
        return False

# Pause between a click and restoring the window, so the app handles the click before its window moves: the click's
# screen position is converted to window coordinates when the app processes the event, not when it is posted.
RESTORE_DELAY = .15

def restoreWindowEnabled():
    return bool(getattr(configCLASS, 'restore_window', False))

def clickThenRestore(args, restore):
    """Run the click, then undo the window change if the Restore window after click setting is on."""
    processMouse(args)
    if restore is None or not restoreWindowEnabled():
        return
    time.sleep(RESTORE_DELAY)
    try:
        restore()
    except Exception as err:
        errorQueue.append(f'Window restore error: {err}')

CLICK_MODES = ('maximize', 'fullscreen')

def macClickMode():
    mode = getattr(configCLASS, 'click_mode', 'maximize')
    return mode if mode in CLICK_MODES else 'maximize'

def macFillScreen(app, mode=None, was_front=False):
    """Make the app's front window fill the screen before a click so coordinates line up, like the Windows maximize.
    Call after activating the app. The App click mode setting picks the order of methods; each falls back to the
    others if the app does not support it:
      maximize:   resize to the screen's visible area, app's own Full Screen menu item, native full screen
      fullscreen: native full screen, app's own Full Screen menu item, resize to the visible area
    A window that already fills the screen in either mode is left alone.
    Returns (filled, restore): restore undoes the change made here (None when nothing changed or on failure), for the
    Restore window after click setting."""
    mode = mode or macClickMode()
    try:
        AS, _ = macAX()
        if not AS.AXIsProcessTrusted():
            errorQueue.append('Window error: MQConduit needs Accessibility permission (System Settings > Privacy & Security)')
            return False, None
        deadline = time.time() + 2.0
        running = macRunningApp(app)
        while running is None and time.time() < deadline:  # just launched by the activate call
            time.sleep(.05)
            running = macRunningApp(app)
        if running is None:
            errorQueue.append(f'Window error: {app} is not running')
            return False, None
        pid = running.processIdentifier()
        ax_app = AS.AXUIElementCreateApplication(pid)
        window = macWaitFrontWindow(ax_app, pid, settle=0 if was_front else .15)
        if window is None:
            errorQueue.append(f'Window error: no window found for {app}')
            return False, None
        # Checking first matters beyond speed: menu items like Live Professor's are toggles with no checkmark, so
        # pressing one on a window that is already full would take it out of full screen.
        if macWindowFillsScreen(window):
            return True, None

        # Each method returns a function that undoes it, or None if the app does not support the method.
        def nativeFullScreen():
            if not macAXSettable(window, 'AXFullScreen'):
                return None
            AS.AXUIElementSetAttributeValue(window, 'AXFullScreen', True)
            # Native full screen animates for about half a second, so allow it longer to settle.
            if not macWaitForFill(ax_app, pid, stable=.7):
                return None
            def restore():
                AS.AXUIElementSetAttributeValue(macFrontAXWindow(ax_app, pid) or window, 'AXFullScreen', False)
                macWaitForUnfill(ax_app, pid)
            return restore

        def appMenuFullScreen():
            item = macFullScreenMenuItem(ax_app)
            if item is None or AS.AXUIElementPerformAction(item, 'AXPress') != 0 or not macWaitForFill(ax_app, pid):
                return None
            def restore():
                # The item is a toggle: press it again only while the window still fills the screen.
                if not macWindowFillsScreen(macFrontAXWindow(ax_app, pid)):
                    return
                item = macFullScreenMenuItem(ax_app)
                if item is not None and AS.AXUIElementPerformAction(item, 'AXPress') == 0:
                    macWaitForUnfill(ax_app, pid)
            return restore

        def resizeToScreen():
            if not (macAXSettable(window, 'AXSize') and macAXSettable(window, 'AXPosition')):
                return None
            x, y, w, h = macWindowFrame(window)
            center = (x + w / 2, y + h / 2)
            screens = macScreenFrames()
            target = next((visible for frame, visible in screens
                           if frame[0] <= center[0] < frame[0] + frame[2] and frame[1] <= center[1] < frame[1] + frame[3]),
                          screens[0][1] if screens else None)
            if not target:
                return None
            # Move before resizing so the new size is not clamped by the window's current position.
            AS.AXUIElementSetAttributeValue(window, 'AXPosition', AS.AXValueCreate(AS.kAXValueCGPointType, AS.CGPoint(target[0], target[1])))
            AS.AXUIElementSetAttributeValue(window, 'AXSize', AS.AXValueCreate(AS.kAXValueCGSizeType, AS.CGSize(target[2], target[3])))
            if not macWaitForFill(ax_app, pid):
                return None
            def restore():
                # Shrink before moving back so the size is not clamped at the full screen position.
                AS.AXUIElementSetAttributeValue(window, 'AXSize', AS.AXValueCreate(AS.kAXValueCGSizeType, AS.CGSize(w, h)))
                AS.AXUIElementSetAttributeValue(window, 'AXPosition', AS.AXValueCreate(AS.kAXValueCGPointType, AS.CGPoint(x, y)))
            return restore

        methods = (resizeToScreen, appMenuFullScreen, nativeFullScreen) if mode == 'maximize' else (nativeFullScreen, appMenuFullScreen, resizeToScreen)
        for method in methods:
            restore = method()
            if restore is not None:
                return True, restore
    except Exception as err:
        errorQueue.append(f'Window error: {err}')
        return False, None
    errorQueue.append(f'Window error: could not make {app} fill the screen, click skipped')
    return False, None

def announceAction(script):
    """Queue the action for display before it runs, so any error it raises is reported after it."""
    commandQueue.append(script)
    pubQueue.append(['return', f'Outgoing Command:{script}'])

def appAction(description, action, *args, **kwargs):
    """Announce one app action and run it, reporting a failure as a backend error. Returns True on success."""
    announceAction(description)
    try:
        action(*args, **kwargs)
        return True
    except appControl.AppControlError as err:
        errorQueue.append(str(err))
    except Exception as err:
        errorQueue.append(f'App action error: {err}')
    return False

# Pause after bringing an app forward on macOS, before sending it keys: activation is asynchronous.
MAC_ACTIVATE_SETTLE = .5

#### app commands
def processApp(args):
    app = args.pop(0)
    command = args.pop(0)
    script = f'No action executed for {app}/{command}'
    if osName == 'Darwin':
        if command == 'activate':
            appAction(f'activate {app}', appControl.activate, app)
        elif command == 'quit':
            appAction(f'quit {app}', appControl.quit, app, on_error=errorQueue.append)
        elif command in ('keystroke', 'string', 'save'):
            if appAction(f'activate {app}', appControl.activate, app):
                time.sleep(MAC_ACTIVATE_SETTLE)
                if command == 'keystroke':
                    processKeystroke(args)
                elif command == 'string':
                    processString(args, app_form=True)
                else:
                    processKeystroke(['s', 'command'])
        elif command == 'click_on':
            was_front = macAppIsFront(app)
            if appAction(f'activate {app}', appControl.activate, app):
                # Coordinates only line up when the window fills the screen, so maximize or go full screen first (App click mode).
                filled, restore = macFillScreen(app, was_front=was_front)
                if filled:
                    clickThenRestore(args, restore)
        elif command == 'hide':
            appAction(f'hide {app}', appControl.hide, app)
        else:
            announceAction(script)
            errorQueue.append(f'Unsupported app action on macOS: {command}')

        try: modifier = args.pop(0)
        except: modifier = False
        if modifier == 'hide':
            time.sleep(1)
            appAction(f'hide {app}', appControl.hide, app)

    elif osName == 'Linux':
        allowed_apps = configCLASS.configs.get('LINUX_APP_ALLOWLIST', [])
        announceAction(script)
        if command == 'activate' and isinstance(allowed_apps, list) and app in allowed_apps and os.path.basename(app) == app:
            subprocess.run([app], check=False)
        elif command != 'activate':
            errorQueue.append(f'Unsupported app action on Linux: {command}')
        else:
            errorQueue.append(f'Linux app is not allowlisted: {app}')

    elif osName == 'Windows':
        if command == 'click_on':
            # Read the window's placement before maximizing so it can be put back after the click.
            restore = winPlacementRestorer(app) if restoreWindowEnabled() else None
            if appAction(f'maximize {app}', appControl.maximize, app, point=clickPoint(args)):
                clickThenRestore(args, restore)
        elif command in ('keystroke', 'string', 'save'):
            if appAction(f'show {app}', appControl.show, app):
                if command == 'keystroke':
                    processKeystroke(args)
                elif command == 'string':
                    processString(args)
                else:
                    processKeystroke(['s', 'ctrl'])
        elif command == 'activate':
            hide = bool(args) and args[0] == 'hide'
            appAction(f'activate {app}' + (' hide' if hide else ''), appControl.activate, app, hide=hide, on_error=errorQueue.append)
        elif command == 'quit':
            appAction(f'quit {app}', appControl.quit, app, on_error=errorQueue.append)
        elif command == 'hide' or command == 'minimize':
            appAction(f'minimize {app}', appControl.minimize, app)
        else:
            announceAction(script)
            errorQueue.append(f'Unsupported app action on Windows: {command}')

    else:
        announceAction(script)


### keystrokes
def processKeystroke(args):
    key = args.pop(0)
    modifier = list(args)
    commandQueue.append(f'{key} using {modifier}')
    pubQueue.append(['return', f'Outgoing Command:{key} using {modifier}'])
    with ownInput():
        try:
            for m in modifier:
                if osName.lower() == 'windows' and m == 'command':
                    m = 'ctrl'
                pyautogui.keyDown(m)
            pyautogui.press(key)
            for m in modifier:
                pyautogui.keyUp(m)
        except Exception:
            pyautogui.press(key)

#### Mouse
def clickPoint(args):
    """The screen point a click_on action will click, as (x, y), or None if it can't be worked out here
    (processMouse then reports why)."""
    args = list(args)
    if args and args[0] == 'click_on':
        args.pop(0)
    try:
        if args and args[0] == 'named':
            coords = namedCoordsByName.get(args[1])
            return (int(coords[0]), int(coords[1])) if isinstance(coords, (list, tuple)) and len(coords) == 2 else None
        return int(args[0]), int(args[1])
    except (IndexError, TypeError, ValueError):
        return None

def processMouse(args):
    if args and args[0] == 'click_on':
        args.pop(0)
    action = 'click_on'
    try:
        appControl.wait_for_mouse_release()
    except appControl.AppControlError as err:
        errorQueue.append(str(err))
        return
    if not args or args[0] != 'named':
        x = int(args[0])
        y = int(args[1])
        commandQueue.append(f'Mouse {action} on {x}, {y}')
        print(f'Outgoing Action:\n Mouse {action} on {x}, {y}')
        pubQueue.append(['return', f'Outgoing Command:\n Mouse {action} on {x}, {y}'])
        click_fn = getattr(pyautogui, 'leftClick', pyautogui.click)
        with ownInput():
            click_fn(x, y)
    else:
        try:
            namedCoord = args[1]
            print(namedCoord)
            print(f'Searching for {namedCoord}')
            coord_found = namedCoordsByName.get(namedCoord)
            if coord_found is None:
                print(f'No named coordinate found with name: {namedCoord}')
                errorQueue.append(f'No named coordinate found with name: {namedCoord}')
                return
            print(f'Outgoing Action:\n Mouse {action} on {namedCoord}')
            commandQueue.append(f'Mouse {action} on {namedCoord}')
            pubQueue.append(['return', f'Outgoing Command:\n Mouse {action} on {namedCoord}'])
            click_fn = getattr(pyautogui, 'leftClick', pyautogui.click)
            with ownInput():
                click_fn(coord_found)
        except TypeError:
            print('No named coordinates loaded')
        except Exception as e:
            print(f'Something went wrong: {e}')
            errorQueue.append(f'Something went wrong: {e}')



## strings
def isNamedKey(name):
    """A key name is longer than one character and valid on this computer (so 'return' is a key but 'a' and 'hello' are text)."""
    try:
        return len(name) > 1 and bool(pyautogui.isValidKey(name.lower()))
    except Exception:
        return False

def splitStringParts(parts):
    """Turn the parts of /string/<text>[/<key>] into (text, key). A '/' in the text splits it into parts, so they are joined back.
    The last part is a key only when there are two or more parts and it is a named key. %2F in the text is typed as '/'."""
    key = None
    if len(parts) >= 2 and isNamedKey(parts[-1]):
        key = parts[-1].lower()
        parts = parts[:-1]
    text = '/'.join(parts).replace('%2F', '/').replace('%2f', '/')
    return text, key

def processString(args, app_form=False):
    if not args:
        raise IndexError('/string needs some text')  # an empty /string raises, as before
    parts = list(args)
    del args[:]
    # /app/<App>/string/<text>/<key>/hide on macOS: leave a final 'hide' after a named key for processApp()
    if app_form and len(parts) >= 3 and parts[-1] == 'hide' and isNamedKey(parts[-2]):
        args.append(parts.pop())
    string, key = splitStringParts(parts)
    # the typed text itself is never logged or published, only how much of it there was
    summary = f'typed {len(string)} character' + ('' if len(string) == 1 else 's')
    commandQueue.append(summary)
    pubQueue.append(['return', f'Outgoing Command:{summary}'])
    with ownInput():
        if string:
            pyautogui.typewrite(string)
        # press the key (ie 'return') after
        if key:
            try:
                pyautogui.press(key)
            except: pass

def processScript(args):
    scriptName = args.pop(0)
    if osName == 'Darwin':
        if os.path.basename(scriptName) != scriptName:
            errorQueue.append(f'Invalid script name: {scriptName}')
            return
        # thanks to http://appscript.sourceforge.net/osascript.html,
        # https://stackoverflow.com/questions/21936597/blocking-and-non-blocking-subprocess-calls
        cmd = ['osascript', f'{path2scripts}{scriptName}.scpt'] + [str(arg) for arg in args]
        # Scripts can run for a long time, so wait for them off the calling thread.
        threading.Thread(target=runMacCommand, args=(cmd, f'Script {scriptName}'), daemon=True).start()


def appRunning(app):
    """Whether the app is running (macOS and Windows). Raises appControl.AppControlError elsewhere."""
    return appControl.is_running(app)

######## should this be in the start_osc_server function? #######
dispatcher = Dispatcher()
dispatcher.set_default_handler(osc_server_handler, needs_reply_address=True)

def ping_handler(client_address, address, *args):
    reason = authenticateOSC(address, args, client_address[0])
    if reason:
        sendOSCReply(client_address, '/auth-error', [reason])
        return
    notePeer('OSC', client_address[0])
    # A signed ping gets its counter echoed so the client can match the reply to its request.
    counter = args[1] if len(args) == 3 and configCLASS.osc_paswd else None
    sendOSCReply(client_address, '/pong', [counter] if counter else [])

def session_handler(client_address, address, *args):
    # Handshake: the client sends a random nonce and gets back a session id and server nonce.
    # Both sides derive the session key from the OSC password, which is never sent.
    client_nonce = args[0] if len(args) == 1 and isinstance(args[0], str) else ''
    if not configCLASS.osc_paswd:
        sendOSCReply(client_address, '/session', [client_nonce])
        return
    try:
        opened = oscSessions.open(oscPassword(), client_nonce, client_address[0])
    except Exception:
        errorQueue.append('Could not validate OSC password')
        opened = None
    if not opened:
        sendOSCReply(client_address, '/auth-error', ['signature'])
        return
    sendOSCReply(client_address, '/session', [client_nonce, opened[0], opened[1]])

def connect_handler(client_address, address, *args):
    # QLab style: /connect <password> trusts this sender's address; later packets need no arguments.
    if not configCLASS.osc_paswd:
        sendOSCReply(client_address, '/connect', ['ok'])
        return
    try:
        password = oscPassword()
    except Exception:
        errorQueue.append('Could not validate OSC password')
        sendOSCReply(client_address, '/auth-error', ['signature'])
        return
    if len(args) == 1 and oscConnections.connect(password, args[0], client_address[0]):
        notePeer('OSC', client_address[0])
        sendOSCReply(client_address, '/connect', ['ok'])
        return
    errorQueue.append('Rejected OSC packet: wrong /connect password')
    sendOSCReply(client_address, '/auth-error', ['signature'])

dispatcher.map('/connect', connect_handler, needs_reply_address=True)
dispatcher.map('/ping', ping_handler, needs_reply_address=True)
dispatcher.map('/session', session_handler, needs_reply_address=True)
###########################
def start_osc_server(host=None, port=None):
    """Start the OSC listener. host may be one address or several (e.g. localhost plus a LAN address)."""
    global oscRunning, oscGeneration
    oscGeneration += 1
    generation = oscGeneration
    host = host or osc_ip
    hosts = (host,) if isinstance(host, str) else tuple(host)
    port = int(port or osc_port)
    maxSeconds = 30
    lastError = None
    for attempt in range(maxSeconds):
        if generation != oscGeneration:
            return None  # superseded by a newer start or a stop
        servers = []
        try:
            for address in hosts:
                servers.append(ReplyingOSCUDPServer((address, port), dispatcher))
            threads = []
            for server in servers:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                threads.append(thread)
            start_osc_server.servers = list(zip(servers, threads))
            oscRunning = True
            errorQueue.append('')
            oscQueue.append('OSC server running')
            print('OSC server running')
            return servers[0]
        except Exception as err:
            for server in servers:
                server.server_close()  # release any address that did bind before retrying
            lastError = err
            oscRunning = False
            message = f'Could not start OSC server\n{err}\nwill keep trying for {maxSeconds - attempt} seconds'
            errorQueue.append(message)
            print(message)
            time.sleep(1)
    if generation == oscGeneration:
        message = f'Could not start OSC server\n{lastError}\nGave up after {maxSeconds} seconds. Free or change the port, then save settings to try again.'
        errorQueue.append(message)
        print(message)
    return None


def stop_osc_server():
    global oscRunning, oscGeneration
    oscGeneration += 1  # cancels any start attempt still retrying
    servers = getattr(start_osc_server, 'servers', None)
    if not servers:
        return False
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    start_osc_server.servers = []
    oscRunning = False
    return True

if __name__ == '__main__':
    start_osc_server()
