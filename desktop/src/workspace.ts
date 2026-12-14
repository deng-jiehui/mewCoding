import type { DesktopApi, ToolMode, WorkspaceDetails, WorktreeAction } from './shared';

type Panel = 'context' | 'skills' | 'memory' | 'tasks' | 'project' | 'integrations';

interface Controls {
  api: DesktopApi;
  configured(): boolean;
  running(): boolean;
  mode(): ToolMode;
  showError(target: HTMLElement, error?: unknown): void;
  confirmAction(title: string, message: string): Promise<boolean>;
  sendPrompt(text: string, skill?: { name: string; args: string }): Promise<void>;
  startAction(action: () => Promise<void>): Promise<void>;
}

const permissionNames: Record<ToolMode, string> = {
  agent: '执行 · 按需确认', plan: '只读', full: '完全访问', strict: '严格规则',
};
const taskStatus: Record<string, string> = { running: '进行中', cancelling: '正在取消', done: '已完成', failed: '失败', cancelled: '已取消' };

function textElement(tag: 'h3' | 'p' | 'pre', text: string) {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}

function card(title: string, lines: string[] = []) {
  const element = document.createElement('section');
  element.className = 'feature-card';
  element.append(textElement('h3', title), ...lines.map((line) => textElement('p', line)));
  return element;
}

function expandable(title: string, body: string) {
  const details = document.createElement('details');
  details.className = 'feature-card';
  const summary = document.createElement('summary');
  summary.textContent = title;
  details.append(summary, textElement('pre', body));
  return details;
}

