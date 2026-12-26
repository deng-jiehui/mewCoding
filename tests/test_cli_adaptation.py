"""从真实命令行跨进程验证分工、技能启用、返修和失败回退。"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from mewcode.evolution.adaptation import LocalLearning


def _tool(index, name, **kwargs):
    return {
        "index": index,
        "id": f"{name}_{index}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(kwargs)},
    }


class _FixtureModel(BaseHTTPRequestHandler):
    """仅替代模型的 SSE 响应。读写工具、权限、验证命令和存储全部走正式代码。"""

    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["content-length"])))
        names = {tool["function"]["name"] for tool in payload.get("tools", [])}
        if "write_file" in names:
            delta = self._lead(payload["messages"])
        else:
            self.server.workers.append(names)
            delta = {"content": '{"findings":[]}'}
        finish = "tool_calls" if "tool_calls" in delta else "stop"
        chunks = [
            {"delta": delta, "finish_reason": None},
            {"delta": {}, "finish_reason": finish},
        ]
        raw = "".join(
            "data: " + json.dumps({"choices": [chunk]}) + "\n\n" for chunk in chunks
        )
        data = (raw + "data: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _lead(self, messages):
        prompt = json.dumps(messages, ensure_ascii=False)
        # 主任务临时预读在每次请求内投影。只按模型自己发起的工具调用推进脚本。
        results = [m for m in messages if m["role"] == "tool"]
        inputs = [m for m in results if m["tool_call_id"].startswith("preload_")]
        self.server.preloads.append([m["content"].splitlines()[0] for m in inputs])
        count = len(results) - len(inputs)
        self.server.leads.append((count, "技能经验" in prompt, "验证失败" in prompt))
        target = self.server.scenario
        if count == 0:
            return {
                "tool_calls": [
                    _tool(0, "read_file", path="client.py"),
                    _tool(
                        1,
                        "write_file",
                        path="api.py",
                        content=f"VALUE = {target if target < 4 else -1}\n",
                    ),
                ]
            }
        if count == 2 and "验证失败" in prompt:
            value = target if target == 4 else -2
            return {
                "tool_calls": [
                    _tool(0, "write_file", path="api.py", content=f"VALUE = {value}\n")
                ]
            }
        return {"content": "Ready."}


@pytest.mark.parametrize("connected", [False, True])
def test_verified_cli_across_processes(tmp_path, connected):
    project = tmp_path / "repo"
    project.mkdir()
    home = tmp_path / "account"
    config = home / ".mewcode"
    config.mkdir(parents=True)
    (config / "trusted-workspaces.yaml").write_text(
        json.dumps({"workspaces": [str(project.resolve())]}), encoding="utf-8"
    )
    client = "from api import VALUE\n" if connected else "DEFAULT = 1\n"
    (project / "client.py").write_text(client, encoding="utf-8")
    (project / "api.py").write_text("VALUE = 0\n", encoding="utf-8")
    # 仅测试子进程运行固定的临时脚本，避免要求宿主安装系统级沙箱。
    env = {
        **os.environ,
        "USERPROFILE": str(home),
        "HOME": str(home),
        "PYTHONUTF8": "1",
        "MEWCODE_COMMAND_SANDBOX": "off",
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]]),
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }
    stages = ["observing", "candidate", "active", "active", "rolled_back"]
    with ThreadingHTTPServer(("127.0.0.1", 0), _FixtureModel) as server:
        (project / "mewcode.yaml").write_text(
            json.dumps(
                {
                    "protocol": "openai",
                    "model": "fixture",
                    "api_key": "fixture",
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "verification_commands": ["python verify.py"],
                    "collaboration": {"workers": 2, "timeout_seconds": 10},
                }
            ),
            encoding="utf-8",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for index, stage in enumerate(stages, 1):
                server.scenario = index
                server.leads, server.workers, server.preloads = [], [], []
                (project / "verify.py").write_text(
                    f"assert open('api.py').read().strip() == 'VALUE = {index}'\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "mewcode",
                        "--config",
                        "mewcode.yaml",
                        "--prompt",
                        f"Fix client.py and api.py for scenario {index}",
                        "--allow-tool",
                        "read_file",
                        "--allow-tool",
                        "write_file",
                        "--allow-tool",
                        "run_command",
                    ],
                    check=False,
                    cwd=project,
                    env=env,
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                    timeout=40,
                )
                events = [json.loads(line) for line in result.stdout.splitlines()]
                assert events and result.returncode == int(index == 5), (
                    result.stderr,
                    events,
                )
                checks = [e["status"] for e in events if e["kind"] == "VerificationOut"]
                expected = (
                    ["passed"]
                    if index < 4
                    else ["failed", "passed" if index == 4 else "failed"]
                )
                assert checks == expected
                assert events[-1]["reason"] == (
                    "completed" if index < 5 else "verification_failed"
                )
                # 相互独立的模块仍需两次调查和一次复核。短依赖链仅在失败后复核。
                assert len(server.workers) == (int(index >= 4) if connected else 3)
                assert all(
                    names <= {"read_file", "find_files", "search_code"}
                    for names in server.workers
                )
                assert server.leads[0] == (0, index >= 4, False)
                assert server.preloads == [["client.py", "api.py"]] * len(server.leads)
                if index >= 4:
                    assert server.leads[2] == (2, True, True)
                skills = json.loads(LocalLearning(home, project).control("show"))[
                    "技能"
                ]
                assert skills["workflow-fix@1"]["阶段"] == stage
        finally:
            server.shutdown()
            thread.join(timeout=3)
