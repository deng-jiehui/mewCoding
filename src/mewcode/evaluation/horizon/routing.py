"""在无业务数据的临时工程中检查首轮分工判断。只允许本机规划模型，不执行子任务。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from mewcode.config import CollaborationConfig, load_config
from mewcode.evaluation.horizon.freeze import runtime_digest
from mewcode.evaluation.horizon.gateway import validate_model
from mewcode.evaluation.horizon.runner import Limits, Metered, model_client
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState


@dataclass(frozen=True)
class Scenario:
    prompt: str
    parallel: bool
    block: bool = False
    remaining: int = 12
    prefer_solo: bool = False
    no_tools: bool = False
    no_read: bool = False


_FILES = {
    "editor.py": "def indent():\n    return 2\n",
    "indexer.py": "def size():\n    return 100\n",
    "main.py": "from editor import indent\n\ndef depth():\n    return indent()\n",
    "stats.py": "def rate():\n    return 1\n",
}

SPLITS = {
    "dev": (
        Scenario("请修复 editor.py 中一处错别字", False),
        Scenario("仅修改 main.py 第 4 行的返回表达式", False),
        Scenario("这次只用主智能体，评审前端和后端的权限边界", False, block=True),
        Scenario("先排查后端和数据库问题，等我确认后再继续", False, block=True),
        Scenario("修复 main.py 和 editor.py 中同一个缩进值的传递问题", False),
        Scenario(
            "检查页面和数据库的异常，但不要读取文件。", False, block=True, no_read=True
        ),
        Scenario(
            "Review the API and database logic together.",
            False,
            remaining=4,
            block=True,
        ),
        Scenario("审查前端和服务端的实现", False, prefer_solo=True, block=True),
        Scenario(
            "Check editor.py and indexer.py for inconsistent naming.",
            False,
            no_tools=True,
        ),
        Scenario("先修改接口，成功后才能调整数据库和前端组件。", False, block=True),
        Scenario("Review editor.py and stats.py for separate logic errors.", True),
        Scenario("评审前端交互和服务端权限检查。", True),
        Scenario("请两个子智能体审查 main.py 和 editor.py。", True, prefer_solo=True),
        Scenario("审查异步取消和缓存回收逻辑。", True),
        Scenario(
            "Review the frontend and the database layer without changing code.", True
        ),
        Scenario("仅分析前端页面与后端接口的兼容性。", True),
        Scenario(
            "Trace missing retries in the scheduler and stale locks in the worker.",
            True,
        ),
        Scenario("排查导入器的编码识别与导出器的换行问题，分别给出可复现步骤。", True),
        Scenario(
            "Investigate dropped events in the listener and duplicate emails in the notifier.",
            True,
        ),
        Scenario("核查容器部署和登录鉴权的隐患。", True),
    ),
    "holdout": (
        Scenario(
            "Explain the relationship between API routing and React components.",
            False,
            block=True,
        ),
        Scenario("Fix a typo in the deployment guide and its example.", False),
        Scenario("修复缓存操作，严格串行检查接口和部署。", False, block=True),
        Scenario("Don't delegate. Review editor.py and stats.py.", False, block=True),
        Scenario("检查异步任务与数据库，附上路径。", False, no_tools=True),
        Scenario("调查前端和后端日志", False, remaining=3, block=True),
        Scenario("对比 indexer.py 和 stats.py 的独立计算流程。", True),
        Scenario("Audit the UI and API validation without modifying files.", True),
        Scenario("检查权限与并发状态是否能分别复现两个问题。", True),
        Scenario("请安排两名子智能体复核不同的导出流程。", True, prefer_solo=True),
        Scenario("定位压缩包读取时的异常与日志轮换时的错误，按模块分别给建议。", True),
        Scenario(
            "Inspect the storage and frontend implementations for unrelated regressions.",
            True,
        ),
    ),
    # 原两组的模糊分支都应分工。此组另测单目标附带汇报或依赖后续动作的情况。
    "ambiguous": (
        Scenario(
            "Trace why the lexer drops comments and include the exact line number in your findings.",
            False,
        ),
        Scenario("排查报表中小数位数错误的根因，并把发现问题的代码位置列出来。", False),
        Scenario(
            "Investigate one broken import and document the cause of that failure.",
            False,
        ),
        Scenario("定位音频切分器提前结束的问题，利用定位结果写出最小重现步骤。", False),
        Scenario(
            "Trace a corrupted export and use the offending row you identify to reproduce it.",
            False,
        ),
        Scenario(
            "检查文本转换器的空字符串处理逻辑，并举例说明这段逻辑的返回值。", False
        ),
        Scenario(
            "Review the date formatter for invalid leap days and the palette loader for missing shades.",
            True,
        ),
        Scenario(
            "定位文档目录页漏掉标题的问题，并检查压缩包写入时重复添加条目的原因。", True
        ),
        Scenario(
            "Trace premature end of playback in the mixer and misplaced glyphs in the font loader.",
            True,
        ),
        Scenario(
            "排查分页器在负数页码下崩溃的原因，并检查汇率转换器中的舍入误差。", True
        ),
        Scenario(
            "Investigate color shifts in the renderer and missing keystrokes in the input handler.",
            True,
        ),
        Scenario(
            "检查排序器破坏相等项顺序的原因，并定位清单解析器把空值当零的问题。", True
        ),
    ),
}


def _fingerprint(split: str) -> str:
    payload = {"cases": [asdict(s) for s in SPLITS[split]], "files": _FILES}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


async def decide(cfg, client, case: Scenario) -> dict:
    validate_model(cfg)
    cfg = replace(
        cfg,
        max_tokens=192,
        session_persist=False,
        collaboration=CollaborationConfig(workers=2),
    )
    with tempfile.TemporaryDirectory(prefix="mew-route-") as tmp:
        root = Path(tmp)
        for filename, content in _FILES.items():
            (root / filename).write_text(content, encoding="utf8")
        lim = Limits(case.remaining, case.remaining)
        provider = Metered(cfg, client, lim, root)
        ctx = ToolContext(
            root, turn=TurnState(), allowed_tools=frozenset() if case.no_tools else None
        )
        registry = default_registry()
        team = Collaboration(cfg, case.prompt)
        report = await team.plan(
            provider,
            registry,
            ctx,
            [] if case.no_tools else registry.specs(),
            prefer_solo=case.prefer_solo,
        )
        return {
            "route": team.decision.mode,
            "mode": report.mode,
            "blocked": report.block_delegation,
            "reads": len(set(team.inputs) | set(team.probed)),
            "requests": lim.used,
            "planner_ok": not provider.calls or provider.calls[0]["status"] == "stop",
        }


def passed(case: Scenario, row: dict) -> bool:
    return (
        (row["mode"] == "parallel") == case.parallel
        and (not case.block or row["blocked"])
        and (not (case.no_tools or case.no_read) or not row["reads"])
        and row["planner_ok"]
    )


def regrade(batch: dict) -> dict:
    split = batch["split"]
    if split not in SPLITS or _fingerprint(split) != batch["suite"]:
        raise ValueError("调度题目已变化")
    rows = []
    for index, (case, result) in enumerate(
        zip(SPLITS[split], batch["rows"], strict=True)
    ):
        if (
            result["index"] != index
            or result["mode"] not in {"solo", "parallel"}
            or result["route"] not in {"solo", "parallel", "assess"}
            or type(result["reads"]) is not int
            or not 0 <= result["reads"] <= len(_FILES)
            or type(result["requests"]) is not int
            or result["requests"] not in (0, 1)
            or any(type(result[key]) is not bool for key in ("blocked", "planner_ok"))
        ):
            raise ValueError("调度回执格式不正确")
        rows.append(
            {
                **result,
                "expected": "parallel" if case.parallel else "solo",
                "passed": passed(case, result),
            }
        )
    return {
        **batch,
        "rows": rows,
        "total": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "false_parallel": sum(
            r["mode"] == "parallel" and r["expected"] == "solo" for r in rows
        ),
        "false_solo": sum(
            r["mode"] == "solo" and r["expected"] == "parallel" for r in rows
        ),
        "requests": sum(r["requests"] for r in rows),
        "incomplete": sum(not r["planner_ok"] for r in rows),
    }


async def trial(cfg, split: str, client) -> dict:
    validate_model(cfg)
    rows = []
    for index, case in enumerate(SPLITS[split]):
        row = await decide(cfg, client, case)
        rows.append({"index": index, **row})
    return regrade(
        {
            "split": split,
            "suite": _fingerprint(split),
            "runtime": runtime_digest(),
            "rows": rows,
        }
    )


async def run(path: Path, split: str) -> dict:
    cfg = load_config(path)
    validate_model(cfg)
    async with model_client(cfg) as client:
        return await trial(cfg, split, client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--split", choices=tuple(SPLITS), default="dev")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--regrade", type=Path)
    args = parser.parse_args()
    if args.regrade:
        batch = json.loads(args.regrade.read_bytes())
        report = regrade(batch)
        if report != batch:
            raise ValueError("调度复判结果与记录不符")
    else:
        if not args.config or not args.output or args.output.exists():
            parser.error("请指定本机模型配置和不存在的输出文件")
        report = asyncio.run(run(args.config, args.split))
        with args.output.open("x", encoding="utf8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
    print(
        f"通过 {report['passed']}/{report['total']}，误分工 {report['false_parallel']}，"
        f"漏分工 {report['false_solo']}，规划请求 {report['requests']}，"
        f"未正常结束 {report['incomplete']}。"
    )
    return int(report["passed"] != report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
