import platform
import os
import getpass
import sys
import json
import shutil
import time

from collections import deque

from modules.configCleanup import remove_wake_settings
from modules.filePermissions import make_private
from modules.passwordVault import PasswordVault

def load_version():
    if getattr(sys, 'frozen', False):
        executable_dir = os.path.dirname(sys.executable)
        version_dirs = [
            getattr(sys, '_MEIPASS', None),
            sys.prefix,
            executable_dir,
            os.path.join(os.path.dirname(executable_dir), 'Resources'),
        ]
    else:
        version_dirs = [os.path.dirname(os.path.abspath(__file__))]

    for directory in version_dirs:
        if directory:
            version_path = os.path.join(directory, 'VERSION')
            if os.path.isfile(version_path):
                with open(version_path, 'r', encoding='ascii') as version_file:
                    return version_file.read().strip()

    raise FileNotFoundError('VERSION file not found')


VERSION_NUMBER = load_version()

pubQueue = deque()
errorQueue = deque()
noticeQueue = deque()  # normal events worth a line in the log, not errors
peerQueue = deque()
_peerLastSeen = {}

def notePeer(source, address):
    """Record that an accepted OSC or API request came from this address (at most once a second per sender)."""
    now = time.monotonic()
    last = _peerLastSeen.get((source, address))
    if last is not None and now - last < 1:
        return
    _peerLastSeen[(source, address)] = now
    peerQueue.append((source, str(address)))

osName = platform.system()
appDir = os.getcwd()
user = getpass.getuser()

configFile = 'MQConduit.config'
## put in MQConduit folder, create if not exist
if osName == 'Darwin':
    path2config = f'/Users/{user}/Library/Application Support/MQConduit/'
    path2scripts = f'{path2config}scripts/'
    path2Coords = f'{path2config}'
    keyFolder = f'/Users/{user}/.ssh/'
    path2key = f'/Users/{user}/.ssh/pass.key'
elif osName == 'Linux':
    path2config = f'/home/{user}/.MQConduit/'
    path2scripts = f'{path2config}scripts/'
    path2Coords = f'{path2config}'
    keyFolder = f'/home/{user}/.ssh/'
    path2key =  f'/home/{user}/.ssh/pass.key'
elif osName == 'Windows':
    path2config = f'C:\\Users\\{user}\\Documents\\MQConduit\\'
    path2Coords = f'{path2config}'
    keyFolder = f'C:\\Users\\{user}\\Documents\\MQConduit\\.ssh'
    path2key = f'{keyFolder}\\pass.key'
configPath = f'{path2config}{configFile}'
# The key is only fetched when it is first needed. path2key is where Linux keeps it, and where older versions did.
passwordVault = PasswordVault(osName, path2key, keyFolder, user)


