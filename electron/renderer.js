const activityList = document.querySelector('#activity-list');
const backendLogs = [];
const logList = document.querySelector('#log-list');
const logPanel = document.querySelector('#log-panel');
const backendLogTab = document.querySelector('#backend-log-tab');
const localMqttLogs = [];
const localMqttLogList = document.querySelector('#local-mqtt-log-list');
const localMqttLogPanel = document.querySelector('#local-mqtt-log-panel');
const localMqttLogTab = document.querySelector('#local-mqtt-log-tab');
const logTabs = [...document.querySelectorAll('.log-tab')];
const apiLogs = [];
const apiLogList = document.querySelector('#api-log-list');
const apiLogPanel = document.querySelector('#api-log-panel');
const apiLogTab = document.querySelector('#api-log-tab');
const apiToggle = document.querySelector('[name="api"]');
const helpTabs = [...document.querySelectorAll('.help-tab')];
var helpFindRefresh = null;
const maxLogLines = 2000;
const maxLocalMqttLogLines = 500;
let activeLogTab = 'backend';
let settings = null;
let toastTimer;
let oscStatusTimer = null;
let mqttMessageTimer = null;
let mqttConnected = false;
let mqttStatusText = 'Waiting for connection';

const fields = [...document.querySelectorAll('#settings-form [name]')];
const localMqttToggle = document.querySelector('[name="local_mqtt"]');
const remoteMqttToggle = document.querySelector('[name="mqtt"]');
const localMqttOptions = document.querySelector('#local-mqtt-options');
const mosquittoInstallControl = document.querySelector('#mosquitto-install-control');
const installMosquittoButton = document.querySelector('#install-mosquitto-button');
const themeButton = document.querySelector('#theme-button');
for (const node of document.querySelectorAll('[data-os]')) node.hidden = node.dataset.os !== window.oscControl.platform;
document.querySelector('#reconnect-shortcut').textContent = window.oscControl.platform === 'darwin' ? 'Cmd+R' : 'Ctrl+R';
document.querySelector('#restart-backend-shortcut').textContent = window.oscControl.platform === 'darwin' ? 'Cmd+Shift+R' : 'Ctrl+Shift+R';
mosquittoInstallControl.hidden = window.oscControl.platform !== 'darwin';

async function updateMosquittoInstallControl() {
  if (window.oscControl.platform !== 'darwin') return;
  const installed = await window.oscControl.isMosquittoInstalled();
  installMosquittoButton.disabled = installed;
  installMosquittoButton.textContent = installed ? 'Mosquitto installed' : 'Install Mosquitto';
}

installMosquittoButton.addEventListener('click', async () => {
  installMosquittoButton.disabled = true;
  try {
    await window.oscControl.installMosquitto();
    installMosquittoButton.textContent = 'Mosquitto installed';
    if (settings?.local_mqtt) window.oscControl.send('reconnect-mqtt', { restart_local_broker: true });
    showToast('Mosquitto installed');
  } catch (error) {
    installMosquittoButton.disabled = false;
    showToast(`Could not install Mosquitto: ${error.message}`);
  }
});

updateMosquittoInstallControl().catch((error) => showToast(`Could not check Mosquitto installation: ${error.message}`));

function updateOptionGroups() {
  for (const group of document.querySelectorAll('[data-depends-on]')) {
    group.hidden = !document.querySelector(`[name="${group.dataset.dependsOn}"]`).checked;
  }
  for (const warning of document.querySelectorAll('[data-warns]')) {
    warning.hidden = !document.querySelector(`[name="${warning.dataset.warns}"]`).checked;
  }
}

document.querySelector('#settings-form').addEventListener('change', updateOptionGroups);

function updateLocalMqttOptions() {
  updateOptionGroups();
  localMqttOptions.hidden = !localMqttToggle.checked;
  localMqttLogTab.hidden = !localMqttToggle.checked;
  if (!localMqttToggle.checked && activeLogTab === 'local-mqtt') {
    selectLogTab(backendLogTab);
  }
}

function updateApiLogTab() {
  apiLogTab.hidden = !apiToggle.checked;
  if (!apiToggle.checked && activeLogTab === 'api') {
    selectLogTab(backendLogTab);
  }
}

apiToggle.addEventListener('change', updateApiLogTab);

// The log panel fills the rest of the window, whatever sits above it (alert strip, tabs, title).
function fitLogPanels() {
  requestAnimationFrame(() => {
    for (const panel of document.querySelectorAll('.log-panel')) {
      if (panel.hidden || !panel.offsetParent) continue;
      const top = panel.getBoundingClientRect().top;
      panel.style.height = `${Math.max(220, Math.floor(window.innerHeight - top - 40))}px`;
    }
  });
}
window.addEventListener('resize', fitLogPanels);

// Log tools: new-line pill, errors-only filter, copy, and undoable clear.
const unseenLines = { backend: 0, 'local-mqtt': 0, api: 0 };
const newLinesPill = document.querySelector('#log-new-pill');

function updateNewLinesPill() {
  const count = unseenLines[activeLogTab] || 0;
  newLinesPill.hidden = count === 0;
  newLinesPill.textContent = `${count} new line${count === 1 ? '' : 's'}, jump to latest`;
}

function trackNewLine(key, panel, atTop) {
  if (atTop) {
    panel.scrollTop = 0;
    unseenLines[key] = 0;
  } else {
    unseenLines[key] += 1;
  }
  updateNewLinesPill();
}

function selectLogTab(selectedTab) {
  if (selectedTab.hidden) return;
  activeLogTab = selectedTab.dataset.logTab;
  for (const tab of logTabs) {
    const selected = tab === selectedTab;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    document.querySelector(`#${tab.getAttribute('aria-controls')}`).hidden = !selected;
  }
  updateNewLinesPill();
  fitLogPanels();
}

for (const tab of logTabs) {
  tab.addEventListener('click', () => selectLogTab(tab));
  tab.addEventListener('keydown', (event) => {
    const availableTabs = logTabs.filter((item) => !item.hidden);
    const currentIndex = availableTabs.indexOf(tab);
    let nextIndex;
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % availableTabs.length;
    else if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + availableTabs.length) % availableTabs.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = availableTabs.length - 1;
    else return;
    event.preventDefault();
    availableTabs[nextIndex].focus();
    selectLogTab(availableTabs[nextIndex]);
  });
}

selectLogTab(backendLogTab);

function selectHelpTab(selectedTab) {
  for (const tab of helpTabs) {
    const selected = tab === selectedTab;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    document.querySelector(`#${tab.getAttribute('aria-controls')}`).hidden = !selected;
  }
  if (typeof helpFindRefresh === 'function') helpFindRefresh();
}

for (const tab of helpTabs) {
  tab.addEventListener('click', () => selectHelpTab(tab));
  tab.addEventListener('keydown', (event) => {
    let nextIndex;
    const currentIndex = helpTabs.indexOf(tab);
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % helpTabs.length;
    else if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + helpTabs.length) % helpTabs.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = helpTabs.length - 1;
    else return;
    event.preventDefault();
    helpTabs[nextIndex].focus();
    selectHelpTab(helpTabs[nextIndex]);
  });
}

selectHelpTab(helpTabs[0]);

localMqttToggle.addEventListener('change', () => {
  if (localMqttToggle.checked && remoteMqttToggle.checked) {
    remoteMqttToggle.checked = false;
    showToast('Remote MQTT turned off. The local broker replaces it.');
  }
  updateLocalMqttOptions();
});

remoteMqttToggle.addEventListener('change', () => {
  if (remoteMqttToggle.checked && localMqttToggle.checked) {
    localMqttToggle.checked = false;
    showToast('Local MQTT turned off. The remote broker replaces it.');
  }
  updateLocalMqttOptions();
});

const themeNames = { system: 'System', light: 'Light', dark: 'Dark' };
const themeOrder = ['system', 'light', 'dark'];
const themeMenu = document.querySelector('#theme-menu');
const themeHoldMs = 400;
let currentTheme = 'system';
let themeHoldTimer = null;
let themeMenuOpenedByHold = false;
let themeSuppressClick = false;

function applyTheme(theme) {
  currentTheme = theme;
  document.documentElement.dataset.theme = theme;
  const next = themeNames[themeOrder[(themeOrder.indexOf(theme) + 1) % themeOrder.length]];
  const label = `Theme: ${themeNames[theme]}. Click for ${next}, or hold for all themes.`;
  themeButton.dataset.tip = `Theme: ${themeNames[theme]} (hold for menu)`;
  themeButton.setAttribute('aria-label', label);
  for (const item of themeMenu.querySelectorAll('[data-theme-choice]')) {
    item.setAttribute('aria-checked', String(item.dataset.themeChoice === theme));
  }
}

function chooseTheme(theme) {
  applyTheme(theme);
  showToast(`Theme: ${themeNames[theme]}`);
  try {
    localStorage.setItem('mqconduit-theme', theme);
  } catch {}
}

function openThemeMenu() {
  const rect = themeButton.getBoundingClientRect();
  themeMenu.style.left = `${rect.right + 8}px`;
  themeMenu.style.bottom = `${window.innerHeight - rect.bottom}px`;
  themeMenu.hidden = false;
  themeButton.setAttribute('aria-expanded', 'true');
}

function closeThemeMenu({ restoreFocus = false } = {}) {
  if (themeMenu.hidden) return;
  themeMenu.hidden = true;
  themeMenuOpenedByHold = false;
  themeButton.setAttribute('aria-expanded', 'false');
  if (restoreFocus) themeButton.focus();
}

let savedTheme = 'system';
try {
  savedTheme = localStorage.getItem('mqconduit-theme') || 'system';
} catch {}
applyTheme(themeOrder.includes(savedTheme) ? savedTheme : 'system');

