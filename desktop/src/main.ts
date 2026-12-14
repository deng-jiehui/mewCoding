import { app, BrowserWindow, dialog, ipcMain, Menu, safeStorage } from 'electron';
import type { IpcMainInvokeEvent } from 'electron';
import { spawn } from 'node:child_process';
import type { ChildProcessByStdio } from 'node:child_process';
import { readFileSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { basename, delimiter, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import type { Readable, Writable } from 'node:stream';
import type { DesktopRequest, DesktopState, EngineEvent, ModelInput, ModelSettings } from './shared';

interface StoredState {
  model?: ModelSettings & { encryptedKey?: string };
  workspace?: string;
}

let window: BrowserWindow | undefined;
type EngineProcess = ChildProcessByStdio<Writable, Readable, Readable>;
let engineProcess: EngineProcess | undefined;
let selectedSession: string | null = null;
let requestId = 0;
const pendingRequests = new Map<number, { resolve(value: unknown): void; reject(error: Error): void }>();
let turnActive = false;
let settings: StoredState = {};
let temporaryKey: string | undefined;

function state(): DesktopState {
  const { model, workspace } = settings;
  return {
    model: model && { protocol: model.protocol, model: model.model, baseUrl: model.baseUrl },
    hasKey: Boolean(temporaryKey || model?.encryptedKey),
    remembersKey: !model || Boolean(model.encryptedKey),
    workspace,
    workspaceName: workspace && (basename(workspace) || workspace),
  };
}

function readSettings(): StoredState {
  try {
    return JSON.parse(readFileSync(join(app.getPath('userData'), 'settings.json'), 'utf8'));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return {};
    dialog.showErrorBox('无法读取 MewCode 设置', String(error));
    return {};
  }
}

function saveSettings(next: StoredState): DesktopState {
  const filename = join(app.getPath('userData'), 'settings.json');
  writeFileSync(`${filename}.tmp`, JSON.stringify(next), { mode: 0o600 });
  renameSync(`${filename}.tmp`, filename);
  settings = next;
  return state();
}

function trustedSender(event: IpcMainInvokeEvent): boolean {
  return Boolean(window && event.sender === window.webContents && event.senderFrame === window.webContents.mainFrame);
}

function closeEngine() {
  const child = engineProcess;
  engineProcess = undefined;
  turnActive = false;
  for (const request of pendingRequests.values()) request.reject(new Error('编程引擎已关闭。'));
  pendingRequests.clear();
  if (!child) return;
  child.stdin.end();
  const timeout = setTimeout(() => child.kill(), 3000);
  timeout.unref();
  child.once('close', () => clearTimeout(timeout));
}

function decryptKey(encryptedKey: string): string {
  try {
    return safeStorage.decryptString(Buffer.from(encryptedKey, 'base64'));
  } catch {
    throw new Error('无法读取已保存的密钥，请在模型设置中重新输入。');
  }
}

function saveModel(input: ModelInput): DesktopState {
  if (input.protocol !== 'openai' && input.protocol !== 'anthropic') throw new Error('请选择模型协议。');
  const model = input.model.trim();
  if (!model) throw new Error('请填写模型名称。');
  let url: URL;
  try {
    url = new URL(input.baseUrl.trim());
  } catch {
    throw new Error('请填写完整的 API 地址。');
  }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('请填写 HTTP 或 HTTPS API 根地址，地址中不能包含凭据、查询参数或片段。');
  }
  const baseUrl = url.href.replace(/\/+$/, '');
  let apiKey = input.apiKey.trim();
  const previous = settings.model;
  const sameEndpoint = previous?.protocol === input.protocol && previous.baseUrl === baseUrl;
  if (!apiKey && sameEndpoint) {
    apiKey = temporaryKey ?? '';
    if (!apiKey && previous.encryptedKey) apiKey = decryptKey(previous.encryptedKey);
  }
  if (!apiKey) throw new Error('请填写此 API 地址的密钥。');
  let encryptedKey: string | undefined;
  if (input.rememberKey) {
    try {
      if (!safeStorage.isEncryptionAvailable() || (process.platform === 'linux' && safeStorage.getSelectedStorageBackend() === 'basic_text')) {
        throw new Error('系统密钥存储不可用');
      }
      encryptedKey = safeStorage.encryptString(apiKey).toString('base64');
    } catch {
      throw new Error('无法通过系统存储保存密钥。请解锁系统密钥存储，或取消勾选「记住 API 密钥」。');
    }
  }
  saveSettings({ ...settings, model: { protocol: input.protocol, model, baseUrl, encryptedKey } });
  temporaryKey = input.rememberKey ? undefined : apiKey;
  closeEngine();
  return state();
}

function send(child: EngineProcess, message: object) {
  child.stdin.write(JSON.stringify(message) + '\n');
}

function requestEngine(child: EngineProcess, request: DesktopRequest) {
  return new Promise((resolve, reject) => {
    const id = ++requestId;
    pendingRequests.set(id, { resolve, reject });
    send(child, { kind: 'request', id, ...request, args: request.args ?? {} });
  });
}

function eventToWindow(event: EngineEvent) {
  window?.webContents.send('engine:event', event);
}

function startEngine(): EngineProcess {
  const { workspace, model } = settings;
  if (!workspace || !statSync(workspace, { throwIfNoEntry: false })?.isDirectory()) {
    throw new Error('工作目录已移动或不可用，请重新选择项目。');
  }
  let apiKey = temporaryKey;
  if (!apiKey && model?.encryptedKey) {
    try { apiKey = decryptKey(model.encryptedKey); } catch { apiKey = undefined; }
  }
  const engine = app.isPackaged
    ? join(process.resourcesPath, 'engine')
    : resolve(__dirname, '..', 'build', 'engine');
  const python = join(engine, process.platform === 'win32' ? 'python.exe' : 'bin/python3.12');
  const env = { ...process.env };
  if (process.platform === 'darwin') {
    env.PATH = [process.env.PATH, '/opt/homebrew/bin', '/usr/local/bin'].filter(Boolean).join(delimiter);
  }

  const child = spawn(python, ['-I', '-B', '-u', '-m', 'mewcode.desktop'], {
    cwd: workspace, env, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
  });
  engineProcess = child;
  let reportedFailure = false;
  const fail = (message: string) => {
    if (engineProcess !== child || reportedFailure) return;
    reportedFailure = true;
    closeEngine();
    eventToWindow({ kind: 'fatal', message });
  };
  child.once('error', (error) => fail(`无法启动编程引擎。${error.message}`));
  child.stdin.on('error', () => fail('与编程引擎的连接已断开。'));
  child.stderr.resume();
  createInterface({ input: child.stdout, crlfDelay: Infinity }).on('line', (line) => {
    if (engineProcess !== child) return;
    let message: EngineEvent | { kind: 'response'; id: number; value: unknown; error?: string };
    try {
      message = JSON.parse(line);
    } catch {
      fail('编程引擎返回了无法读取的消息。');
      return;
    }
    if (message.kind === 'response') {
      const request = pendingRequests.get(message.id);
      pendingRequests.delete(message.id);
      if (message.error !== undefined) request?.reject(new Error(message.error));
      else request?.resolve(message.value);
      return;
    }
    if (message.kind === 'done') turnActive = false;
    if (message.kind === 'session-started') selectedSession = message.id;
    if (message.kind === 'fatal') fail(message.message);
    else eventToWindow(message);
  });
  child.once('close', (code) => fail(`编程引擎已关闭${code === null ? '' : `（退出码 ${code}）`}。`));
  send(child, { protocol: model?.protocol, model: model?.model, baseUrl: model?.baseUrl, apiKey });
  if (selectedSession) {
    const id = selectedSession;
    void requestEngine(child, { operation: 'select', args: { id } }).catch((error: Error) => {
      if (engineProcess !== child || selectedSession !== id) return;
      selectedSession = null;
      eventToWindow({ kind: 'error', message: error.message });
    });
  }
  return child;
}

function validText(value: unknown, limit: number): value is string {
  return typeof value === 'string' && value.length <= limit;
}

function validateRequest(request: DesktopRequest): void {
  const sessionId = (id: unknown) => typeof id === 'string' && /^\d{8}-\d{6}-[a-f0-9]{4}$/.test(id);
  const taskId = (id: unknown) => typeof id === 'string' && /^t\d+$/.test(id);
  const turnId = (id: unknown) => typeof id === 'string' && /^[a-f0-9]{12}$/.test(id);
  let valid = false;
  switch (request?.operation) {
    case 'inspect': case 'connect': valid = true; break;
    case 'history': valid = validText(request.args?.query, 300) && (request.args.archived === null || typeof request.args.archived === 'boolean'); break;
    case 'select': valid = request.args?.id === null || sessionId(request.args?.id); break;
    case 'rename': valid = sessionId(request.args?.id) && validText(request.args?.title, 100) && !!request.args.title.trim(); break;
    case 'archive': valid = sessionId(request.args?.id) && typeof request.args.archived === 'boolean'; break;
    case 'delete': valid = sessionId(request.args?.id); break;
    case 'hooks': valid = typeof request.args?.enabled === 'boolean'; break;
    case 'task-stop': valid = taskId(request.args?.id); break;
    case 'turn-diff': valid = turnId(request.args?.id); break;
    case 'turn-undo': valid = turnId(request.args?.id) && ['agent', 'full', 'strict'].includes(request.args.mode); break;
    case 'task-send': valid = taskId(request.args?.id) && validText(request.args?.text, 10_000) && !!request.args.text.trim(); break;
  }
  if (!valid) throw new Error('无效的桌面操作。');
}

function startTurn(mode: unknown, message: object, needsModel: boolean) {
  if (turnActive) throw new Error('请等待当前回复完成。');
  if (mode !== 'agent' && mode !== 'plan' && mode !== 'full' && mode !== 'strict') throw new Error('工具模式无效。');
  if (needsModel) {
    const { model } = settings;
    if (!model || !(temporaryKey || (model.encryptedKey && decryptKey(model.encryptedKey)))) {
      throw new Error('请先配置模型和 API 密钥。');
    }
  }
  const child = engineProcess ?? startEngine();
  turnActive = true;
  send(child, { ...message, mode });
}

function registerIpc() {
  ipcMain.handle('desktop:state', (event) => {
    if (trustedSender(event)) return state();
  });
  ipcMain.handle('desktop:workspace', async (event) => {
    if (!trustedSender(event) || !window) return;
    const result = await dialog.showOpenDialog(window, {
      properties: ['openDirectory'], defaultPath: settings.workspace,
    });
    if (result.canceled || result.filePaths[0] === settings.workspace) return state();
    closeEngine();
    selectedSession = null;
    return saveSettings({ ...settings, workspace: result.filePaths[0] });
  });
  ipcMain.handle('desktop:model', (event, input) => {
    if (trustedSender(event)) return saveModel(input);
  });
  ipcMain.handle('engine:request', async (event, request: DesktopRequest) => {
    if (!trustedSender(event)) return;
    validateRequest(request);
    const child = engineProcess ?? startEngine();
    const result = await requestEngine(child, request);
    if (engineProcess === child) {
      if (request.operation === 'select') selectedSession = request.args.id;
      if (request.operation === 'delete' && selectedSession === request.args.id) selectedSession = null;
    }
    return result;
  });
  ipcMain.handle('engine:prompt', (event, text, mode, skill) => {
    if (!trustedSender(event)) return;
    if (!validText(text, 100_000) || !text.trim()) {
      throw new Error('消息为空或超过长度限制。');
    }
    if (skill !== undefined && (!validText(skill?.name, 100) || !validText(skill?.args, 10_000))) throw new Error('技能参数无效。');
    startTurn(mode, { kind: 'prompt', text, skill: skill?.name, skillArgs: skill?.args }, true);
  });
  ipcMain.handle('engine:compact', (event, mode) => {
    if (trustedSender(event)) startTurn(mode, { kind: 'compact' }, true);
  });
  ipcMain.handle('engine:worktree', (event, action, name, mode) => {
    if (!trustedSender(event)) return;
    if (!['enter', 'exit', 'remove'].includes(action) || !validText(name, 100) || (action !== 'exit' && !name.trim())) {
      throw new Error('无效的工作树操作。');
    }
    startTurn(mode, { kind: 'worktree', action, args: action === 'exit' ? {} : { name } }, false);
  });
  ipcMain.handle('engine:answer', (event, id, choice) => {
    if (trustedSender(event) && engineProcess && Number.isSafeInteger(id) && ['y', 'n', 'a', 'p'].includes(choice)) {
      send(engineProcess, { kind: 'answer', id, choice });
    }
  });
  ipcMain.handle('engine:stop', (event) => {
    if (trustedSender(event) && engineProcess && turnActive) send(engineProcess, { kind: 'cancel' });
  });
}

function openWindow() {
  const browser = new BrowserWindow({
    width: 1120,
    height: 770,
    minWidth: 620,
    minHeight: 450,
    title: 'MewCode',
    backgroundColor: '#151715',
    icon: join(__dirname, 'icon.png'),
    webPreferences: {
      preload: join(__dirname, 'preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false,
    },
  });
  window = browser;
  browser.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  browser.webContents.on('will-navigate', (event) => event.preventDefault());
  browser.on('closed', () => {
    window = undefined;
    closeEngine();
  });
  void browser.loadFile(join(__dirname, 'index.html'));
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (!window) return openWindow();
    if (window.isMinimized()) window.restore();
    window.focus();
  });
  void app.whenReady().then(() => {
    if (process.platform !== 'darwin') Menu.setApplicationMenu(null);
    settings = readSettings();
    registerIpc();
    openWindow();
    app.on('activate', () => { if (!window) openWindow(); });
  });
  app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });
}
