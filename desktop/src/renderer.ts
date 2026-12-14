import DOMPurify from 'dompurify';
import { marked } from 'marked';
import type { Approval, ConversationSnapshot, DesktopApi, DesktopState, EngineEvent, Protocol, SessionSummary, ToolMode } from './shared';
import { installWorkspacePanel } from './workspace';
import './style.css';

declare global {
  interface Window { mewcode: DesktopApi }
}

function element<T extends HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

const api = window.mewcode;
const workspaceButton = element<HTMLButtonElement>('workspace');
const settingsButton = element<HTMLButtonElement>('settings');
const newChatButton = element<HTMLButtonElement>('new-chat');
const sendButton = element<HTMLButtonElement>('send');
const stopButton = element<HTMLButtonElement>('stop');
const composer = element<HTMLFormElement>('composer');
const messageInput = element<HTMLTextAreaElement>('message');
const mode = element<HTMLSelectElement>('mode');
const chat = element('messages');
const scroll = element('chat-scroll');
const chatError = element('chat-error');
const modelDialog = element<HTMLDialogElement>('model-dialog');
const form = element<HTMLFormElement>('model-form');
const protocol = element<HTMLSelectElement>('protocol');
const baseUrl = element<HTMLInputElement>('base-url');
const modelName = element<HTMLInputElement>('model-name');
const apiKey = element<HTMLInputElement>('api-key');
const rememberKey = element<HTMLInputElement>('remember-key');
const settingsError = element('settings-error');
const saveButton = element<HTMLButtonElement>('save-model');
const historySearch = element<HTMLInputElement>('history-search');
const historyList = element<HTMLUListElement>('history-list');
const archiveButton = element<HTMLButtonElement>('archived');
const sessionDialog = element<HTMLDialogElement>('session-dialog');
const sessionForm = element<HTMLFormElement>('session-form');
const sessionTitle = element<HTMLInputElement>('session-title');
const sessionError = element('session-error');
const confirmDialog = element<HTMLDialogElement>('confirm-dialog');

const defaults = { openai: 'https://api.openai.com/v1', anthropic: 'https://api.anthropic.com' };
let state: DesktopState = { hasKey: false, remembersKey: true };
let running = false;
let busy = false;
let stopping = false;
let activeSession: string | null = null;
let sessions: SessionSummary[] = [];
let editingSession: SessionSummary | undefined;
let archived = false;
let historyVersion = 0;
let historyTimer: ReturnType<typeof setTimeout> | undefined;
let reply: { body: HTMLElement; text: string } | undefined;
const tools = new Map<string, ReturnType<typeof toolCard>>();
const approvals = new Map<number, HTMLElement>();

function showError(target: HTMLElement, error?: unknown) {
  target.textContent = error instanceof Error ? error.message.replace(/^Error invoking remote method '[^']+': Error: /, '') : '';
  target.hidden = !target.textContent;
}

function configured() {
  return Boolean(state.workspace && state.model && state.hasKey);
}

function render() {
  const workspaceValue = element('workspace-value');
  workspaceValue.textContent = state.workspaceName ?? '选择项目目录';
  workspaceValue.title = state.workspace ?? '';
  const modelValue = element('model-value');
  modelValue.textContent = state.model?.model ?? '尚未配置模型';
  modelValue.title = state.model?.model ?? '';
  const ready = configured();
  sendButton.disabled = !ready || busy || !messageInput.value.trim();
  sendButton.hidden = running;
  stopButton.hidden = !running;
  stopButton.disabled = stopping;
  stopButton.textContent = stopping ? '正在停止…' : '停止生成';
  workspaceButton.disabled = busy || running;
  settingsButton.disabled = busy || running;
  newChatButton.disabled = busy || running;
  element<HTMLButtonElement>('workspace-tools').disabled = !state.workspace || busy;
  historySearch.disabled = !state.workspace;
  archiveButton.disabled = !state.workspace;
  for (const button of historyList.querySelectorAll('button')) button.disabled = busy || running;
  mode.disabled = running;
  messageInput.disabled = !ready;
  element('welcome').hidden = chat.childElementCount > 0;
  element('indicator').classList.toggle('active', running);
  element('status').textContent = running ? '正在生成' : ready ? '准备就绪' : '等待配置';
  let detail = '选择项目目录并配置模型，即可开始。';
  if (state.model && !state.hasKey) detail = '请在模型设置中输入 API 密钥。';
  if (ready) detail = `可以询问代码、分析方案或在「${state.workspaceName}」中协作。`;
  element('welcome-detail').textContent = detail;
}

