const { app, BrowserWindow, clipboard, dialog, ipcMain, Menu, net, Notification, protocol, shell } = require('electron');
const { pathToFileURL } = require('node:url');
const { assembleHtml } = require('./assemble.cjs');
const { spawn } = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');
const os = require('node:os');

// Web links the window may open. They go to the user's browser, never into the app's window.
const WEB_LINKS = new Set(['https://buymeacoffee.com/dregsoft']);

app.commandLine.appendSwitch('disable-audio-input');
app.commandLine.appendSwitch('disable-audio-output');
app.commandLine.appendSwitch('mute-audio');
app.commandLine.appendSwitch('disable-background-networking');
app.commandLine.appendSwitch('disable-component-update');
app.commandLine.appendSwitch('disable-extensions');
app.commandLine.appendSwitch('disable-spell-checking');
app.commandLine.appendSwitch('disable-sync');
app.commandLine.appendSwitch('disable-translate');

// The window loads mqconduit://app/index.html so index.html can be assembled from the files in views/.
protocol.registerSchemesAsPrivileged([{ scheme: 'mqconduit', privileges: { standard: true, secure: true, supportFetchAPI: true } }]);

function serveAppFiles() {
  const appRoot = path.resolve(__dirname);
  protocol.handle('mqconduit', (request) => {
    const relative = decodeURIComponent(new URL(request.url).pathname).replace(/^\/+/, '') || 'index.html';
    const full = path.resolve(appRoot, relative);
    if (!full.startsWith(appRoot + path.sep)) return new Response('Not found', { status: 404 });
    if (full.endsWith('.html')) {
      try {
        return new Response(assembleHtml(appRoot, relative), { headers: { 'content-type': 'text/html; charset=utf-8' } });
      } catch {
        return new Response('Not found', { status: 404 });
      }
    }
    return net.fetch(pathToFileURL(full).toString());
  });
}

const projectRoot = app.isPackaged ? process.resourcesPath : path.resolve(__dirname, '..');
const backendPath = app.isPackaged
  ? path.join(process.resourcesPath, 'mqconduit-backend', `mqconduit-backend${process.platform === 'win32' ? '.exe' : ''}`)
  : path.join(__dirname, 'backend.py');
const logExcludedEvents = new Set([
  'peer', 'peer-host', 'sessions', 'app-suggestion', 'app-aliases',
  'permission-prompts', 'permission-answer-result', 'permission-text', 'permission-rules'
]);
let backend;
let mainWindow;
let pendingInput = '';
let pendingError = '';
let rendererReady = false;
// The backend's last state, kept here so a window that is closed and re-created can be told what it missed.
let lastBackendState = null;
const pendingRendererEvents = [];
const maxPendingRendererEvents = 500;

function sendToRenderer(channel, payload) {
  if (channel === 'backend:event' && ['backend-ready', 'backend-restarting', 'backend-exit'].includes(payload?.type)) {
    lastBackendState = payload.type === 'backend-ready' ? { type: 'backend-ready' } : { type: payload.type, message: payload.message };
  }
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (rendererReady && mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send(channel, payload);
  } else {
    if (pendingRendererEvents.length >= maxPendingRendererEvents) {
      pendingRendererEvents.shift();
    }
    pendingRendererEvents.push({ channel, payload });
  }
}

