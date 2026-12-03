const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('goldMt5', Object.freeze({
  state: () => ipcRenderer.invoke('mt5:state'),
  connect: () => ipcRenderer.invoke('mt5:connect'),
  disconnect: () => ipcRenderer.invoke('mt5:disconnect'),
  refresh: () => ipcRenderer.invoke('mt5:refresh'),
  archive: request => ipcRenderer.invoke('mt5:archive', request),
  installIntegration: () => ipcRenderer.invoke('mt5:install-integration'),
  setZonesVisible: visible => ipcRenderer.invoke('mt5:zones-visible', visible === true)
}));

contextBridge.exposeInMainWorld('goldUpdates', Object.freeze({
  check: () => ipcRenderer.invoke('updates:check'),
  apply: () => ipcRenderer.invoke('updates:apply')
}));

contextBridge.exposeInMainWorld('goldAegis', Object.freeze({
  state: () => ipcRenderer.invoke('aegis:state'),
  start: options => ipcRenderer.invoke('aegis:start', options && typeof options === 'object' ? { ...options } : {}),
  stop: () => ipcRenderer.invoke('aegis:stop'),
  pause: paused => ipcRenderer.invoke('aegis:pause', { paused: paused === true }),
  flatten: () => ipcRenderer.invoke('aegis:flatten'),
  resetHalt: () => ipcRenderer.invoke('aegis:reset-halt')
}));

contextBridge.exposeInMainWorld('goldStudio', Object.freeze({
  list: () => ipcRenderer.invoke('aegis:studio-list'),
  save: (strategy, previous) => ipcRenderer.invoke('aegis:studio-save', { strategy: JSON.parse(JSON.stringify(strategy)), previous: previous || null }),
  remove: name => ipcRenderer.invoke('aegis:studio-remove', { name: String(name) }),
  backtest: options => ipcRenderer.invoke('aegis:studio-backtest', JSON.parse(JSON.stringify(options || {}))),
  progress: () => ipcRenderer.invoke('aegis:studio-progress'),
  last: () => ipcRenderer.invoke('aegis:studio-last'),
  cancel: () => ipcRenderer.invoke('aegis:studio-cancel'),
  pickHistory: () => ipcRenderer.invoke('aegis:studio-pick-history')
}));

contextBridge.exposeInMainWorld('goldAgents', Object.freeze({
  state: () => ipcRenderer.invoke('aegis:agents-state'),
  update: settings => ipcRenderer.invoke('aegis:agents-update', JSON.parse(JSON.stringify(settings || {}))),
  start: () => ipcRenderer.invoke('aegis:agents-start'),
  stop: () => ipcRenderer.invoke('aegis:agents-stop'),
  pickFolder: () => ipcRenderer.invoke('aegis:agents-pick-folder'),
  pickHistory: () => ipcRenderer.invoke('aegis:agents-pick-history'),
  research: names => ipcRenderer.invoke('aegis:agents-research', { names: Array.isArray(names) ? names.map(String) : [] }),
  swarmNow: () => ipcRenderer.invoke('aegis:agents-swarm-now'),
  swarmToggle: on => ipcRenderer.invoke('aegis:agents-swarm-toggle', { on: on === true }),
  checkFeeds: text => ipcRenderer.invoke('aegis:agents-check-feeds', { text: String(text ?? '') })
}));