class DataManager(object):
    def __init__(self):
        self.configs = {}

    def read_configFile(self):
        try:
            # check if the config file exists, if so do stuff
            if os.path.exists(configPath):
                f = open(f'{configPath}', 'r')
                config = json.loads(f.read())
                f.close()
                self.configs = config
                # erase the old wake settings (and the saved password) from the file straight away
                try:
                    remove_wake_settings(self.configs, configPath)
                except Exception:
                    # never put the settings (or any password) in this message
                    errorQueue.append(f'Could not remove old wake settings from the config file in {path2config}')
            # if config file not found, make it
            else:
                ## copy template file and rename, mkdir as needed
                if not os.path.exists(path2config):
                    os.mkdir(path2config)
                # installers ship the template as MQConduit.config; the source folder only has the template
                source = f'{appDir}/{configFile}'
                if not os.path.exists(source):
                    source += '.template'
                shutil.copyfile(source, f'{configPath}')
                noticeQueue.append(f'First start: created the settings file in {path2config}')
                self.read_configFile()
        except FileNotFoundError as err:
            print(err)
            errorQueue.append(f'Could not open config file in {path2config}')


    def save_configs(self):

        self.configs['MQTT_USER'] = self.mqtt_user

    def load_configs(self):
        self.osName = osName
        self.hostname = platform.uname().node
        self.configFile = configFile
        self.path2key = path2key
        self.path2config = path2config
        self.mqtt = self.configs['MQTT']
        self.mqtt_port = self.configs['MQTT_PORT']
        self.mqtt_broker = self.configs['MQTT_BROKER']
        self.mqtt_user = self.configs['MQTT_USER']
        self.mqtt_paswd = self.configs['MQTT_PASWD']
        self.local_mqtt = self.configs.get('LOCAL_MQTT', False)
        self.local_mqtt_port = self.configs.get('LOCAL_MQTT_PORT', 1883)
        self.local_mqtt_user = self.configs.get('LOCAL_MQTT_USER', 'mqtt_user')
        self.local_mqtt_paswd = self.configs.get('LOCAL_MQTT_PASWD', '')
        if self.local_mqtt_user == 'mqconduit' and not self.local_mqtt_paswd:
            self.local_mqtt_user = 'mqtt_user'
        self.osc = self.configs['OSC']
        self.osc_ip = self.configs['OSC_IP']
        self.osc_port = self.configs['OSC_PORT']
        self.osc_paswd = self.configs.get('OSC_PASWD', '')
        self.api = self.configs.get('API', True)
        self.api_port = self.configs.get('API_PORT', 34523)
        self.api_ip = self.configs.get('API_IP', '127.0.0.1')
        self.api_paswd = self.configs.get('API_PASWD', '')
        self.network_interface = self.configs.get('NETWORK_INTERFACE', '')
        self.named_coords_file = self.configs.get('NAMED_COORDS_FILE') or os.path.join(path2Coords, 'namedCoords.json')
        # macOS: how an app window fills the screen before /app/<app>/click_on ('maximize' or 'fullscreen').
        self.click_mode = self.configs.get('CLICK_MODE', 'maximize')
        # Put the app's window back the way it was after /app/<app>/click_on.
        self.restore_window = bool(self.configs.get('RESTORE_WINDOW', False))

    def write_config(self):
        self.configs['MQTT'] = self.mqtt
        self.configs['MQTT_PORT'] = int(self.mqtt_port)
        self.configs['MQTT_BROKER'] = self.mqtt_broker
        self.configs['MQTT_USER'] = self.mqtt_user
        self.configs['MQTT_PASWD'] = self.mqtt_paswd
        self.configs['LOCAL_MQTT'] = self.local_mqtt
        self.configs['LOCAL_MQTT_PORT'] = int(self.local_mqtt_port)
        self.configs['LOCAL_MQTT_USER'] = self.local_mqtt_user
        self.configs['LOCAL_MQTT_PASWD'] = self.local_mqtt_paswd
        self.configs['OSC'] = self.osc
        self.configs['OSC_IP'] = self.osc_ip
        self.configs['OSC_PORT'] = int(self.osc_port)
        self.configs['OSC_PASWD'] = self.osc_paswd
        self.configs['API'] = self.api
        self.configs['API_PORT'] = int(self.api_port)
        self.configs['API_IP'] = self.api_ip
        self.configs['API_PASWD'] = self.api_paswd
        self.configs['NETWORK_INTERFACE'] = self.network_interface
        self.configs['NAMED_COORDS_FILE'] = self.named_coords_file
        self.configs['CLICK_MODE'] = self.click_mode
        self.configs['RESTORE_WINDOW'] = self.restore_window
        with open(configPath, 'w') as config_file:
            json.dump(self.configs, config_file, indent=4)
        print("Config: Config Written")


configCLASS = DataManager()
configCLASS.read_configFile()
# make the key and config files private (Mac and Linux), after the config has been read or created
for _file, _err in make_private([path2key, configPath, os.path.join(path2config, 'permissions.json')], osName):
    errorQueue.append(f'Could not make {_file} private (permissions): {_err}')
# before anything else reads the passwords or the config file
for _message in passwordVault.prepare(configCLASS.configs, configPath):
    errorQueue.append(_message)
configCLASS.load_configs()
