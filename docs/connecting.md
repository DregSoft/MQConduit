# Connecting

There are three ways to send actions to MQConduit:

| Way in | Good for | When you first install |
|---|---|---|
| [HTTP API](#http-api) | Companion and web requests | On, for this computer only |
| [OSC](#osc) | QLab, TouchOSC and Companion | Off |
| [MQTT](#mqtt) | Controlling several computers from one place | Off |

Turn them on or off in Settings. Changes take effect as soon as you save.

To let other devices on your network send actions over the HTTP API or OSC, turn on **Allow network access** for it. Set a password first, and only do this on a network you trust.

## HTTP API

The API uses port 34523 unless you change it. If you set a password, enter the same one in Companion and it takes care of the rest.

## OSC

OSC uses port 8000 unless you change it. If you set a password:

- **Companion:** enter the same password there.
- **QLab:** enter it as the passcode. QLab only accepts a 4-digit number, so your OSC password has to be one too.
- **TouchOSC and similar apps:** send `/connect` with the password first. MQConduit answers `/connect ok` and then accepts actions from that device.

A device that connects with `/connect` or a QLab passcode has to connect again after an hour without use, or when you change the password. After five wrong passwords it has to wait a minute. Companion never sends the password itself, but these apps do, so use them only on a network you trust.

## MQTT

With MQTT, all your devices send their messages through one central program, called a broker. Send each action to a topic with the name of the computer that should run it. That name is shown as **Host** on the Overview screen.

You can use a broker you already have, or let MQConduit run one for you:

- **Your own broker:** turn on **Enable remote MQTT** and enter its address, username and password.
- **MQConduit's broker:** choose a password, then turn on **Enable local MQTT**. The username is `mqtt_user` and the port is 1883 unless you change them. Other devices connect using this computer's address.

Only one of the two can be on at a time.

MQTT messages and passwords can be read by others on the same network, so use it only on a network you trust. If other devices can't connect, check that your firewall allows the port.

### Installing the broker

MQConduit's broker is an optional extra called Mosquitto.

- **Windows:** it is ticked in the installer. To add it later, run the installer again.
- **Mac:** MQConduit offers to install it the first time you open it. You can also add it later in Settings.

It is Mosquitto 2.1.2, with its own open-source licenses (EPL-2.0/EDL-1.0), which are included.

## If something isn't working

The Overview screen shows whether each connection is on. The Log screen shows what has arrived and any errors.

Writing your own software to talk to MQConduit? See [Build your own client](client.md).