function startBackend() {
  const localPython = process.platform === 'win32'
    ? path.join(projectRoot, 'venv', 'Scripts', 'python.exe')
    : path.join(projectRoot, 'venv', 'bin', 'python3');
  const packagedExecutable = app.isPackaged;
  const python = packagedExecutable
    ? backendPath
    : process.env.OSCCONTROL_PYTHON || (fs.existsSync(localPython) ? localPython : 'python3');
  const args = packagedExecutable ? [] : ['-u', backendPath];
  const backendEnvironment = { ...process.env, PYTHONUNBUFFERED: '1' };
  if (process.platform === 'darwin' && packagedExecutable) {
    backendEnvironment.MQCONDUIT_MOSQUITTO_PATH = mosquittoExecutablePath();
  }
  pendingInput = '';
  pendingError = '';
  backend = spawn(python, args, {
    cwd: projectRoot,
    stdio: ['pipe', 'pipe', 'pipe'],
    env: backendEnvironment
  });

  function handleBackendLine(stream, line) {
    if (stream !== 'stdout') {
      sendToRenderer('backend:log', {
        stream,
        message: line,
        level: /error|exception|traceback|failed/i.test(line) ? 'error' : 'info'
      });
      sendToRenderer('backend:event', { type: 'log', source: 'Backend', message: line });
      return;
    }

    try {
      const event = JSON.parse(line);
      if (event.type === 'interfaces') {
        networkInterfaces = event.interfaces || [];
        defaultInterface = event.default || null;
        buildAppMenu();
        sendMachineInfo();
        return;
      }
      const settingsInterface = event.settings?.network_interface;
      if (settingsInterface !== undefined && settingsInterface !== selectedInterface) {
        selectedInterface = settingsInterface;
        buildAppMenu();
        sendMachineInfo();
      }
      if (event.type === 'backend-ready') sendCommand('list-interfaces');
      if (event.type === 'show-help') {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.show();
          mainWindow.focus();
          sendToRenderer('app:show-help');
        }
        return;
      }
      // Permission prompts are handled here, before the window hears about them, so a window that is closed or hidden can still be
      // brought up. The window shows the prompt itself, so a prompt can never need the window to be open first.
      if (event.type === 'permission-prompts') handlePermissionPrompts(event.prompts);
      // Peer and session updates only drive the status tiles, and app matches have their own strip and Settings list; keep them out of the Log.
      // Settings events carry saved passwords for the Settings form, and permission events can carry typed text, so none of these reach the Log.
      if (!event.settings && !logExcludedEvents.has(event.type) && event.source !== 'Local MQTT' && event.source !== 'API') {
        sendToRenderer('backend:log', {
          stream,
          message: line,
          level: /error|exception|traceback|failed/i.test(line) ? 'error' : 'info'
        });
      }
      sendToRenderer('backend:event', event);
    } catch {
      sendToRenderer('backend:log', {
        stream,
        message: line,
        level: /error|exception|traceback|failed/i.test(line) ? 'error' : 'info'
      });
      sendToRenderer('backend:event', { type: 'log', source: 'Backend', message: line });
    }
  }

  function consumeBackendOutput(stream, chunk, flush = false) {
    const pending = stream === 'stdout' ? pendingInput : pendingError;
    if (flush && pending.length === 0) return;
    const lines = `${pending}${chunk}`.split(/\r?\n/);
    const trailing = flush ? '' : lines.pop();
    if (stream === 'stdout') pendingInput = trailing;
    else pendingError = trailing;
    for (const line of lines) {
      handleBackendLine(stream, line);
    }
  }

  backend.stdout.setEncoding('utf8');
  backend.stdout.on('data', (chunk) => consumeBackendOutput('stdout', chunk));
  backend.stderr.setEncoding('utf8');
  backend.stderr.on('data', (chunk) => consumeBackendOutput('stderr', chunk));
  backend.on('error', (error) => {
    sendToRenderer('backend:log', { stream: 'process', message: error.message, level: 'error' });
    sendToRenderer('backend:event', { type: 'error', source: 'Backend', message: error.message });
  });
  const child = backend;
  child.on('close', (code) => {
    // Whatever was waiting is gone with the old backend.
    if (backend === child) endPromptAttention();
    consumeBackendOutput('stdout', '', true);
    consumeBackendOutput('stderr', '', true);
    if (child.restartRequested) {
      sendToRenderer('backend:log', { stream: 'process', message: 'Backend restarting', level: 'info' });
      sendToRenderer('backend:event', { type: 'backend-restarting', message: 'Restarting backend' });
      if (backend === child) startBackend();
      return;
    }
    sendToRenderer('backend:log', {
      stream: 'process',
      message: code === 0 ? 'Backend stopped' : `Backend exited with code ${code}`,
      level: code === 0 ? 'info' : 'error'
    });
    sendToRenderer('backend:event', {
      type: 'backend-exit',
      message: code === 0 ? 'Backend stopped' : `Backend exited with code ${code}`
    });
  });
}

