import { app, BrowserWindow, dialog, ipcMain, Menu, nativeImage, safeStorage, screen, session, shell, Tray } from 'electron';
import { fileURLToPath } from 'node:url';
import { createMt5Session } from './mt5-session.js';
import { createUpdater } from './updater.js';
import { BUILD } from './build-info.js';
import { workerPath } from './mt5-runtime.js';
import { createAegisTrader, traderPath } from './aegis-trader.js';
import { createAegisStudio } from './aegis-studio.js';
import { createAegisAgents } from './aegis-agents.js';
import { installMt5Integration } from './mt5-integration.js';
import { randomBytes } from 'node:crypto';
import { mkdirSync, appendFileSync, readdirSync, readFileSync, writeFileSync, renameSync } from 'node:fs';
import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { createMarketServer } from '../server.js';
import { createLicenseManager } from '../license.js';
import { createSetupStore } from '../setup-store.js';
import { createSettingsStore } from '../settings-store.js';

app.setName('GOLD-3Po Market Lab');
if (process.platform === 'win32') app.setAppUserModelId('by.gold3po.marketlab');
const userDataPath = path.join(app.getPath('appData'), app.getName());
app.setPath('userData', userDataPath);

// A packaged window has no console, so every bridge failure used to disappear with it. Keep a
// per-day log next to the archive: an install can then be diagnosed from a file, not a screenshot.
const logDir = path.join(userDataPath, 'logs');
function bridgeLog(scope, message) {
  try {
    mkdirSync(logDir, { recursive: true });
    appendFileSync(path.join(logDir, `app-${new Date().toISOString().slice(0, 10)}.log`), `${new Date().toISOString()} [${scope}] ${message}\n`);
  } catch { /* logging must never break the app */ }
}

const RELEASES_URL = 'https://github.com/vadzimchudzin/gold-3Po-/releases';

// A silent installer replaces whatever is registered under the app id, so an in-app update has to
// land on the folder this process runs from. An unpacked copy has no uninstaller next to the exe,
// and updating from it would install a second copy elsewhere while the old folder stays behind —
// which is exactly what "the update deleted the app" looks like from the outside.
function isInstalledCopy(dir) {
  try {
    return readdirSync(dir).some(name => /^Uninstall .*\.exe$/i.test(name));
  } catch { return false; }
}

const isSmokeTest = process.argv.includes('--smoke-test');
const appIconPath = app.isPackaged
  ? path.join(process.resourcesPath, 'gold3po-icon.ico')
  : fileURLToPath(new URL('../assets/gold3po-icon.ico', import.meta.url));

let mainWindow = null;
let tray = null;
let marketServer = null;
let localOrigin = null;
let apiStartup = null;
let isClosingServer = false;
let isQuitting = false;
let quitReady = false;
let mt5;
let aegis;
let studio;
let agents;
let mt5ConnectTask = null;
let marketIngestToken;
let localApiPort = null;
const adapterDir = app.isPackaged ? path.join(process.resourcesPath, 'adapters', 'mt5') : fileURLToPath(new URL('../adapters/mt5/', import.meta.url));

