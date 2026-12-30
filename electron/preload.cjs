const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('oscControl', {
  platform: process.platform,
  showAbout() {
    ipcRenderer.send('app:show-about');
  },
  rendererReady() {
    ipcRenderer.send('renderer:ready');
  },
  send(command, payload) {
    ipcRenderer.send('backend:command', { command, payload });
  },
  bringToFront() {
    ipcRenderer.send('app:bring-to-front');
  },
  restartBackend() {
    ipcRenderer.send('backend:restart');
  },
  copyText(text) {
    return ipcRenderer.invoke('app:copy-text', text);
  },
  isMosquittoInstalled() {
    return ipcRenderer.invoke('app:mosquitto-installed');
  },
  installMosquitto() {
    return ipcRenderer.invoke('app:install-mosquitto');
  },
  browseCoordsFile(currentPath) {
    return ipcRenderer.invoke('app:browse-coords-file', currentPath);
  },
  chooseApp(requested) {
    return ipcRenderer.invoke('app:choose-app', requested);
  },
  onEvent(callback) {
    const listener = (_event, payload) => callback(payload);
    ipcRenderer.on('backend:event', listener);
    return () => ipcRenderer.removeListener('backend:event', listener);
  },
  onBackendLog(callback) {
    const listener = (_event, payload) => callback(payload);
    ipcRenderer.on('backend:log', listener);
    return () => ipcRenderer.removeListener('backend:log', listener);
  },
  onShowHelp(callback) {
    const listener = () => callback();
    ipcRenderer.on('app:show-help', listener);
    return () => ipcRenderer.removeListener('app:show-help', listener);
  }
});