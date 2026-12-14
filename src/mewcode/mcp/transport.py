"""MCP 传输层：stdio 行协议 + Streamable HTTP。

JSON-RPC 2.0 异步配对：request() 分配递增 id 登记 PendingMap，
响应由后台 reader（stdio）或同次 POST 响应体（HTTP）按 id 路由回 Future。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
from abc import ABC, abstractmethod
from collections import deque
from pathlib import Path
from typing import Any

import httpx

from mewcode.providers.sse import iter_sse
from mewcode.runtime import SessionJobs

# MCP 协议基线版本（spec §3.2：发基线，采用 server 返回的版本）
PROTOCOL_VERSION = "2025-03-26"


class McpError(Exception):
    """JSON-RPC error 响应 / 传输层错误。"""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class PendingMap:
    """id → asyncio.Future 配对器。单次语义：resolve/reject 后即移除。"""

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}

    def new(self) -> tuple[int, asyncio.Future]:
        mid = next(self._ids)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        return mid, fut

    def resolve(self, mid: Any, result: Any) -> None:
        fut = self._pending.pop(mid, None)
        if fut is not None and not fut.done():
            fut.set_result(result)

    def reject(self, mid: Any, exc: BaseException) -> None:
        fut = self._pending.pop(mid, None)
        if fut is not None and not fut.done():
            fut.set_exception(exc)

    def discard(self, mid: Any) -> None:
        self._pending.pop(mid, None)

    def fail_all(self, exc: BaseException) -> None:
        """关闭/断连兜底：所有 pending 立即拿到异常，不悬挂不泄漏。"""
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()


class Transport(ABC):
    """MCP 传输抽象：request（等响应）/ notify（不等响应）/ aclose。"""

    def __init__(self) -> None:
        self.pending = PendingMap()
        self._replies = SessionJobs()
        self._closed = False

    async def start(self) -> "Transport":
        return self

    @abstractmethod
    async def _send(self, msg: dict) -> None:
        """写出一条 JSON-RPC 消息。HTTP 实现需在同次响应体内 _dispatch。"""

    @abstractmethod
    async def aclose(self) -> None:
        """关闭传输、取消 reader、pending 兜底。"""

    async def request(
        self, method: str, params: dict | None = None, timeout: float = 15.0
    ) -> dict:
        """发送请求并等待同 id 响应；超时抛 asyncio.TimeoutError。"""
        if self._closed:
            raise McpError("transport 已关闭")
        mid, fut = self.pending.new()

        async def _roundtrip() -> dict:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "method": method,
                    "params": params or {},
                }
            )
            return await fut

        try:
            return await asyncio.wait_for(_roundtrip(), timeout)
        finally:
            self.pending.discard(mid)

    async def notify(self, method: str, params: dict | None = None) -> None:
        if self._closed:
            return
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        try:
            await self._send(msg)
        except Exception:
            pass  # 通知失败不致命（如 initialized 丢包），不向上抛

    def _dispatch(self, msg: dict) -> None:
        """入站消息路由：响应按 id 配对；server 请求回 -32601；通知忽略。"""
        if self._closed or not isinstance(msg, dict):
            return
        mid = msg.get("id")
        if "method" in msg:
            if mid is not None:  # server→client 请求：不支持，回错误防其挂起
                self._replies.start_job(
                    self._send(
                        {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "error": {"code": -32601, "message": "not supported"},
                        }
                    )
                )
            return
        if "result" in msg:
            self.pending.resolve(mid, msg["result"])
        elif "error" in msg:
            err = msg["error"] or {}
            self.pending.reject(
                mid, McpError(str(err.get("message", "unknown")), err.get("code"))
            )


class StdioTransport(Transport):
    """本地子进程传输：stdin/stdout 行分隔 JSON-RPC。

    stderr 由独立 reader 排入有界环形缓冲——不读会撑满管道缓冲卡死子进程，
    尾部若干行在连接失败时拼进 warning 供调试。
    """

    _STDERR_MAX = 100

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
    ) -> None:
        super().__init__()
        self._command = command
        self._args = args or []
        self._env_extra = env or {}
        self._cwd = cwd
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task] = []
        self._stderr_buf: deque[str] = deque(maxlen=self._STDERR_MAX)

    async def start(self) -> "StdioTransport":
        start = asyncio.create_task(asyncio.create_subprocess_exec(
            self._command,
            *self._args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**{key: value for key, value in os.environ.items()
                    if key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "COMSPEC",
                               "PATHEXT", "TEMP", "TMP", "TMPDIR")}, **self._env_extra},
            cwd=self._cwd,
        ))
        try:
            self._proc = await asyncio.shield(start)
        except asyncio.CancelledError:
            self._proc = await start
            await self.aclose()
            raise
        self._tasks = [
            asyncio.create_task(self._stdout_loop()),
            asyncio.create_task(self._stderr_loop()),
        ]
        return self

    def stderr_tail(self, n: int = 5) -> list[str]:
        return list(self._stderr_buf)[-n:]

    async def _send(self, msg: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise McpError("子进程不可用")
        proc.stdin.write(json.dumps(msg, ensure_ascii=False).encode() + b"\n")
        try:
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as e:
            raise McpError(f"子进程 stdin 已断开: {e}") from e

    async def _stdout_loop(self) -> None:
        try:
            assert self._proc is not None and self._proc.stdout is not None
            async for raw in self._proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    self._dispatch(json.loads(line))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue  # 杂散非 JSON / 非 UTF-8 行跳过，一行坏数据不打死会话
        except RuntimeError:
            pass
        finally:
            # EOF/进程退出：pending 兜底，等待方拿异常而不是悬挂
            self.pending.fail_all(McpError("mcp server 子进程已退出"))

    async def _stderr_loop(self) -> None:
        try:
            assert self._proc is not None and self._proc.stderr is not None
            async for raw in self._proc.stderr:
                self._stderr_buf.append(
                    raw.decode("utf-8", errors="replace").rstrip()
                )
        except RuntimeError:
            pass

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.pending.fail_all(McpError("transport closed"))
        await self._replies.aclose()
        for reader in self._tasks:
            reader.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        proc = self._proc
        if proc is None:
            return
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        # reader 已退出，由 communicate 排空剩余输出，避免满管道阻塞 wait。
        drain = asyncio.create_task(proc.communicate())
        try:
            await asyncio.wait_for(asyncio.shield(drain), timeout=5)
        except TimeoutError:
            if proc.returncode is None:
                proc.kill()
            await drain


class HttpTransport(Transport):
    """Streamable HTTP 传输：每请求一个 POST。

    响应三分流：application/json 单条 / text-event-stream 逐事件 /
    202 Accepted（通知）。initialize 响应的 Mcp-Session-Id 缓存并自动携带。
    """

    def __init__(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__()
        self._url = url
        self._headers = headers or {}
        self._client = client or httpx.AsyncClient()
        self._owns_client = client is None
        self._session_id: str | None = None

    async def _send(self, msg: dict) -> None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers,
        }
        if self._session_id:
            headers["mcp-session-id"] = self._session_id
        resp = await self._client.post(
            self._url, content=json.dumps(msg), headers=headers
        )
        if sid := resp.headers.get("mcp-session-id"):
            self._session_id = sid
        if resp.status_code == 202:  # Accepted：通知类无响应体
            return
        resp.raise_for_status()
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            async for ev in iter_sse(resp):
                try:
                    self._dispatch(json.loads(ev.data))
                except json.JSONDecodeError:
                    continue
        else:
            data = resp.json()
            if isinstance(data, list):  # 批量响应逐条分发
                for m in data:
                    self._dispatch(m)
            else:
                self._dispatch(data)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.pending.fail_all(McpError("transport closed"))
        await self._replies.aclose()
        if self._owns_client:
            await self._client.aclose()