// A quick click cycles System, Light, Dark. Holding the button opens a menu of all three.
themeButton.addEventListener('pointerdown', (event) => {
  if (event.button !== 0) return;
  themeSuppressClick = false;
  clearTimeout(themeHoldTimer);
  themeHoldTimer = setTimeout(() => {
    themeHoldTimer = null;
    themeSuppressClick = true;
    themeMenuOpenedByHold = true;
    openThemeMenu();
  }, themeHoldMs);
});
for (const cancelEvent of ['pointerleave', 'pointercancel']) {
  themeButton.addEventListener(cancelEvent, () => {
    clearTimeout(themeHoldTimer);
    themeHoldTimer = null;
  });
}
document.addEventListener('pointerup', (event) => {
  clearTimeout(themeHoldTimer);
  themeHoldTimer = null;
  if (!themeMenuOpenedByHold) return;
  // Releasing over an item after a hold picks it; releasing elsewhere leaves the menu open.
  themeMenuOpenedByHold = false;
  const item = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-theme-choice]');
  if (item) {
    chooseTheme(item.dataset.themeChoice);
    closeThemeMenu();
  }
});
themeButton.addEventListener('click', () => {
  if (themeSuppressClick) {
    themeSuppressClick = false;
    return;
  }
  if (!themeMenu.hidden) {
    closeThemeMenu();
    return;
  }
  chooseTheme(themeOrder[(themeOrder.indexOf(currentTheme) + 1) % themeOrder.length]);
});
// Keyboard and right-click ways to reach the menu, since holding is a pointer gesture.
themeButton.addEventListener('contextmenu', (event) => {
  event.preventDefault();
  clearTimeout(themeHoldTimer);
  openThemeMenu();
});
themeButton.addEventListener('keydown', (event) => {
  if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
    event.preventDefault();
    openThemeMenu();
    themeMenu.querySelector(`[data-theme-choice="${currentTheme}"]`).focus();
  }
});
themeMenu.addEventListener('click', (event) => {
  const item = event.target.closest('[data-theme-choice]');
  if (!item) return;
  chooseTheme(item.dataset.themeChoice);
  closeThemeMenu({ restoreFocus: true });
});
themeMenu.addEventListener('keydown', (event) => {
  const items = [...themeMenu.querySelectorAll('[data-theme-choice]')];
  const index = items.indexOf(document.activeElement);
  if (event.key === 'Escape') {
    event.preventDefault();
    closeThemeMenu({ restoreFocus: true });
  } else if (event.key === 'ArrowDown') {
    event.preventDefault();
    items[(index + 1) % items.length].focus();
  } else if (event.key === 'ArrowUp') {
    event.preventDefault();
    items[(index - 1 + items.length) % items.length].focus();
  } else if (event.key === 'Tab') {
    closeThemeMenu();
  }
});
document.addEventListener('pointerdown', (event) => {
  if (!themeMenu.hidden && !themeMenu.contains(event.target) && !themeButton.contains(event.target)) closeThemeMenu();
});
window.addEventListener('blur', () => closeThemeMenu());
window.addEventListener('resize', () => closeThemeMenu());

function showToast(message) {
  const toast = document.querySelector('#toast');
  toast.textContent = message;
  toast.classList.add('visible');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('visible'), 5000);
}

const alertStrip = document.querySelector('#alert-strip');
const alertText = document.querySelector('#alert-text');
const alertRestart = document.querySelector('#alert-restart');
let alertKind = null;

const alertGoto = document.querySelector('#alert-goto');
let alertGotoField = null;

function showAlert(message, kind = 'error', gotoField = null) {
  if (alertKind === 'backend' && kind !== 'backend') return;
  alertKind = kind;
  alertText.textContent = message;
  alertRestart.hidden = kind !== 'backend';
  alertGotoField = gotoField;
  alertGoto.hidden = !gotoField;
  alertStrip.hidden = false;
  fitLogPanels();
}

function hideAlert(kind) {
  if (kind && alertKind !== kind) return;
  alertKind = null;
  alertStrip.hidden = true;
  fitLogPanels();
}

document.querySelector('#alert-dismiss').addEventListener('click', () => hideAlert());

// App name matches: when an action names an app that isn't found, the backend suggests the closest app
// (or none). The strip stays until the user decides, since they may not be at this computer when it appears.
const matchStrip = document.querySelector('#match-strip');
const matchText = document.querySelector('#match-text');
const matchUse = document.querySelector('#match-use');
const pendingMatches = [];

function showNextMatch() {
  const match = pendingMatches[0];
  if (!match) {
    matchStrip.hidden = true;
    fitLogPanels();
    return;
  }
  const name = (text) => {
    const strong = document.createElement('strong');
    strong.textContent = text;
    return strong;
  };
  if (match.name) {
    matchText.replaceChildren('No app named ', name(match.requested), ' was found on this computer. Did you mean ', name(match.name), '?');
    matchUse.textContent = `Use ${match.name}`;
    matchUse.hidden = false;
  } else {
    matchText.replaceChildren('No app named ', name(match.requested), ' was found on this computer. Choose the app to use for it.');
    matchUse.hidden = true;
  }
  matchStrip.hidden = false;
  fitLogPanels();
}

function addMatchSuggestion(event) {
  // One prompt per name: a newer suggestion for the same name replaces the older one.
  const index = pendingMatches.findIndex((match) => match.requested.toLowerCase() === event.requested.toLowerCase());
  const match = { requested: event.requested, name: event.name || null };
  if (index >= 0) pendingMatches[index] = match;
  else pendingMatches.push(match);
  showNextMatch();
}

function finishMatch() {
  pendingMatches.shift();
  showNextMatch();
}

// runPending: also run the action that failed for this name (from the "Did you mean" strip, not Settings).
async function chooseAppFor(requested, runPending = false) {
  const path = await window.oscControl.chooseApp(requested);
  if (!path) return false;
  window.oscControl.send('choose-app-match', { requested, path, run_pending: runPending });
  return true;
}

matchUse.addEventListener('click', () => {
  const match = pendingMatches[0];
  if (!match) return;
  window.oscControl.send('accept-app-match', { requested: match.requested, run_pending: true });
  finishMatch();
});
document.querySelector('#match-choose').addEventListener('click', async () => {
  const match = pendingMatches[0];
  if (match && await chooseAppFor(match.requested, true)) finishMatch();
});
document.querySelector('#match-dismiss').addEventListener('click', () => {
  const match = pendingMatches[0];
  if (match) window.oscControl.send('dismiss-app-match', { requested: match.requested });
  finishMatch();
});

// Permission prompts. The backend holds the list and the window only shows it. One question is shown at a time,
// as a strip under the top bar on every screen. The backend sends the list when it changes, so the seconds left are
// counted down here. All text from the backend goes in with textContent, never as HTML.
const permissionStrip = document.querySelector('#permission-strip');
const permissionSentence = document.querySelector('#permission-sentence');
const permissionRisk = document.querySelector('#permission-risk');
const permissionRepeat = document.querySelector('#permission-repeat');
const permissionMore = document.querySelector('#permission-more');
const permissionTimer = document.querySelector('#permission-timer');
const permissionUnknown = document.querySelector('#permission-unknown');
const permissionReveal = document.querySelector('#permission-reveal');
const permissionRevealButton = document.querySelector('#permission-reveal-button');
const permissionSecret = document.querySelector('#permission-secret');
const permissionError = document.querySelector('#permission-error');
const permissionOnce = document.querySelector('#permission-once');
const permissionTrust = document.querySelector('#permission-trust');
const permissionTrustButton = document.querySelector('#permission-trust-button');
const permissionMenus = [
  { wrap: document.querySelector('#permission-allow-wrap'), button: document.querySelector('#permission-allow-button'), menu: document.querySelector('#permission-allow-menu') },
  { wrap: document.querySelector('#permission-block-wrap'), button: document.querySelector('#permission-block-button'), menu: document.querySelector('#permission-block-menu') }
];
const [allowMenu, blockMenu] = permissionMenus;
let shownPrompt = null;          // the prompt on screen (its id, choices and so on)
let promptDeadline = 0;          // when the shown prompt runs out, by this window's clock
let promptAnswering = null;      // { id, timer } while an answer is on its way
let promptRevealed = false;      // the person asked to see the hidden text
let promptFocusReturn = null;    // where focus was before the strip first took it
let promptKeepFocus = false;     // an answer was just given from inside the strip

const sourceKinds = { OSC: 'OSC', API: 'API' };
const typeNames = {
  app: 'app actions (open, show, hide)', quit: 'quit actions', click: 'clicks', key: 'single key presses',
  combo: 'key combinations', text: 'typed text', script: 'scripts', other: 'unrecognised commands'
};

// Source keys look like 'OSC:192.0.2.20', 'API:...', 'MQTT' or 'unknown'. IPv6 addresses contain colons, so split on the first one only.
function describeSource(key) {
  const text = String(key ?? '');
  const colon = text.indexOf(':');
  const kind = colon < 0 ? text : text.slice(0, colon);
  const address = colon < 0 ? '' : text.slice(colon + 1);
  if (sourceKinds[kind] && address) {
    const host = peerHosts[address];
    return { who: host ? `${host} (${address})` : address, via: kind, short: host || address };
  }
  if (kind === 'MQTT') return { who: 'the MQTT broker (any device on it)', via: '', short: 'MQTT' };
  return { who: 'an unknown sender', via: '', short: 'an unknown sender' };
}

function sourceText(key) {
  const { who, via } = describeSource(key);
  return via ? `${who} via ${via}` : who;
}

function capitalFirst(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// "presses Cmd+S in Safari" -> "press Cmd+S in Safari" (every summary starts with one of: presses, types, clicks, opens, quits, hides, runs)
function bareVerb(summary) {
  const text = String(summary ?? '');
  const space = text.indexOf(' ');
  const word = space < 0 ? text : text.slice(0, space);
  const rest = space < 0 ? '' : text.slice(space);
  if (/sses$/.test(word)) return word.slice(0, -2) + rest;
  if (/s$/.test(word)) return word.slice(0, -1) + rest;
  return text;
}

const keyboardTypes = ['key', 'combo', 'text', 'click'];

function promptSentence(prompt) {
  let what = bareVerb(prompt.summary).replace(', then hides ', ', then hide ');
  if (keyboardTypes.includes(prompt.type) && !prompt.app) what += ' in an app that could not be identified';
  const source = describeSource(prompt.source);
  const lead = sourceText(prompt.source);
  // a host name or address starts the sentence as it is; only the plain-words forms get a capital
  return `${source.via ? lead : capitalFirst(lead)} wants to ${what}.`;
}

// What each choice covers, matched to what the backend's rule check really does (modules/permissions.py find_rule).
function choiceText(choice, prompt) {
  const who = describeSource(prompt.source).short;
  const kind = typeNames[prompt.type] || 'actions of this kind';
  switch (choice) {
    case 'once':
      return { title: 'Allow once', hint: 'Run this one now. Nothing is saved.' };
    case 'action':
      return {
        title: 'Always allow this exact action',
        hint: prompt.type === 'script'
          ? `This script only, whatever it is given, when it comes from ${who}.`
          : `Only this same action${prompt.app ? ` in ${prompt.app}` : ''}, when it comes from ${who}.`
      };
    case 'type_app':
      return { title: `Always allow ${kind} in ${prompt.app}`, hint: `All ${kind} in ${prompt.app}, but only from ${who}.` };
    case 'type':
      return { title: `Always allow ${kind}, in any app`, hint: `Every one of them from ${who}, whichever app they go to.` };
    case 'everything':
      return { title: 'Always allow everything from this sender', hint: `Open, quit, click, key and type actions from ${who}. Scripts and unrecognised commands are still asked about.` };
    case 'block_once':
      return { title: 'Block this time', hint: 'Drop this one. Nothing is saved.' };
    case 'block_always':
      return { title: `Always block ${kind} from this sender`, hint: `Blocks every one of them from ${who}, in any app. A block rule wins over an allow rule.` };
    default:
      return { title: choice, hint: '' };
  }
}

function setPermissionMenuItems(entry, choices, prompt) {
  const previous = entry.menu.contains(document.activeElement) ? document.activeElement.dataset.choice : null;
  entry.menu.replaceChildren(...choices.map((choice) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'theme-menu-item permission-menu-item';
    item.setAttribute('role', 'menuitem');
    item.dataset.choice = choice;
    const text = choiceText(choice, prompt);
    const title = document.createElement('span');
    title.className = 'permission-menu-title';
    title.textContent = text.title;
    const hint = document.createElement('span');
    hint.className = 'permission-menu-hint';
    hint.textContent = text.hint;
    item.append(title, hint);
    return item;
  }));
  if (previous) entry.menu.querySelector(`[data-choice="${previous}"]`)?.focus();
  entry.wrap.hidden = choices.length === 0;
}

