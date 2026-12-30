import time
import threading
import os
import json
import paho.mqtt.client as mqtt
from collections import deque

from osc2ascript import commandQueue, oscQueue, errorQueue, osc_handler, open_config, loggedOSCAddress
from globals import *

mqttQueue = deque()
mqtt_config = open_config()
mqttConnected = False
publishQueueActive = False
# Paho waits one keepalive interval for a ping response before reporting loss.
MQTT_KEEPALIVE_SECONDS = 5

#####################
mqttRunning = False
try:
    hostname = os.uname().nodename
except:
    hostname = configCLASS.hostname
broker_address = mqtt_config['MQTT_BROKER']
broker_port = mqtt_config['MQTT_PORT']
username = mqtt_config['MQTT_USER']
password = None  # the backend sets it just before connecting, so a locked Keychain can't stop the import
jsonData = {}

client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, hostname)


############

def run_osc_action(address):
    # A failing action must not raise out of the MQTT callback; it is already reported as a backend error.
    try:
        osc_handler(address, log_received=False, source=('MQTT', None))
    except Exception:
        pass

def loggedMessage(msg):
    # Returns the text to log: an old /wakeup/<password> address is cut down to /wakeup.
    if msg.startswith('/'):
        return loggedOSCAddress(msg)
    try:
        data = json.loads(msg)
    except ValueError:
        return msg
    if isinstance(data, dict) and isinstance(data.get('OSC'), str):
        masked = loggedOSCAddress(data['OSC'])
        if masked != data['OSC']:
            # log a masked copy only; the original is passed on unchanged
            return json.dumps({**data, 'OSC': masked})
    return msg

def on_message(client, userdata, message):
    global jsonData
    msg = str(message.payload.decode("utf-8","ignore"))
    # print("data Received",msg)
    mqttQueue.append(f'Incoming MQTT:\n{loggedMessage(msg)}')

    if msg.startswith('/'):
        run_osc_action(msg)
        return
    try:
        jsonData = json.loads(msg)
    except ValueError:
        if not msg:
            errorQueue.append('Received an empty MQTT message')
        return

    if isinstance(jsonData, dict) and 'OSC' in jsonData:
        osc_message = jsonData['OSC']
        if isinstance(osc_message, str):
            run_osc_action(osc_message)
        else:
            errorQueue.append('Received MQTT JSON with a non-string OSC action')

def on_connect(client, userdata, connect_flags, reason_code, properties):
    global mqttRunning, publishQueueActive
    if not reason_code.is_failure:
        mqttRunning = True
        publishQueueActive = True
        topic = 'connection'
        mqttQueue.append('MQTT connected')
        errorQueue.append('')
        subscribe(topic)
        subscribe(hostname)
        publish(hostname, f'{hostname} connected ok')
    elif reason_code.value in {134, 135}:
        mqttRunning = False
        errorQueue.append('MQTT Auth. Error')
        mqttQueue.append('Unable to connect to MQTT broker')
    else:
        mqttRunning = False
        errorQueue.append(f'MQTT connection rejected: {reason_code}')
        mqttQueue.append('Unable to connect to MQTT broker')

def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    global mqttRunning
    wasConnected = mqttRunning
    mqttRunning = False
    if wasConnected:
        if reason_code.value == 0:
            mqttQueue.append('MQTT disconnected')
        else:
            mqttQueue.append(f'MQTT connection lost (reason code {reason_code.value})')

def subscribe(topic):
    client.subscribe(topic)
    mqttQueue.append(f'Subscribed to topic {hostname}')

def publish(topic, message):
    client.publish(topic,message)

def connectBroker():
    mqttQueue.append('Connecting to MQTT broker...')
    maxAttempts = 10
    for i in range(maxAttempts):
        try:
            client.connect(broker_address, port=broker_port, keepalive=MQTT_KEEPALIVE_SECONDS)
            client.loop_start()
            mqttConnected = True
            break
        except Exception as err:
            if i < maxAttempts -1:
                errorQueue.append(f'Could not connect to MQTT broker\n{err}\nwill keep trying {maxAttempts - i} times')
            else:
                errorQueue.append(f'Unable to connect to MQTT broker')
                mqttQueue.append('Unable to connect to MQTT broker')

def drainPublishQueue():
    if not publishQueueActive:
        return
    while True:
        try:
            queuedPub = pubQueue.popleft()
        except IndexError:
            return
        try:
            publish(str(queuedPub[0]), str(queuedPub[1]))
        except Exception as err:
            errorQueue.append(f'Could not publish MQTT message: {err}')

#####################

client.on_message=on_message #attach function to callback
client.on_connect=on_connect
client.on_disconnect=on_disconnect
client.username_pw_set(username,password)

########################################
if __name__ == '__main__':
    try:
        client.username_pw_set(username, passwordVault.read(mqtt_config['MQTT_PASWD']))
        clientThread = threading.Thread(target=connectBroker)
        clientThread.start()
    except ConnectionRefusedError as e:
        print(e)
    except Exception as e:
        print(e)


    deadline = time.monotonic() + 1000
    while time.monotonic() < deadline:
        drainPublishQueue()
        time.sleep(.25)
    client.loop_stop() #stop the loop
