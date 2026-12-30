# Actions

An action is an address such as `/app/Spotify/activate`. The same addresses work over OSC, MQTT and the HTTP API. See [Connecting](connecting.md) for how to send them.

MQConduit asks before running an action you haven't allowed yet. See [Permissions](permissions.md).

## Apps

| Action | Address |
|---|---|
| Launch Spotify | `/app/Spotify/activate` |
| Launch Spotify and hide it | `/app/Spotify/activate/hide` |
| Quit Spotify | `/app/Spotify/quit` |
| Send a keystroke to an app | `/app/Numbers/keystroke/o/command` |
| Click in an app | `/app/Spotify/click_on/600/130` |

On Windows, `hide` minimizes the app to the taskbar; on macOS, it hides the app.

### App names

Use the app's name as you see it on your computer. On Windows, the name of the program file or its Start menu shortcut works too.

If MQConduit can't find an app with that name, it suggests the closest match at the top of its window ("Did you mean Spotify?"):

- **Use** saves the suggestion.
- **Choose app…** lets you pick the app yourself.
- **Dismiss** ignores it.

After you pick an app, the action that failed runs, as long as it was sent in the last 5 minutes. You can change or remove saved names in **Settings > App names**.

## Keys and text

| Action | Address |
|---|---|
| Save | `/keystroke/s/command` |
| Cycle open apps | `/keystroke/tab/command/shift` |
| Type text | `/string/hello world` |

Put the main key first, then any keys to hold down with it, such as `command` or `shift`.

To press a key after typing, add its name to the end, as in `/string/hello/return`. Text can contain a `/`, such as a web address. If the word after the last `/` is also a key name and you want it typed, write `%2F` instead of that `/`.

## Mouse

| Action | Address |
|---|---|
| Click in an app | `/app/Spotify/click_on/600/130` |
| Click anywhere | `/mouse/click_on/600/130` |
| Click a named point | `/app/Spotify/click_on/named/Spotify_Play` |

Record named points with [ClickPoint](https://github.com/DregSoft/ClickPoint).

The two numbers say how far the spot is from the left and from the top of the screen.

Before clicking in an app, MQConduit makes the app fill the screen, so the click lands in the same place every time. If it can't, it skips the click and shows an error.

Two options in Settings, under **Named coordinates**, change how this works:

- **App click mode** (Mac): **Maximize** fills the screen below the menu bar. **Full screen** uses the Mac's full screen view. If an app can't do one, MQConduit tries the other. Record your named points in the same mode.
- **Restore window after click:** puts the window back the way it was. Each click then takes a little longer.

On a Mac, MQConduit needs Accessibility permission to click and press keys (System Settings > Privacy & Security).

## Scripts

`/script/<ScriptName>` runs one of your own AppleScripts (Mac only). Save it as a `.scpt` file in the `scripts` folder inside the [MQConduit folder](settings.md). To pass a value to the script, add it to the end, as in `/script/<ScriptName>/<value>`.

## Help

`/help` shows the MQConduit help page.

## Key names

```text
'\t', '\n', '\r', ' ', '!', '"', '#', '$', '%', '&', "'", '(',
')', '*', '+', ',', '-', '.', '/', '0', '1', '2', '3', '4', '5', '6', '7',
'8', '9', ':', ';', '<', '=', '>', '?', '@', '[', '\\', ']', '^', '_', '`',
'a', 'b', 'c', 'd', 'e','f', 'g', 'h', 'i', 'j', 'k', 'l', 'm', 'n', 'o',
'p', 'q', 'r', 's', 't', 'u', 'v', 'w', 'x', 'y', 'z', '{', '|', '}', '~',
'accept', 'add', 'alt', 'altleft', 'altright', 'apps', 'backspace',
'browserback', 'browserfavorites', 'browserforward', 'browserhome',
'browserrefresh', 'browsersearch', 'browserstop', 'capslock', 'clear',
'convert', 'ctrl', 'ctrlleft', 'ctrlright', 'decimal', 'del', 'delete',
'divide', 'down', 'end', 'enter', 'esc', 'escape', 'execute', 'f1', 'f10',
'f11', 'f12', 'f13', 'f14', 'f15', 'f16', 'f17', 'f18', 'f19', 'f2', 'f20',
'f21', 'f22', 'f23', 'f24', 'f3', 'f4', 'f5', 'f6', 'f7', 'f8', 'f9',
'final', 'fn', 'hanguel', 'hangul', 'hanja', 'help', 'home', 'insert', 'junja',
'kana', 'kanji', 'launchapp1', 'launchapp2', 'launchmail',
'launchmediaselect', 'left', 'modechange', 'multiply', 'nexttrack',
'nonconvert', 'num0', 'num1', 'num2', 'num3', 'num4', 'num5', 'num6',
'num7', 'num8', 'num9', 'numlock', 'pagedown', 'pageup', 'pause', 'pgdn',
'pgup', 'playpause', 'prevtrack', 'print', 'printscreen', 'prntscrn',
'prtsc', 'prtscr', 'return', 'right', 'scrolllock', 'select', 'separator',
'shift', 'shiftleft', 'shiftright', 'sleep', 'space', 'stop', 'subtract', 'tab',
'up', 'volumedown', 'volumemute', 'volumeup', 'win', 'winleft', 'winright', 'yen',
'command', 'option', 'optionleft', 'optionright'
```
