# Decides whether an incoming action may run, must wait for the person at the computer, or is blocked.
# This module has no import side effects and never touches the real system, so it can be tested without
# loading globals.py, osc2ascript or pyautogui. The things it needs from the app (front app, saved app
# matches, named clicks, key names) are passed in.
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
import unicodedata
from collections import deque, namedtuple
from dataclasses import dataclass, replace

from modules.configCleanup import save_config_safely

TYPES = ('app', 'quit', 'click', 'key', 'combo', 'text', 'script', 'other')
RISK = {'app': 'Low', 'quit': 'Medium', 'click': 'Medium', 'key': 'Medium',
        'combo': 'High', 'text': 'High', 'script': 'High', 'other': 'High'}
TYPE_LABELS = {'app': 'App actions (open, show, hide)', 'quit': 'Quit actions', 'click': 'Clicks',
               'key': 'Single key presses', 'combo': 'Key combinations', 'text': 'Typed text',
               'script': 'Scripts', 'other': 'Unrecognised commands'}
KEYBOARD_TYPES = ('click', 'key', 'combo', 'text')   # these go to whichever app is in front, or at the point
OPEN_TYPES = ('app', 'quit')                          # these are never paused while a prompt is open

EXPIRE_SECONDS = 30
SETTLE_SECONDS = 0.5
MAX_PROMPTS = 5
MAX_PER_SOURCE = 3
MAX_PAUSED = 50

MODIFIERS = frozenset((
    'ctrl', 'shift', 'alt', 'option', 'command', 'win', 'fn',
    'ctrlleft', 'ctrlright', 'shiftleft', 'shiftright', 'altleft', 'altright',
    'optionleft', 'optionright', 'winleft', 'winright'))
MODIFIER_NAMES = {'command': 'Cmd', 'ctrl': 'Ctrl', 'shift': 'Shift', 'alt': 'Alt',
                  'option': 'Option', 'win': 'Win', 'fn': 'Fn'}

EFFECTS = ('allow', 'block')
SCOPES = ('action', 'type_app', 'type', 'everything')
MODES = ('ask', 'allow', 'block')
RULE_KEYS = frozenset(('id', 'effect', 'scope', 'source', 'type', 'app', 'requested', 'detail', 'label', 'created'))
KEY_PATTERN = re.compile(r'^[0-9a-f]{64}$')


# ------------------------------------------------------------------------------------------ app names

def normalize_app(name):
    """Make an app name comparable: ignore case, one trailing .app/.exe/.lnk, and everything except letters
    and digits (of any language) plus '+' and '#'. Empty means the app is unknown."""
    if not isinstance(name, str):
        return ''
    name = unicodedata.normalize('NFC', name).casefold()
    for ending in ('.app', '.exe', '.lnk'):
        if name.endswith(ending):
            name = name[:-len(ending)]
            break
    return ''.join(ch for ch in name if ch.isalnum() or ch in '+#')


def _clean(value, limit=40):
    """Text that is safe to show: no control characters, cut to a short length."""
    text = ''.join(ch if ch.isprintable() else ' ' for ch in str(value))
    return text if len(text) <= limit else text[:limit - 3] + '...'


def source_key(source):
    """('OSC', ip) -> 'OSC:ip', ('API', ip) -> 'API:ip', ('MQTT', None) -> 'MQTT'. Anything else is 'unknown'."""
    try:
        kind, ip = source
    except (TypeError, ValueError):
        return 'unknown'
    if kind == 'MQTT' and ip is None:
        return 'MQTT'
    if kind in ('OSC', 'API') and isinstance(ip, str) and 0 < len(ip) <= 64 and ip.isprintable() and ' ' not in ip:
        return f'{kind}:{ip}'
    return 'unknown'


# ------------------------------------------------------------------------------------------ classifier

class Context:
    """What the classifier needs from the app. Pass any object with these four things."""

    def __init__(self, os_name, is_named_key=None, named_coords=None, find_match=None):
        self.os_name = os_name
        self.is_named_key = is_named_key or (lambda name: False)
        self.named_coords = named_coords or (lambda name: None)
        self.find_match = find_match or (lambda requested: None)