function openPermissionMenu(entry, which = 'first') {
  for (const other of permissionMenus) if (other !== entry) closePermissionMenu(other);
  const items = [...entry.menu.querySelectorAll('[data-choice]')];
  if (!items.length) return;
  entry.menu.classList.remove('align-right');
  entry.menu.hidden = false;
  entry.button.setAttribute('aria-expanded', 'true');
  if (entry.menu.getBoundingClientRect().right > window.innerWidth - 12) entry.menu.classList.add('align-right');
  (which === 'last' ? items[items.length - 1] : items[0]).focus();
}

function closePermissionMenu(entry, { restoreFocus = false } = {}) {
  if (entry.menu.hidden) return;
  entry.menu.hidden = true;
  entry.button.setAttribute('aria-expanded', 'false');
  if (restoreFocus) entry.button.focus();
}

function closePermissionMenus() {
  for (const entry of permissionMenus) closePermissionMenu(entry);
}

for (const entry of permissionMenus) {
  entry.button.addEventListener('click', () => {
    if (entry.menu.hidden) openPermissionMenu(entry);
    else closePermissionMenu(entry, { restoreFocus: true });
  });
  entry.button.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      openPermissionMenu(entry, event.key === 'ArrowUp' ? 'last' : 'first');
    }
  });
  entry.menu.addEventListener('click', (event) => {
    const item = event.target.closest('[data-choice]');
    if (!item) return;
    closePermissionMenu(entry);
    answerPrompt(item.dataset.choice);
  });
  entry.menu.addEventListener('keydown', (event) => {
    const items = [...entry.menu.querySelectorAll('[data-choice]')];
    const index = items.indexOf(document.activeElement);
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();   // closes the menu only; it must not also block the prompt
      closePermissionMenu(entry, { restoreFocus: true });
    } else if (event.key === 'ArrowDown') {
      event.preventDefault();
      items[(index + 1) % items.length].focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      items[(index - 1 + items.length) % items.length].focus();
    } else if (event.key === 'Home') {
      event.preventDefault();
      items[0].focus();
    } else if (event.key === 'End') {
      event.preventDefault();
      items[items.length - 1].focus();
    } else if (event.key === 'Tab') {
      closePermissionMenu(entry);
    }
  });
}
document.addEventListener('pointerdown', (event) => {
  for (const entry of permissionMenus) {
    if (!entry.menu.hidden && !entry.wrap.contains(event.target)) closePermissionMenu(entry);
  }
});
window.addEventListener('blur', closePermissionMenus);
window.addEventListener('resize', closePermissionMenus);

// Escape inside the strip means "Block this time", unless a menu is open (the menu handles its own Escape).
permissionStrip.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape' || event.defaultPrevented) return;
  event.preventDefault();
  event.stopPropagation();
  const open = permissionMenus.find((entry) => !entry.menu.hidden);
  if (open) closePermissionMenu(open, { restoreFocus: true });
  else answerPrompt('block_once');
});

// A refusal comes back in plain words. The prompt stays usable.
function refusalText(reason) {
  const text = String(reason ?? '');
  if (/too soon after the prompt/.test(text)) return 'That came too quickly after the question appeared. MQConduit ignores very fast clicks so a stray one cannot answer for you. Try again.';
  if (/too soon after MQConduit/.test(text)) return 'MQConduit was just clicking or typing itself, so it ignored that answer. Try again in a moment.';
  if (/not offered/.test(text)) return 'That choice is not available for this question.';
  if (/not the current|no such prompt/.test(text)) return 'That question is no longer waiting. It may have expired or been answered.';
  return text ? capitalFirst(text) : 'The answer was not accepted. Try again.';
}

function answerPrompt(choice) {
  const prompt = shownPrompt;
  if (!prompt || promptAnswering || !prompt.choices.includes(choice)) return;
  closePermissionMenus();
  promptKeepFocus = permissionStrip.contains(document.activeElement);
  permissionError.textContent = '';
  const answering = { id: prompt.id, timer: setTimeout(() => {
    // no reply: do not leave the buttons stuck
    if (promptAnswering === answering) promptAnswering = null;
  }, 4000) };
  promptAnswering = answering;
  window.oscControl.send('permission-answer', { id: prompt.id, choice });
}

function handleAnswerResult(event) {
  if (!promptAnswering || promptAnswering.id !== event.id) return;
  clearTimeout(promptAnswering.timer);
  promptAnswering = null;
  if (event.ok) {
    permissionError.textContent = '';
    return;
  }
  promptKeepFocus = false;
  if (shownPrompt && shownPrompt.id === event.id) {
    permissionError.textContent = refusalText(event.reason);
    if (/not the current|no such prompt/.test(String(event.reason))) window.oscControl.send('get-permission-prompts');
  }
}

permissionOnce.addEventListener('click', () => answerPrompt('once'));
permissionTrustButton.addEventListener('click', () => answerPrompt('everything'));

permissionRevealButton.addEventListener('click', () => {
  if (!shownPrompt) return;
  if (promptRevealed) {
    hidePromptSecret();
    return;
  }
  promptRevealed = true;
  permissionRevealButton.textContent = 'Hide';
  permissionRevealButton.setAttribute('aria-expanded', 'true');
  window.oscControl.send('reveal-permission-text', { id: shownPrompt.id });   // asked for only now
});

function hidePromptSecret() {
  promptRevealed = false;
  permissionSecret.textContent = '';
  permissionSecret.hidden = true;
  permissionRevealButton.textContent = 'Show';
  permissionRevealButton.setAttribute('aria-expanded', 'false');
}

function showPromptSecret(event) {
  if (!promptRevealed || !shownPrompt || shownPrompt.id !== event.id) return;
  permissionSecret.textContent = typeof event.text === 'string' ? event.text : 'This is no longer available.';
  permissionSecret.hidden = false;
}

function typingInField() {
  const active = document.activeElement;
  return Boolean(active && (active.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName)));
}

function updatePromptTimer() {
  if (!shownPrompt) return;
  const left = Math.max(0, Math.ceil((promptDeadline - Date.now()) / 1000));
  permissionTimer.textContent = `${left} s left`;
}
setInterval(updatePromptTimer, 250);

function unknownTargetText(prompt) {
  if (prompt.target_known !== false) return '';
  const trust = prompt.choices.includes('everything')
    ? ' If you trust everything from this sender, later ones like it will run.'
    : '';
  return `MQConduit cannot tell which app this would go to, so this one will not run even if you allow it.${trust}`;
}

// Only the words change (a host name arrived): the seconds left and keyboard position stay as they are.
function refreshPromptNames() {
  if (!shownPrompt) return;
  permissionSentence.textContent = promptSentence(shownPrompt);
  const direct = shownPrompt.first_from_source && shownPrompt.choices.includes('everything');
  if (allowMenu.menu.hidden) setPermissionMenuItems(allowMenu, shownPrompt.choices.filter((choice) => !['once', 'block_once', 'block_always'].includes(choice) && !(direct && choice === 'everything')), shownPrompt);
  if (blockMenu.menu.hidden) setPermissionMenuItems(blockMenu, shownPrompt.choices.filter((choice) => choice === 'block_once' || choice === 'block_always'), shownPrompt);
}

function showPermissionPrompts(prompts) {
  const list = Array.isArray(prompts) ? prompts : [];
  const prompt = list.find((item) => item.current) || list[0] || null;
  if (!prompt) {
    hidePermissionStrip();
    return;
  }
  const isNew = !shownPrompt || shownPrompt.id !== prompt.id;
  if (isNew) {
    closePermissionMenus();
    hidePromptSecret();
    permissionError.textContent = '';
    if (promptAnswering && promptAnswering.id !== prompt.id) {
      clearTimeout(promptAnswering.timer);
      promptAnswering = null;
    }
    if (permissionStrip.hidden && document.hasFocus() && document.activeElement !== document.body && !permissionStrip.contains(document.activeElement)) promptFocusReturn = document.activeElement;
  }
  const choicesChanged = isNew || shownPrompt.choices.join() !== prompt.choices.join() || shownPrompt.app !== prompt.app
    || shownPrompt.source !== prompt.source || shownPrompt.type !== prompt.type;
  shownPrompt = prompt;
  promptDeadline = Date.now() + (Number(prompt.seconds_left) || 0) * 1000;
  // Fill in place, so a repeat of the list does not lose the keyboard position or close an open menu.
  const sentence = promptSentence(prompt);
  if (permissionSentence.textContent !== sentence) permissionSentence.textContent = sentence;
  permissionRisk.textContent = `${prompt.risk} risk`;
  permissionRepeat.hidden = !(prompt.count > 1);
  permissionRepeat.textContent = prompt.count > 1 ? `x${prompt.count}` : '';
  permissionMore.hidden = !(prompt.waiting > 0);
  permissionMore.textContent = prompt.waiting > 0 ? `${prompt.waiting} more waiting` : '';
  const unknown = unknownTargetText(prompt);
  permissionUnknown.hidden = !unknown;
  if (permissionUnknown.textContent !== unknown) permissionUnknown.textContent = unknown;
  permissionReveal.hidden = !prompt.can_reveal;
  permissionRevealButton.setAttribute('aria-label', prompt.type === 'script' ? 'Show or hide the script arguments' : 'Show or hide the typed text');
  const choices = prompt.choices;
  permissionOnce.hidden = !choices.includes('once');
  const direct = prompt.first_from_source && choices.includes('everything');
  permissionTrust.hidden = !direct;
  if (choicesChanged) {
    setPermissionMenuItems(allowMenu, choices.filter((choice) => !['once', 'block_once', 'block_always'].includes(choice) && !(direct && choice === 'everything')), prompt);
    setPermissionMenuItems(blockMenu, choices.filter((choice) => choice === 'block_once' || choice === 'block_always'), prompt);
    if (allowMenu.menu.hidden === false && !allowMenu.menu.children.length) closePermissionMenu(allowMenu);
  }
  const wasHidden = permissionStrip.hidden;
  permissionStrip.hidden = false;
  updatePromptTimer();
  if (wasHidden) fitLogPanels();
  if (isNew && document.hasFocus() && (promptKeepFocus || !typingInField())) permissionOnce.focus();
  promptKeepFocus = false;
}

