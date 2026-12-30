# Build and run MQConduit yourself

To just use the app, download an installer from the [Releases page](https://github.com/DregSoft/MQConduit/releases) instead.

## Run from source

You need Git, Python 3 and Node.js. This setup was tested on macOS with Python 3.9 and Node.js 22. On Windows, first install the [Microsoft Visual C++ runtime](https://docs.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170).

1. Get the code:

```sh
git clone https://github.com/DregSoft/MQConduit.git
cd MQConduit
```

2. Create the Python environment and install its packages.

macOS:

```sh
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
```

Windows (PowerShell):

```powershell
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
```

3. Install the Electron packages and start the app:

```sh
cd electron
npm install
npm start
```

For source runs that need the optional local broker, run `npm run prepare:mosquitto` once from `electron` before starting the app.

The app uses `../venv/bin/python3` when available, otherwise `python3` from `PATH`. Set `OSCCONTROL_PYTHON` to use another interpreter. The selected Python environment must have the packages in `requirements.txt` installed.

## Build an installer

Run the command for your system from the `electron` directory, after the setup above. Each installer has to be built on its own system.

macOS (Apple Silicon):

```sh
npm run build:mac
```

Windows:

```sh
npm run build:win
```

The `.app` and `.dmg`, or the Windows installer, are written to `electron/release`.

Once everything is installed, `npm start`, `npm run build` (Windows), `npm run build:win` and `npm run build:mac` also work from the repository root.

### macOS

- **Mosquitto:** the build needs Mosquitto 2.1.2 installed through Homebrew, so the broker and its dependencies can be packed into the app.
- **Signing:** the build must be signed with an Apple-issued code-signing identity for local-network permission to be reliably associated with MQConduit. Electron Builder uses an available identity from your Keychain. Distribution to other Macs additionally requires notarization.

### Windows

The build downloads the pinned Mosquitto release from the official project site.

## How it fits together

- The Electron app in `electron/` is the window. The Python code (`osc2ascript.py`, `globals.py` and `modules/`) receives and runs the actions.
- The packaged Python backend uses a bundled directory rather than a one-file executable, to avoid unpacking its runtime each time the app launches.
- The release version is defined in the `VERSION` file. The Electron build synchronizes its package metadata from this file automatically.
