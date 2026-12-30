# Encrypts the passwords saved in MQConduit.config, and looks after the key that unlocks them.
# The key is kept by the operating system: Keychain on macOS, Credential Manager on Windows.
# Linux keeps it in a private file, because a desktop password store isn't always available there.
# This module has no import side effects so it can be tested without loading globals.py.
import base64
import binascii
import json
import os
import threading

from cryptography.fernet import Fernet, InvalidToken

from modules.configCleanup import save_config_safely

PASSWORD_SETTINGS = ('MQTT_PASWD', 'LOCAL_MQTT_PASWD', 'OSC_PASWD', 'API_PASWD')
SERVICE = 'MQConduit password key'
STORE_NAMES = {'Darwin': 'Keychain', 'Windows': 'Windows Credential Manager'}


class PasswordStoreError(RuntimeError):
    """The key or a saved password can't be used. The message never contains a password or a key."""


def is_encrypted(value):
    """True for text written by encrypt(), judged by its structure and not by its length."""
    if not isinstance(value, str) or not value.startswith('gAAAA'):
        return False
    try:
        raw = base64.b64decode(value, altchars=b'-_', validate=True)
    except (binascii.Error, ValueError):
        return False
    # Fernet: version (1), time (8), IV (16), one or more 16-byte blocks, HMAC (32)
    return len(raw) >= 73 and (len(raw) - 57) % 16 == 0


def read_key_file(path):
    """The key in the file, or None if there is no file or it is empty."""
    try:
        with open(path, 'rb') as key_file:
            return key_file.read().strip().decode('ascii') or None
    except FileNotFoundError:
        return None


class SystemKeyStore:
    """One entry in Keychain or Credential Manager."""

    def __init__(self, osName, account):
        self.name = STORE_NAMES[osName]
        self._osName = osName
        self._account = account

    def _backend(self):
        # Chosen explicitly: keyring's automatic search may find nothing in the packaged app.
        if self._osName == 'Darwin':
            from keyring.backends.macOS import Keyring
            return Keyring()
        from keyring.backends.Windows import WinVaultKeyring
        backend = WinVaultKeyring()
        backend.persist = 'local machine'  # don't copy the key to other computers in a Windows domain
        return backend

    def get(self):
        return self._backend().get_password(SERVICE, self._account)

    def set(self, key):
        self._backend().set_password(SERVICE, self._account, key)

    def delete(self):
        self._backend().delete_password(SERVICE, self._account)


class FileKeyStore:
    """The key file used on Linux."""

    name = 'key file'

    def __init__(self, path2key, keyFolder):
        self._path, self._folder = path2key, keyFolder

    def get(self):
        return read_key_file(self._path)

    def set(self, key):
        if not os.path.exists(self._folder):
            os.mkdir(self._folder, 0o700)
        # private from the moment the file exists (the mode only applies to a new file)
        fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as key_file:
            # also covers an empty key file that already existed with looser permissions
            os.fchmod(key_file.fileno(), 0o600)
            key_file.write(key.encode('ascii'))

    def delete(self):
        os.remove(self._path)