function hidePermissionStrip() {
  const hadFocus = permissionStrip.contains(document.activeElement) || promptKeepFocus;
  closePermissionMenus();
  hidePromptSecret();            // typed text leaves the page as soon as its prompt goes
  permissionError.textContent = '';
  if (promptAnswering) clearTimeout(promptAnswering.timer);
  promptAnswering = null;
  shownPrompt = null;
  promptKeepFocus = false;
  if (permissionStrip.hidden) return;
  permissionStrip.hidden = true;
  fitLogPanels();
  const back = promptFocusReturn && promptFocusReturn.isConnected && !promptFocusReturn.closest('[hidden]') ? promptFocusReturn : null;
  promptFocusReturn = null;
  if (hadFocus && document.hasFocus()) (back || document.querySelector('.rail-button.active'))?.focus();
}

// Saved rules and the mode, shown in Settings. They save straight away through their own commands, and the controls
// have no name attribute, so Settings never sees them as changes and Save settings never sends them.
const ruleList = document.querySelector('#rule-list');
const permissionMode = document.querySelector('#permission-mode');
let permissionRules = [];

function renderPermissionRules() {
  if (!ruleList) return;
  if (!permissionRules.length) {
    const empty = document.createElement('li');
    empty.className = 'alias-empty';
    empty.textContent = 'No saved rules yet. Choose an Allow or Block option when MQConduit asks.';
    ruleList.replaceChildren(empty);
    return;
  }
  ruleList.replaceChildren(...permissionRules.map((rule) => {
    const row = document.createElement('li');
    row.className = 'alias-row';
    const effect = document.createElement('span');
    effect.className = 'rule-effect';
    effect.textContent = rule.effect === 'block' ? 'Block' : 'Allow';
    const body = document.createElement('span');
    body.className = 'rule-body';
    const label = document.createElement('span');
    label.textContent = rule.label;
    const from = document.createElement('small');
    from.textContent = `From ${sourceText(rule.source)}`;
    body.append(label, from);
    if (rule.needs_approval) {
      const note = document.createElement('small');
      note.className = 'rule-warning';
      note.textContent = `Needs a new approval: the app match for "${rule.requested ?? ''}" has changed, so this rule is not used and you will be asked again. Remove it, or answer the next question.`;
      body.append(note);
    }
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'quiet-button';
    remove.textContent = 'Remove';
    remove.setAttribute('aria-label', `Remove the rule for ${rule.label} from ${sourceText(rule.source)}`);
    remove.addEventListener('click', () => {
      removedRuleIndex = permissionRules.indexOf(rule);
      window.oscControl.send('remove-permission-rule', { id: rule.id });
    });
    row.append(effect, body, remove);
    return row;
  }));
}

let removedRuleIndex = -1;

function showPermissionRules(event) {
  permissionRules = Array.isArray(event.rules) ? event.rules : [];
  if (permissionMode && ['ask', 'allow', 'block'].includes(event.mode) && permissionMode.value !== event.mode) permissionMode.value = event.mode;
  updatePermissionModeWarning();
  renderPermissionRules();
  if (removedRuleIndex >= 0) {
    // the clicked row is gone: keep keyboard focus in the list
    const buttons = ruleList.querySelectorAll('button');
    (buttons[Math.min(removedRuleIndex, buttons.length - 1)] || permissionMode)?.focus();
    removedRuleIndex = -1;
  }
}

function updatePermissionModeWarning() {
  const warning = document.querySelector('#permission-mode-warning');
  if (warning && permissionMode) warning.hidden = permissionMode.value !== 'allow';
}

permissionMode?.addEventListener('change', () => {
  updatePermissionModeWarning();
  window.oscControl.send('set-permission-mode', { mode: permissionMode.value });
});

function requestPermissionState() {
  window.oscControl.send('get-permission-prompts');
  window.oscControl.send('get-permission-rules');
}

function showAppAliases(aliases) {
  const list = document.querySelector('#alias-list');
  if (!list) return;
  if (!aliases.length) {
    const empty = document.createElement('li');
    empty.className = 'alias-empty';
    empty.textContent = 'No saved matches yet.';
    list.replaceChildren(empty);
    return;
  }
  list.replaceChildren(...aliases.map((alias) => {
    const row = document.createElement('li');
    row.className = 'alias-row';
    const requested = document.createElement('code');
    requested.textContent = alias.requested;
    const arrow = document.createElement('span');
    arrow.className = 'alias-arrow';
    arrow.setAttribute('aria-label', 'uses');
    arrow.textContent = '→';
    const target = document.createElement('span');
    target.textContent = alias.name;
    if (alias.path) target.title = alias.path;
    const actions = document.createElement('span');
    actions.className = 'field-row';
    const change = document.createElement('button');
    change.type = 'button';
    change.className = 'quiet-button';
    change.textContent = 'Change…';
    change.addEventListener('click', () => chooseAppFor(alias.requested));
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'quiet-button';
    remove.textContent = 'Remove';
    remove.setAttribute('aria-label', `Remove the saved match for ${alias.requested}`);
    remove.addEventListener('click', () => window.oscControl.send('remove-app-alias', { requested: alias.requested }));
    actions.append(change, remove);
    row.append(requested, arrow, target, actions);
    return row;
  }));
}
alertGoto.addEventListener('click', () => {
  if (!alertGotoField) return;
  showView('settings');
  const input = document.querySelector(`[name="${alertGotoField}"]`);
  if (!input) return;
  input.scrollIntoView({ block: 'center' });
  input.focus();
});
alertRestart.addEventListener('click', () => {
  window.oscControl.restartBackend();
  document.querySelector('#backend-state').textContent = 'Starting backend';
  hideAlert('backend');
});

document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape') return;
  const open = document.activeElement?.closest?.('.error-row');
  if (open) document.activeElement.blur();
  else if (!alertStrip.hidden && alertKind !== 'backend') hideAlert();
});

// Longer than a 5-second heartbeat plus network jitter, so a steady ping never flashes "5s ago".
const justNowMs = 6000;

function relativeAge(date) {
  const elapsed = Math.max(0, Date.now() - date);
  if (elapsed < justNowMs) return 'just now';
  const seconds = Math.round(elapsed / 1000);
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s ago`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m ago`;
}

let lastActionAt = null;
let lastActionSource = '';
let lastIncomingSource = '';
function refreshActionAge() {
  if (!lastActionAt) return;
  const via = lastActionSource ? `${lastActionSource} · ` : '';
  document.querySelector('#command-time').textContent = `${via}${lastActionAt.toLocaleTimeString([], { hour12: false })} · ${relativeAge(lastActionAt)}`;
}
setInterval(refreshActionAge, 1000);

// Errors from the backend's error queue that are not about running an action
// (listeners, MQTT, OSC auth, config) leave the Last Action tile alone.
const nonActionErrorPattern = /^(Could not start|Rejected OSC packet|Could not validate OSC password|Could not send OSC reply|MQTT|Could not connect to MQTT|Unable to connect to MQTT|Could not publish MQTT|Received (an empty )?MQTT|Saved passwords|Config file not found|Named coordinates file not found|Could not open config|Problem (loading|opening) config)/i;

function isActionError(message) {
  const text = String(message ?? '').trim();
  return Boolean(text) && !nonActionErrorPattern.test(text);
}

function showActionError(message) {
  const status = document.querySelector('#command-status');
  const link = document.createElement('button');
  link.className = 'text-link';
  link.type = 'button';
  link.dataset.goView = 'log';
  link.textContent = 'See Log';
  status.replaceChildren('Backend error · ', link);
  status.title = String(message).trim();
  document.querySelector('.command-panel').classList.add('action-error');
  document.querySelector('#command-light').classList.remove('active');
  document.querySelector('#command-light').classList.add('failed');
  document.querySelector('#command-light-text').textContent = 'Failed';
  lastActionAt = new Date();
  lastActionSource = lastIncomingSource;
  refreshActionAge();
  if (!document.hasFocus()) {
    showView('overview');
    window.oscControl.bringToFront();
  }
}

function clearActionError() {
  document.querySelector('#command-status').title = '';
  document.querySelector('.command-panel').classList.remove('action-error');
  document.querySelector('#command-light').classList.remove('failed');
}

function currentTimestamp() {
  const epochMilliseconds = performance.timeOrigin + performance.now();
  const wholeMilliseconds = Math.floor(epochMilliseconds);
  const date = new Date(wholeMilliseconds);
  const time = date.toLocaleTimeString([], { hour12: false });
  const fractionalSecond = date.getMilliseconds() + (epochMilliseconds - wholeMilliseconds);
  const fractionalDigits = String(Math.floor(fractionalSecond * 10)).padStart(4, '0');
  return `${time}.${fractionalDigits}`;
}

function setStatus(source, message, active = true, updateCommandTime = true) {
  const nodes = {
    OSC: ['#osc-status', '#osc-light'],
    API: ['#api-status', '#api-light'],
    MQTT: ['#mqtt-status', '#mqtt-light'],
    Action: ['#command-status', '#command-light']
  };
  const target = nodes[source];
  if (!target) return;
  const isListenerFailure = (source === 'OSC' || source === 'API') && message.startsWith('Could not start');
  const isFailure = isListenerFailure || (source === 'MQTT' && (message === 'Unable to connect to MQTT broker' || message === 'Connection failed'));
  const isDisconnected = source === 'MQTT' && (message === 'MQTT disconnected' || message === 'Disconnected' || message === 'Connection lost');
  if (source === 'MQTT') {
    if (message === 'MQTT connected') mqttConnected = true;
    else if (message === 'Connecting to MQTT broker...' || isFailure || isDisconnected) mqttConnected = false;
  }
  const displayMessage = source === 'MQTT' && message === 'Connecting to MQTT broker...'
    ? 'Connecting to broker...'
    : source === 'MQTT' && isFailure
      ? 'Connection failed'
      : source === 'MQTT' && message === 'MQTT disconnected'
        ? 'Disconnected'
    : source === 'MQTT' && mqttConnected
      ? 'Listening for MQTT'
      : message;
  if (source === 'MQTT') mqttStatusText = displayMessage;
  document.querySelector(target[0]).textContent = displayMessage;
  const subLine = document.querySelector(`${target[0]}-sub`);
  if (subLine) subLine.textContent = '';
  if (target[1]) {
    const light = document.querySelector(target[1]);
    light.classList.toggle('active', active && !isFailure && !isDisconnected);
    const lightText = document.querySelector(`${target[1]}-text`);
    if (lightText) {
      lightText.textContent = isFailure ? 'Failed'
        : isDisconnected ? 'Lost'
          : (source === 'MQTT' && message === 'Connecting to MQTT broker...') || message === 'Starting…' ? 'Connecting'
            : message === 'Backend stopped' ? 'Stopped'
              : active ? 'OK' : 'Off';
    }
    light.classList.toggle('connecting', (source === 'MQTT' && message === 'Connecting to MQTT broker...') || message === 'Starting…');
    light.classList.toggle('failed', isFailure);
    light.classList.toggle('disconnected', isDisconnected);
  }
  if (source === 'Action' && updateCommandTime) {
    lastActionAt = new Date();
    lastActionSource = lastIncomingSource;
    refreshActionAge();
  }
}