function sendMachineInfo() {
  const wanted = selectedInterface && selectedInterface !== '*' ? selectedInterface : defaultInterface;
  const chosen = networkInterfaces.find((item) => item.name === wanted) || networkInterfaces[0] || null;
  sendToRenderer('backend:event', {
    type: 'machine-info',
    hostname: os.hostname(),
    address: chosen ? chosen.address : '',
    interface: chosen ? chosen.name : '',
    others: networkInterfaces.filter((item) => item !== chosen).map((item) => `${item.name} ${item.address}`)
  });
}

function sendCommand(command, payload = {}) {
  if (backend && backend.stdin.writable) {
    backend.stdin.write(`${JSON.stringify({ command, ...payload })}\n`);
  }
}

function mosquittoInstallDirectory() {
  return path.join(app.getPath('userData'), 'mosquitto', 'macos');
}

function mosquittoExecutablePath() {
  return path.join(mosquittoInstallDirectory(), 'mosquitto');
}

function isMosquittoInstalled() {
  return fs.existsSync(mosquittoExecutablePath());
}

function installMosquitto() {
  if (process.platform !== 'darwin' || !app.isPackaged) {
    throw new Error('Bundled Mosquitto installation is available in the packaged macOS app.');
  }

  const source = path.join(process.resourcesPath, 'mosquitto', 'macos');
  if (!fs.existsSync(path.join(source, 'mosquitto'))) {
    throw new Error('The bundled Mosquitto runtime is missing from this app.');
  }

  const destination = mosquittoInstallDirectory();
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.rmSync(destination, { recursive: true, force: true });
  fs.cpSync(source, destination, { recursive: true });
  fs.chmodSync(mosquittoExecutablePath(), 0o755);
  fs.rmSync(path.join(app.getPath('userData'), 'mosquitto-install-skipped'), { force: true });
}

async function offerMosquittoInstall() {
  if (process.platform !== 'darwin' || !app.isPackaged || isMosquittoInstalled()) return;

  const skippedChoice = path.join(app.getPath('userData'), 'mosquitto-install-skipped');
  if (fs.existsSync(skippedChoice)) return;

  const { response } = await dialog.showMessageBox({
    type: 'question',
    title: 'Install Mosquitto?',
    message: 'Install the optional Mosquitto broker?',
    detail: 'Mosquitto enables the local MQTT broker in MQConduit. You can install it later from Settings.',
    buttons: ['Install Mosquitto', 'Continue without'],
    defaultId: 0,
    cancelId: 1
  });

  if (response === 0) {
    try {
      installMosquitto();
    } catch (error) {
      await dialog.showMessageBox({
        type: 'error',
        title: 'Mosquitto installation failed',
        message: 'MQConduit could not install Mosquitto.',
        detail: error.message,
        buttons: ['OK']
      });
    }
  } else {
    fs.mkdirSync(path.dirname(skippedChoice), { recursive: true });
    fs.writeFileSync(skippedChoice, 'skipped');
  }
}

// background: create the window without showing it, then show it without taking focus (a prompt needs the window,
// but must not pull focus from the app that the approved action is about to use).
function createWindow({ background = false } = {}) {
  mainWindow = new BrowserWindow({
    show: !background,
    width: 1070,
    height: 680,
    minWidth: 760,
    minHeight: 450,
    backgroundColor: '#10111b',
    title: 'MQConduit',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true
    }
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (WEB_LINKS.has(url)) shell.openExternal(url).catch((error) => console.error('Could not open the link:', error));
    return { action: 'deny' };
  });
  mainWindow.loadURL('mqconduit://app/index.html');
  if (background) {
    mainWindow.once('ready-to-show', () => {
      if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.isVisible()) mainWindow.showInactive();
    });
  }
  mainWindow.on('focus', () => closePromptNotification());
  // Right-click copies selected text (and cuts, pastes and selects all in fields) on every OS.
  mainWindow.webContents.on('context-menu', (_event, params) => {
    const flags = params.editFlags;
    const items = params.isEditable
      ? [
          { role: 'cut', enabled: flags.canCut },
          { role: 'copy', enabled: flags.canCopy },
          { role: 'paste', enabled: flags.canPaste },
          { type: 'separator' },
          { role: 'selectAll', enabled: flags.canSelectAll }
        ]
      : params.selectionText
        ? [{ role: 'copy' }, { role: 'selectAll' }]
        : [{ role: 'selectAll' }];
    Menu.buildFromTemplate(items).popup({ window: mainWindow });
  });
  mainWindow.on('closed', () => {
    mainWindow = null;
    rendererReady = false;
    pendingRendererEvents.length = 0;
  });
}