@dataclass(frozen=True, repr=False)
class Request:
    """One thing an action wants to do. `detail` and `secret` can hold typed text, so they are never in
    the description or repr."""
    type: str
    risk: str
    summary: str                 # what it does, without the app or the hide part
    detail: str                  # exact action as JSON (includes whether it hides)
    sensitive: bool = False      # detail is stored only as a keyed hash
    secret: str = None           # text a person may ask to see
    requested: str = None        # the app name as asked for (named forms only)
    app_display: str = None      # the app's name for showing
    app: str = ''                # the app, normalised ('' = unknown)
    app_kind: str = 'none'       # 'named', 'front', 'point', or 'none' (app does not apply)
    point: tuple = None
    hides: bool = False

    @property
    def description(self):
        text = self.summary
        if self.type in KEYBOARD_TYPES and self.app_display:
            text += f' in {self.app_display}'
        if self.hides:
            text += f', then hides {self.app_display or "the app"}'
        return text

    def __repr__(self):
        return f'Request({self.type}, {self.risk}, app={self.app_display!r}, {self.description!r})'


def _detail(*items):
    return json.dumps(list(items), separators=(',', ':'))


def _norm_key(name):
    return name.lower() if len(name) > 1 else name


def _resolve_named(requested, context):
    """The app a named form (/app/X/...) aims at: the saved match if there is one, else the name as asked."""
    try:
        record = context.find_match(requested)
    except Exception:
        record = None
    name = record.get('name') if isinstance(record, dict) else None
    if not isinstance(name, str) or not name:
        name = requested
    return {'requested': requested, 'app_display': _clean(name), 'app': normalize_app(name), 'app_kind': 'named'}


def _other(parts, who, name, app_form):
    name = _clean(name, 30)
    if app_form:
        summary = f"runs '{name}' for {who.get('app_display') or 'an app'}, but it is not understood"
    else:
        summary = f"runs an unrecognised command '{name}'"
    return Request(type='other', risk=RISK['other'], summary=summary, detail=_detail('other', parts),
                   sensitive=True, **who)


def _app_request(kind, hides, who):
    name = who['app_display'] or 'an app'
    if kind == 'quit':
        return Request(type='quit', risk=RISK['quit'], summary=f'quits {name}', detail=_detail('quit', hides),
                       hides=hides, **who)
    if kind == 'hide':
        return Request(type='app', risk=RISK['app'], summary=f'hides {name}', detail=_detail('app', 'hide', False), **who)
    return Request(type='app', risk=RISK['app'], summary=f'opens {name}', detail=_detail('app', 'activate', hides),
                   hides=hides, **who)


def _key_request(key, mods, context, who, hides=False):
    mods = ['ctrl' if m == 'command' and context.os_name == 'Windows' else m for m in mods]
    key = _norm_key(key)
    mods = [_norm_key(m) for m in mods]
    if mods and all(m in MODIFIERS for m in mods):
        mods = sorted(set(mods))
    real = bool(mods) and all(m in MODIFIERS for m in mods)
    if len(key) == 1:
        label = key.upper() if real else key     # case only matters when there is no modifier
    else:
        label = key.capitalize()
    label = _clean(label, 20)
    if not mods:
        summary = f'presses {label}'
    elif real:
        summary = 'presses ' + '+'.join([MODIFIER_NAMES.get(m, m.capitalize()) for m in mods] + [label])
    else:
        summary = f'presses {label} with ' + _clean(', '.join(mods), 60)
    kind = 'combo' if mods else 'key'
    return Request(type=kind, risk=RISK[kind], summary=summary, detail=_detail(kind, key, mods, hides),
                   hides=hides, **who)


def _click_info(args, context):
    """Mirror processMouse. Returns ('ok', (x, y), name), ('none',) when nothing would happen, or ('bad',)
    when the click does something odd (malformed named coordinates)."""
    args = list(args)
    if args and args[0] == 'click_on':
        args.pop(0)
    if not args or args[0] != 'named':
        try:
            return 'ok', (int(args[0]), int(args[1])), None
        except (IndexError, ValueError, TypeError):
            return ('none',)
    if len(args) < 2:
        return ('none',)
    try:
        coords = context.named_coords(args[1])
    except Exception:
        coords = None
    if coords is None:
        return ('none',)
    try:
        if not isinstance(coords, (list, tuple)) or len(coords) != 2:
            raise ValueError
        return 'ok', (int(coords[0]), int(coords[1])), args[1]
    except (ValueError, TypeError):
        return ('bad',)