class PasswordVault:
    def __init__(self, osName, path2key, keyFolder, account, store=None):
        self._osName = osName
        self._path2key = path2key
        self._keyFolder = keyFolder
        uses_system = osName in STORE_NAMES
        self._store = store or (SystemKeyStore(osName, account) if uses_system
                                else FileKeyStore(path2key, keyFolder))
        # The key file of versions before the system store. It is only ever read, then deleted.
        self._old_path = path2key if uses_system else None
        self._lock = threading.RLock()
        self._key = None
        self._old_key = None
        self._failure = None

    # ---- the key

    def _load(self):
        """Read the key from the store once. After a failure, keep failing until unlock():
        asking again for every request could show a Keychain prompt every few seconds."""
        if self._failure:
            raise PasswordStoreError(self._failure)
        if self._key:
            return self._key
        try:
            key = self._store.get()
            if key:
                Fernet(key)
        except Exception as error:
            self._failure = (f'{self._store.name} did not give MQConduit its password key '
                             f'({type(error).__name__}). Allow or unlock it, then restart MQConduit')
            raise PasswordStoreError(self._failure) from None
        self._key = key or None
        return self._key

    def _create(self):
        key = Fernet.generate_key().decode('ascii')
        try:
            self._store.set(key)
            saved = self._store.get()
        except Exception as error:
            raise PasswordStoreError(
                f'could not save the password key in {self._store.name} ({type(error).__name__})') from None
        if saved != key:
            raise PasswordStoreError(f'{self._store.name} did not keep the password key')
        self._key = key
        return key

    def unlock(self):
        """Allow one more try after a failure. Called when the user saves Settings or reconnects MQTT."""
        with self._lock:
            self._failure = None

    # ---- passwords

    def read(self, stored):
        """The plain password. Raises PasswordStoreError if it can't be read; never returns '' for a saved one,
        because the listeners treat an empty password as "no password needed"."""
        if not stored:
            return ''
        stored = str(stored)  # a hand-edited file may hold a number
        if not is_encrypted(stored):
            return stored
        with self._lock:
            failure = None
            try:
                key = self._load()
            except PasswordStoreError as error:
                key, failure = None, error
            for candidate in (key, self._old_key):
                if candidate:
                    try:
                        password = Fernet(candidate).decrypt(stored.encode('ascii')).decode('utf-8')
                    except InvalidToken:
                        continue
                    if password:
                        return password
            if failure:
                raise failure
            raise PasswordStoreError('a saved password cannot be read because its key is missing or different. '
                                     'Enter the password again in Settings')

    def encrypt(self, password):
        """Encrypted text for the config file. Makes a key if there is none: the user has just typed a password."""
        with self._lock:
            try:
                key = self._load() or self._old_key or self._create()
            except PasswordStoreError:
                # The old key file still protects the other passwords until the upgrade succeeds.
                if not self._old_key:
                    raise
                key = self._old_key
            return Fernet(key).encrypt(password.encode('utf-8')).decode('ascii')

    # ---- startup

    def prepare(self, config, config_path):
        """Encrypt plain passwords in the config, and move an old key file into the system store.

        Updates the dict and the file. Returns messages for the user; on failure both keep their old contents
        and the old key file stays, so the passwords still work."""
        with self._lock:
            try:
                return self._prepare(config, config_path)
            except PasswordStoreError as error:
                return [f'Saved passwords: {error}']
            except Exception as error:
                return [f'Saved passwords: could not update them ({type(error).__name__}). Nothing was changed']

    def _prepare(self, config, config_path):
        if self._old_path:
            old_key = read_key_file(self._old_path)
            if old_key:
                try:
                    Fernet(old_key)
                    self._old_key = old_key
                except ValueError:
                    pass  # not a usable key; passwords that need it are reported below
        key = self._load()

        plain, unreadable = {}, []
        changed = False
        for name in PASSWORD_SETTINGS:
            stored = config.get(name)
            if not stored:
                continue
            try:
                plain[name] = self.read(stored)
            except PasswordStoreError:
                unreadable.append(name)
                continue
            if not is_encrypted(stored) or not self._opens(key, stored):
                changed = True

        messages = []
        if unreadable:
            messages.append('Saved passwords: the key is missing or different, so these cannot be read: '
                            f'{", ".join(unreadable)}. Enter them again in Settings')
        if changed:
            if key or not unreadable or self._old_key:
                self._rewrite(config, config_path, plain, created=not key)
            else:
                # Never make a replacement key by ourselves while passwords exist that need the lost one.
                return messages
        if self._old_key and not unreadable:
            messages += self._remove_old_key()
        return messages

    @staticmethod
    def _opens(key, stored):
        if not key:
            return False
        try:
            Fernet(key).decrypt(stored.encode('ascii'))
            return True
        except InvalidToken:
            return False

    def _rewrite(self, config, config_path, plain, created):
        key = self._create() if created else self._key
        fernet = Fernet(key)
        updated = dict(config)
        for name, password in plain.items():
            updated[name] = fernet.encrypt(password.encode('utf-8')).decode('ascii')
        saved = False
        try:
            save_config_safely(updated, config_path)
            saved = True
            with open(config_path, 'r') as config_file:
                on_disk = json.load(config_file)
            for name, password in plain.items():
                if fernet.decrypt(on_disk[name].encode('ascii')).decode('utf-8') != password:
                    raise ValueError(name)
        except Exception:
            if saved:
                save_config_safely(config, config_path)
            if created:
                self._key = None
                try:
                    self._store.delete()
                except Exception:
                    pass  # an unused key does no harm; the next start uses it
            raise
        config.update(updated)

    def _remove_old_key(self):
        try:
            os.remove(self._old_path)
        except FileNotFoundError:
            pass
        except OSError as error:
            return [f'Saved passwords: moved the key to {self._store.name}, but could not delete the old key file '
                    f'{self._old_path} ({type(error).__name__}). Delete it yourself']
        self._old_key = None
        if self._osName == 'Windows':
            # Documents\MQConduit\.ssh is MQConduit's own folder. ~/.ssh on a Mac is not, so it is left alone.
            try:
                os.rmdir(self._keyFolder)
            except OSError:
                pass
        return []
