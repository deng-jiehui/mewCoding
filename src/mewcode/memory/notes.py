"""自动笔记：四类记忆 + frontmatter 笔记文件 + 代码重建索引。

双域：~/.mewcode/memory/（user）与 .mewcode/memory/（project）。
触发：每 5 个完成回合 OR 用户消息含记忆关键词（should_update）。
更新：单发 LLM → JSON ops → 应用 → 重建 MEMORY.md 索引。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from mewcode.errors import ProviderError
from mewcode.providers.base import Done, Message, Provider, TextDelta

TYPES = ("user", "feedback", "project", "reference")
SCOPES = ("user", "project")
INDEX_NAME = "MEMORY.md"
INDEX_MAX_LINES = 200
INDEX_MAX_BYTES = 25 * 1024
TRIGGER_ROUNDS = 5
_KEYWORD_RE = re.compile(
    r"记住|记一下|别忘了|切记|remember|keep in mind|note that", re.I
)
_SLUG_RE = re.compile(r"[^a-z0-9一-鿿]+")
_OPS_RE = re.compile(r"\[.*\]", re.S)

MEMORY_SYSTEM = """你是记忆提取器。判断本轮对话中是否存在值得跨会话记住的信息，输出 JSON 数组。

四类记忆：
- user：用户偏好（语言、风格、习惯、工作方式）
- feedback：纠正与反馈（用户指出错误、给过的否定/肯定）
- project：项目知识（架构约定、技术栈决定、坑与解决方案）
- reference：外部资料指向（文档链接、规范来源）

规则：
- 宁可不记——日常问答、一次性任务、可从代码推断的内容都不要记
- 已有索引中存在的条目不要重复；语义更新用同名 write 覆盖，过时信息用 delete
- 输出格式为且仅为 JSON 数组（无其他文字）：
  [{"op":"write","scope":"user|project","type":"user|feedback|project|reference","name":"标题","desc":"一句话","body":"正文"},
   {"op":"delete","scope":"user|project","type":"...","name":"标题"}]