function showIncomingMqttMessage(message) {
  const incomingMessage = message.slice('Incoming MQTT:\n'.length);
  document.querySelector('#mqtt-status').textContent = incomingMessage;
  document.querySelector('#mqtt-status').title = incomingMessage;
  clearTimeout(mqttMessageTimer);
  mqttMessageTimer = setTimeout(() => {
    mqttMessageTimer = null;
    document.querySelector('#mqtt-status').textContent = mqttStatusText;
  }, 10000);
}

const listenerState = {
  OSC: { up: false, failure: '' },
  API: { up: false, failure: '' }
};

function listenerEnabled(source) {
  return !settings || settings[source.toLowerCase()] !== false;
}

// UDP and HTTP have no connection to report, so the tiles say who was last heard and how long ago.
const peerState = { OSC: { at: null, address: '' }, API: { at: null, address: '' } };
const sessionCounts = { OSC: 0, API: 0 };
const peerHosts = {};

// Main line: who (the hostname when it resolves, otherwise the address). Sub line: how long ago and any sessions.
function listenerIdleText(source) {
  const peer = peerState[source];
  const count = sessionCounts[source];
  const sessions = count ? `${count} client${count === 1 ? '' : 's'}` : '';
  if (!peer.at) return { main: 'Waiting for first message', sub: sessions };
  const host = peerHosts[peer.address];
  return { main: `Heard from ${host || peer.address}`, sub: [relativeAge(peer.at), sessions].filter(Boolean).join(' · ') };
}

function applyListenerStatus(source) {
  const state = listenerState[source];
  if (!listenerEnabled(source)) setStatus(source, 'Disabled in settings', false);
  else if (state.failure) setStatus(source, state.failure, false);
  else if (state.up) {
    const idle = listenerIdleText(source);
    setStatus(source, idle.main, true);
    document.querySelector(`#${source.toLowerCase()}-status-sub`).textContent = idle.sub;
  }
  else setStatus(source, 'Starting…', false);
}

// Redraw the idle text unless an incoming action is being shown or the listener is not running.
function refreshListenerIdleText(source) {
  const timer = source === 'OSC' ? oscStatusTimer : apiStatusTimer;
  const state = listenerState[source];
  if (timer || !state.up || state.failure || !listenerEnabled(source)) return;
  const idle = listenerIdleText(source);
  const valueNode = document.querySelector(`#${source.toLowerCase()}-status`);
  // The ticking age lives in the sub line, which is not a live region. Only rewrite the announced
  // value when its words change, so screen readers are not told again every second.
  if (valueNode.textContent === idle.main) document.querySelector(`#${source.toLowerCase()}-status-sub`).textContent = idle.sub;
  else applyListenerStatus(source);
}
setInterval(() => {
  refreshListenerIdleText('OSC');
  refreshListenerIdleText('API');
}, 1000);

function listenerFailureText(source, detail) {
  const port = settings?.[`${source.toLowerCase()}_port`];
  if (/address already in use|errno 48|errno 98|10048/i.test(detail)) return `Could not start: port ${port ?? ''} is already in use`.replace('  ', ' ');
  if (/permission denied|errno 13|10013/i.test(detail)) return 'Could not start: permission denied';
  if (/cannot assign|errno 49|errno 99|10049/i.test(detail)) return 'Could not start: network address unavailable';
  return 'Could not start. See the activity feed.';
}

function resetOscStatusAfterDelay() {
  clearTimeout(oscStatusTimer);
  oscStatusTimer = setTimeout(() => {
    oscStatusTimer = null;
    applyListenerStatus('OSC');
  }, 10000);
}

let apiStatusTimer = null;
function resetApiStatusAfterDelay() {
  clearTimeout(apiStatusTimer);
  apiStatusTimer = setTimeout(() => {
    apiStatusTimer = null;
    applyListenerStatus('API');
  }, 10000);
}

function activityKey(source, message) {
  // Retry countdowns ("will keep trying for 27 seconds") change every second; ignore them when comparing.
  return `${source}\n${message.replace(/will keep trying for \d+ seconds/g, '')}`;
}

function setActivityMessage(row, message) {
  const text = row.querySelector('.event-message');
  row.querySelector('.event-text').textContent = message;
  text.title = message;
  text.setAttribute('aria-label', `Error message: ${message}`);
  const popupMessage = row.querySelector('.error-popup-message');
  if (popupMessage) popupMessage.textContent = message;
}

function addActivity(source, message, isError = false) {
  const key = activityKey(source, message);
  const newest = activityList.firstElementChild;
  if (isError && newest?.dataset.key === key) {
    const count = Number(newest.dataset.count || 1) + 1;
    newest.dataset.count = String(count);
    newest.querySelector('.event-time').textContent = currentTimestamp();
    setActivityMessage(newest, message);
    let badge = newest.querySelector('.event-count');
    if (!badge) {
      badge = document.createElement('span');
      badge.className = 'event-count';
      newest.querySelector('.event-message').append(badge);
    }
    badge.textContent = `×${count}`;
    return;
  }
  const row = document.createElement('li');
  row.className = `activity-row${isError ? ' error-row' : ''}`;
  row.dataset.key = key;
  row.dataset.count = '1';
  const time = document.createElement('span');
  time.className = 'event-time';
  time.textContent = currentTimestamp();
  const label = document.createElement('span');
  label.className = `event-source${isError ? ' error' : ''}`;
  label.textContent = source;
  const text = document.createElement('span');
  text.className = 'event-message';
  const textBody = document.createElement('span');
  textBody.className = 'event-text';
  text.append(textBody);
  if (isError) text.tabIndex = 0;
  row.append(time, label, text);
  if (isError) {
    const popup = document.createElement('div');
    popup.className = 'error-popup';
    popup.setAttribute('role', 'group');
    popup.setAttribute('aria-label', 'Error message');
    const fullMessage = document.createElement('pre');
    fullMessage.className = 'error-popup-message';
    const copyButton = document.createElement('button');
    copyButton.className = 'error-copy-button';
    copyButton.type = 'button';
    copyButton.textContent = 'Copy error';
    copyButton.addEventListener('click', async () => {
      try {
        await window.oscControl.copyText(fullMessage.textContent);
        showToast('Error copied');
      } catch (error) {
        showToast(`Could not copy error: ${error.message}`);
      }
    });
    popup.append(fullMessage, copyButton);
    row.append(popup);
  }
  setActivityMessage(row, message);
  if (!isError) text.removeAttribute('aria-label');
  if (activityList.firstElementChild?.classList.contains('empty-state')) {
    activityList.replaceChildren();
  }
  activityList.prepend(row);
  if (activityList.children.length > 80) activityList.lastElementChild.remove();
  const eventCount = activityList.children.length;
  document.querySelector('#feed-count').textContent = `${eventCount} EVENT${eventCount === 1 ? '' : 'S'}`;
}

function addBackendLog(entry) {
  const shouldScrollToNewest = logPanel.scrollTop < 40;
  const logEntry = {
    time: currentTimestamp(),
    stream: entry.stream || 'stdout',
    message: String(entry.message ?? ''),
    level: entry.level || 'info'
  };
  backendLogs.push(logEntry);
  if (backendLogs.length > maxLogLines) backendLogs.shift();

  const row = document.createElement('li');
  row.className = `log-row${logEntry.level === 'error' ? ' error' : ''}`;
  const time = document.createElement('time');
  time.className = 'log-time';
  time.textContent = logEntry.time;
  const stream = document.createElement('span');
  stream.className = `log-stream ${logEntry.stream}`;
  stream.textContent = logEntry.stream;
  const message = document.createElement('pre');
  message.className = 'log-message';
  message.textContent = logEntry.message;
  row.append(time, stream, message);
  if (backendLogs.length === 1) logList.replaceChildren();
  logList.prepend(row);
  if (logList.children.length > maxLogLines) logList.lastElementChild.remove();
  document.querySelector('#backend-log-count').textContent = `${backendLogs.length} LINE${backendLogs.length === 1 ? '' : 'S'}`;
  trackNewLine('backend', logPanel, shouldScrollToNewest);
}

function addLocalMqttLog(entry) {
  const shouldScrollToNewest = localMqttLogPanel.scrollTop < 40;
  const logEntry = {
    time: currentTimestamp(),
    message: String(entry.message ?? ''),
    level: entry.type === 'error' ? 'error' : 'info'
  };
  localMqttLogs.push(logEntry);
  if (localMqttLogs.length > maxLocalMqttLogLines) localMqttLogs.shift();

  const row = document.createElement('li');
  row.className = `log-row${logEntry.level === 'error' ? ' error' : ''}`;
  const time = document.createElement('time');
  time.className = 'log-time';
  time.textContent = logEntry.time;
  const stream = document.createElement('span');
  stream.className = 'log-stream local-mqtt';
  stream.textContent = 'broker';
  const message = document.createElement('pre');
  message.className = 'log-message';
  message.textContent = logEntry.message;
  row.append(time, stream, message);
  if (localMqttLogs.length === 1) localMqttLogList.replaceChildren();
  localMqttLogList.prepend(row);
  if (localMqttLogList.children.length > maxLocalMqttLogLines) localMqttLogList.lastElementChild.remove();
  document.querySelector('#local-mqtt-log-count').textContent = `${localMqttLogs.length} LINE${localMqttLogs.length === 1 ? '' : 'S'}`;
  trackNewLine('local-mqtt', localMqttLogPanel, shouldScrollToNewest);
}

function addApiLog(entry) {
  const shouldScrollToNewest = apiLogPanel.scrollTop < 40;
  const logEntry = {
    time: currentTimestamp(),
    message: String(entry.message ?? ''),
    level: entry.type === 'error' ? 'error' : 'info'
  };
  apiLogs.push(logEntry);
  if (apiLogs.length > maxLocalMqttLogLines) apiLogs.shift();

  const row = document.createElement('li');
  row.className = `log-row${logEntry.level === 'error' ? ' error' : ''}`;
  const time = document.createElement('time');
  time.className = 'log-time';
  time.textContent = logEntry.time;
  const stream = document.createElement('span');
  stream.className = 'log-stream api';
  stream.textContent = 'api';
  const message = document.createElement('pre');
  message.className = 'log-message';
  message.textContent = logEntry.message;
  row.append(time, stream, message);
  if (apiLogs.length === 1) apiLogList.replaceChildren();
  apiLogList.prepend(row);
  if (apiLogList.children.length > maxLocalMqttLogLines) apiLogList.lastElementChild.remove();
  document.querySelector('#api-log-count').textContent = `${apiLogs.length} LINE${apiLogs.length === 1 ? '' : 'S'}`;
  trackNewLine('api', apiLogPanel, shouldScrollToNewest);
}

