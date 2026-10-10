# MewCode · Phase 8 实施计划（Plan）

> 依 [spec.md](spec.md)。新增 `src/mewcode/memory/` 包；不动 Provider / 压缩 / 权限核心。

## 架构

```
memory/
├── instructions.py  # 三层指令文件 + @include 解析（纯函数，零副作用）
├── session.py       # SessionStore：JSONL 追加 / 扫描 / 恢复修复 / GC
├── notes.py         # NoteStore：笔记文件 + 索引重建 + LLM ops 更新
└── __init__.py      # MemoryManager 门面（供 app.py 一处装配）
```

## 依赖与集成点

```
cli.py                run_repl(cfg, provider, registry, permission)
                          │
app.py  ┌──────────────┼────────────────────┐
        │ instructions.load(cwd, home)      │  → extra_modules
        │ SessionStore(cwd)  ──bind──→ conv.listener
        │ NoteStore(cwd, home) → index → extra_modules（每次 ask 重读）
        │ /resume → store.load → conv.replace_range → compactor
        │ AgentDone(completed) → create_task(notes.update(...))
        └──────────────┴────────────────────┘
```

## 实施步骤

### T1 指令文件

`instructions.py`：

```python
def load_instructions(cwd: Path, home: Path) -> list[SystemBlock]:
    """三层加载 + include 展开 + 拼接为 SystemBlock(cache=False)。"""

def _expand(text: str, root: Path, visited: set[Path], depth: int) -> str:
    """@relpath 行展开；超深/越界/缺失/循环 → 行尾附注跳过。"""
```

- 正则 `^@(\S+)` 逐行处理
- 每层文件缺失 → 跳过该层
- 测试：三层顺序、include 展开、深度 5 截断、循环 visited、越界拦截、缺失附注

### T2 会话存档

`session.py`：

```python
class SessionStore:
    def __init__(self, cwd: Path) -> None
    def new_session(self) -> str            # 生成 id，懒建文件
    def bind(self, conv: Conversation)      # 挂 listener
    # listener 协议
    def message_added(self, msg)            # append m 行
    def history_rebuilt(self, conv)         # append compact 标记 + 全量 m 行
    def list_sessions(self) -> list[Meta]   # 扫描算元信息
    def load(self, ident: str) -> LoadResult  # 解析+修复，ident=N 或 id 前缀
    def gc(self, days=30)                   # 删过期
```

`Conversation` 构造注入 `listener`（默认 None，四处调用点）。每行 `flush()+fsync`。

- 序列化/反序列化互为往返，ReminderBlock 保留
- `load` 返回 `(messages, warnings)`；悬空配对截断逻辑独立函数可测
- 测试：m/compact 行往返、坏行跳过、悬空截断、compact 标记优先、meta 扫描、GC

### T3 自动笔记

`notes.py`：

```python
class NoteStore:
    def __init__(self, cwd: Path, home: Path) -> None
    def index_text(self, scope) -> str      # 扫描目录 → MEMORY.md 文本
    async def update(self, provider, user_text, asst_text) -> int
    """LLM 提取 → 解析 ops → 应用 → 重生成索引。返回应用条数。"""
    def _parse_ops(self, text) -> list[Op]  # 容错解析
    def _apply(self, ops) -> int            # write/delete
    def rebuild_index(self, scope)          # 目录 → MEMORY.md
```

- frontmatter：生成用 `yaml.safe_dump`，解析手写 `---` 块切分 + `yaml.safe_load`
- `should_update(user_text) -> bool`：5 回合计数 + 关键词检测，封装触发决策
- slug：name → 小写、非字母数字→`_`、截 40 字
- 测试：write 建文件+frontmatter、同名覆盖、delete、索引重生成、200 行截断、坏 JSON/缺字段丢弃、四类枚举校验、双 scope 分流

### T4 接线

- `config`：`memory_enabled`、`session_persist`（默认 True）+ 校验
- `app.py`：
  - 启动：`instructions.load` → `extra_modules`；`SessionStore` bind conv + GC
  - `ask()`：notes.index_text ×2 → `extra_modules`（与 instructions 合并）
  - `/resume` 列出 / 加载（重建 + 压缩 + 时间提醒）
  - `/memory` 显示索引
  - `AgentDone("completed")` → `create_task(notes.update(...))`（攒 user+asst 文本）
  - `/clear` → `session_store.new_session()`
- `cli.py`：`config.example.yaml` 增补
- `.gitignore`：sessions/memory
- 集成测试：FakeProvider 剧本走通「完成一轮 → 后台 update → 文件出现」；`/resume` 链路用 SessionStore 直接验证（TUI 手测）

## 风险与对策

| 风险 | 对策 |
|---|---|
| 后台 update 任务异常冒泡 | `create_task` 包 `try/except Exception` 全吞 |
| resume 与压缩账本交互 | resume 后首请求照走 `before_request`，账本自然重建 |
| 用户同时手动编辑 memory 目录 | 索引永远扫描生成，手工加文件也进索引（feature） |
| 笔记 slug 碰撞 | slug 重复时加 `-2/-3` 后缀 |
| include 展开导致 system 超长 | 不特殊处理——`context_window` 压缩兜底本就覆盖 |