export function installWorkspacePanel(controls: Controls) {
  const { api } = controls;
  const dialog = document.querySelector<HTMLDialogElement>('#tools-dialog')!;
  const content = document.getElementById('tools-content')!;
  const error = document.getElementById('tools-error')!;
  const tabs = dialog.querySelectorAll<HTMLButtonElement>('[data-panel]');
  const inputDialog = document.querySelector<HTMLDialogElement>('#input-dialog')!;
  const input = document.querySelector<HTMLInputElement>('#action-input')!;
  let current: Panel = 'context';
  let details: WorkspaceDetails | undefined;
  let version = 0;

  function ask(title: string, label: string, required = false) {
    document.getElementById('input-title')!.textContent = title;
    document.getElementById('input-label')!.textContent = label;
    input.value = '';
    input.required = required;
    inputDialog.returnValue = '';
    inputDialog.showModal();
    return new Promise<string | undefined>((resolve) => inputDialog.addEventListener('close', () => {
      resolve(inputDialog.returnValue === 'submit' ? input.value.trim() : undefined);
    }, { once: true }));
  }

  function button(label: string, handle: () => void | Promise<unknown>, disabled = false) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'secondary';
    button.textContent = label;
    button.disabled = disabled;
    button.onclick = async () => {
      button.disabled = true;
      controls.showError(error);
      try { await handle(); }
      catch (failure) { controls.showError(error, failure); }
      finally { button.disabled = disabled; }
    };
    return button;
  }

  function actions(element: HTMLElement, ...buttons: HTMLButtonElement[]) {
    const group = document.createElement('div');
    group.className = 'feature-actions';
    group.append(...buttons);
    element.append(group);
  }

  async function refresh() {
    const request = ++version;
    try {
      const result = await api.request({ operation: 'inspect' });
      if (request !== version || !dialog.open) return;
      details = result;
      render();
    } catch (failure) {
      if (request === version) controls.showError(error, failure);
    }
  }

  async function worktree(action: WorktreeAction) {
    const name = action === 'exit' ? '' : await ask(action === 'enter' ? '进入工作树' : '删除工作树', '工作树名称', true);
    if (name === undefined) return;
    if (action === 'remove' && !await controls.confirmAction('删除工作树', `删除「${name}」对应的工作树和分支？有未提交或未推送变更时，引擎会拒绝删除。`)) return;
    dialog.close();
    await controls.startAction(() => api.worktree(action, name, controls.mode()));
  }

  function render() {
    const info = details;
    if (!info) return;
    const running = controls.running();
    const canPrompt = controls.configured() && !running;
    content.replaceChildren();
    if (current === 'context') {
      const section = card('上下文与权限', [
        info.sessionId ? `会话 ${info.sessionId}` : info.persist ? '发送消息后开始保存会话' : '当前配置已关闭新会话存档',
        `${info.messages} 条上下文消息 · 约 ${info.tokens.toLocaleString()} / ${info.contextWindow.toLocaleString()} token`,
        `${info.offloaded} 项工具输出已移出模型上下文`, `工具模式 · ${permissionNames[controls.mode()]}`,
      ]);
      actions(section, button('整理上下文', async () => {
        dialog.close();
        await controls.startAction(() => api.compact(controls.mode()));
      }, !canPrompt || info.messages < 2), button('审查代码', async () => {
        const target = await ask('审查代码', '指定文件或范围，可留空审查未提交改动');
        if (target === undefined) return;
        dialog.close();
        await controls.sendPrompt(`请审查${target || '当前项目未提交的改动'}，关注正确性、边界情况和可读性，按严重程度列出问题。`);
      }, !canPrompt));
      content.append(section, expandable('权限规则文件', info.ruleFiles.join('\n') || '尚未配置规则文件。'));
      if (info.turnPlan) content.append(expandable('当前任务进度', info.turnPlan));
      for (const turn of info.turns) {
        const summary = card(`轮次 ${turn.id}`, [`${turn.changed} 个文件${turn.undone ? ' · 已撤销' : ''}`]);
        if (turn.checks) summary.append(expandable('验证结果', turn.checks));
        actions(summary, button('查看差异', async () => {
          const diff = await api.request({ operation: 'turn-diff', args: { id: turn.id } });
          summary.querySelector('[data-turn-diff]')?.remove();
          const panel = expandable('文件差异', diff || '本轮没有文件快照。');
          panel.dataset.turnDiff = 'true';
          panel.open = true;
          summary.append(panel);
        }), button('撤销本轮文件改动', async () => {
          if (!await controls.confirmAction('撤销文件改动', `还原轮次 ${turn.id} 的 ${turn.changed} 个文件？后来被修改的文件会保留。`)) return;
          await api.request({ operation: 'turn-undo', args: { id: turn.id, mode: controls.mode() } });
          await refresh();
        }, running || controls.mode() === 'plan' || turn.undone || !turn.changed));
        content.append(summary);
      }
    }
    if (current === 'skills') {
      if (!info.skills.length) content.append(textElement('p', '当前项目没有可用技能。'));
      for (const skill of info.skills) {
        const labels: Record<string, string> = { builtin: '内置', project: '项目', user: '用户' };
        const section = card(skill.name, [skill.description, `${labels[skill.source] ?? skill.source} · ${skill.mode === 'fork' ? '独立执行' : '当前会话'}${skill.active ? ' · 已激活' : ''}`]);
        actions(section, button('使用技能', async () => {
          const args = await ask(skill.name, '给技能的指令或参数，可留空');
          if (args === undefined) return;
          dialog.close();
          await controls.sendPrompt(args ? `使用 ${skill.name} 技能：${args}` : `使用 ${skill.name} 技能`, { name: skill.name, args });
        }, !canPrompt || (skill.mode === 'fork' && ['plan', 'strict'].includes(controls.mode()))));
        content.append(section);
      }
    }
    if (current === 'memory') {
      if (!info.memory) content.append(textElement('p', '当前配置已关闭自动记忆与指令加载。'));
      content.append(expandable('用户记忆', info.notes.user || '暂无用户记忆。'),
        expandable('项目记忆', info.notes.project || '暂无项目记忆。'),
        expandable('生效指令', info.instructions.join('\n\n') || '暂无自定义指令。'));
    }
    if (current === 'tasks') {
      const roles = card('子 Agent', [info.roles.join('、') || '未配置角色', info.background ? '支持后台任务' : '后台执行已由当前配置关闭']);
      actions(roles, button('刷新任务', refresh));
      content.append(roles);
      if (!info.tasks.length) content.append(textElement('p', '当前没有后台任务。可在对话中让 MewCode 委派任务。'));
      for (const task of info.tasks) {
        const section = card(`${task.name} · ${taskStatus[task.status] ?? task.status}`, [task.title]);
        if (task.result) section.append(textElement('pre', task.result));
        if (Object.keys(task.usage).length) section.append(textElement('p', Object.entries(task.usage).map(([name, total]) => `${name} ${total}`).join(' · ')));
        if (task.status === 'cancelling' || task.status === 'cancelled') {
          content.append(section);
          continue;
        }
        const live = task.status === 'running';
        actions(section, button(live ? '停止任务' : '追加指令', async () => {
          if (live) await api.request({ operation: 'task-stop', args: { id: task.id } });
          else {
            const text = await ask('追加指令', '给此子 Agent 的新任务', true);
            if (!text) return;
            await api.request({ operation: 'task-send', args: { id: task.id, text } });
          }
          await refresh();
        }, (!live && (running || controls.mode() === 'plan' || controls.mode() === 'strict'))));
        content.append(section);
      }
    }
    if (current === 'project') {
      const section = card('工作目录', [info.workingDirectory, info.worktree ? `当前工作树 · ${info.worktree}` : info.git ? '当前使用项目目录' : '此目录没有可用的 Git 工作树']);
      const disabled = running || !info.git || controls.mode() === 'plan';
      actions(section, button('进入工作树', () => worktree('enter'), disabled || !!info.worktree),
        button('退出工作树', () => worktree('exit'), disabled || !info.worktree),
        button('删除工作树', () => worktree('remove'), disabled));
      content.append(section);
    }
    if (current === 'integrations') {
      const mcp = card('MCP 服务', info.mcp.length ? info.mcp.map((server) => `${server.name} · ${server.connected ? '已连接' : '未连接'}`) : ['未配置 MCP 服务']);
      actions(mcp, button('连接服务', async () => { await api.request({ operation: 'connect' }); await refresh(); }, running || !info.mcp.some((server) => !server.connected)));
      const hooks = card('Hooks', [info.hooksEnabled ? '已启用 · 在执行和完全访问模式下运行' : '未启用', '启用后会执行已配置的命令、HTTP 请求或自动任务。']);
      for (const hook of info.hooks) hooks.append(textElement('p', `${hook.event} · ${hook.action} · ${hook.source}`));
      actions(hooks, button(info.hooksEnabled ? '关闭 Hooks' : '启用 Hooks', async () => {
        await api.request({ operation: 'hooks', args: { enabled: !info.hooksEnabled } });
        await refresh();
      }, running || !info.hooks.length));
      const toolList = info.tools.map((tool) => `${tool.name}${tool.readOnly ? ' · 只读' : ''}\n${tool.description}`).join('\n\n');
      content.append(mcp, hooks, expandable(`已注册工具（${info.tools.length}）`, toolList));
      if (info.warnings.length) content.append(expandable('配置提示', info.warnings.join('\n')));
    }
  }

  for (const tab of tabs) tab.onclick = () => {
    current = tab.dataset.panel as Panel;
    for (const candidate of tabs) candidate.setAttribute('aria-pressed', String(candidate === tab));
    render();
    void refresh();
  };
  document.getElementById('workspace-tools')!.onclick = () => {
    details = undefined;
    content.replaceChildren(textElement('p', '正在读取工作区…'));
    controls.showError(error);
    dialog.showModal();
    void refresh();
  };
  api.onEvent((event) => {
    if (event.kind === 'done' && dialog.open) void refresh();
  });
}
