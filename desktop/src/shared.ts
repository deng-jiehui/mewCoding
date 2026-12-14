export type Protocol = 'openai' | 'anthropic';
export type ToolMode = 'agent' | 'plan' | 'full' | 'strict';
export type Approval = 'y' | 'n' | 'a' | 'p';

export interface ModelSettings {
  protocol: Protocol;
  model: string;
  baseUrl: string;
}

export interface DesktopState {
  model?: ModelSettings;
  hasKey: boolean;
  remembersKey: boolean;
  workspace?: string;
  workspaceName?: string;
}

export interface ModelInput extends ModelSettings {
  apiKey: string;
  rememberKey: boolean;
}

export interface SessionSummary {
  id: string;
  title: string;
  updatedAt: number;
  archived: boolean;
}

export type HistoryMessage =
  | { kind: 'user' | 'assistant'; text: string }
  | { kind: 'tool'; name: string; input: object; text?: string; failed?: boolean };

export interface ConversationSnapshot {
  id: string | null;
  messages: HistoryMessage[];
  repaired: boolean;
  badLines: number;
}

export interface WorkspaceDetails {
  sessionId: string | null;
  persist: boolean;
  memory: boolean;
  messages: number;
  tokens: number;
  contextWindow: number;
  offloaded: number;
  workingDirectory: string;
  worktree: string | null;
  git: boolean;
  hooksEnabled: boolean;
  hooks: { event: string; action: string; source: string }[];
  warnings: string[];
  ruleFiles: string[];
  instructions: string[];
  notes: { user: string; project: string };
  skills: { name: string; description: string; source: string; mode: string; active: boolean }[];
  roles: string[];
  background: boolean;
  tasks: { id: string; name: string; title: string; status: string; result: string | null; usage: Record<string, number> }[];
  turns: { id: string; changed: number; undone: boolean; checks: string }[];
  turnPlan: string;
  mcp: { name: string; connected: boolean }[];
  tools: { name: string; description: string; readOnly: boolean }[];
}

export type DesktopRequest =
  | { operation: 'history'; args: { query: string; archived: boolean | null } }
  | { operation: 'select'; args: { id: string | null } }
  | { operation: 'rename'; args: { id: string; title: string } }
  | { operation: 'archive'; args: { id: string; archived: boolean } }
  | { operation: 'delete'; args: { id: string } }
  | { operation: 'inspect' | 'connect'; args?: undefined }
  | { operation: 'hooks'; args: { enabled: boolean } }
  | { operation: 'task-stop'; args: { id: string } }
  | { operation: 'turn-diff'; args: { id: string } }
  | { operation: 'turn-undo'; args: { id: string; mode: ToolMode } }
  | { operation: 'task-send'; args: { id: string; text: string } };

interface DesktopResults {
  history: SessionSummary[];
  select: ConversationSnapshot;
  inspect: WorkspaceDetails;
  rename: null;
  archive: null;
  delete: null;
  connect: null;
  hooks: null;
  'task-stop': string;
  'turn-diff': string;
  'turn-undo': string;
  'task-send': string;
}

export type WorktreeAction = 'enter' | 'exit' | 'remove';

export type EngineEvent =
  | { kind: 'ready'; warnings: string[] }
  | { kind: 'text'; text: string }
  | { kind: 'permission'; id: number; name: string; detail: string }
  | { kind: 'permission-closed'; id: number; choice: Approval | null }
  | { kind: 'tool-start'; id: string; name: string; input: object }
  | { kind: 'tool-end'; id: string; text: string; failed: boolean }
  | { kind: 'error' | 'notice'; message: string }
  | { kind: 'compacted'; action: string; detail: string }
  | { kind: 'usage'; usage: Record<string, number> }
  | { kind: 'session-started'; id: string }
  | { kind: 'fatal'; message: string }
  | { kind: 'verification'; command: string; status: 'passed' | 'failed' | 'skipped' | 'cancelled'; exit_code: number | null; output: string; workspace: string | null }
  | { kind: 'done'; reason: string };

export interface DesktopApi {
  state(): Promise<DesktopState>;
  chooseWorkspace(): Promise<DesktopState>;
  saveModel(settings: ModelInput): Promise<DesktopState>;
  request<Request extends DesktopRequest>(request: Request): Promise<DesktopResults[Request['operation']]>;
  prompt(text: string, mode: ToolMode, skill?: { name: string; args: string }): Promise<void>;
  compact(mode: ToolMode): Promise<void>;
  worktree(action: WorktreeAction, name: string, mode: ToolMode): Promise<void>;
  answer(id: number, choice: Approval): Promise<void>;
  stop(): Promise<void>;
  onEvent(listener: (event: EngineEvent) => void): void;
}