def _click_request(point, name, who):
    who = dict(who, point=point)
    summary = f'clicks "{_clean(name, 30)}" at {point[0]}, {point[1]}' if name else f'clicks at {point[0]}, {point[1]}'
    return Request(type='click', risk=RISK['click'], summary=summary, detail=_detail('click', point[0], point[1]), **who)


def _string_info(parts, context, app_form):
    """Mirror processString and splitStringParts. Returns (text, key, hides), or None when nothing would be typed."""
    parts = list(parts)
    if not parts:
        return None
    hides = False
    if app_form and context.os_name == 'Darwin' and len(parts) >= 3 and parts[-1] == 'hide' and context.is_named_key(parts[-2]):
        hides = True
        parts.pop()
    key = None
    if len(parts) >= 2 and context.is_named_key(parts[-1]):
        key = parts[-1].lower()
        parts = parts[:-1]
    text = '/'.join(parts).replace('%2F', '/').replace('%2f', '/')
    if not text and not key:
        return None
    return text, key, hides


def _text_request(info, who):
    text, key, hides = info
    key_label = _clean(key.capitalize(), 20) if key else None
    if text:
        count = len(text)
        summary = f'types {count} character' + ('' if count == 1 else 's') + (f', then {key_label}' if key else '')
    else:
        summary = f'presses {key_label}'
    return Request(type='text', risk=RISK['text'], summary=summary, detail=_detail('text', text, key, hides),
                   sensitive=True, secret=text, hides=hides, **who)


def _classify_app(parts, context):
    args = parts[1:]
    if len(args) < 2:
        return None
    app, command, rest = args[0], args[1], args[2:]
    who = _resolve_named(app, context)
    os_name = context.os_name
    hide_next = bool(rest) and rest[0] == 'hide'

    def bad():
        # the app is still brought forward, so the request is not harmless
        return _other(parts, who, command, True)

    if os_name == 'Linux':
        return _app_request('activate', False, who) if command == 'activate' else None
    if os_name not in ('Darwin', 'Windows'):
        return None
    mac = os_name == 'Darwin'
    if command == 'activate':
        return _app_request('activate', hide_next, who)
    if command == 'quit':
        return _app_request('quit', hide_next and mac, who)
    if command == 'hide' or (command == 'minimize' and not mac):
        return _app_request('hide', False, who)
    if command == 'keystroke':
        if not rest or rest[0] == '':
            return bad()
        mods = rest[1:]
        hides = mac and bool(mods) and mods[0] == 'hide'
        if hides:
            mods = mods[1:]
        return _key_request(rest[0], mods, context, who, hides)
    if command == 'string':
        info = _string_info(rest, context, True)
        return _text_request(info, who) if info else bad()
    if command == 'save':
        return _key_request('s', ['command' if mac else 'ctrl'], context, who, hide_next and mac)
    if command == 'click_on':
        info = _click_info(rest, context)
        return _click_request(info[1], info[2], who) if info[0] == 'ok' else bad()
    # an unknown command: macOS still hides the app if the next argument is 'hide'
    if mac and hide_next:
        return _app_request('hide', False, who)
    return None


def needs_confirmed_target(request_type, app_kind):
    """True for a plain key, text or click: it goes to whichever app is in front (or under the click), so it only
    runs if that app was recorded when the action arrived and is still there. The runner (osc2ascript.runReleased)
    and the prompt's target_known flag both use this, so they cannot disagree."""
    return (app_kind == 'front' and request_type in ('key', 'combo', 'text')) or (app_kind == 'point' and request_type == 'click')


def classify(address, context):
    """Work out what an address would do, mirroring parseIncomingOSC and the process* functions.
    Returns a Request, or None when nothing would happen (so no permission is needed)."""
    if not isinstance(address, str):
        return None
    parts = address.split('/')[1:]      # the first part is dropped whatever it is
    if not parts or parts[0] == '':
        return None
    destination, args = parts[0], parts[1:]
    if destination in ('help', 'system', 'wakeup'):
        return None
    if destination == 'app':
        return _classify_app(parts, context)
    if destination == 'keystroke':
        if not args or args[0] == '':
            return None
        return _key_request(args[0], args[1:], context, {'app_kind': 'front'})
    if destination == 'mouse':
        info = _click_info(args, context)
        if info[0] == 'none':
            return None
        if info[0] == 'bad':
            return _other(parts, {}, 'mouse', False)
        return _click_request(info[1], info[2], {'app_kind': 'point'})
    if destination == 'string':
        info = _string_info(args, context, False)
        return _text_request(info, {'app_kind': 'front'}) if info else None
    if destination == 'script':
        if context.os_name != 'Darwin' or not args or os.path.basename(args[0]) != args[0]:
            return None
        extra = args[1:]
        summary = f"runs script '{_clean(args[0], 40)}'" + (f" with: {_clean(' '.join(extra), 80)}" if extra else '')
        return Request(type='script', risk=RISK['script'], summary=summary,
                       detail=_detail('script', args[0]), secret=' '.join(extra) if extra else None)
    # An unrecognised destination does nothing in the app today, so it needs no permission. The step test in
    # tests/test_permissions.py fails when a destination is added to osc2ascript.py without being classified here,
    # so a new destination can never run unchecked.
    return None