function registerMt5Ipc() {
  mt5 = createMt5Session({
    workerCommand: app.isPackaged ? workerPath(process.resourcesPath) : 'py.exe',
    workerArgs: app.isPackaged ? [] : ['-3.10', path.join(adapterDir, 'mt5_connector.py')],
    apiOrigin: localOrigin,
    token: marketIngestToken,
    // Ticks are read every 300 ms, so the app's candle moves with the terminal's instead of in
    // two-second jumps; a lost bridge reopens itself (3 s, backing off to 30 s) until the operator
    // presses Disconnect.
    pollMs: 300,
    licenseCheckMs: 2000,
    reconnectMs: 3000
  });
  // Updates come from the published releases, so a fresh build reaches every workstation without a
  // manual reinstall. Nothing is downloaded until the operator asks for it.
  const updater = createUpdater({
    repo: 'vadzimchudzin/gold-3Po-',
    // The tag this build was packaged from, not package.json: a three-part version cannot tell
    // 0.9.7.42 from 0.9.7.43, so every build would offer to reinstall the newest release over
    // itself and the silent installer would uninstall the copy the operator is running.
    currentVersion: BUILD.tag || app.getVersion(),
    log: message => bridgeLog('update', message),
    download: async target => {
      const response = await fetch(target.url, { redirect: 'follow' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const file = path.join(app.getPath('temp'), target.name.replace(/[^\w.\- ]/g, '_'));
      await writeFile(file, Buffer.from(await response.arrayBuffer()));
      return file;
    },
    install: async file => {
      const { spawn } = await import('node:child_process');
      const installDir = path.dirname(process.execPath);
      if (app.isPackaged && !isInstalledCopy(installDir)) {
        await shell.openExternal(RELEASES_URL);
        throw new Error('Эта копия запущена не из установленной программы: обновление поставило бы вторую копию в другую папку. Открыл страницу загрузки — поставьте установщик вручную.');
      }
      // /D must be the last argument and unquoted: NSIS takes the rest of the line as the target
      // folder. Without it the silent install lands in the default per-user directory, leaving the
      // running copy behind with its old files.
      bridgeLog('update', `installing ${file} into ${installDir}`);
      spawn(file, ['/S', `/D=${installDir}`], { detached: true, stdio: 'ignore' }).unref();
      isQuitting = true;
    if (mainWindow) writeWindowState(mainWindow);
    flushStorage();
      setTimeout(() => app.quit(), 600);
    }
  });
  const handle = (name, callback) => ipcMain.handle(`mt5:${name}`, (event, value) => {
    const frame = event.senderFrame;
    if (isQuitting || event.sender !== mainWindow?.webContents || !frame || frame.parent || new URL(frame.url).origin !== localOrigin) {
      throw new Error('Запрос MT5 отклонён.');
    }
    return callback(value);
  });
  handle('state', () => { const current = mt5.state(); logStatus(current); return current; });
  handle('connect', () => connectAndRepairMt5());
  handle('disconnect', () => mt5.disconnect());
  handle('refresh', () => mt5.refresh());
  handle('archive', request => mt5.archive(request && typeof request === 'object' ? { days: Number(request.days), stop: request.stop === true } : {}));
  handle('install-integration', () => repairMt5Integration());
  handle('zones-visible', visible => mt5.setZonesVisible(visible === true));
  const handleUpdate = (name, callback) => ipcMain.handle(`updates:${name}`, (event, value) => {
    const frame = event.senderFrame;
    if (isQuitting || event.sender !== mainWindow?.webContents || !frame || frame.parent || new URL(frame.url).origin !== localOrigin) {
      throw new Error('Запрос обновления отклонён.');
    }
    return callback(value);
  });
  handleUpdate('check', () => updater.check());
  handleUpdate('apply', () => updater.apply());
}

// The Aegis autotrader: the five validated gold sleeves and their risk manager, attached to the
// same already-authorized MT5 terminal. It is a separate process, so it keeps trading while the
// window is closed; the app starts, watches and commands it.
function registerAegisIpc() {
  const aegisDir = app.isPackaged ? process.resourcesPath : fileURLToPath(new URL('../adapters/aegis/', import.meta.url));
  const traderCommand = app.isPackaged ? traderPath(process.resourcesPath) : 'py.exe';
  studio = createAegisStudio({
    command: traderCommand,
    args: app.isPackaged ? [] : ['-3.10', 'aegis_trader.py'],
    cwd: aegisDir,
    dataDir: userDataPath,
    defaultsDir: app.isPackaged ? path.join(process.resourcesPath, 'aegis-strategies') : path.join(aegisDir, 'strategies'),
    log: message => bridgeLog('studio', message)
  });
  aegis = createAegisTrader({
    command: traderCommand,
    args: app.isPackaged ? [] : ['-3.10', '-m', 'aegis_live'],
    cwd: aegisDir,
    dataDir: userDataPath,
    strategiesDir: studio.dir,
    shadowDir: path.join(userDataPath, 'shadow'),
    log: message => bridgeLog('aegis', message)
  });
  const handle = (name, callback) => ipcMain.handle(`aegis:${name}`, (event, value) => {
    const frame = event.senderFrame;
    if (isQuitting || event.sender !== mainWindow?.webContents || !frame || frame.parent || new URL(frame.url).origin !== localOrigin) {
      throw new Error('Запрос к автотрейдеру отклонён.');
    }
    return callback(value && typeof value === 'object' ? value : {});
  });
  handle('state', () => aegis.state());
  handle('start', options => aegis.start(options));
  handle('stop', () => aegis.stop());
  handle('pause', ({ paused }) => aegis.pause(paused === true));
  handle('flatten', () => aegis.flatten());
  handle('reset-halt', () => aegis.resetHalt());
  handle('studio-list', () => studio.list());
  handle('studio-save', value => studio.save(value));
  handle('studio-remove', value => studio.remove(value));
  handle('studio-backtest', value => studio.backtest(value));
  handle('studio-progress', () => studio.progress());
  handle('studio-last', () => studio.last());
  handle('studio-cancel', () => studio.cancel());
  handle('studio-pick-history', async () => {
    const r = await dialog.showOpenDialog(mainWindow, {
      title: 'История XAUUSD M1', properties: ['openFile'],
      filters: [{ name: 'Минутки (CSV из MT5, parquet)', extensions: ['csv', 'txt', 'parquet'] }]
    });
    return r.canceled ? null : r.filePaths[0];
  });
  const secure = safeStorage.isEncryptionAvailable();
  agents = createAegisAgents({
    command: traderCommand,
    args: app.isPackaged ? [] : ['-3.10', 'aegis_trader.py'],
    cwd: aegisDir,
    dataDir: app.getPath('userData'),
    trader: aegis,
    strategiesDir: studio.dir,
    shadowDir: path.join(userDataPath, 'shadow'),
    encrypt: text => (secure ? `enc:${safeStorage.encryptString(text).toString('base64')}` : text),
    decrypt: text => (text.startsWith('enc:') ? safeStorage.decryptString(Buffer.from(text.slice(4), 'base64')) : text),
    log: message => bridgeLog('agents', message)
  });
  handle('agents-state', () => agents.state());
  handle('agents-update', value => agents.update(value));
  handle('agents-start', () => agents.start());
  handle('agents-stop', () => agents.stop());
  handle('agents-research', value => agents.research(value.names));
  handle('agents-swarm-now', () => agents.swarmNow());
  handle('agents-swarm-toggle', value => agents.swarmToggle(value?.on === true));
  handle('agents-check-feeds', value => agents.checkFeeds(typeof value?.text === 'string' ? value.text : undefined));
  handle('agents-pick-history', async () => {
    const r = await dialog.showOpenDialog(mainWindow, {
      title: 'История XAUUSD M1 для исследователя', properties: ['openFile'],
      filters: [{ name: 'Минутки (CSV из MT5, parquet)', extensions: ['csv', 'txt', 'parquet'] }]
    });
    return r.canceled ? null : r.filePaths[0];
  });
  handle('agents-pick-folder', async () => {
    const r = await dialog.showOpenDialog(mainWindow, { title: 'Папка памяти сделок', properties: ['openDirectory', 'createDirectory'] });
    return r.canceled ? null : r.filePaths[0];
  });
  try { aegis.resume(); } catch (error) { bridgeLog('aegis', `resume failed: ${error?.message || error}`); }
  try { agents.resume(); } catch (error) { bridgeLog('agents', `resume failed: ${error?.message || error}`); }
  app.on('will-quit', () => agents?.shutdown());
}

async function repairMt5Integration() {
  if (mt5.state().state !== 'online') throw new Error('Сначала подключите уже авторизованный терминал MT5.');
  const result = await installMt5Integration({
    sourceDir: adapterDir,
    terminalPath: mt5.terminalPath(),
    terminalDataPath: mt5.terminalDataPath(),
    commonDataPath: mt5.commonDataPath(),
    token: marketIngestToken
  });
  mt5.setIntegrationMessage(result.message);
  return result;
}

async function connectAndRepairMt5() {
  if (mt5ConnectTask) return mt5ConnectTask;
  mt5ConnectTask = (async () => {
    if (isQuitting) throw new Error('Приложение завершает работу.');
    const response = await fetch(`${localOrigin}/v1/license/status`, { signal: AbortSignal.timeout(5000) });
    const licence = response.ok ? await response.json() : null;
    if (!licence?.valid) {
      mt5.setIntegrationMessage('Сначала активируйте лицензию GOLD-3Po. Подключение к MT5 не выполнялось.');
      return mt5.state();
    }
    const connected = await mt5.connect();
    logStatus(connected);
    if (connected.state !== 'online') return connected;
    try {
      await repairMt5Integration();
    } catch (error) {
      mt5.setIntegrationMessage('MT5 подключён, но автообновление MQL5-компонентов не завершено: ' + (error?.message || String(error)));
    }
    return mt5.state();
  })();
  try { return await mt5ConnectTask; }
  finally { mt5ConnectTask = null; }
}

function logError(error) {
  const message = error instanceof Error ? error.stack || error.message : String(error);
  process.stderr.write(message + '\n');
  bridgeLog('error', message);
}

// The renderer asks for the bridge state every few seconds; logging only changes keeps the file
// readable while still capturing every transition (online → stale → reconnecting → offline).
let lastLoggedStatus = '';
function logStatus(status) {
  const line = [status.state, status.feed, status.accountLabel, status.terminalTickAt ? 'tick ' + status.terminalTickAt : '', status.message].filter(Boolean).join(' | ');
  if (line === lastLoggedStatus) return;
  lastLoggedStatus = line;
  bridgeLog('mt5', line);
}

async function readOrCreateSettings(userDataPath) {
  const settingsPath = path.join(userDataPath, 'settings.json');

  try {
    const settings = JSON.parse(await readFile(settingsPath, 'utf8'));
    if (typeof settings.marketIngestToken !== 'string' || settings.marketIngestToken.length < 24) {
      throw new Error('The local settings file does not contain a valid market ingestion token.');
    }
    return settings;
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;

    const settings = {
      marketIngestToken: randomBytes(32).toString('hex'),
      port: 8787,
      createdAt: new Date().toISOString()
    };
    await writeFile(settingsPath, JSON.stringify(settings, null, 2) + '\n', { encoding: 'utf8', flag: 'wx' });
    return settings;
  }
}

function listen(server, port) {
  return new Promise((resolve, reject) => {
    const onError = error => {
      server.off('listening', onListening);
      reject(error);
    };
    const onListening = () => {
      server.off('error', onError);
      resolve(server.address());
    };
    server.once('error', onError);
    server.once('listening', onListening);
    server.listen(port, '127.0.0.1');
  });
}

async function startLocalApi() {
  const settings = await readOrCreateSettings(userDataPath);
  marketIngestToken = settings.marketIngestToken;
  const port = Number(settings.port || 8787);
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    throw new Error('The local API port in settings.json must be between 1024 and 65535.');
  }

  const storagePath = path.join(userDataPath, 'market-events.jsonl');
  // Licence state lives beside the market archive in userData so it survives
  // app updates and is never written inside the read-only asar package.
  const license = createLicenseManager({
    licenseFile: path.join(userDataPath, 'license.json'),
    stateFile: path.join(userDataPath, 'license-state.json')
  });
  const setupStore = createSetupStore({ file: path.join(userDataPath, 'setups.json') });
  // Zone and MT5 drawing preferences; a separate file so the app's own settings.json (token, port) is never overwritten.
  const settingsStore = createSettingsStore({ file: path.join(userDataPath, 'zone-settings.json') });
  marketServer = createMarketServer({
    token: settings.marketIngestToken,
    storageFile: storagePath,
    license,
    setupStore,
    settingsStore
  }).server;

  const address = await listen(marketServer, port);
  localApiPort = address.port;
  localOrigin = `http://127.0.0.1:${address.port}`;
  return localOrigin;
}

async function stopLocalApi() {
  if (!marketServer?.listening || isClosingServer) return;
  isClosingServer = true;

  const server = marketServer;
  await new Promise(resolve => {
    server.close(() => resolve());
    server.closeAllConnections?.();
  });

  marketServer = null;
  isClosingServer = false;
}

function restoreMainWindow() {
  if (isSmokeTest || isQuitting) return;

  if (!mainWindow || mainWindow.isDestroyed()) {
    if (localOrigin) void createMainWindow().catch(handleStartupFailure);
    return;
  }

  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function createTray() {
  try {
    const icon = nativeImage.createFromPath(appIconPath);
    if (icon.isEmpty()) throw new Error('GOLD-3Po icon asset could not be loaded.');
    const menu = Menu.buildFromTemplate([
      { label: 'Open', click: restoreMainWindow },
      { label: 'Exit', click: () => app.quit() }
    ]);
    tray = new Tray(icon);
    tray.setToolTip(app.getName());
    tray.setContextMenu(menu);
    tray.on('double-click', restoreMainWindow);
  } catch (error) {
    // Keep ordinary window behavior if the desktop cannot provide a tray.
    tray?.destroy();
    tray = null;
    logError(error);
  }
}

const SPLASH_MIN_MS = 2200;
let splashWindow = null;

function showSplash() {
  const splash = new BrowserWindow({
    width: 480,
    height: 560,
    frame: false,
    resizable: false,
    movable: true,
    transparent: false,
    backgroundColor: '#050505',
    alwaysOnTop: true,
    skipTaskbar: true,
    show: false,
    icon: appIconPath,
    title: 'GOLD-3Po',
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true }
  });
  splash.once('ready-to-show', () => splash.show());
  splash.on('closed', () => { if (splashWindow === splash) splashWindow = null; });
  splash.loadFile(fileURLToPath(new URL('./splash.html', import.meta.url))).catch(logError);
  splashWindow = splash;
  return Date.now();
}

function closeSplash(startedAt) {
  const splash = splashWindow;
  if (!splash || splash.isDestroyed()) return;
  const wait = Math.max(0, SPLASH_MIN_MS - (Date.now() - startedAt));
  setTimeout(() => { if (!splash.isDestroyed()) splash.close(); }, wait);
}

// Window size, position and maximized state survive a restart. A saved position that is no longer on
// any screen (a monitor was unplugged) is dropped and the window opens centred.
const windowStatePath = () => path.join(userDataPath, 'window-state.json');
function readWindowState() {
  try {
    const state = JSON.parse(readFileSync(windowStatePath(), 'utf8'));
    const { x, y, width, height } = state.bounds || {};
    if (![width, height].every(Number.isFinite) || width < 1040 || height < 720) return null;
    const bounds = { width: Math.round(width), height: Math.round(height) };
    if ([x, y].every(Number.isFinite)) {
      const visible = screen.getAllDisplays().some(({ workArea: a }) => x + 80 > a.x && x + 80 < a.x + a.width && y + 20 > a.y && y + 20 < a.y + a.height);
      if (visible) Object.assign(bounds, { x: Math.round(x), y: Math.round(y) });
    }
    return { bounds, maximized: state.maximized === true };
  } catch { return null; }
}
function writeWindowState(window) {
  if (!window || window.isDestroyed()) return;
  try {
    const file = windowStatePath(), tmp = file + '.tmp';
    writeFileSync(tmp, JSON.stringify({ bounds: window.getNormalBounds(), maximized: window.isMaximized() }));
    renameSync(tmp, file);
  } catch (error) { logError(error); }
}
// Chromium writes localStorage lazily; push it to disk before the app hides or exits.
function flushStorage() { try { session.defaultSession.flushStorageData(); } catch {} }

function createMainWindow(splashStartedAt) {
  const saved = readWindowState();
  const window = new BrowserWindow({
    width: saved?.bounds.width ?? 1480,
    height: saved?.bounds.height ?? 980,
    ...(Number.isFinite(saved?.bounds.x) ? { x: saved.bounds.x, y: saved.bounds.y } : {}),
    minWidth: 1040,
    minHeight: 720,
    show: false,
    autoHideMenuBar: true,
    backgroundColor: '#101010',
    title: 'GOLD-3Po Market Lab',
    icon: appIconPath,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
      preload: fileURLToPath(new URL('./preload.cjs', import.meta.url))
    }
  });

  mainWindow = window;
  let showOnReady = true;

  let stateTimer = null;
  const rememberWindow = () => { clearTimeout(stateTimer); stateTimer = setTimeout(() => writeWindowState(window), 500); };
  for (const event of ['resize', 'move', 'maximize', 'unmaximize']) window.on(event, rememberWindow);

  const hideToTray = () => {
    clearTimeout(stateTimer); writeWindowState(window); flushStorage();
    if (!tray || isQuitting) return false;
    showOnReady = false;
    window.hide();
    return true;
  };

  window.on('minimize', hideToTray);
  window.on('close', event => {
    if (hideToTray()) event.preventDefault();
  });

  window.webContents.setWindowOpenHandler(({ url }) => {
    try {
      const target = new URL(url);
      if (target.protocol === 'https:') void shell.openExternal(url);
    } catch {
      // Reject malformed or unsupported external URLs.
    }
    return { action: 'deny' };
  });

  window.webContents.on('will-navigate', (event, targetUrl) => {
    try {
      if (new URL(targetUrl).origin !== localOrigin) event.preventDefault();
    } catch {
      event.preventDefault();
    }
  });

  window.once('ready-to-show', () => {
    // maximize() also shows the window, so it only runs when the window is to be shown anyway.
    if (showOnReady && !isQuitting) { if (saved?.maximized) window.maximize(); window.show(); }
    closeSplash(splashStartedAt);
  });
  window.on('closed', () => {
    if (mainWindow === window) mainWindow = null;
  });

  return window.loadURL(localOrigin);
}

