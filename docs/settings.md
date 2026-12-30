# Settings file

You can change almost everything in the Settings window, and that is the safest way. This page is for when you need the file itself, for example to back it up.

The file is called `MQConduit.config` and is in the MQConduit folder:

- Mac: `~/Library/Application Support/MQConduit/`
- Windows: `Documents\MQConduit\`
- Linux: `~/.MQConduit/`

To edit it by hand, close MQConduit and make a copy of the file first. Change only the values, and keep the quotes, commas and brackets as they are. To go back to the defaults, delete the file and open MQConduit again.

## Passwords

If you type a password into the file, MQConduit scrambles it the next time it starts. Only this computer can unscramble it, using a key kept in Keychain on a Mac or Credential Manager on Windows. On Linux the key is in `~/.ssh/pass.key`.

- **Moving to another computer:** enter your passwords again in Settings. They don't move with the file.
- **If your Mac asks about Keychain:** choose **Always Allow**. Without it, MQConduit can't read your passwords and refuses anything that needs one.
- **Updating from 26.12.16.1 or earlier:** your passwords are moved over for you. If you go back to an older version later, you have to enter them again.

## OSC

- `OSC`: turn OSC on or off (default `false`).
- `OSC_IP`: who can send OSC. `127.0.0.1` (the default) means this computer only. `0.0.0.0` lets other devices on your network send actions too, so set a password first.
- `OSC_PORT`: OSC port (default `8000`).
- `OSC_PASWD`: the OSC password (default empty, which means no password is needed).

## HTTP API

- `API`: turn the HTTP API on or off (default `true`).
- `API_IP`: who can use the API. It works the same way as `OSC_IP`.
- `API_PORT`: API port (default `34523`).
- `API_PASWD`: the API password (default empty, which means no password is needed).

## Network

- `NETWORK_INTERFACE`: which network connection (such as Wi-Fi or Ethernet) other devices can use to reach MQConduit. Empty (the default) uses your computer's main connection, and `*` uses all of them. It is easier to choose this from the **Network** menu.

## MQTT

- `MQTT`: turn MQTT on or off (default `false`; turn it on in Settings).
- `MQTT_BROKER`: address of the MQTT broker (default `example.local`).
- `MQTT_PORT`: port of the MQTT broker (default `1883`).
- `MQTT_USER`: MQTT username (default `mqtt_user`).
- `MQTT_PASWD`: MQTT password.
- `LOCAL_MQTT`: run MQConduit's own broker (default `false`). When on, it is used instead of `MQTT_BROKER`.
- `LOCAL_MQTT_PORT`: local broker port (default `1883`).
- `LOCAL_MQTT_USER`: local broker username (default `mqtt_user`).
- `LOCAL_MQTT_PASWD`: local broker password (default empty). The local broker can't be turned on until one is set.

## App actions

- `NAMED_COORDS_FILE`: the file of named points recorded with ClickPoint (default `namedCoords.json` in the MQConduit folder, which is also where ClickPoint saves).
- `CLICK_MODE`: Mac only. How an app fills the screen before a click: `maximize` (default) or `fullscreen`. Record your ClickPoint points in the same mode.
- `RESTORE_WINDOW`: put the app's window back the way it was after a click (default `false`).
- `LINUX_APP_ALLOWLIST`: Linux only. The program names MQConduit may open, such as `["firefox"]` (default `[]`, none). Add only programs you trust.

## Other files in the folder

- `app_aliases.json`: the [app names](actions.md#app-names) you have matched.
- `permissions.json`: what you have [allowed and blocked](permissions.md).
- `namedCoords.json`: named points recorded with ClickPoint.
