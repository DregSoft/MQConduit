import hashlib
import hmac
import re
import secrets
import threading
import time

SESSION_IDLE_SECONDS = 3600
SESSION_LIMIT = 64
# Counters may arrive out of order (UDP, concurrent HTTP), so accept a window behind the highest seen.
SESSION_COUNTER_WINDOW = 64


def derive_session_key(secret, client_nonce, server_nonce):
    message = '\n'.join(('session', client_nonce, server_nonce))
    return hmac.new(secret.encode('utf-8'), message.encode('utf-8'), hashlib.sha256).digest()


def make_request_signature(session_key, session_id, counter, method, resource, body=b''):
    if isinstance(body, str):
        body = body.encode('utf-8')
    body_hash = hashlib.sha256(body).hexdigest()
    message = '\n'.join((session_id, counter, method.upper(), resource, body_hash))
    return hmac.new(session_key, message.encode('utf-8'), hashlib.sha256).hexdigest()


class SessionStore:
    """Clock-free request authentication: a handshake derives a per-session key from the
    shared password, then each request carries a counter that can be used only once."""

    def __init__(self):
        self._sessions = {}
        self._lock = threading.Lock()

    @staticmethod
    def _secret_hash(secret):
        return hashlib.sha256(secret.encode('utf-8')).digest()

    def count(self):
        """Distinct clients with a signed session still inside the idle window.

        A handshake needs no password, so only sessions that have made an accepted signed request
        count, and one sender that reconnects (new session, same address) counts once."""
        now = time.monotonic()
        with self._lock:
            for key in [k for k, s in self._sessions.items() if now - s['used'] > SESSION_IDLE_SECONDS]:
                del self._sessions[key]
            signed = [s for s in self._sessions.values() if s['highest'] > 0]
            peers = {s['peer'] for s in signed if s['peer'] is not None}
            return len(peers) + sum(1 for s in signed if s['peer'] is None)

    def open(self, secret, client_nonce, peer=None):
        """Returns (session_id, server_nonce), or None if the handshake is malformed."""
        if not secret or not isinstance(client_nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', client_nonce):
            return None
        session_id = secrets.token_hex(16)
        server_nonce = secrets.token_hex(16)
        now = time.monotonic()
        with self._lock:
            for key in [k for k, s in self._sessions.items() if now - s['used'] > SESSION_IDLE_SECONDS]:
                del self._sessions[key]
            # Handshakes are unauthenticated, so cap the table; an evicted client just handshakes again.
            while len(self._sessions) >= SESSION_LIMIT:
                del self._sessions[min(self._sessions, key=lambda k: self._sessions[k]['used'])]
            self._sessions[session_id] = {
                'key': derive_session_key(secret, client_nonce, server_nonce),
                'secret_hash': self._secret_hash(secret),
                'highest': 0,
                'seen': set(),
                'used': now,
                'peer': peer,
            }
        return session_id, server_nonce

    def reject_reason(self, secret, session_id, counter, signature, method, resource, body=b''):
        """Returns None when the request is authentic, otherwise 'session' (handshake again),
        'signature' (wrong password or tampered request) or 'replay' (counter already used)."""
        if not secret:
            return 'signature'
        if not all(isinstance(value, str) for value in (session_id, counter, signature)):
            return 'signature'
        if not re.fullmatch(r'[0-9a-f]{32}', session_id):
            return 'session'
        if not re.fullmatch(r'[1-9][0-9]{0,14}', counter) or not re.fullmatch(r'[0-9a-f]{64}', signature):
            return 'signature'
        if '\n' in resource or '\r' in resource:
            return 'signature'

        number = int(counter)
        now = time.monotonic()
        with self._lock:
            session = self._sessions.get(session_id)
            if session and now - session['used'] > SESSION_IDLE_SECONDS:
                session = None
            # A changed password invalidates sessions derived from the old one.
            if session and not hmac.compare_digest(session['secret_hash'], self._secret_hash(secret)):
                session = None
            if session is None:
                self._sessions.pop(session_id, None)
                return 'session'
            expected = make_request_signature(session['key'], session_id, counter, method, resource, body)
            if not hmac.compare_digest(signature, expected):
                return 'signature'
            floor = session['highest'] - SESSION_COUNTER_WINDOW
            if number <= floor or number in session['seen']:
                return 'replay'
            session['seen'].add(number)
            if number > session['highest']:
                session['highest'] = number
                floor = number - SESSION_COUNTER_WINDOW
                session['seen'] = {n for n in session['seen'] if n > floor}
            session['used'] = now
        return None


CONNECT_FAILURE_LIMIT = 5
CONNECT_FAILURE_WINDOW = 60


class ConnectStore:
    """QLab-style authentication: a client sends /connect <password> and its address is then
    trusted until it has been idle for an hour. UDP source addresses can be spoofed and the
    password travels unencrypted, so this suits a trusted network only."""

    def __init__(self):
        self._peers = {}
        self._failures = {}
        self._lock = threading.Lock()

    def _expire(self, now):
        for peer in [p for p, c in self._peers.items() if now - c['used'] > SESSION_IDLE_SECONDS]:
            del self._peers[peer]

    def connect(self, secret, password, peer):
        """True when the password is right. Repeated wrong guesses from one address are refused for a minute."""
        now = time.monotonic()
        with self._lock:
            self._expire(now)
            recent = [t for t in self._failures.get(peer, ()) if now - t < CONNECT_FAILURE_WINDOW]
            if len(recent) >= CONNECT_FAILURE_LIMIT:
                self._failures[peer] = recent
                return False
            if (not secret or not isinstance(password, str)
                    or not hmac.compare_digest(hashlib.sha256(password.encode('utf-8')).digest(),
                                               hashlib.sha256(secret.encode('utf-8')).digest())):
                self._failures[peer] = recent + [now]
                if len(self._failures) > SESSION_LIMIT * 4:
                    self._failures = {p: t for p, t in self._failures.items() if t and now - t[-1] < CONNECT_FAILURE_WINDOW}
                return False
            self._failures.pop(peer, None)
            while len(self._peers) >= SESSION_LIMIT and peer not in self._peers:
                del self._peers[min(self._peers, key=lambda p: self._peers[p]['used'])]
            self._peers[peer] = {'secret_hash': SessionStore._secret_hash(secret), 'used': now}
        return True

    def allows(self, secret, peer):
        """True when this address connected with the current password; each use restarts the idle window."""
        if not secret:
            return False
        now = time.monotonic()
        with self._lock:
            self._expire(now)
            entry = self._peers.get(peer)
            if entry is None or not hmac.compare_digest(entry['secret_hash'], SessionStore._secret_hash(secret)):
                self._peers.pop(peer, None)
                return False
            entry['used'] = now
        return True

    def count(self):
        with self._lock:
            self._expire(time.monotonic())
            return len(self._peers)