async function runSmokeTest() {
  const healthResponse = await fetch(`${localOrigin}/health`, { signal: AbortSignal.timeout(10000) });
  if (!healthResponse.ok) throw new Error(`Health endpoint returned HTTP ${healthResponse.status}.`);

  const health = await healthResponse.json();
  if (health.status !== 'ok' || health.ingestConfigured !== true) {
    throw new Error('The local market API did not report a configured healthy state.');
  }

  const pageResponse = await fetch(localOrigin, { signal: AbortSignal.timeout(10000) });
  if (!pageResponse.ok) throw new Error(`Application page returned HTTP ${pageResponse.status}.`);

  const html = await pageResponse.text();
  if (!html.includes('priceChart') || !html.includes('market-client.js')) {
    throw new Error('The packaged application HTML is missing required workspace elements.');
  }

  for (const asset of ['/app.js', '/market-client.js', '/strategy-client.js', '/alerts-client.js', '/archive-client.js', '/license-client.js', '/mt5-client.js', '/mt5-status.js', '/footprint-candle.js', '/chart-view.js', '/delta-pane.js', '/styles.css']) {
    const response = await fetch(localOrigin + asset, { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error(`Application asset ${asset} returned HTTP ${response.status}.`);
  }

  const appIcon = nativeImage.createFromPath(appIconPath);
  if (appIcon.isEmpty()) throw new Error('The packaged C-3PO application icon could not be loaded.');

  const licenseResponse = await fetch(`${localOrigin}/v1/license/status`, { signal: AbortSignal.timeout(10000) });
  if (!licenseResponse.ok) throw new Error(`Licence status endpoint returned HTTP ${licenseResponse.status}.`);
  const licenseStatus = await licenseResponse.json();
  if (typeof licenseStatus.machineId !== 'string' || !licenseStatus.machineId) {
    throw new Error('The licence endpoint did not report a machine ID.');
  }

  process.stdout.write('GOLD3PO_ELECTRON_SMOKE_OK\n');
  await stopLocalApi();
  app.exit(0);
}

async function bootstrap() {
  if (isQuitting) return;

  apiStartup = startLocalApi();
  try {
    await apiStartup;
  } finally {
    apiStartup = null;
  }
  if (isQuitting) return;

  if (isSmokeTest) {
    await runSmokeTest();
    return;
  }

  const splashStartedAt = showSplash();
  registerMt5Ipc();
  registerAegisIpc();
  createTray();
  await createMainWindow(splashStartedAt);
  // On every launch, attach only to the already-authorized running terminal and repair
  // the MQL5 files there. The MT5 account itself is never logged into or switched.
  void connectAndRepairMt5().catch(error => mt5?.setIntegrationMessage('Автоподключение MT5: ' + (error?.message || String(error))));
}

function handleStartupFailure(error) {
  logError(error);
  if (isSmokeTest) {
    app.exit(1);
    return;
  }

  const reason = error?.code === 'EADDRINUSE'
    ? 'Local port 8787 is already in use. Close the other application using it and restart GOLD-3Po.'
    : (error instanceof Error ? error.message : String(error));

  dialog.showErrorBox(
    'GOLD-3Po Market Lab',
    'The application could not start its local market service.\n\n' + reason
  );
  app.exit(1);
}

function launch() {
  // Chromium needs this directory to acquire its process singleton on first run.
  mkdirSync(userDataPath, { recursive: true });
  if (!app.requestSingleInstanceLock()) {
    app.quit();
    return;
  }

  app.on('second-instance', restoreMainWindow);
  app.on('activate', restoreMainWindow);
  app.on('window-all-closed', () => {
    if (!tray && process.platform !== 'darwin') app.quit();
  });

  app.on('before-quit', event => {
    if (quitReady) return;
    event.preventDefault();
    if (isQuitting) return;
    isQuitting = true;

    // If Exit arrives during startup, close the API once its listen attempt settles.
    void Promise.resolve(apiStartup).catch(() => {})
      .then(() => mt5?.disconnect('Приложение завершает работу.').catch(() => {}))
      .then(stopLocalApi).catch(logError).finally(() => {
        quitReady = true;
        app.quit();
      });
  });

  app.on('will-quit', () => {
    tray?.destroy();
    tray = null;
  });

  app.whenReady().then(bootstrap).catch(error => {
    if (!isQuitting) handleStartupFailure(error);
  });
}

try {
  launch();
} catch (error) {
  handleStartupFailure(error);
}