function resetChat(snapshot?: ConversationSnapshot, title = '新对话') {
  chat.replaceChildren();
  activeSession = snapshot?.id ?? null;
  mode.value = 'agent';
  reply = undefined;
  tools.clear();
  approvals.clear();
  element('chat-title').textContent = title;
  element('usage').textContent = '';
  messageInput.value = '';
  for (const message of snapshot?.messages ?? []) {
    if (message.kind === 'tool') {
      const card = toolCard(message.name, message.input);
      updateTool(card, message.text, message.failed);
    } else if (message.kind === 'user') appendMessage('user-message', message.text);
    else renderReply(appendMessage('assistant-message reply'), message.text);
  }
  if (snapshot?.repaired || snapshot?.badLines) appendMessage('notice', '已恢复可继续使用的对话上下文。');
  showError(chatError);
  render();
  scrollToLatest();
}

function renderHistory() {
  historyList.replaceChildren();
  for (const session of sessions) {
    const row = document.createElement('li');
    row.className = 'history-row';
    const title = document.createElement('button');
    title.className = 'history-title';
    title.textContent = session.title;
    title.title = `${session.title}\n${new Date(session.updatedAt).toLocaleString()}`;
    if (session.id === activeSession) title.setAttribute('aria-current', 'true');
    title.onclick = () => void openSession(session);
    const options = document.createElement('button');
    options.className = 'quiet chat-options';
    options.textContent = '⋯';
    options.setAttribute('aria-label', `${session.title}的会话选项`);
    options.onclick = () => {
      editingSession = session;
      sessionTitle.value = session.title;
      element('session-archive').textContent = session.archived ? '取消归档' : '归档';
      showError(sessionError);
      sessionDialog.showModal();
    };
    row.append(title, options);
    historyList.append(row);
  }
  render();
}

async function refreshHistory() {
  const version = ++historyVersion;
  const status = element('history-status');
  const query = historySearch.value.trim();
  element('history-label').textContent = query ? '搜索结果' : archived ? '已归档对话' : '最近对话';
  if (!state.workspace) {
    sessions = [];
    status.textContent = '选择项目后查看历史';
    renderHistory();
    return;
  }
  try {
    const rows = await api.request({ operation: 'history', args: { query, archived: query && !archived ? null : archived } });
    if (version !== historyVersion) return;
    sessions = rows;
    status.textContent = rows.length ? '' : query ? '找不到匹配的对话' : archived ? '暂无归档对话' : '暂无会话记录';
    renderHistory();
  } catch (error) {
    if (version !== historyVersion) return;
    status.textContent = '无法读取会话记录';
    showError(chatError, error);
  }
}

async function openSession(session?: SessionSummary) {
  if (busy || running || (session?.id && session.id === activeSession)) return;
  busy = true;
  render();
  try {
    const snapshot = state.workspace ? await api.request({ operation: 'select', args: { id: session?.id ?? null } }) : undefined;
    resetChat(snapshot, session?.title);
    renderHistory();
  } catch (error) {
    showError(chatError, error);
  } finally {
    busy = false;
    render();
    messageInput.focus();
  }
}

historySearch.addEventListener('input', () => {
  clearTimeout(historyTimer);
  historyVersion++;
  historyTimer = setTimeout(() => void refreshHistory(), 150);
});
archiveButton.onclick = () => {
  archived = !archived;
  archiveButton.setAttribute('aria-pressed', String(archived));
  void refreshHistory();
};
document.addEventListener('keydown', (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
    event.preventDefault();
    historySearch.focus();
    historySearch.select();
  }
});