# ------------------------------------------------------------------------------------------ rule store

def _check_rule(rule):
    """Raise ValueError unless the rule is well formed."""
    if not isinstance(rule, dict) or set(rule) != RULE_KEYS:
        raise ValueError('rule has the wrong shape')
    for name in ('id', 'source', 'app', 'detail', 'label'):
        if not isinstance(rule[name], str):
            raise ValueError(f'rule {name} is not text')
    if not rule['id'] or not rule['source'] or rule['source'] == 'unknown':
        raise ValueError('rule has no id or source')
    if rule['effect'] not in EFFECTS or rule['scope'] not in SCOPES:
        raise ValueError('rule has a bad effect or scope')
    if rule['requested'] is not None and not isinstance(rule['requested'], str):
        raise ValueError('rule requested name is not text')
    if isinstance(rule['created'], bool) or not isinstance(rule['created'], (int, float)):
        raise ValueError('rule has no time')
    scope = rule['scope']
    if scope == 'everything':
        if rule['type'] != '':
            raise ValueError('everything rule has a type')
    elif rule['type'] not in TYPES:
        raise ValueError('rule has a bad type')
    if scope == 'type_app' and not rule['app']:
        raise ValueError('type_app rule has no app')
    if scope == 'action' and not rule['detail']:
        raise ValueError('action rule has no detail')
    if scope == 'action' and rule['type'] in ('text', 'other') and not rule['detail'].startswith('hmac:'):
        raise ValueError('text rule is not stored as a code')
    if rule['effect'] == 'allow' and rule['type'] in ('script', 'other') and scope != 'action':
        raise ValueError('scripts and other commands can only be allowed one by one')


