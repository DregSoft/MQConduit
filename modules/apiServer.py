import json
import platform
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import osc2ascript
from globals import errorQueue, notePeer
from modules import permissions
from modules.crypto import SessionStore
from modules.passwordVault import PasswordStoreError

# Single seam to the action engine; repoint this if the engine moves out of osc2ascript.
execute_action = osc2ascript.parseIncomingOSC

MAX_BODY = 64 * 1024
APP_SETTLE_SECONDS = 4
# Matches the GUI status reset delay in renderer.js.
LAST_ACTION_TTL = 10
# A held action (or one allowed but not yet run) stays visible while it waits. This cap, a little over the
# time a held action can wait, stops one whose resolution never arrives from staying forever.
PENDING_CAP = permissions.EXPIRE_SECONDS + 5
apiQueue = deque()
last_action = {}
sessions = SessionStore()
# Guards last_action and the held-action bookkeeping below. Never held while calling the action engine.
_last_lock = threading.Lock()
_hold = {'id': None}     # id of the held action last_action describes, if it is one
_early = {}              # id -> resolutions that arrived before last_action was written (kept short)
EARLY_LIMIT = 200
HELD_REPLIES = {'held': (202, 'held'), 'blocked': (403, 'blocked'), 'too_many': (429, 'busy')}


def _set_last_action(values, hold_id=None):
    """Replace last_action. If it describes a held action, apply anything that already happened to it."""
    with _last_lock:
        last_action.clear()
        last_action.update({**values, 'time': time.time()})
        _hold['id'] = hold_id
        if hold_id is not None:
            for state, error in _early.pop(hold_id, []):
                _apply_resolution(state, error)


def _apply_resolution(state, error=None):
    """Update last_action for a held action (call with _last_lock held). Executed is true only once it has run."""
    if state == 'done':
        last_action.update({'executed': True, 'state': 'allowed'})
        last_action.pop('error', None)
    elif state == 'failed':
        last_action.update({'executed': False, 'state': 'error', 'error': error or 'The action failed'})
    elif state == 'allowed':
        last_action.update({'executed': False, 'state': 'allowed'})
    else:  # blocked or dropped
        last_action.update({'executed': False, 'state': state})
    last_action['time'] = time.time()


def on_action_resolved(hold_id, state, error=None):
    """Called when a held action is allowed, blocked, dropped, has run, or failed. Only the held action that
    last_action still describes is changed; one that has not been written yet is remembered for a moment."""
    with _last_lock:
        if _hold['id'] == hold_id and hold_id is not None:
            _apply_resolution(state, error)
        elif hold_id is not None:
            _early.setdefault(hold_id, []).append((state, error))
            while len(_early) > EARLY_LIMIT:
                _early.pop(next(iter(_early)))


def _app_running(name):
    # App state is available on macOS and Windows; None elsewhere.
    if platform.system() not in ('Darwin', 'Windows') or not name:
        return None
    try:
        return osc2ascript.appRunning(name)
    except Exception:
        return None


def _app_target(address):
    parts = address.split('/')
    if len(parts) >= 4 and parts[1] == 'app' and parts[3] in ('activate', 'quit'):
        return unquote(parts[2]), parts[3] == 'activate'
    return None, None


def _confirm_app_state(name, want_running):
    # Launch/quit are asynchronous, so wait for the app to reach the requested state.
    deadline = time.monotonic() + APP_SETTLE_SECONDS
    running = _app_running(name)
    while running is not None and running != want_running and time.monotonic() < deadline:
        time.sleep(0.25)
        running = _app_running(name)
    return running


