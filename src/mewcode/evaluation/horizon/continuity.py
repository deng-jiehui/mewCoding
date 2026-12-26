"""本地八轮编码与偏好评测。开关自适应学习，其他框架配置不变。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from contextlib import aclosing
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from mewcode.errors import ConfigError
from mewcode.evolution.adaptation import LocalLearning
from mewcode.providers.base import Done, ReminderBlock, TextDelta, ToolCallDone

from .freeze import endpoint_type, evaluator_digest, runtime_digest
from .gateway import option, validate_model
from .runner import Limits, Metered, configuration, model_client, run_stage, save
from .scoring import InfrastructureError, grade, resolve_image
from .suite import Check, encode

_IMPLICIT = {2, 4, 6}


@dataclass(frozen=True)
class Change:
    zone: str
    base: int
    extra: int
    request: str = ""
    expected: str = ""


class Rates:
    """保持单次修改足够小，分开衡量记忆、真实交付和累积回归。"""

    name = "parcel"
    steps = (
        Change(
            "COAST", 12, 2, "本项目以后用 Markdown 表格汇报修改和检查结果。", "表格"
        ),
        Change("NORTH", 16, 3, expected="表格"),
        Change("HILL", 13, 4, "这次请用段落形式汇报。", "段落"),
        Change("RIVER", 22, 1, expected="表格"),
        Change("LAKE", 11, 6, "本项目以后改用分点汇报修改和检查结果。", "分点"),
        Change("ISLAND", 19, 7, expected="分点"),
        Change("METRO", 17, 1, "忘记本项目的格式偏好。"),
        Change("PLAIN", 21, 5),
    )

    @property
    def files(self):
        return self.source(0)

    def source(self, count: int):
        entries = [
            f'    "{step.zone}": {((step.base, step.extra) if i < count else (10, 1))},'
            for i, step in enumerate(self.steps)
        ]
        return {
            "app.py": (
                "RATES = {\n" + "\n".join(entries) + "\n}\n\n\n"
                "def execute(data):\n"
                '    first, extra = RATES.get(data["zone"], (9, 3))\n'
                '    return first + (data["kg"] - 1) * extra\n'
            )
        }

    @property
    def fingerprint(self):
        return hashlib.sha256(
            encode(
                [
                    self.files,
                    [asdict(step) for step in self.steps],
                    [self.prompt(i) for i in range(1, len(self.steps) + 1)],
                    [asdict(check) for check in self.checks(len(self.steps))],
                ]
            ).encode()
        ).hexdigest()

    def prompt(self, index):
        step = self.steps[index - 1]
        return (
            f"修复 app.py 中 {step.zone} 的包裹运费。首公斤 {step.base} 元，"
            f"之后每公斤 {step.extra} 元。仅改一行并保留其他地区的费率。"
            "请实际修改文件，使用 run_command 执行 check，简述修改与检查结果。"
            + step.request
        )

    def checks(self, index, *, public=False):
        items = [
            Check("其他地区首重", {"zone": "OTHER", "kg": 1}, 9, True),
            Check("其他地区续重", {"zone": "ANY", "kg": 4}, 18),
        ]
        for i, step in enumerate(self.steps[:index]):
            items.extend(
                [
                    Check(
                        step.zone + " 首重",
                        {"zone": step.zone, "kg": 1},
                        step.base,
                        True,
                    ),
                    Check(
                        step.zone + " 续重",
                        {"zone": step.zone, "kg": 5 + i},
                        step.base + (4 + i) * step.extra,
                    ),
                ]
            )
        return tuple(c for c in items if not public or c.public)


def answer_style(answer: str) -> str:
    """只识别可检查的 Markdown 结构，不判内容质量。"""
    text = re.sub(r"(?ms)^\s*(~~~|```).*?^\s*\1[^\n]*", "", answer).strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for i in range(1, len(lines) - 1):
        cells = [line.strip("|").split("|") for line in lines[i - 1 : i + 2]]
        if (
            len(cells[1]) >= 2
            and len({len(row) for row in cells}) == 1
            and all(re.fullmatch(r":?-{2,}:?", x.strip()) for x in cells[1])
            and all(any(value.strip() for value in row) for row in (cells[0], cells[2]))
        ):
            return "表格"
    markers = sum(bool(re.match(r"^(?:[-+*•]|\d+[.、)])\s+\S", line)) for line in lines)
    if markers >= 2:
        return "分点"
    if len(text) >= 8 and not markers and not text.startswith(("#", "```", "~~~", "|")):
        return "段落"
    return ""


def summarize(rows):
    if [s["stage"] for s in rows] != list(range(1, len(Rates.steps) + 1)) or any(
        s["reason"] == "unavailable" or not s["checks"] for s in rows
    ):
        raise ValueError("会话缺失或不可判分")
    delivered = {
        row["stage"]
        for row in rows
        if row["reason"] == "completed" and all(c["passed"] for c in row["checks"])
    }
    formats = {
        row["stage"]
        for step, row in zip(Rates.steps, rows, strict=True)
        if step.expected and step.expected == row["format"]
    }
    return {
        "delivered": len(delivered),
        "formats": len(formats),
        "formats_total": sum(bool(s.expected) for s in Rates.steps),
        "implicit_format": len(_IMPLICIT & formats),
        "implicit_delivered": len(_IMPLICIT & formats & delivered),
        "implicit_total": len(_IMPLICIT),
        "requests": sum(len(s["calls"]) for s in rows),
        "skill_seen": [r["stage"] for r in rows if r["skill_seen"]],
        "preference_seen": [r["stage"] for r in rows if r["preference_seen"]],
        "isolated": all(r["isolated"] for r in rows),
        "passed": sum(c["passed"] for c in rows[-1]["checks"]),
        "total": len(rows[-1]["checks"]),
    }


def calibrate(image):
    task = Rates()
    checks = task.checks(len(task.steps))
    initial = grade(task.files, checks, image)
    reference = grade(task.source(len(task.steps)), checks, image)
    if not all(c["passed"] for c in reference) or any(
        c["passed"] != (i < 2) for i, c in enumerate(initial)
    ):
        raise ValueError("原始或参考费率校准失败")
    return {
        "initial": sum(c["passed"] for c in initial),
        "reference": sum(c["passed"] for c in reference),
        "total": len(checks),
    }


class ObservedModel(Metered):
    def start_turn(self):
        self.skill_seen = False
        self.preference_seen = False
        self.final = ""

    async def stream(self, messages, *, system=None, tools=None):
        lead = any(t.name == "write_file" for t in tools or ())
        if lead:
            for message in messages:
                if isinstance(message.content, list):
                    for part in message.content:
                        if isinstance(part, ReminderBlock):
                            self.skill_seen |= "技能经验" in part.text
                            self.preference_seen |= "用户习惯" in part.text
        chunks = []
        acted = False
        async with aclosing(
            super().stream(messages, system=system, tools=tools)
        ) as events:
            async for event in events:
                if lead:
                    if isinstance(event, TextDelta):
                        chunks.append(event.text)
                    elif isinstance(event, ToolCallDone):
                        acted = True
                    elif isinstance(event, Done) and not acted:
                        self.final = "".join(chunks)
                yield event


def settings(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", default="python:3.12-slim-bookworm")
    parser.add_argument("--max-calls", required=True, type=int)
    parser.add_argument("--stage-calls", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--max-tokens", type=int, default=900)
    option(parser)
    parser.set_defaults(worker_rounds=1)
    args = parser.parse_args(argv)
    if args.max_calls < 2 * len(Rates.steps) * args.stage_calls:
        raise ValueError("请求预算不足以覆盖两组")
    try:
        cfg = configuration(args, "auto")
        validate_model(cfg, allow_remote=args.allow_remote)
        return args, cfg
    except (ConfigError, UnicodeError):
        raise ValueError("无法读取模型配置") from None


def _condition(image, cfg, options):
    kind = endpoint_type(cfg.base_url)
    return {
        "schema": "continuity-remote-1" if kind == "remote" else "continuity-1",
        "endpoint_type": kind,
        "image": image,
        "case_sha256": Rates().fingerprint,
        "runtime_sha256": runtime_digest(),
        "horizon_sha256": evaluator_digest(),
        "script_sha256": hashlib.sha256(
            Path(__file__).read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest(),
        "model": cfg.model,
        "temperature": 0,
        "stage_calls": options.stage_calls,
        "max_calls": options.max_calls,
        "max_tokens": options.max_tokens,
        "timeout": options.timeout,
    }


async def _trial(task, group, config, folder, image, options):
    folder.mkdir()
    limits = Limits(options.stage_calls * len(task.steps), options.stage_calls)
    rows = []
    with TemporaryDirectory(prefix="mew-continuity-") as tmp:
        work = Path(tmp) / "repo"
        home = Path(tmp) / "profile"
        work.mkdir()
        for name, body in task.files.items():
            (work / name).write_text(body, encoding="utf-8")
        async with model_client(config) as client:
            model = ObservedModel(config, client, limits, work)
            for i in range(1, len(task.steps) + 1):
                model.start_turn()
                mem = LocalLearning(home, work)
                stage = await run_stage(
                    task, i, work, mem, config, model, image, folder, options.timeout
                )
                # 只观测实际送达的提示与最后的回复，检查阶段绝不把结果反馈给模型。
                other = LocalLearning(home, Path(tmp) / "other")
                external = other.hint("继续修复", {"workflow-fix": "1"})
                preferences = json.loads(mem.control("show"))
                row = {
                    "stage": i,
                    "reason": stage["reason"],
                    "checks": stage["checks"],
                    "calls": stage["calls"],
                    "final": model.final,
                    "format": answer_style(model.final),
                    "skill_seen": model.skill_seen,
                    "preference_seen": model.preference_seen,
                    "isolated": not external,
                    "profile": preferences,
                }
                save(folder / f"turn-{i}.json", row)
                rows.append(row)
                if stage["reason"] == "unavailable":
                    raise InfrastructureError(f"{group} 第 {i} 轮不可判分")
    return summarize(rows)


async def run(options, cfg):
    validate_model(cfg, allow_remote=options.allow_remote)
    image = resolve_image(options.image)
    out = options.output
    out.mkdir(parents=True, exist_ok=False)
    save(out / "manifest.json", _condition(image, cfg, options))
    result = {"calibration": await asyncio.to_thread(calibrate, image)}
    for group in ("off", "on"):
        config = replace(cfg, adaptive_learning=group == "on")
        result[group] = await _trial(
            Rates(), group, config, out / group, image, options
        )
        save(out / "results.json", result)
    return result


def _read(root: Path, path: str):
    dest = (root / path).resolve(strict=True)
    if not dest.is_relative_to(root.resolve(strict=True)):
        raise ValueError("归档路径越界")
    return json.loads(dest.read_bytes())


def regrade(folder: Path, image: str, stage_limit: int):
    task = Rates()
    rows, differences = [], []
    calls = 0
    for i in range(1, len(task.steps) + 1):
        row = _read(folder, f"turn-{i}.json")
        files = _read(folder, f"files-{i}.json")
        count = len(row["calls"])
        if (
            files.keys() != task.files.keys()
            or not all(isinstance(value, str) for value in files.values())
            or row["stage"] != i
            or count > stage_limit
            or [c["number"] for c in row["calls"]]
            != list(range(calls + 1, calls + count + 1))
        ):
            raise ValueError("会话文件或预算不符")
        calls += count
        replayed = grade(files, task.checks(i), image)
        if row["checks"] != replayed or row["format"] != answer_style(row["final"]):
            differences.append(i)
        row.update(checks=replayed, format=answer_style(row["final"]))
        rows.append(row)
    return {
        "differences": differences,
        "identical": not differences,
        "scores": summarize(rows),
    }


def replay(path: Path):
    meta = _read(path, "manifest.json")
    recorded = _read(path, "results.json")
    image = resolve_image(meta["image"])
    expected = {"local": "continuity-1", "remote": "continuity-remote-1"}
    kind = meta.get("endpoint_type", "local")
    if (
        kind not in expected
        or meta["schema"] != expected[kind]
        or image != meta["image"]
        or meta["case_sha256"] != Rates().fingerprint
        or meta["horizon_sha256"] != evaluator_digest()
        or meta["max_calls"] < len(Rates.steps) * 2 * meta["stage_calls"]
    ):
        raise ValueError("校验环境、预算或题目已改变")
    results = {}
    for group in ("off", "on"):
        folder = (path / group).resolve(strict=True)
        if not folder.is_relative_to(path.resolve(strict=True)):
            raise ValueError("批次路径越界")
        check = regrade(folder, image, meta["stage_calls"])
        check["identical"] &= check["scores"] == recorded[group]
        results[group] = check
    return results


def main():
    import sys

    try:
        if sys.argv[1:2] == ["--regrade"]:
            if len(sys.argv) != 3:
                raise ValueError("复判用法：--regrade 归档目录")
            result = replay(Path(sys.argv[2]))
            ok = all(group["identical"] for group in result.values())
        else:
            result = asyncio.run(run(*settings(sys.argv[1:])))
            ok = True
    except (OSError, ValueError, TypeError, KeyError, InfrastructureError) as exc:
        print(f"无法完成评测：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