ipcMain.on('renderer:ready', (event) => {
  if (event.sender !== mainWindow?.webContents) return;
  rendererReady = true;
  let queuedBackendState = false;
  for (const { channel, payload } of pendingRendererEvents.splice(0)) {
    if (channel === 'backend:event' && ['backend-ready', 'backend-restarting', 'backend-exit'].includes(payload?.type)) queuedBackendState = true;
    sendToRenderer(channel, payload);
  }
  // A re-created window missed the backend's state events, so repeat the last one (without settings; the window asks for those itself).
  if (lastBackendState && !queuedBackendState) sendToRenderer('backend:event', { ...lastBackendState });
  if (networkInterfaces.length) sendMachineInfo();
});

ipcMain.on('backend:command', (event, message) => {
  if (event.sender !== mainWindow?.webContents) return;
  if (message && typeof message.command === 'string') {
    sendCommand(message.command, message.payload || {});
  }
});

function backendRunning() {
  return Boolean(backend) && backend.exitCode === null && backend.signalCode === null;
}

function restartBackend() {
  if (!backendRunning()) {
    startBackend();
    return;
  }
  if (backend.restartRequested) return;
  backend.restartRequested = true;
  sendToRenderer('backend:event', { type: 'backend-restarting', message: 'Restarting backend' });
  const stopping = backend;
  sendCommand('shutdown');
  const forceStop = setTimeout(() => {
    if (stopping.exitCode === null && stopping.signalCode === null) stopping.kill();
  }, 3000);
  forceStop.unref();
}

ipcMain.on('backend:restart', (event) => {
  if (event.sender !== mainWindow?.webContents) return;
  if (!backendRunning()) startBackend();
});

function bringWindowToFront() {
  if (!mainWindow || mainWindow.isDestroyed()) {
    if (app.isReady()) createWindow();
    return;
  }
  if (mainWindow.isMinimized()) mainWindow.restore();
  if (process.platform === 'darwin') {
    // macOS only raises windows of the active app, so activate the app first, then the window.
    app.show();
    app.focus({ steal: true });
    mainWindow.show();
    mainWindow.moveTop();
    mainWindow.focus();
    return;
  }
  mainWindow.show();
  // Windows blocks focus stealing from background apps; briefly going always-on-top gets past it.
  mainWindow.setAlwaysOnTop(true);
  mainWindow.focus();
  mainWindow.setAlwaysOnTop(false);
}

ipcMain.on('app:bring-to-front', (event) => {
  if (event.sender !== mainWindow?.webContents) return;
  bringWindowToFront();
});

// Prompts: when a new question becomes the current one, make sure the person can notice it, without taking focus.
// The previously approved action's target app may be in the middle of being brought forward again, and any focus
// change here would drop it. So there is deliberately no focus() or show() below, only showInactive().
let currentPromptId = null;
let promptNotification = null;
let promptBounceId = null;

function closePromptNotification() {
  if (!promptNotification) return;
  const old = promptNotification;
  promptNotification = null;
  old.removeAllListeners('click');
  old.close();
}

function endPromptAttention() {
  currentPromptId = null;
  closePromptNotification();
  if (process.platform === 'darwin' && promptBounceId !== null && app.dock) app.dock.cancelBounce(promptBounceId);
  promptBounceId = null;
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.flashFrame(false);
}

// Friendly enough for a notification. Splits on the first colon only, because IPv6 addresses contain colons.
function promptSourceText(source) {
  const text = String(source ?? '');
  const colon = text.indexOf(':');
  if (colon < 0) return text === 'MQTT' ? 'MQTT' : 'An unknown sender';
  return `${text.slice(colon + 1)} via ${text.slice(0, colon)}`;
}

