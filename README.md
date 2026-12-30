# MQConduit

Control your computer from Companion, QLab, TouchOSC, MQTT or your own scripts. They send it an action, and MQConduit opens the app, presses the keys, types the text or clicks the mouse for you.

It runs on macOS and Windows.

## Get MQConduit

**Download it:** get the installer for your computer from the [Releases page](https://github.com/DregSoft/MQConduit/releases). The Mac version is for Apple Silicon.

**Or build your own:** follow [Build and run MQConduit yourself](docs/building.md).

On a Mac, MQConduit needs Accessibility permission (System Settings > Privacy & Security) to control other apps.

## Try it

Open MQConduit, then paste this into Terminal on the same Mac:

```sh
curl http://127.0.0.1:34523/ -d '{"address": "/app/Safari/activate"}'
```

MQConduit asks whether to allow it. Choose **Allow once** and Safari opens.

Some other actions:

| Action | Address |
|---|---|
| Open an app | `/app/Spotify/activate` |
| Press Command-S | `/keystroke/s/command` |
| Type text | `/string/hello world` |
| Click in an app | `/app/Spotify/click_on/600/130` |

## Stay safe

Anything that can reach MQConduit can ask to control your computer. Set a password before allowing network access, and use it only on a network you trust. **Before a show, send one action from each controller and trust it**, so nothing waits for approval.

## Documentation

- [Actions](docs/actions.md): apps, keys, text and mouse
- [Connecting](docs/connecting.md): setting up Companion, QLab, TouchOSC and MQTT
- [Permissions](docs/permissions.md): what is allowed to run, and who can send it
- [Settings file](docs/settings.md): every option, and where files are kept

For programmers:

- [Build your own client](docs/client.md): the HTTP API, OSC and request signing
- [Build and run MQConduit yourself](docs/building.md)

## Contributing

Bug reports, feature requests and other issues and contributions are welcome. Please open an issue. Accepted changes may be added with a later update, so a pull request can be closed without being merged directly.

## Support MQConduit

MQConduit is free. If it helps you, you can [buy me a coffee](https://buymeacoffee.com/dregsoft).

## License

MQConduit is free software under the GNU General Public License, version 3 or (at your option) any later version. See the `LICENSE` file.