function confirmAction(title: string, message: string): Promise<boolean> {
  element('confirm-title').textContent = title;
  element('confirm-message').textContent = message;
  confirmDialog.returnValue = 'cancel';
  confirmDialog.showModal();
  return new Promise((resolve) => confirmDialog.addEventListener('close', () => resolve(confirmDialog.returnValue === 'confirm'), { once: true }));
}

for (const button of document.querySelectorAll<HTMLButtonElement>('[data-close]')) {
  button.onclick = () => button.closest('dialog')?.close();
}

async function editSession(operation: 'rename' | 'archive' | 'delete') {
  const session = editingSession;
  if (!session) return;
  const id = session.id;
  try {
    const title = sessionTitle.value.trim();
    if (operation === 'delete') {
      if (!await confirmAction('删除会话', `永久删除「${session.title}」及其本地消息记录？`)) return;
      await api.request({ operation, args: { id } });
      if (activeSession === id) resetChat();
    } else if (operation === 'archive') {
      await api.request({ operation, args: { id, archived: !session.archived } });
    } else {
      if (!title || title === session.title) { sessionDialog.close(); return; }
      await api.request({ operation, args: { id, title } });
      if (activeSession === id) element('chat-title').textContent = title;
    }
    sessionDialog.close();
    await refreshHistory();
  } catch (error) {
    showError(sessionError, error);
  }
}

sessionForm.onsubmit = (event) => { event.preventDefault(); void editSession('rename'); };
element('session-archive').onclick = () => void editSession('archive');
element('session-delete').onclick = () => void editSession('delete');

workspaceButton.addEventListener('click', async () => {
  busy = true;
  render();
  try {
    const oldWorkspace = state.workspace;
    state = await api.chooseWorkspace();
    if (oldWorkspace !== state.workspace) {
      historySearch.value = '';
      archiveButton.setAttribute('aria-pressed', 'false');
      archived = false;
      sessions = [];
      renderHistory();
      resetChat();
      await refreshHistory();
    }
  } catch (error) {
    showError(chatError, error);
  } finally {
    busy = false;
    render();
  }
});

function updateKeyHint() {
  const saved = state.model;
  const canReuse = state.hasKey && saved?.protocol === protocol.value && saved.baseUrl === baseUrl.value.trim().replace(/\/+$/, '');
  apiKey.required = !canReuse;
  apiKey.placeholder = canReuse ? '留空以保留当前密钥' : '';
}

settingsButton.addEventListener('click', () => {
  protocol.value = state.model?.protocol ?? 'openai';
  baseUrl.value = state.model?.baseUrl ?? defaults.openai;
  modelName.value = state.model?.model ?? '';
  rememberKey.checked = state.remembersKey;
  showError(settingsError);
  updateKeyHint();
  modelDialog.showModal();
});
protocol.addEventListener('change', () => {
  baseUrl.value = state.model?.protocol === protocol.value ? state.model.baseUrl : defaults[protocol.value as Protocol];
  updateKeyHint();
});
baseUrl.addEventListener('input', updateKeyHint);
element('close-settings').addEventListener('click', () => modelDialog.close());
modelDialog.addEventListener('close', () => { apiKey.value = ''; });
form.addEventListener('submit', async (event) => {
  event.preventDefault();
  saveButton.disabled = true;
  try {
    state = await api.saveModel({
      protocol: protocol.value as Protocol,
      model: modelName.value,
      baseUrl: baseUrl.value,
      apiKey: apiKey.value,
      rememberKey: rememberKey.checked,
    });
    modelDialog.close();
    mode.value = 'agent';
    render();
  } catch (error) {
    showError(settingsError, error);
  } finally {
    saveButton.disabled = false;
  }
});

function appendMessage(className: string, text?: string): HTMLElement {
  const block = document.createElement('div');
  block.className = className;
  if (text !== undefined) block.textContent = text;
  chat.append(block);
  return block;
}

function scrollToLatest() {
  scroll.scrollTop = scroll.scrollHeight;
}