function handlePermissionPrompts(prompts) {
  const list = Array.isArray(prompts) ? prompts : [];
  const current = list.find((item) => item && item.current) || null;
  if (!current) {
    endPromptAttention();
    return;
  }
  if (current.id === currentPromptId) return;   // the list is re-sent on merges and answers
  currentPromptId = current.id;
  if (mainWindow && !mainWindow.isDestroyed() && mainWindow.isFocused()) return;   // already looking at it
  if (!mainWindow || mainWindow.isDestroyed()) {
    // On macOS the window can be closed while the app runs. (Windows quits when the window closes.)
    if (process.platform === 'darwin' && app.isReady()) createWindow({ background: true });
  } else if (mainWindow.isMinimized()) {
    // Windows can restore a minimised window without activating it; macOS has only restore().
    if (process.platform === 'win32') mainWindow.showInactive();
    else mainWindow.restore();
  } else if (!mainWindow.isVisible()) {
    mainWindow.showInactive();
  }
  if (process.platform === 'darwin') {
    if (app.dock) {
      if (promptBounceId !== null) app.dock.cancelBounce(promptBounceId);
      promptBounceId = app.dock.bounce('critical');
    }
  } else if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.flashFrame(true);
  }
  closePromptNotification();
  if (Notification.isSupported()) {
    // The summary is already masked ("types 12 characters"), so it never holds typed text.
    promptNotification = new Notification({
      title: 'MQConduit needs an answer',
      body: `${promptSourceText(current.source)}: ${String(current.summary ?? '').slice(0, 200)}`
    });
    promptNotification.on('click', () => bringWindowToFront());
    promptNotification.show();
  }
}

ipcMain.on('app:show-about', (event) => {
  if (event.sender !== mainWindow?.webContents) return;

  const aboutOptions = {
    applicationName: 'MQConduit',
    applicationVersion: app.getVersion(),
    version: '',
    credits: 'Created by Nate Dreger\nGitHub: https://github.com/DregSoft/MQConduit',
    website: 'https://github.com/DregSoft/MQConduit'
  };

  if (process.platform === 'darwin') {
    app.setAboutPanelOptions(aboutOptions);
    app.showAboutPanel();
    return;
  }

  const detail = [
    `Version ${app.getVersion()}`,
    '',
    aboutOptions.credits,
    '',
    aboutOptions.website
  ].join('\n');

  dialog.showMessageBox({
    type: 'info',
    title: 'About MQConduit',
    message: 'MQConduit',
    detail,
    buttons: ['OK'],
    defaultId: 0,
    cancelId: 0,
    noLink: false
  });
});

ipcMain.handle('app:browse-coords-file', async (event, currentPath) => {
  if (event.sender !== mainWindow?.webContents) return null;
  const result = await dialog.showOpenDialog(mainWindow, {
    title: 'Select named coordinates file',
    defaultPath: typeof currentPath === 'string' && currentPath ? currentPath : undefined,
    properties: ['openFile'],
    filters: [{ name: 'JSON', extensions: ['json'] }, { name: 'All files', extensions: ['*'] }]
  });
  return result.canceled ? null : result.filePaths[0];
});

ipcMain.handle('app:choose-app', async (event, requested) => {
  if (event.sender !== mainWindow?.webContents) return null;
  const isMac = process.platform === 'darwin';
  const result = await dialog.showOpenDialog(mainWindow, {
    title: typeof requested === 'string' && requested ? `Choose the app to use for "${requested}"` : 'Choose an app',
    defaultPath: isMac ? '/Applications' : undefined,
    // On macOS an .app bundle is a folder, but the open dialog treats it as a single file to pick.
    properties: ['openFile'],
    filters: isMac
      ? [{ name: 'Applications', extensions: ['app'] }]
      : [{ name: 'Programs and shortcuts', extensions: ['exe', 'lnk'] }]
  });
  return result.canceled ? null : result.filePaths[0];
});

ipcMain.handle('app:copy-text', (event, text) => {
  if (event.sender !== mainWindow?.webContents || typeof text !== 'string') {
    throw new Error('Unable to copy error message');
  }
  clipboard.writeText(text);
});

