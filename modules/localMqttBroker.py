import base64
import hashlib
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PASSWORD_HASH_ITERATIONS = 100_000


def _platform_folder():
    if sys.platform == 'win32':
        return 'windows'
    if sys.platform == 'darwin':
        return 'macos'
    if sys.platform.startswith('linux'):
        return 'linux'
    raise RuntimeError(f'Bundled Mosquitto is not available on {platform.system()}')


def resolve_binaries():
    broker_name = 'mosquitto.exe' if sys.platform == 'win32' else 'mosquitto'
    override = os.environ.get('MQCONDUIT_MOSQUITTO_PATH')
    if override:
        broker_path = Path(override).expanduser().resolve()
        if broker_path.is_file():
            return broker_path
        if sys.platform == 'darwin':
            raise FileNotFoundError(
                'Mosquitto is not installed with this copy of MQConduit. Install the optional '
                'Mosquitto broker from the app settings, or set MQCONDUIT_MOSQUITTO_PATH to '
                'a Mosquitto executable.'
            )
        raise FileNotFoundError('MQCONDUIT_MOSQUITTO_PATH must point to a Mosquitto executable')

    if getattr(sys, 'frozen', False):
        executable_dir = Path(sys.executable).resolve().parent
        resource_dir = executable_dir.parent / 'mosquitto' / _platform_folder()
    else:
        resource_dir = PROJECT_ROOT / 'electron' / 'dist' / 'mosquitto' / _platform_folder()

    broker_path = resource_dir / broker_name
    if broker_path.is_file():
        return broker_path

    broker_path = Path(shutil.which(broker_name) or '')
    if broker_path.is_file():
        return broker_path

    if sys.platform == 'win32':
        install_guidance = 'Rerun the Windows installer and select the optional Mosquitto broker component'
    elif sys.platform == 'darwin':
        install_guidance = 'Install the optional Mosquitto broker from the app settings'
    else:
        install_guidance = 'Install Mosquitto'
    raise FileNotFoundError(
        f'Mosquitto is not installed with this copy of MQConduit. {install_guidance}, or set '
        'MQCONDUIT_MOSQUITTO_PATH to a Mosquitto executable.'
    )


def write_config(config_path, password_path, persistence_path, port, addresses=('0.0.0.0',)):
    config_path = Path(config_path)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    persistence_path = Path(persistence_path)
    persistence_path.mkdir(parents=True, exist_ok=True)
    persistence_directory = f'{persistence_path.as_posix().rstrip("/")}/'
    config_path.write_text(
        '\n'.join((
            *(f'listener {int(port)} {address}' for address in addresses),
            'allow_anonymous false',
            f'password_file {Path(password_path).as_posix()}',
            'persistence true',
            f'persistence_location {persistence_directory}',
            'log_dest stdout',
            '',
        )),
        encoding='utf-8',
    )


START_ATTEMPTS = 10
START_RETRY_SECONDS = 3


def ensure_port_available(port, addresses=('0.0.0.0',)):
    for address in addresses:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            if sys.platform == 'win32' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                # Sockets left in TIME_WAIT after a restart must not count as in use.
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind((address, int(port)))
            except OSError as error:
                raise OSError(f'Local MQTT port {port} is unavailable on {address}: {error}') from error


class LocalMqttBroker:
    def __init__(self, emit):
        self.emit = emit
        self.process = None
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._cancel = threading.Event()

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    def start(self, port, username, password, data_dir, addresses=('0.0.0.0',)):
        if not username or ':' in username or any(char in username for char in '\r\n'):
            raise ValueError('Local MQTT username must be non-empty and cannot contain a colon or newline')
        if not password or any(char in password for char in '\r\n'):
            raise ValueError('A non-empty local MQTT password without newlines is required')
        if not 1 <= int(port) <= 65535:
            raise ValueError('Local MQTT port must be between 1 and 65535')

        # Abort any start still retrying; the new request takes over.
        self._cancel.set()
        with self._start_lock:
            self._cancel.clear()
            with self._lock:
                self._stop_locked()
            broker_path = resolve_binaries()
            data_dir = Path(data_dir)
            data_dir.mkdir(parents=True, exist_ok=True)
            password_file = data_dir / 'mosquitto.passwd'
            self._write_password_file(password_file, username, password)

            config_path = data_dir / 'mosquitto.conf'
            persistence_path = data_dir / 'mosquitto-data'
            write_config(config_path, password_file, persistence_path, port, addresses)
            command = [str(broker_path), '-c', str(config_path), '-v']
            options = {
                'stdin': subprocess.DEVNULL,
                'stdout': subprocess.PIPE,
                'stderr': subprocess.STDOUT,
                'text': True,
                'encoding': 'utf-8',
                'errors': 'replace',
            }
            if sys.platform == 'win32':
                options['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

            for attempt in range(1, START_ATTEMPTS + 1):
                try:
                    self._launch(command, options, port, addresses)
                    return
                except (OSError, RuntimeError, TimeoutError) as error:
                    if attempt == START_ATTEMPTS:
                        raise
                    self.emit(f'Local MQTT broker could not start ({error}); retrying in {START_RETRY_SECONDS} seconds ({attempt}/{START_ATTEMPTS})')
                    if self._cancel.wait(START_RETRY_SECONDS):
                        return

    def _launch(self, command, options, port, addresses):
        ensure_port_available(port, addresses)
        process = subprocess.Popen(command, **options)
        with self._lock:
            self.process = process
        threading.Thread(target=self._read_output, args=(process,), daemon=True).start()

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if process.poll() is not None:
                with self._lock:
                    if self.process is process:
                        self.process = None
                raise RuntimeError(f'Mosquitto exited during startup with code {process.returncode}')
            try:
                with socket.create_connection(('127.0.0.1', int(port)), timeout=0.25):
                    self.emit(f'Local MQTT broker listening on {", ".join(addresses)}:{int(port)}')
                    return
            except OSError:
                time.sleep(0.1)
        with self._lock:
            if self.process is process:
                self._stop_locked()
        raise TimeoutError(f'Mosquitto did not start listening on port {port}')

    def cancel(self):
        self._cancel.set()

    def stop(self):
        self._cancel.set()
        with self._start_lock:
            with self._lock:
                self._stop_locked()

    def _stop_locked(self):
        process = self.process
        self.process = None
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=3)
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        self.emit('Local MQTT broker stopped')

    def _write_password_file(self, password_path, username, password):
        salt = secrets.token_bytes(64)
        password_hash = hashlib.pbkdf2_hmac(
            'sha512',
            password.encode('utf-8'),
            salt,
            PASSWORD_HASH_ITERATIONS,
            dklen=64,
        )
        salt_text = base64.b64encode(salt).decode('ascii')
        hash_text = base64.b64encode(password_hash).decode('ascii')
        # Mosquitto's password-file type 7 uses SHA-512 PBKDF2.
        encoded = f'{username}:$7${PASSWORD_HASH_ITERATIONS}${salt_text}${hash_text}\n'
        temporary_path = password_path.with_suffix('.tmp')
        temporary_path.write_text(encoded, encoding='utf-8')
        try:
            os.chmod(temporary_path, 0o600)
        except OSError:
            if sys.platform != 'win32':
                raise
        temporary_path.replace(password_path)

    def _read_output(self, process):
        if process.stdout is None:
            return
        for line in process.stdout:
            message = line.strip()
            if message and 'PINGREQ' not in message and 'PINGRESP' not in message:
                self.emit(message)
        process.stdout.close()