function clearApiLog() {
  apiLogs.length = 0;
  apiLogList.replaceChildren();
  const empty = document.createElement('li');
  empty.className = 'log-empty';
  empty.textContent = 'API output will appear here.';
  apiLogList.append(empty);
  document.querySelector('#api-log-count').textContent = '0 LINES';
}

function clearBackendLog() {
  backendLogs.length = 0;
  logList.replaceChildren();
  const empty = document.createElement('li');
  empty.className = 'log-empty';
  empty.textContent = 'Backend output will appear here.';
  logList.append(empty);
  document.querySelector('#backend-log-count').textContent = '0 LINES';
}

function clearLocalMqttLog() {
  localMqttLogs.length = 0;
  localMqttLogList.replaceChildren();
  const empty = document.createElement('li');
  empty.className = 'log-empty';
  empty.textContent = 'Local MQTT output will appear here.';
  localMqttLogList.append(empty);
  document.querySelector('#local-mqtt-log-count').textContent = '0 LINES';
}

const logStreams = {
  backend: { logs: backendLogs, list: logList, panel: logPanel, count: '#backend-log-count', clear: clearBackendLog },
  'local-mqtt': { logs: localMqttLogs, list: localMqttLogList, panel: localMqttLogPanel, count: '#local-mqtt-log-count', clear: clearLocalMqttLog },
  api: { logs: apiLogs, list: apiLogList, panel: apiLogPanel, count: '#api-log-count', clear: clearApiLog }
};

const undoToast = document.querySelector('#undo-toast');
let undoTimer;
let undoAction = null;

function showUndoToast(message, onUndo) {
  document.querySelector('#undo-text').textContent = message;
  undoAction = onUndo;
  undoToast.classList.add('visible');
  clearTimeout(undoTimer);
  undoTimer = setTimeout(() => {
    undoToast.classList.remove('visible');
    undoAction = null;
  }, 8000);
}

document.querySelector('#undo-button').addEventListener('click', () => {
  if (undoAction) undoAction();
  undoAction = null;
  undoToast.classList.remove('visible');
  clearTimeout(undoTimer);
});

function clearActiveLog() {
  const key = activeLogTab in logStreams ? activeLogTab : 'backend';
  const stream = logStreams[key];
  const entries = [...stream.logs];
  const nodes = [...stream.list.children].filter((node) => !node.classList.contains('log-empty'));
  if (!entries.length) return;
  stream.clear();
  unseenLines[key] = 0;
  updateNewLinesPill();
  showUndoToast(`Cleared ${entries.length} line${entries.length === 1 ? '' : 's'}`, () => {
    const newer = [...stream.logs];
    const newerNodes = [...stream.list.children].filter((node) => !node.classList.contains('log-empty'));
    stream.logs.length = 0;
    stream.logs.push(...entries, ...newer);
    stream.list.replaceChildren(...newerNodes, ...nodes);
    const total = stream.logs.length;
    document.querySelector(stream.count).textContent = `${total} LINE${total === 1 ? '' : 'S'}`;
  });
}

for (const [key, stream] of Object.entries(logStreams)) {
  stream.panel.addEventListener('scroll', () => {
    if (stream.panel.scrollTop < 40 && unseenLines[key]) {
      unseenLines[key] = 0;
      updateNewLinesPill();
    }
  });
}

newLinesPill.addEventListener('click', () => {
  const key = activeLogTab in logStreams ? activeLogTab : 'backend';
  logStreams[key].panel.scrollTop = 0;
  unseenLines[key] = 0;
  updateNewLinesPill();
});

// Click a log line to copy it. Skipped while text is selected so selecting still works.
function logRowText(row) {
  return `${row.querySelector('.log-time').textContent} ${row.querySelector('.log-stream').textContent} ${row.querySelector('.log-message').textContent}`;
}

for (const stream of Object.values(logStreams)) {
  stream.list.addEventListener('click', async (event) => {
    const row = event.target.closest('.log-row');
    if (!row || window.getSelection().toString()) return;
    try {
      await window.oscControl.copyText(logRowText(row));
      showToast('Copied log line');
    } catch (error) {
      showToast(`Could not copy: ${error.message}`);
    }
  });
}

const errorsOnlyButton = document.querySelector('#errors-only-button');
errorsOnlyButton.addEventListener('click', () => {
  const on = errorsOnlyButton.getAttribute('aria-pressed') !== 'true';
  errorsOnlyButton.setAttribute('aria-pressed', String(on));
  document.querySelector('#log-view').classList.toggle('errors-only', on);
  updateLogFilterNote();
});

document.querySelector('#copy-log-button').addEventListener('click', async () => {
  const key = activeLogTab in logStreams ? activeLogTab : 'backend';
  const errorsOnly = errorsOnlyButton.getAttribute('aria-pressed') === 'true';
  const rows = [...logStreams[key].list.querySelectorAll('.log-row')]
    .filter((row) => !row.hidden && (!errorsOnly || row.classList.contains('error')))
    .reverse();
  if (!rows.length) {
    showToast('No log lines to copy');
    return;
  }
  const text = rows
    .map(logRowText)
    .join('\n');
  try {
    await window.oscControl.copyText(text);
    showToast(`Copied ${rows.length} line${rows.length === 1 ? '' : 's'}`);
  } catch (error) {
    showToast(`Could not copy: ${error.message}`);
  }
});

// Log search: hides lines whose time, source or message do not contain the typed text.
const logSearch = document.querySelector('#log-search');
const logFilterNote = document.querySelector('#log-filter-note');
let logQuery = '';
let logNoteFrame = 0;

function rowMatchesQuery(row) {
  return !logQuery || logRowText(row).toLowerCase().includes(logQuery);
}

function updateLogFilterNote() {
  cancelAnimationFrame(logNoteFrame);
  logNoteFrame = requestAnimationFrame(() => {
    const errorsOnly = errorsOnlyButton.getAttribute('aria-pressed') === 'true';
    if (!logQuery && !errorsOnly) {
      logFilterNote.hidden = true;
      return;
    }
    const key = activeLogTab in logStreams ? activeLogTab : 'backend';
    const rows = [...logStreams[key].list.querySelectorAll('.log-row')];
    const shown = rows.filter((row) => !row.hidden && (!errorsOnly || row.classList.contains('error'))).length;
    logFilterNote.textContent = rows.length
      ? `Showing ${shown} of ${rows.length} line${rows.length === 1 ? '' : 's'}${shown ? '' : '. Nothing matches.'}`
      : '';
    logFilterNote.hidden = !rows.length;
  });
}

function applyLogSearch() {
  for (const stream of Object.values(logStreams)) {
    for (const row of stream.list.querySelectorAll('.log-row')) row.hidden = !rowMatchesQuery(row);
  }
  updateLogFilterNote();
}

logSearch.addEventListener('input', () => {
  logQuery = logSearch.value.trim().toLowerCase();
  applyLogSearch();
});
logSearch.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape' || !logSearch.value) return;
  event.preventDefault();
  logSearch.value = '';
  logQuery = '';
  applyLogSearch();
});
// New lines (and lines restored by Undo) are filtered as they arrive.
const logRowObserver = new MutationObserver((mutations) => {
  for (const mutation of mutations) {
    for (const node of mutation.addedNodes) {
      if (node.classList?.contains('log-row')) node.hidden = !rowMatchesQuery(node);
    }
  }
  updateLogFilterNote();
});
for (const stream of Object.values(logStreams)) logRowObserver.observe(stream.list, { childList: true });
for (const tab of logTabs) tab.addEventListener('click', updateLogFilterNote);
document.addEventListener('keydown', (event) => {
  if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'f') return;
  if (!document.querySelector('#log-view').classList.contains('active')) return;
  event.preventDefault();
  logSearch.focus();
  logSearch.select();
});

// Section jump row in the sticky Settings header.
const settingsHeading = document.querySelector('.settings-heading');

function syncSettingsHeaderOffset() {
  // The heading sticks 22px above its resting spot, so only part of its height covers the page.
  const covered = Math.max(0, settingsHeading.offsetHeight - 22);
  document.documentElement.style.setProperty('--settings-head-offset', `${covered + 12}px`);
}
new ResizeObserver(syncSettingsHeaderOffset).observe(settingsHeading);
syncSettingsHeaderOffset();

document.querySelector('.settings-jump').addEventListener('click', (event) => {
  const button = event.target.closest('[data-jump]');
  if (!button) return;
  let id = button.dataset.jump;
  if (id === 'mqtt') id = localMqttToggle.checked ? 'settings-mqtt-local' : 'settings-mqtt-remote';
  const target = document.getElementById(id);
  if (!target || target.hidden) return;
  target.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
});

const saveButton = document.querySelector('#save-button');
const revertButton = document.querySelector('#revert-button');
let settingsValues = null;

function currentFieldValues() {
  return fields.map((field) => (field.type === 'checkbox' ? field.checked : field.value));
}

function updateSaveButton() {
  const dirty = settingsValues !== null && JSON.stringify(currentFieldValues()) !== JSON.stringify(settingsValues);
  saveButton.hidden = !dirty;
  revertButton.hidden = !dirty;
  const dot = document.querySelector('#settings-dirty-dot');
  dot.hidden = !dirty;
  document.querySelector('.rail-button[data-view="settings"]').setAttribute('aria-label', dirty ? 'Settings (unsaved changes)' : 'Settings');
  if (dirty) document.querySelector('#applied-note').hidden = true;
}

function markSettingsClean() {
  settingsValues = currentFieldValues();
  updateSaveButton();
}

revertButton.addEventListener('click', () => {
  if (!settingsValues) return;
  fields.forEach((field, index) => {
    if (field.type === 'checkbox') field.checked = settingsValues[index];
    else field.value = settingsValues[index];
  });
  updateLocalMqttOptions();
  updateApiLogTab();
  updateSaveButton();
  if (typeof validatePorts === 'function') validatePorts();
  document.querySelector('#settings-message').textContent = '';
});

document.querySelector('#settings-form').addEventListener('input', updateSaveButton);
document.querySelector('#settings-form').addEventListener('change', updateSaveButton);