ipcMain.handle('app:mosquitto-installed', (event) => {
  if (event.sender !== mainWindow?.webContents) return false;
  return isMosquittoInstalled();
});

ipcMain.handle('app:install-mosquitto', (event) => {
  if (event.sender !== mainWindow?.webContents) {
    throw new Error('Unable to install Mosquitto');
  }
  installMosquitto();
  return true;
});

function buildAppMenu() {
  const reconnectMenuItem = {
    label: 'Reconnect MQTT',
    accelerator: 'CmdOrCtrl+R',
    click: () => sendCommand('reconnect-mqtt')
  };
  const backendMenu = {
    label: 'Backend',
    submenu: [{
      label: 'Restart Backend',
      accelerator: 'CmdOrCtrl+Shift+R',
      click: () => restartBackend()
    }]
  };
  const setInterface = (name) => () => sendCommand('set-network-interface', { interface: name });
  const interfaceItems = networkInterfaces.map((item) => ({
    label: `${item.name} (${item.address})`,
    type: 'radio',
    checked: selectedInterface === item.name,
    click: setInterface(item.name)
  }));
  if (selectedInterface && selectedInterface !== '*' && !networkInterfaces.some((item) => item.name === selectedInterface)) {
    interfaceItems.push({ label: `${selectedInterface} (not available)`, type: 'radio', checked: true, click: setInterface(selectedInterface) });
  }
  const systemDefaultLabel = defaultInterface ? `System Default (${defaultInterface})` : 'System Default';
  const networkMenu = {
    label: 'Network',
    submenu: [
      { label: systemDefaultLabel, type: 'radio', checked: !selectedInterface, click: setInterface('') },
      { label: 'All Interfaces', type: 'radio', checked: selectedInterface === '*', click: setInterface('*') },
      ...interfaceItems,
      { type: 'separator' },
      { label: 'Rescan Interfaces', click: () => sendCommand('list-interfaces') }
    ]
  };
  const editMenu = { role: 'editMenu' };
  if (process.platform === 'darwin') {
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      {
        label: app.name,
        submenu: [
          { role: 'about' },
          { type: 'separator' },
          { role: 'services' },
          { type: 'separator' },
          { role: 'hide' },
          { role: 'hideOthers' },
          { role: 'unhide' },
          { type: 'separator' },
          { role: 'quit' }
        ]
      },
      editMenu,
      networkMenu,
      backendMenu,
      {
        label: 'MQTT',
        submenu: [reconnectMenuItem]
      },
      {
        role: 'help',
        submenu: [{
          label: 'MQConduit Help',
          click: () => {
            if (!mainWindow || mainWindow.isDestroyed()) return;
            mainWindow.show();
            mainWindow.focus();
            sendToRenderer('app:show-help');
          }
        }]
      }
    ]));
  } else if (process.platform === 'win32') {
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      {
        label: 'File',
        submenu: [{ role: 'quit' }]
      },
      editMenu,
      networkMenu,
      backendMenu,
      {
        label: 'MQTT',
        submenu: [reconnectMenuItem]
      },
      {
        role: 'help',
        submenu: [{
          label: 'MQConduit Help',
          click: () => {
            if (!mainWindow || mainWindow.isDestroyed()) return;
            mainWindow.show();
            mainWindow.focus();
            sendToRenderer('app:show-help');
          }
        }]
      }
    ]));
  }
}

let networkInterfaces = [];
let defaultInterface = null;
let selectedInterface = '';

app.whenReady().then(async () => {
  serveAppFiles();
  buildAppMenu();
  app.setAboutPanelOptions({
    applicationName: 'MQConduit',
    applicationVersion: app.getVersion(),
    version: '',
    credits: 'Created by Nate Dreger\nGitHub: https://github.com/DregSoft/MQConduit',
    website: 'https://github.com/DregSoft/MQConduit'
  });
  await offerMosquittoInstall();
  startBackend();
  createWindow();
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('before-quit', () => {
  if (backend && !backend.killed) {
    sendCommand('shutdown');
    const forceStop = setTimeout(() => backend.kill(), 1500);
    forceStop.unref();
  }
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});