function finishReply() {
  if (!reply) return;
  renderReply(reply.body, reply.text);
  reply = undefined;
}

function renderReply(body: HTMLElement, text: string) {
  const html = marked.parse(text, { async: false });
  const content = DOMPurify.sanitize(html, {
    ALLOWED_TAGS: ['p', 'br', 'em', 'strong', 'del', 'code', 'pre', 'blockquote', 'hr', 'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'table', 'thead', 'tbody', 'tr', 'th', 'td'],
    ALLOWED_ATTR: [],
    RETURN_DOM_FRAGMENT: true,
  });
  body.replaceChildren(content ?? text);
  const actions = document.createElement('div');
  actions.className = 'reply-action';
  const copy = document.createElement('button');
  copy.className = 'quiet';
  copy.textContent = '复制回复';
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(text); copy.textContent = '已复制'; }
    catch (error) { showError(chatError, error); }
  };
  actions.append(copy);
  body.append(actions);
}

function showPermission(event: Extract<EngineEvent, { kind: 'permission' }>) {
  const card = appendMessage('approval');
  approvals.set(event.id, card);
  const title = document.createElement('strong');
  title.textContent = `允许执行 ${event.name}？`;
  const detail = document.createElement('pre');
  detail.textContent = event.detail;
  const actions = document.createElement('div');
  actions.className = 'approval-actions';
  for (const [choice, label] of [['n', '拒绝'], ['a', '本会话允许'], ['p', '为项目记住'], ['y', '允许一次']] as const) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = choice === 'y' ? 'primary' : 'secondary';
    button.textContent = label;
    button.onclick = async () => {
      for (const action of actions.querySelectorAll('button')) action.disabled = true;
      try {
        await api.answer(event.id, choice);
      } catch (error) {
        for (const action of actions.querySelectorAll('button')) action.disabled = false;
        showError(chatError, error);
      }
    };
    actions.append(button);
  }
  card.append(title, detail, actions);
}

const toolNames: Record<string, string> = {
  read_file: '读取文件', write_file: '写入文件', edit_file: '编辑文件',
  find_files: '查找文件', search_code: '搜索代码', web_search: '搜索网页', run_command: '执行命令',
  update_plan: '更新任务进度',
  skill: '使用技能', agent: '委派任务', task_list: '查询任务', task_get: '查看任务',
  task_stop: '停止任务', send_message: '追加任务', worktree_enter: '进入工作树',
  worktree_exit: '退出工作树', worktree_remove: '删除工作树',
};

const approvalLabels: Record<Approval, string> = { y: '已允许一次', n: '已拒绝', a: '本会话已允许', p: '已为项目保存规则' };

function toolCard(toolName: string, input: object) {
  const card = document.createElement('details');
  card.className = 'tool';
  const summary = document.createElement('summary');
  const args = document.createElement('pre');
  args.textContent = JSON.stringify(input, null, 2);
  const output = document.createElement('pre');
  output.hidden = true;
  const name = toolNames[toolName] ?? toolName;
  summary.textContent = `${name} · 进行中`;
  card.append(summary, args, output);
  chat.append(card);
  return { summary, output, name };
}

function updateTool(tool: ReturnType<typeof toolCard>, text?: string, failed?: boolean) {
  tool.summary.textContent = `${tool.name} · ${text === undefined ? '已中断' : failed ? '未完成' : '已完成'}`;
  tool.output.textContent = text ?? '';
  tool.output.hidden = text === undefined;
}