def _make_handler(get_password, get_status=None):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _password(self):
            """The API password, or None after refusing the request because the saved one can't be read."""
            try:
                return get_password()
            except PasswordStoreError:
                self._send(503, {'status': 'error', 'message': 'MQConduit cannot read its saved API password'})
                return None

        def _authorized(self, method, resource, body=b''):
            expected = self._password()
            if expected is None:
                return False
            if not expected:
                notePeer('API', self.client_address[0])
                return True
            reason = sessions.reject_reason(
                expected,
                self.headers.get('X-MQConduit-Session', ''),
                self.headers.get('X-MQConduit-Counter', ''),
                self.headers.get('X-MQConduit-Signature', ''),
                method,
                resource,
                body,
            )
            if reason:
                # 'session' tells the client to handshake again; 'signature' means a wrong password.
                self._send(401, {'status': 'error', 'message': 'Unauthorized', 'reason': reason})
                return False
            notePeer('API', self.client_address[0])
            return True

        def _open_session(self, payload):
            expected = self._password()
            if expected is None:
                return
            if not expected:
                return self._send(200, {'status': 'ok', 'auth': False})
            opened = sessions.open(expected, payload.get('client_nonce'), self.client_address[0])
            if not opened:
                return self._send(400, {'status': 'error', 'message': 'Expected "client_nonce" as 32 lowercase hex characters'})
            self._send(200, {'status': 'ok', 'auth': True, 'session': opened[0], 'server_nonce': opened[1]})

        def do_GET(self):
            url = urlparse(self.path)
            if url.path.rstrip('/') not in ('', '/status'):
                return self._send(404, {'status': 'error', 'message': 'Not found'})
            if not self._authorized('GET', self.path):
                return
            state = get_status() if get_status else {}
            with _last_lock:
                current = dict(last_action)
            pending = current.get('state') == 'held' or (current.get('state') == 'allowed' and current.get('executed') is False)
            if current and time.time() - current.get('time', 0) > (PENDING_CAP if pending else LAST_ACTION_TTL):
                current = {}
            body = {'status': 'ok', **state, 'last_action': current}
            apps = [a for a in parse_qs(url.query).get('app', []) if a][:10]
            if apps:
                body['apps'] = {a: _app_running(a) for a in apps}
            self._send(200, body)

        def do_POST(self):
            try:
                length = int(self.headers.get('Content-Length', 0))
            except ValueError:
                return self._send(400, {'status': 'error', 'message': 'Invalid Content-Length'})
            if length <= 0 or length > MAX_BODY:
                return self._send(400, {'status': 'error', 'message': 'Invalid body size'})
            try:
                raw_body = self.rfile.read(length)
                payload = json.loads(raw_body)
                if not isinstance(payload, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {'status': 'error', 'message': 'Body must be a JSON object'})
            if urlparse(self.path).path.rstrip('/') == '/session':
                return self._open_session(payload)
            if not self._authorized('POST', self.path, raw_body):
                return
            # Same format as OSC: {"address": "/app/Safari/open", "args": []}
            address = payload.get('address')
            args = payload.get('args', [])
            if not isinstance(address, str) or not address.startswith('/') or not isinstance(args, list):
                return self._send(400, {'status': 'error', 'message': 'Expected "address" (e.g. "/app/Safari/open") and optional "args" list'})
            # an old /wakeup/<password> address must not reach the log, the reply or last_action
            logged_address = osc2ascript.loggedOSCAddress(address)
            apiQueue.append(f'Incoming API:\n{logged_address}')
            try:
                outcome = execute_action(address, *args, source=('API', self.client_address[0]))
            except Exception as err:
                _set_last_action({'address': logged_address, 'executed': False, 'error': str(err)})
                return self._send(500, {'status': 'error', 'message': str(err)})
            if isinstance(outcome, permissions.Decision) and outcome.result != 'run':
                # held, blocked or too busy: reply at once, without waiting for any app
                code, name = HELD_REPLIES.get(outcome.result, (403, 'blocked'))
                reply = {'status': name, 'executed': False, 'address': logged_address}
                state = {'held': 'held', 'blocked': 'blocked'}.get(outcome.result, 'dropped')
                _set_last_action({'address': logged_address, 'executed': False, 'state': state},
                                 outcome.id if outcome.result == 'held' else None)
                return self._send(code, reply)
            result = {'status': 'received', 'address': logged_address, 'executed': True}
            app, want_running = _app_target(address)
            if app:
                running = _confirm_app_state(app, want_running)
                result.update({'app': app, 'running': running, 'confirmed': running == want_running if running is not None else None})
            _set_last_action(result)
            self._send(200, result)

        def log_message(self, *_):
            pass

    return Handler


def start_api_server(host, port, get_password, get_status=None):
    """Start the API listener. host may be one address or several (e.g. localhost plus a LAN address)."""
    hosts = (host,) if isinstance(host, str) else tuple(host)
    servers = []
    try:
        for address in hosts:
            servers.append(ThreadingHTTPServer((address, int(port)), _make_handler(get_password, get_status)))
    except OSError as err:
        for server in servers:
            server.server_close()  # release any address that did bind
        errorQueue.append(f'Could not start API server\n{err}')
        return None
    start_api_server.server = servers[0]
    start_api_server.servers = servers
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    listeners = getattr(osc2ascript, 'actionListeners', None)
    if listeners is not None and on_action_resolved not in listeners:
        listeners.append(on_action_resolved)
    apiQueue.append(f'API server running on port {port}')
    return servers[0]


def stop_api_server():
    servers = getattr(start_api_server, 'servers', None) or []
    start_api_server.server = None
    start_api_server.servers = []
    for server in servers:
        server.shutdown()
        server.server_close()
