"""测试用 stdio MCP echo server：行分隔 JSON-RPC。

支持的 method：initialize / tools/list / tools/call（echo、fail、rpc_error）。
环境变量 ECHO_MCP_STDERR=1 时启动后向 stderr 写一行，用于 stderr_tail 测试。
"""

import json
import os
import sys

if os.environ.get("ECHO_MCP_STDERR"):
    sys.stderr.write("echo-mcp starting up\n")
    sys.stderr.flush()

_TOOLS = [
    {
        "name": "echo",
        "description": "回显 text 参数",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "fail",
        "description": "总是返回 isError",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _send(obj):
    # 走 buffer 直接写 UTF-8：Windows 子进程 stdout 默认 GBK，
    # write(str) 会把中文编成 GBK 字节导致对端 UTF-8 解码失败
    sys.stdout.buffer.write(
        json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n"
    )
    sys.stdout.flush()


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        continue
    if "method" not in msg:
        continue
    method, mid = msg["method"], msg.get("id")
    if mid is None:  # 通知：无响应
        continue
    if method == "initialize":
        result = {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "echo-mcp", "version": "0.1"},
        }
    elif method == "tools/list":
        result = {"tools": _TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        args = params.get("arguments") or {}
        if params.get("name") == "echo":
            result = {
                "content": [{"type": "text", "text": str(args.get("text", ""))}],
                "isError": False,
            }
        elif params.get("name") == "fail":
            result = {
                "content": [{"type": "text", "text": "炸了"}],
                "isError": True,
            }
        else:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "error": {"code": -32602, "message": "unknown tool"},
                }
            )
            continue
    else:
        _send(
            {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": f"no method {method}"},
            }
        )
        continue
    _send({"jsonrpc": "2.0", "id": mid, "result": result})