api.onEvent((event) => {
  const follow = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 100;
  switch (event.kind) {
    case 'ready':
      break;
    case 'session-started':
      activeSession = event.id;
      void refreshHistory();
      break;
    case 'text':
      reply ??= { body: appendMessage('assistant-message reply'), text: '' };
      reply.text += event.text;
      reply.body.textContent = reply.text;
      break;
    case 'permission':
      element<HTMLDialogElement>('tools-dialog').close();
      showPermission(event);
      break;
    case 'permission-closed': {
      const actions = approvals.get(event.id)?.querySelector('.approval-actions');
      if (actions) actions.textContent = event.choice ? approvalLabels[event.choice] : '请求已结束';
      approvals.delete(event.id);
      break;
    }
    case 'tool-start': {
      finishReply();
      tools.set(event.id, toolCard(event.name, event.input));
      break;
    }
    case 'tool-end': {
      const tool = tools.get(event.id);
      if (!tool) break;
      updateTool(tool, event.text, event.failed);
      tools.delete(event.id);
      break;
    }
    case 'error':
      finishReply();
      appendMessage('notice error', event.message);
      break;
    case 'notice':
      appendMessage('notice', event.message);
      break;
    case 'compacted':
      appendMessage('notice', `上下文整理 · ${event.detail}`);
      break;
    case 'usage': {
      const input = event.usage.input_tokens;
      const output = event.usage.output_tokens;
      if (input !== undefined || output !== undefined) element('usage').textContent = `输入 ${input?.toLocaleString() ?? '—'} · 输出 ${output?.toLocaleString() ?? '—'} token`;
      break;
    }
    case 'verification': {
      const labels = { passed: '通过', failed: '未通过', skipped: '未运行', cancelled: '已取消' };
      const workspace = event.workspace ? ` · ${event.workspace}` : '';
      appendMessage('notice', `验证 · ${labels[event.status]} · ${event.command}${workspace}\n${event.output}`);
      break;
    }
    case 'fatal':
    case 'done':
      finishReply();
      running = false;
      stopping = false;
      for (const tool of tools.values()) updateTool(tool);
      tools.clear();
      if (event.kind === 'fatal') {
        for (const card of approvals.values()) {
          const actions = card.querySelector('.approval-actions');
          if (actions) actions.textContent = '请求已结束';
        }
        approvals.clear();
        appendMessage('notice error', event.message);
      } else if (event.reason === 'cancelled') appendMessage('notice', '已停止生成。');
      else if (event.reason === 'max_iterations') appendMessage('notice', '已达到本轮工具调用上限，可以继续发送消息。');
      else if (event.reason === 'truncated') appendMessage('notice', '模型输出达到上限，本轮尚未完成。');
      else if (event.reason === 'unknown_tool') appendMessage('notice', '模型连续调用了未知工具，已停止。');
      if (event.kind === 'done') void refreshHistory();
      render();
      break;
  }
  render();
  if (follow || event.kind === 'permission') scrollToLatest();
});

newChatButton.onclick = () => void openSession();

messageInput.addEventListener('input', render);
messageInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (!running && !sendButton.disabled) composer.requestSubmit();
  }
});
async function sendPrompt(text: string, skill?: { name: string; args: string }) {
  if (running || busy || !text || !configured()) return;
  showError(chatError);
  running = true;
  const firstMessage = !chat.querySelector('.user-message');
  const question = appendMessage('user-message', text);
  if (firstMessage) element('chat-title').textContent = text;
  messageInput.value = '';
  render();
  scrollToLatest();
  try {
    await api.prompt(text, mode.value as ToolMode, skill);
  } catch (error) {
    question.remove();
    if (firstMessage) element('chat-title').textContent = '新对话';
    running = false;
    messageInput.value = text;
    render();
    showError(chatError, error);
  }
}

composer.addEventListener('submit', (event) => {
  event.preventDefault();
  void sendPrompt(messageInput.value.trim());
});

installWorkspacePanel({
  api, configured, running: () => running, mode: () => mode.value as ToolMode,
  showError, confirmAction, sendPrompt,
  startAction: async (action) => {
    if (running || busy) return;
    showError(chatError);
    running = true;
    render();
    try { await action(); }
    catch (error) { running = false; render(); showError(chatError, error); }
  },
});

stopButton.addEventListener('click', async () => {
  stopping = true;
  render();
  try {
    await api.stop();
  } catch (error) {
    stopping = false;
    render();
    showError(chatError, error);
  }
});

void api.state().then(async (saved) => {
  state = saved;
  render();
  await refreshHistory();
}).catch((error) => showError(chatError, error));