class RuleStore:
    """The mode and rules, saved as JSON: {mode, key, rules}. Typed text is stored only as a keyed hash."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self.errors = deque()
        self._mode = 'ask'
        self._key = secrets.token_hex(32)
        self._rules = []
        self._memory_only = False
        self._load()

    def _load(self):
        try:
            with open(self.path, 'rb') as f:
                raw = f.read()
        except FileNotFoundError:
            return
        except OSError:
            self._damaged('could not be read')
            return
        try:
            data = json.loads(raw.decode('utf-8'))
            if not isinstance(data, dict) or set(data) != {'mode', 'key', 'rules'}:
                raise ValueError('wrong shape')
            if data['mode'] not in MODES or not isinstance(data['key'], str) or not KEY_PATTERN.match(data['key']):
                raise ValueError('bad mode or key')
            if not isinstance(data['rules'], list):
                raise ValueError('rules is not a list')
            seen = set()
            for rule in data['rules']:
                _check_rule(rule)
                if rule['id'] in seen:
                    raise ValueError('duplicate rule id')
                seen.add(rule['id'])
        except (ValueError, RecursionError):
            self._damaged('is not valid')
            return
        self._mode, self._key, self._rules = data['mode'], data['key'], data['rules']

    def _damaged(self, why):
        """Never allow anything because of a read error: move the file aside and start empty in Ask mode."""
        try:
            os.replace(self.path, self.path + '.bad')
            self.errors.append(f'The permissions file {why}. It was renamed to permissions.json.bad and permissions start empty in Ask mode.')
        except OSError:
            self._memory_only = True
            self.errors.append(f'The permissions file {why} and could not be moved aside. Permissions start empty in Ask mode and will not be saved this session.')

    def _save(self):
        if self._memory_only:
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            save_config_safely({'mode': self._mode, 'key': self._key, 'rules': self._rules}, self.path)
        except Exception as err:
            self.errors.append(f'Could not save permissions (the change is kept until MQConduit quits): {type(err).__name__}')

    def get_mode(self):
        with self._lock:
            return self._mode

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError('mode must be ask, allow or block')
        with self._lock:
            self._mode = mode
            self._save()

    def code(self, detail):
        """The keyed hash that stands in for a detail that must not be saved (typed text, other commands)."""
        with self._lock:
            key = bytes.fromhex(self._key)
        return 'hmac:' + hmac.new(key, detail.encode('utf-8'), hashlib.sha256).hexdigest()

    def snapshot(self):
        with self._lock:
            return self._mode, [dict(rule) for rule in self._rules]

    def add_rule(self, effect, scope, source, type='', app='', requested=None, detail='', label=''):
        rule = {'id': secrets.token_hex(6), 'effect': effect, 'scope': scope, 'source': source, 'type': type,
                'app': app, 'requested': requested, 'detail': detail, 'label': label, 'created': time.time()}
        _check_rule(rule)
        with self._lock:
            self._rules.append(rule)
            self._save()
        return dict(rule)

    def remove_rule(self, rule_id):
        with self._lock:
            kept = [rule for rule in self._rules if rule['id'] != rule_id]
            found = len(kept) != len(self._rules)
            if found:
                self._rules = kept
                self._save()
            return found

    def list_rules(self, context):
        """Every rule, each with needs_approval: an allow rule whose app name no longer resolves to its app."""
        _, rules = self.snapshot()
        for rule in rules:
            rule['needs_approval'] = rule['effect'] == 'allow' and not _still_resolves(rule, context)
        return rules


def _still_resolves(rule, context):
    if not rule['app'] or rule['requested'] is None:
        return True
    return _resolve_named(rule['requested'], context)['app'] == rule['app']


def _rule_applies(rule, request, code):
    scope = rule['scope']
    if scope == 'everything':
        return True
    if rule['type'] != request.type:
        return False
    if scope == 'type':
        return True
    if rule['app'] != request.app:
        return False
    return scope == 'type_app' or rule['detail'] == code


def find_rule(rules, request, source, code, context):
    """'block' if a block rule matches, else 'allow' if a usable allow rule does, else None."""
    unknown_app = request.app_kind != 'none' and not request.app
    allows = []
    for rule in rules:
        if rule['source'] != source or not _rule_applies(rule, request, code):
            continue
        if rule['effect'] == 'block':
            return 'block'
        allows.append(rule)
    for rule in allows:
        if unknown_app and rule['scope'] != 'everything':
            continue
        if request.type in ('script', 'other') and rule['scope'] != 'action':
            continue
        if not _still_resolves(rule, context):
            continue
        return 'allow'
    return None


# ------------------------------------------------------------------------------------------ manager

Decision = namedtuple('Decision', 'result reason id description')
Released = namedtuple('Released', 'id address source type app arrival token app_kind point', defaults=(None, 'none', None))


class _Entry:
    def __init__(self, entry_id, address, source, request, arrival, token=None):
        self.token = token       # what the probe gave for the app (a process id or window handle), if anything
        self.id = entry_id
        self.address = address
        self.source = source
        self.request = request
        self.arrival = arrival
        self.count = 1
        self.current_since = arrival


class Permissions:
    """Holds actions that need an answer and decides the rest. decide() never waits.

    events: a deque of dicts {'kind', 'text', 'id'} (kinds: prompt, allowed, blocked, dropped, log, error).
    next_released() hands out actions that may now run. None of these carry typed text."""

    def __init__(self, store, context, clock=time.monotonic, own_apps=('MQConduit',)):
        self.store = store
        self.context = context
        self.clock = clock
        self.events = deque()
        self._own_apps = {normalize_app(name) for name in own_apps} - {''}
        self._lock = threading.RLock()
        self._prompts = []
        self._paused = []
        self._released = deque()
        self._next_id = 1
        self._current_id = None
        self._own_input = None
        self._stop = threading.Event()
        self._thread = None
        self._listeners = []

    # ---- helpers (call with the lock held)

    def add_listener(self, listener):
        """Call listener(event) for every event. It runs with the lock held, so it must be quick and must not
        call back into this manager."""
        self._listeners.append(listener)

    def _event(self, kind, text, entry_id=None, request_type=None, source=None):
        event = {'kind': kind, 'text': text, 'id': entry_id, 'type': request_type, 'source': source}
        self.events.append(event)
        for listener in self._listeners:
            try:
                listener(event)
            except Exception:
                pass

    def _drain_errors(self):
        while self.store.errors:
            self._event('error', self.store.errors.popleft())

    def _verdict(self, request, source, rules):
        code = self.store.code(request.detail) if request.sensitive else request.detail
        return find_rule(rules, request, source, code, self.context)

    def _new_id(self):
        entry_id = self._next_id
        self._next_id += 1
        return entry_id

    def _release(self, entry):
        self._released.append(Released(entry.id, entry.address, entry.source, entry.request.type,
                                       entry.request.app_display, entry.arrival, entry.token,
                                       entry.request.app_kind, entry.request.point))
        self._event('allowed', f'Allowed: {entry.request.description} from {entry.source}', entry.id,
                    entry.request.type, entry.source)

    def _drop(self, entry, kind, why):
        if kind == 'dropped':
            line = f'Dropped (no answer): {entry.request.type} from {entry.source}'
            self._event('dropped', line, entry.id, entry.request.type, entry.source)
        else:
            self._event('blocked', f'Blocked ({why}): {entry.request.description} from {entry.source}', entry.id,
                        entry.request.type, entry.source)

    def _settle(self):
        """After any change to the prompts: pick the current one, and let paused actions go when none is left."""
        if self._prompts:
            if self._prompts[0].id != self._current_id:
                self._current_id = self._prompts[0].id
                self._prompts[0].current_since = self.clock()
        else:
            self._current_id = None
            for entry in sorted(self._paused, key=lambda e: e.arrival):
                self._release(entry)
            self._paused = []
        self._event('prompt', f'{len(self._prompts)} waiting for an answer')

    def _expire(self):
        now = self.clock()
        changed = False
        for waiting in (self._prompts, self._paused):
            for entry in list(waiting):
                if now - entry.arrival >= EXPIRE_SECONDS:
                    waiting.remove(entry)
                    self._drop(entry, 'dropped', None)
                    changed = True
        if changed:
            self._settle()
        self._drain_errors()

    def _choices(self, entry):
        request = entry.request
        blocks = ['block_once', 'block_always']
        if entry.source == 'unknown':
            return ['once', 'block_once']
        unknown_app = request.app_kind != 'none' and not request.app
        if request.type in ('script', 'other'):
            return ['once'] + ([] if unknown_app else ['action']) + blocks
        if unknown_app:
            return ['once', 'everything'] + blocks
        return ['once', 'action', 'type_app', 'type', 'everything'] + blocks

    # ---- deciding

    def _probe(self, fn, *args):
        """Ask a probe for the app. It may return a name, or (name, token) where the token (a process id or
        window handle) lets the app be found again later. Returns (name, token); (None, None) if unknown."""
        if fn is None:
            return None, None
        try:
            found = fn(*args)
        except Exception:
            return None, None
        token = None
        if isinstance(found, (tuple, list)) and len(found) == 2:
            found, token = found
        return (found, token) if isinstance(found, str) else (None, None)

    def decide(self, address, source, front_app=None, app_at_point=None):
        try:
            request = classify(address, self.context)
        except Exception:
            request = _other([str(address)], {}, 'unknown', False)    # fail closed
        if request is None:
            return Decision('run', 'no permission needed', None, '')
        source = source_key(source)
        token = None
        if request.app_kind in ('front', 'point'):
            if request.app_kind == 'front':
                name, token = self._probe(front_app)
            else:
                name, token = self._probe(app_at_point, *request.point)
            if normalize_app(name):
                request = replace(request, app_display=_clean(name), app=normalize_app(name))
            else:
                token = None
        with self._lock:
            self._expire()
            description = request.description
            if request.type in KEYBOARD_TYPES and request.app and request.app in self._own_apps:
                self._event('blocked', f'Blocked (aimed at MQConduit itself): {description} from {source}',
                            None, request.type, source)
                return Decision('blocked', 'own app', None, description)
            mode, rules = self.store.snapshot()
            self._drain_errors()
            verdict = self._verdict(request, source, rules)    # no rule can name the 'unknown' source
            if verdict == 'block' or (verdict is None and mode == 'block'):
                why = 'rule' if verdict else 'Block and log mode'
                self._event('blocked', f'Blocked ({why}): {description} from {source}', None, request.type, source)
                return Decision('blocked', why, None, description)
            if verdict == 'allow' or (verdict is None and mode == 'allow'):
                by_mode = verdict is None
                reason = 'Allow and log mode' if by_mode else 'allowed by a rule'
                if not self._prompts or request.type in OPEN_TYPES:
                    if by_mode:
                        self._event('allowed', f'Allowed (Allow and log mode): {description} from {source}',
                                    None, request.type, source)
                    return Decision('run', reason, None, description)
                if len(self._paused) >= MAX_PAUSED:
                    self._event('log', f'Too many paused: {request.type} from {source}')
                    return Decision('too_many', 'too many paused', None, description)
                entry = _Entry(self._new_id(), address, source, request, self.clock(), token)
                self._paused.append(entry)
                self._event('held', f'Held: {description} from {source}', entry.id, request.type, source)
                return Decision('held', 'paused while a prompt is open', entry.id, description)
            for entry in self._prompts:
                r = entry.request
                if entry.source == source and (r.type, r.app, r.detail, r.secret) == (request.type, request.app, request.detail, request.secret):
                    entry.count += 1
                    self._event('log', f'Merged repeat: {request.type} from {source} (x{entry.count})', entry.id)
                    self._event('prompt', f'{len(self._prompts)} waiting for an answer')
                    return Decision('held', 'merged into a waiting prompt', entry.id, description)
            if len(self._prompts) >= MAX_PROMPTS or sum(e.source == source for e in self._prompts) >= MAX_PER_SOURCE:
                self._event('log', f'Too many waiting: {request.type} from {source}')
                return Decision('too_many', 'too many waiting', None, description)
            entry = _Entry(self._new_id(), address, source, request, self.clock(), token)
            self._prompts.append(entry)
            self._event('held', f'Held: {description} from {source}', entry.id, request.type, source)
            self._settle()
            return Decision('held', 'waiting for an answer', entry.id, description)

    # ---- answering

    def note_own_input(self):
        """Call when MQConduit makes a click or key press itself, so a prompt cannot be answered by it."""
        with self._lock:
            self._own_input = self.clock()

    def _make_rule(self, entry, choice):
        request = entry.request
        if choice == 'block_always':
            effect, scope = 'block', 'type'
        else:
            effect, scope = 'allow', choice
        has_app = scope in ('action', 'type_app')
        app = request.app if has_app else ''
        detail = ''
        if scope == 'action':
            detail = self.store.code(request.detail) if request.sensitive else request.detail
        if scope == 'everything':
            label = 'Everything'
        elif scope == 'type':
            label = TYPE_LABELS[request.type]
        elif scope == 'type_app':
            label = f'{TYPE_LABELS[request.type]} in {request.app_display}'
        elif request.sensitive:
            label = f'{TYPE_LABELS[request.type]} (saved as a code)'
        elif request.type == 'script':
            label = f"runs script '{_clean(json.loads(request.detail)[1], 40)}'"    # the rule covers any arguments
        else:
            label = request.description
        return self.store.add_rule(effect, scope, entry.source, '' if scope == 'everything' else request.type, app,
                                   request.requested if app else None, detail, label)

    def _recheck(self):
        """A rule was saved: drop waiting prompts it blocks, release or pause the ones it allows."""
        _, rules = self.store.snapshot()
        for entry in list(self._prompts):
            verdict = self._verdict(entry.request, entry.source, rules)
            if verdict is None:
                continue
            self._prompts.remove(entry)
            if verdict == 'block':
                self._drop(entry, 'blocked', 'rule')
            elif entry.request.type in OPEN_TYPES:
                self._release(entry)
            else:
                self._paused.append(entry)
        for entry in list(self._paused):
            if self._verdict(entry.request, entry.source, rules) == 'block':
                self._paused.remove(entry)
                self._drop(entry, 'blocked', 'rule')

    def set_mode(self, mode):
        """Save the mode, then settle the questions already waiting: Allow and log releases them as if allowed once,
        Block and log drops the ones no rule covers. Raises ValueError for an unknown mode."""
        with self._lock:
            self.store.set_mode(mode)
            self._expire()
            _, rules = self.store.snapshot()
            for entry in list(self._prompts):
                verdict = self._verdict(entry.request, entry.source, rules)
                if verdict == 'block':
                    self._prompts.remove(entry)
                    self._drop(entry, 'blocked', 'rule')
                elif mode == 'allow':
                    self._prompts.remove(entry)
                    self._release(entry)
                elif mode == 'block' and verdict is None:
                    self._prompts.remove(entry)
                    self._drop(entry, 'blocked', 'Block and log mode')
            self._settle()
            self._drain_errors()

    def answer(self, prompt_id, choice):
        """Answer the current prompt. Returns {'ok': bool, 'reason': text}; a refusal leaves the prompt waiting."""
        with self._lock:
            self._expire()
            if not self._prompts or self._prompts[0].id != prompt_id:
                known = any(e.id == prompt_id for e in self._prompts)
                return {'ok': False, 'reason': 'not the current prompt' if known else 'no such prompt (it may have expired)'}
            entry = self._prompts[0]
            now = self.clock()
            if now - entry.current_since < SETTLE_SECONDS:
                return {'ok': False, 'reason': 'too soon after the prompt appeared'}
            if self._own_input is not None and now - self._own_input < SETTLE_SECONDS:
                return {'ok': False, 'reason': 'too soon after MQConduit made its own input'}
            if choice not in self._choices(entry):
                return {'ok': False, 'reason': 'that choice is not offered'}
            rule = None
            if choice not in ('once', 'block_once'):
                rule = self._make_rule(entry, choice)
            self._prompts.remove(entry)
            if choice in ('block_once', 'block_always'):
                self._drop(entry, 'blocked', 'you chose to block it')
            else:
                self._release(entry)
            if rule:
                self._recheck()
            self._settle()
            self._drain_errors()
            return {'ok': True, 'reason': ''}

    # ---- running released actions

    def log(self, text):
        """Add a log line to the events (the text must not contain typed text)."""
        with self._lock:
            self._event('log', text)

    def drop(self, item, reason):
        """Record that a released action was not run after all (for example the app in front changed)."""
        with self._lock:
            self._event('dropped', f'Dropped ({reason}): {item.type} from {item.source}', item.id, item.type, item.source)
        return False

    def check_fresh(self, item):
        """True if the released action is still inside its 30 seconds. If not, it is dropped and logged."""
        with self._lock:
            if self.clock() - item.arrival < EXPIRE_SECONDS:
                return True
        return self.drop(item, 'no answer in time')

    def held_count(self):
        """Prompts plus paused actions."""
        with self._lock:
            self._expire()
            return len(self._prompts) + len(self._paused)

    def take_events(self):
        """Remove and return every queued event."""
        with self._lock:
            self._expire()
            taken = list(self.events)
            self.events.clear()
            return taken

    # ---- reading state

    def expire(self):
        with self._lock:
            self._expire()

    def next_released(self):
        """The next action that may run, or None. Anything that has waited 30 seconds is dropped, not returned."""
        with self._lock:
            self._expire()
            while self._released:
                item = self._released.popleft()
                if self.clock() - item.arrival >= EXPIRE_SECONDS:
                    line = f'Dropped (no answer): {item.type} from {item.source}'
                    self._event('dropped', line, item.id, item.type, item.source)
                    continue
                return item
            return None

    def prompts(self):
        """The waiting prompts as plain dicts for the window, oldest first."""
        with self._lock:
            self._expire()
            _, rules = self.store.snapshot()
            now = self.clock()
            result = []
            for index, entry in enumerate(self._prompts):
                request = entry.request
                choices = self._choices(entry)
                first = 'everything' in choices and not any(r['source'] == entry.source for r in rules)
                # a plain key, text or click with no recorded app is dropped even after Allow (see runReleased)
                known = not needs_confirmed_target(request.type, request.app_kind) or entry.token is not None
                result.append({
                    'id': entry.id, 'source': entry.source, 'type': request.type, 'app': request.app_display,
                    'summary': request.description, 'risk': request.risk,
                    'seconds_left': max(0, math.ceil(EXPIRE_SECONDS - (now - entry.arrival))),
                    'count': entry.count, 'waiting': len(self._prompts) - index - 1, 'choices': choices,
                    'can_reveal': bool(request.secret), 'first_from_source': first, 'target_known': known,
                    'current': index == 0})
            return result

    def reveal(self, prompt_id):
        """The typed text (or script arguments) of a waiting prompt, only when asked for."""
        with self._lock:
            self._expire()
            for entry in self._prompts:
                if entry.id == prompt_id:
                    return entry.request.secret
            return None

    # ---- timer thread

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def _run(self):
        while not self._stop.wait(1.0):
            self.expire()

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread:
            thread.join(2)
        self._thread = None
