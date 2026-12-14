import { contextBridge, ipcRenderer } from 'electron';
import type { DesktopApi } from './shared';

const api: DesktopApi = {
  state: () => ipcRenderer.invoke('desktop:state'),
  chooseWorkspace: () => ipcRenderer.invoke('desktop:workspace'),
  saveModel: (settings) => ipcRenderer.invoke('desktop:model', settings),
  request: (request) => ipcRenderer.invoke('engine:request', request),
  prompt: (text, mode, skill) => ipcRenderer.invoke('engine:prompt', text, mode, skill),
  compact: (mode) => ipcRenderer.invoke('engine:compact', mode),
  worktree: (action, name, mode) => ipcRenderer.invoke('engine:worktree', action, name, mode),
  answer: (id, choice) => ipcRenderer.invoke('engine:answer', id, choice),
  stop: () => ipcRenderer.invoke('engine:stop'),
  onEvent: (listener) => ipcRenderer.on('engine:event', (_event, message) => listener(message)),
};

contextBridge.exposeInMainWorld('mewcode', api);