function showSettings(nextSettings) {
  settings = nextSettings;
  document.querySelector('.osc-panel').hidden = settings.osc === false;
  document.querySelector('.status-grid').classList.toggle('osc-disabled', settings.osc === false);
  if (!settings.osc) {
    clearTimeout(oscStatusTimer);
    oscStatusTimer = null;
  }
  if (!settings.osc) Object.assign(listenerState.OSC, { up: false, failure: '' });
  else if (settings.osc_running) Object.assign(listenerState.OSC, { up: true, failure: '' });
  applyListenerStatus('OSC');
  document.querySelector('#osc-address').textContent = settings.osc ? String(settings.osc_port) : '';
  document.querySelector('[name="osc_password"]').placeholder = settings.osc_password_configured ? 'Blank keeps saved password' : 'No password set';
  document.querySelector('.api-panel').hidden = settings.api === false;
  if (!settings.api) {
    clearTimeout(apiStatusTimer);
    apiStatusTimer = null;
  }
  if (!settings.api) Object.assign(listenerState.API, { up: false, failure: '' });
  else if (settings.api_running) Object.assign(listenerState.API, { up: true, failure: '' });
  applyListenerStatus('API');
  document.querySelector('#api-address').textContent = settings.api ? String(settings.api_port) : '';
  document.querySelector('[name="api_password"]').placeholder = settings.api_password_configured ? 'Blank keeps saved password' : 'No password set';
  document.querySelector('.mqtt-panel').hidden = !settings.mqtt && !settings.local_mqtt;
  document.querySelector('#mqtt-broker').textContent = settings.local_mqtt ? '127.0.0.1' : settings.mqtt_broker || 'Not configured';
  document.querySelector('#mqtt-broker-label').textContent = settings.local_mqtt
    ? `LOCAL PORT ${settings.local_mqtt_port}`
    : `PORT ${settings.mqtt_port}`;
  document.querySelector('[name="mqtt_password"]').placeholder = settings.mqtt_password_configured ? 'Blank keeps saved password' : 'Set password';
  document.querySelector('[name="local_mqtt_password"]').placeholder = settings.local_mqtt_password_configured ? 'Blank keeps saved password' : 'Set password';
  for (const field of fields) {
    const name = field.name;
    if (name === 'allow_osc_network') field.checked = settings.osc_ip === '0.0.0.0';
    else if (name === 'allow_api_network') field.checked = settings.api_ip === '0.0.0.0';
    else if (name === 'mqtt') field.checked = Boolean(settings.mqtt && !settings.local_mqtt);
    else if (field.type === 'checkbox') field.checked = Boolean(settings[name]);
    else field.value = settings[name] ?? '';
  }
  updateLocalMqttOptions();
  updateApiLogTab();
  markSettingsClean();
  if (typeof validatePorts === 'function') validatePorts();
}

document.querySelector('#about-button').addEventListener('click', () => window.oscControl.showAbout());

function setMachineChip(id, value, label) {
  const chip = document.querySelector(id);
  chip.textContent = value || '--';
  chip.disabled = !value;
  chip.dataset.copy = value || '';
  chip.setAttribute('aria-label', value ? `Copy ${label} ${value}` : `${label} unavailable`);
}

for (const chip of document.querySelectorAll('.copy-chip')) {
  chip.addEventListener('click', async () => {
    if (!chip.dataset.copy) return;
    try {
      await window.oscControl.copyText(chip.dataset.copy);
      showToast(`Copied ${chip.dataset.copy}`);
    } catch (error) {
      showToast(`Could not copy: ${error.message}`);
    }
  });
}

let mqttAlertShown = false;
function handleMqttAlert(message) {
  if (message === 'MQTT connected') {
    mqttAlertShown = false;
    hideAlert('mqtt');
  } else if (message === 'Unable to connect to MQTT broker' && !mqttAlertShown) {
    mqttAlertShown = true;
    const field = settings?.local_mqtt ? 'local_mqtt_port' : 'mqtt_port';
    showAlert('MQTT: could not connect to the broker. Check that the broker is running and that the address and port are correct.', 'mqtt', field);
  }
}

function handleEvent(event) {
  if (event.type === 'peer') {
    if (peerState[event.source]) {
      peerState[event.source] = { at: Date.now(), address: String(event.address ?? '') };
      refreshListenerIdleText(event.source);
    }
    return;
  }
  if (event.type === 'peer-host') {
    if (event.host) peerHosts[event.address] = event.host;
    else delete peerHosts[event.address];
    refreshPromptNames();   // the sender's friendly name may have just arrived
    renderPermissionRules();
    refreshListenerIdleText('OSC');
    refreshListenerIdleText('API');
    return;
  }
  if (event.type === 'sessions') {
    for (const source of ['OSC', 'API']) sessionCounts[source] = Number(event.counts?.[source]) || 0;
    refreshListenerIdleText('OSC');
    refreshListenerIdleText('API');
    return;
  }
  if (event.type === 'permission-prompts') {
    showPermissionPrompts(event.prompts);
    return;
  }
  if (event.type === 'permission-answer-result') {
    handleAnswerResult(event);
    return;
  }
  if (event.type === 'permission-text') {
    showPromptSecret(event);
    return;
  }
  if (event.type === 'permission-rules') {
    showPermissionRules(event);
    return;
  }
  if (event.type === 'machine-info') {
    setMachineChip('#machine-host', event.hostname, 'hostname');
    setMachineChip('#machine-ip', event.address, 'IP address');
    document.querySelector('#machine-ip').title = event.others?.length
      ? `Copy IP address (${event.interface}). Also: ${event.others.join(', ')}`
      : 'Copy IP address';
    return;
  }
  if (event.source === 'API' && ['log', 'error', 'status'].includes(event.type)) {
    addApiLog(event);
    if (event.type !== 'status') {
      if (event.type === 'error') showAlert(event.message);
      return;
    }
  }
  if (event.source === 'Local MQTT' && (event.type === 'log' || event.type === 'error')) {
    addLocalMqttLog(event);
    if (event.type === 'error') showAlert(event.message);
    return;
  }
  if (event.settings) showSettings(event.settings);
  if (event.type === 'backend-ready') {
    document.querySelector('#backend-state').textContent = 'Backend online';
    document.querySelector('#backend-dot').classList.add('online');
    document.querySelector('#backend-dot').classList.remove('offline');
    hideAlert('backend');
    requestPermissionState();
  } else if (event.type === 'backend-exit') {
    hidePermissionStrip();
    document.querySelector('#backend-state').textContent = 'Backend stopped';
    document.querySelector('#backend-dot').classList.remove('online');
    document.querySelector('#backend-dot').classList.add('offline');
    showAlert('Backend stopped. Actions will not run until it is restarted.', 'backend');
    for (const source of ['OSC', 'API']) Object.assign(listenerState[source], { up: false, failure: '' });
    for (const source of ['OSC', 'API', 'MQTT']) setStatus(source, 'Backend stopped', false);
  } else if (event.type === 'backend-restarting') {
    hidePermissionStrip();
    document.querySelector('#backend-state').textContent = 'Restarting backend';
    document.querySelector('#backend-dot').classList.remove('online');
    document.querySelector('#backend-dot').classList.add('offline');
    hideAlert('backend');
    for (const source of ['OSC', 'API']) Object.assign(listenerState[source], { up: false, failure: '' });
    for (const source of ['OSC', 'API', 'MQTT']) setStatus(source, 'Restarting backend', false);
  }
  if (event.type === 'status') {
    if (event.source === 'OSC' && settings && settings.osc === false) {
      addActivity(event.source, event.message);
    } else if (event.source === 'OSC') {
      if (event.message.startsWith('Incoming OSC')) lastIncomingSource = 'OSC';
      Object.assign(listenerState.OSC, { up: true, failure: '' });
      setStatus(event.source, event.message);
      resetOscStatusAfterDelay();
      addActivity(event.source, event.message);
    } else if (event.source === 'API' && settings && settings.api === false) {
      addActivity(event.source, event.message);
    } else if (event.source === 'API') {
      if (event.message.startsWith('Incoming API')) lastIncomingSource = 'API';
      Object.assign(listenerState.API, { up: true, failure: '' });
      setStatus(event.source, event.message);
      resetApiStatusAfterDelay();
      addActivity(event.source, event.message);
    } else if (event.source === 'Action') {
      clearActionError();
      setStatus(event.source, event.message);
      addActivity(event.source, event.message);
    } else if (event.source === 'MQTT' && event.message.startsWith('Incoming MQTT:\n')) {
      lastIncomingSource = 'MQTT';
      showIncomingMqttMessage(event.message);
      addActivity(event.source, event.message);
    } else {
      const failed = event.source === 'Error' && /^Could not start (OSC|API) server\n?([^\n]*)/.exec(event.message);
      if (failed) {
        const [, listener, detail] = failed;
        const text = listenerFailureText(listener, detail);
        Object.assign(listenerState[listener], { up: false, failure: text });
        clearTimeout(listener === 'OSC' ? oscStatusTimer : apiStatusTimer);
        setStatus(listener, text, false);
        const gaveUp = /Gave up after/.test(event.message) ? ' Stopped retrying.' : '';
        showAlert(`${listener} listener: ${text.replace('Could not start: ', 'could not start, ')}. ${detail}${gaveUp}`.trim(), 'error', `${listener.toLowerCase()}_port`);
      } else if (event.source === 'Error' && isActionError(event.message)) {
        showActionError(event.message);
      } else {
        setStatus(event.source, event.message);
        if (event.source === 'MQTT') handleMqttAlert(event.message);
      }
      addActivity(event.source, event.message, event.source === 'Error');
    }
  } else if (event.type === 'log' || event.type === 'error') {
    if (event.type === 'error' && event.source === 'MQTT') {
      setStatus('MQTT', 'Connection lost', false);
    }
    addActivity(event.source || 'Backend', event.message, event.type === 'error' || event.source === 'Error');
    if (event.type === 'error') showAlert(event.message);
  } else if (event.type === 'app-suggestion') {
    addMatchSuggestion(event);
  } else if (event.type === 'app-aliases') {
    showAppAliases(event.aliases || []);
  } else if (event.type === 'settings-saved') {
    document.querySelector('#settings-message').textContent = '';
    document.querySelector('#settings-message').classList.remove('error');
    markSettingsClean();
    const appliedNote = document.querySelector('#applied-note');
    appliedNote.textContent = 'Saved';
    appliedNote.hidden = false;
    showToast('Settings saved');
  }
}

// Find in Help (Cmd/Ctrl+F while Help is open). Searches all three Help tabs, highlights the active tab's
// matches with the CSS Custom Highlight API, and switches tabs when the next match is on another one.
const helpFind = document.querySelector('#help-find');
const helpFindInput = document.querySelector('#help-find-input');
const helpFindCount = document.querySelector('#help-find-count');
const helpFindPrev = document.querySelector('#help-find-prev');
const helpFindNext = document.querySelector('#help-find-next');
let helpMatches = [];
let helpCurrent = -1;

function helpPanelFor(tab) {
  return document.querySelector(`#${tab.getAttribute('aria-controls')}`);
}

function collectHelpMatches(query) {
  const found = [];
  const needle = query.toLowerCase();
  // Start with the tab being read, so match 1 is on screen and Next walks on through the others.
  const start = Math.max(0, helpTabs.findIndex((tab) => tab.getAttribute('aria-selected') === 'true'));
  for (const tab of [...helpTabs.slice(start), ...helpTabs.slice(0, start)]) {
    const panel = helpPanelFor(tab);
    const walker = document.createTreeWalker(panel, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      let hiddenAncestor = false;
      for (let el = node.parentElement; el && el !== panel; el = el.parentElement) {
        if (el.hidden) {
          hiddenAncestor = true;
          break;
        }
      }
      if (hiddenAncestor) continue;
      const text = node.nodeValue.toLowerCase();
      for (let at = text.indexOf(needle); at !== -1; at = text.indexOf(needle, at + needle.length)) {
        found.push({ tab, node, start: at, end: at + needle.length });
      }
    }
  }
  return found;
}