- 无可记内容输出 []"""


def _slugify(name: str) -> str:
    s = _SLUG_RE.sub("_", name.lower()).strip("_")[:40]
    return s or "note"


def _parse_frontmatter(text: str) -> dict:
    """解析文件头 `---` 块的 YAML；无块或坏块返回 {}。"""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end == -1:
        return {}
    try:
        d = yaml.safe_load(text[4:end])
    except yaml.YAMLError:
        return {}
    return d if isinstance(d, dict) else {}


def _note_path(directory: Path, ntype: str, name: str) -> Path:
    """{type}_{slug}.md；slug 碰撞加 -2/-3 后缀。"""
    slug = _slugify(name)
    p = directory / f"{ntype}_{slug}.md"
    n = 2
    while p.exists() and _parse_frontmatter(
        p.read_text(encoding="utf-8", errors="replace")
    ).get("name") != name:
        p = directory / f"{ntype}_{slug}-{n}.md"
        n += 1
    return p


class NoteStore:
    def __init__(self, cwd: Path, home: Path) -> None:
        self._dirs = {
            "project": Path(cwd) / ".mewcode" / "memory",
            "user": Path(home) / ".mewcode" / "memory",
        }
        self._rounds = 0

    # ---- 触发判定 ----

    def should_update(self, user_text: str) -> bool:
        """每 TRIGGER_ROUNDS 回合 OR 关键词 → True；命中后计数清零。"""
        self._rounds += 1
        if _KEYWORD_RE.search(user_text) or self._rounds >= TRIGGER_ROUNDS:
            self._rounds = 0
            return True
        return False

    # ---- 索引 ----

    def _dir(self, scope: str) -> Path:
        return self._dirs[scope]

    def index_text(self, scope: str) -> str:
        """扫描目录生成索引文本（= MEMORY.md 内容），上限截断。"""
        d = self._dir(scope)
        if not d.is_dir():
            return ""
        lines: list[str] = []
        for p in sorted(d.glob("*.md")):
            if p.name == INDEX_NAME:
                continue
            try:
                fm = _parse_frontmatter(
                    p.read_text(encoding="utf-8", errors="replace")
                )
            except OSError:
                continue
            name, desc = fm.get("name", p.stem), fm.get("description", "")
            lines.append(f"- [{name}]({p.name}) — {desc}")
        text = "\n".join(lines)
        if len(lines) > INDEX_MAX_LINES or len(text.encode()) > INDEX_MAX_BYTES:
            keep, size = [], 0
            for line in lines[:INDEX_MAX_LINES]:
                if size + len(line.encode()) + 1 > INDEX_MAX_BYTES:
                    break
                keep.append(line)
                size += len(line.encode()) + 1
            text = "[索引超上限截断]\n" + "\n".join(keep)
        return text

    def rebuild_index(self, scope: str) -> None:
        """MEMORY.md = 扫描产物；索引即目录真相。"""
        d = self._dir(scope)
        d.mkdir(parents=True, exist_ok=True)
        (d / INDEX_NAME).write_text(
            self.index_text(scope) or "- （空）", encoding="utf-8"
        )

    # ---- ops 应用 ----

    def _apply(self, ops: list[dict]) -> int:
        applied = 0
        for op in ops:
            scope, ntype = op.get("scope"), op.get("type")
            name = str(op.get("name") or "").strip()
            if scope not in SCOPES or not name:
                continue
            d = self._dir(scope)
            if op.get("op") == "write":
                if ntype not in TYPES:
                    continue
                d.mkdir(parents=True, exist_ok=True)
                path = _note_path(d, ntype, name)
                fm = yaml.safe_dump(
                    {
                        "name": name,
                        "description": str(op.get("desc") or ""),
                        "type": ntype,
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ).strip()
                body = str(op.get("body") or "")
                path.write_text(f"---\n{fm}\n---\n{body}\n", encoding="utf-8")
                applied += 1
            elif op.get("op") == "delete":
                for p in d.glob("*.md") if d.is_dir() else []:
                    if p.name == INDEX_NAME:
                        continue
                    fm = _parse_frontmatter(
                        p.read_text(encoding="utf-8", errors="replace")
                    )
                    if fm.get("name") == name or _slugify(name) in p.stem:
                        p.unlink()
                        applied += 1
                        break
        return applied

    # ---- LLM 更新 ----

    async def update(
        self, provider: Provider, user_text: str, asst_text: str
    ) -> int:
        """单发 LLM 提取 → ops → 应用 → 重建双域索引。失败全吞返回 0。"""
        prompt = (
            "本轮用户输入：\n" + user_text[:4000]
            + "\n\n助手回复：\n" + asst_text[:4000]
            + "\n\n现有记忆索引（user 域）：\n" + (self.index_text("user") or "（空）")
            + "\n\n现有记忆索引（project 域）：\n" + (self.index_text("project") or "（空）")
        )
        chunks: list[str] = []
        try:
            async for ev in provider.stream(
                [Message("user", prompt)], system=MEMORY_SYSTEM, tools=[]
            ):
                if isinstance(ev, TextDelta):
                    chunks.append(ev.text)
                elif isinstance(ev, Done):
                    break
        except (ProviderError, OSError):
            return 0
        ops = self._parse_ops("".join(chunks))
        if not ops:
            return 0
        applied = self._apply(ops)
        for scope in SCOPES:
            try:
                self.rebuild_index(scope)
            except OSError:
                pass
        return applied

    @staticmethod
    def _parse_ops(text: str) -> list[dict]:
        """容错提取 JSON 数组；非数组/坏 JSON → []。"""
        m = _OPS_RE.search(text)
        if not m:
            return []
        try:
            data = json.loads(m.group(0))
        except (json.JSONDecodeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [d for d in data if isinstance(d, dict)]