function matchRange(match) {
  const range = document.createRange();
  range.setStart(match.node, match.start);
  range.setEnd(match.node, match.end);
  return range;
}

function paintHelpHighlights() {
  if (!CSS.highlights) return;
  CSS.highlights.delete('help-find');
  CSS.highlights.delete('help-find-current');
  if (!helpMatches.length) return;
  const activeTab = helpTabs.find((tab) => tab.getAttribute('aria-selected') === 'true');
  const here = helpMatches.filter((match) => match.tab === activeTab);
  if (here.length) CSS.highlights.set('help-find', new Highlight(...here.map(matchRange)));
  const current = helpMatches[helpCurrent];
  if (current && current.tab === activeTab) CSS.highlights.set('help-find-current', new Highlight(matchRange(current)));
}

function updateHelpFindCount() {
  const query = helpFindInput.value;
  if (!query) helpFindCount.textContent = '';
  else if (!helpMatches.length) helpFindCount.textContent = 'No matches';
  else helpFindCount.textContent = `${helpCurrent + 1} of ${helpMatches.length}`;
  helpFindPrev.disabled = helpFindNext.disabled = !helpMatches.length;
  helpFind.classList.toggle('has-query', Boolean(query));
}

function goToHelpMatch(index) {
  if (!helpMatches.length) return;
  helpCurrent = (index + helpMatches.length) % helpMatches.length;
  const match = helpMatches[helpCurrent];
  if (match.tab.getAttribute('aria-selected') !== 'true') {
    // Switching tabs repaints the highlights through helpFindRefresh.
    selectHelpTab(match.tab);
  }
  match.node.parentElement?.closest('details')?.setAttribute('open', '');
  paintHelpHighlights();
  updateHelpFindCount();
  match.node.parentElement?.scrollIntoView({ block: 'center', behavior: 'auto' });
}

// Typing starts a fresh search: the counter returns to 1 and the first match, on the tab being read,
// is current.
function runHelpFind() {
  const query = helpFindInput.value;
  helpMatches = query ? collectHelpMatches(query) : [];
  helpCurrent = -1;
  if (helpMatches.length) {
    goToHelpMatch(0);
  } else {
    paintHelpHighlights();
    updateHelpFindCount();
  }
}

function focusHelpFind() {
  helpFindInput.focus();
  helpFindInput.select();
}

function clearHelpFind() {
  helpFindInput.value = '';
  runHelpFind();
}

helpFindRefresh = paintHelpHighlights;

// While find is active (the field is focused or holds a search), the sticky Help heading stays pinned at
// the top of the window: focusing the field scrolls it there, and the page cannot be scrolled back above it.
function helpFindActive() {
  return document.activeElement === helpFindInput || helpFindInput.value !== '';
}

function pinHelpHeading() {
  const heading = document.querySelector('.help-sticky');
  const stuckTop = parseFloat(getComputedStyle(heading).top) || 0;
  const gap = heading.getBoundingClientRect().top - stuckTop;
  if (gap > 1) window.scrollBy({ top: gap, behavior: 'auto' });
}

helpFindInput.addEventListener('focus', pinHelpHeading);
window.addEventListener('scroll', () => {
  if (helpFindActive() && document.querySelector('#help-view').classList.contains('active')) pinHelpHeading();
}, { passive: true });
helpFindInput.addEventListener('input', runHelpFind);
helpFindInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') {
    event.preventDefault();
    goToHelpMatch(helpCurrent + (event.shiftKey ? -1 : 1));
  } else if (event.key === 'Escape') {
    event.preventDefault();
    if (helpFindInput.value) clearHelpFind();
    else helpFindInput.blur();
  }
});
helpFindNext.addEventListener('click', () => goToHelpMatch(helpCurrent + 1));
helpFindPrev.addEventListener('click', () => goToHelpMatch(helpCurrent - 1));
document.addEventListener('keydown', (event) => {
  if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'f') return;
  if (!document.querySelector('#help-view').classList.contains('active')) return;
  event.preventDefault();
  focusHelpFind();
});

function showView(viewName) {
  const selectedButton = document.querySelector(`.rail-button[data-view="${viewName}"]`);
  if (!selectedButton) return;
  document.querySelectorAll('.rail-button').forEach((item) => {
    const isSelected = item === selectedButton;
    item.classList.toggle('active', isSelected);
    if (isSelected) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
  });
  document.querySelectorAll('.view').forEach((view) => view.classList.toggle('active', view.id === `${viewName}-view`));
  if (viewName !== 'help') clearHelpFind();
  document.querySelector('#view-label').textContent = viewName.toUpperCase();
  fitLogPanels();
}

// Status values clip long text, so the full message can be copied. A real Copy button carries the
// action for keyboard and screen-reader users; clicking the value itself still copies for the mouse.
for (const button of document.querySelectorAll('.status-copy')) {
  const node = button.closest('.status-line').querySelector('.status-value');
  const copyStatus = async () => {
    const text = node.textContent.trim();
    if (!text) {
      showToast('Nothing to copy yet');
      return;
    }
    try {
      await window.oscControl.copyText(text);
      showToast(`Copied ${text.length > 60 ? `${text.slice(0, 57)}...` : text}`);
    } catch (error) {
      showToast(`Could not copy: ${error.message}`);
    }
  };
  button.addEventListener('click', copyStatus);
  node.addEventListener('click', (event) => {
    // Leave links and buttons inside the value (such as See Log) alone, and let text be selected.
    if (event.target.closest('button, a') || window.getSelection().toString()) return;
    copyStatus();
  });
}

document.addEventListener('click', (event) => {
  const target = event.target.closest?.('[data-go-view]');
  if (target) showView(target.dataset.goView);
});

if (window.oscControl.platform === 'win32') document.querySelector('#quick-start-example').textContent = '/app/Notepad/activate';

// Every code sample in Help copies on click. Only the main examples and command rows are
// keyboard-focusable, so the long key-name lists don't add dozens of tab stops.
for (const code of document.querySelectorAll('#help-view code')) code.title = 'Click to copy';
for (const code of document.querySelectorAll('#help-view .copy-code, #help-view .help-examples code, #help-view .help-command-row > code')) {
  code.tabIndex = 0;
  code.setAttribute('role', 'button');
  code.setAttribute('aria-label', `Copy ${code.textContent}`);
  code.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      code.click();
    }
  });
}

document.querySelector('#help-view').addEventListener('click', async (event) => {
  const code = event.target.closest?.('code');
  if (!code) return;
  const text = code.textContent;
  try {
    await window.oscControl.copyText(text);
    showToast(`Copied ${text.length > 60 ? `${text.slice(0, 57)}...` : text}`);
  } catch (error) {
    showToast(`Could not copy: ${error.message}`);
  }
});

document.querySelectorAll('.rail-button').forEach((button) => {
  button.addEventListener('click', () => showView(button.dataset.view));
});
window.oscControl.onShowHelp(() => showView('help'));

// Inline port checks: range for every enabled port, and the one real clash (API and local MQTT are both TCP).
const portFields = ['osc_port', 'api_port', 'local_mqtt_port', 'mqtt_port'].map((name) => document.querySelector(`[name="${name}"]`));

for (const input of portFields) {
  const note = document.createElement('span');
  note.className = 'field-error';
  note.id = `error-${input.name}`;
  note.hidden = true;
  input.closest('.field').append(note);
  input.setAttribute('aria-describedby', note.id);
}

function validatePorts() {
  const problems = {};
  const enabled = (name) => document.querySelector(`[name="${name}"]`)?.checked;
  for (const input of portFields) {
    if (input.closest('[hidden]')) continue;
    const value = Number(input.value);
    if (input.value === '' || !Number.isInteger(value) || value < 1 || value > 65535) {
      problems[input.name] = 'Enter a port from 1 to 65535.';
    }
  }
  const apiPort = document.querySelector('[name="api_port"]');
  const localPort = document.querySelector('[name="local_mqtt_port"]');
  if (enabled('api') && enabled('local_mqtt') && apiPort.value !== '' && apiPort.value === localPort.value) {
    problems.api_port ??= 'The local MQTT broker uses this port too.';
    problems.local_mqtt_port ??= 'The API uses this port too.';
  }
  for (const input of portFields) {
    const note = document.querySelector(`#error-${input.name}`);
    note.textContent = problems[input.name] || '';
    note.hidden = !problems[input.name];
    input.setAttribute('aria-invalid', problems[input.name] ? 'true' : 'false');
  }
  return problems;
}

document.querySelector('#settings-form').addEventListener('input', validatePorts);
document.querySelector('#settings-form').addEventListener('change', validatePorts);

// Show/hide for typed passwords.
for (const input of document.querySelectorAll('#settings-form input[type="password"]')) {
  const row = document.createElement('span');
  row.className = 'password-row';
  input.replaceWith(row);
  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.className = 'password-toggle';
  toggle.textContent = 'Show';
  toggle.setAttribute('aria-label', 'Show password');
  toggle.setAttribute('aria-pressed', 'false');
  toggle.addEventListener('click', () => {
    const shown = input.type === 'password';
    input.type = shown ? 'text' : 'password';
    toggle.textContent = shown ? 'Hide' : 'Show';
    toggle.setAttribute('aria-label', shown ? 'Hide password' : 'Show password');
    toggle.setAttribute('aria-pressed', String(shown));
  });
  row.append(input, toggle);
}

document.querySelector('#settings-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const problems = validatePorts();
  const firstBad = Object.keys(problems)[0];
  if (firstBad) {
    showToast('Fix the highlighted ports before saving');
    document.querySelector(`[name="${firstBad}"]`).focus();
    return;
  }
  const values = Object.fromEntries(fields.map((field) => [field.name, field.type === 'checkbox' ? field.checked : field.value]));
  values.mqtt = values.mqtt || values.local_mqtt;
  window.oscControl.send('save-settings', { settings: values });
});

document.querySelector('#save-button').addEventListener('click', () => {
  document.querySelector('#settings-form').requestSubmit();
});
document.querySelector('#browse-coords-button').addEventListener('click', async () => {
  const input = document.querySelector('[name="named_coords_file"]');
  const selected = await window.oscControl.browseCoordsFile(input.value);
  if (selected) input.value = selected;
});
document.querySelector('#reset-coords-button').addEventListener('click', () => {
  if (settings?.default_named_coords_file) document.querySelector('[name="named_coords_file"]').value = settings.default_named_coords_file;
});
document.querySelector('#clear-log-button').addEventListener('click', clearActiveLog);

window.oscControl.onEvent(handleEvent);
window.oscControl.onBackendLog(addBackendLog);
window.oscControl.rendererReady();
window.oscControl.send('get-settings');
requestPermissionState();
// Escape dismisses an info tooltip shown by keyboard focus.
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && document.activeElement?.classList.contains('info-tip')) document.activeElement.blur();
});
