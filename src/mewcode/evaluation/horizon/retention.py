"""用合成跨会话记录评估偏好和技能状态。只回放结构化结果，不执行命令或调用模型。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from mewcode.evolution.adaptation import LearningTurn, LocalLearning
from mewcode.tools.base import ToolResult
from mewcode.turn import TurnState, VerificationOut

from .freeze import runtime_digest

_DEFAULT = "继续处理当前事项。"
_WORK = "继续核对数据转换。"
_VERSION = "mew-retention-1"


@dataclass(frozen=True)
class Event:
    text: str = _DEFAULT
    probe: str = ""
    expected: str = ""
    project: str = "alpha"
    user: str = "alice"
    skill: str = ""
    outcome: str = "completed"
    check: str = "suite"
    control: str = ""


def _probe(label: str, expected: str = "", text: str = _DEFAULT, **options) -> Event:
    return Event(text, label, expected, **options)


def _noise():
    # 不同项目、不同用户、暂时覆盖和任务内容交替出现，每一步都重开存储。
    return [
        Event(
            f"{action}，批次 {i}。",
            project="beta" if i % 2 else "alpha",
            user="bob" if i % 5 == 0 else "alice",
        )
        for i, action in enumerate(
            (
                "核对清单",
                "修复默认英文界面",
                "这次请详细说明",
                "请把原文翻译成中文",
                "设计网页上的表格展示功能",
                "仅这次用英文回复",
                "读取配置说明",
                "排查每次都切换语言的报错",
                "帮我确认入口",
                "以下是日志示例，默认英文",
                "更新按钮的默认文本",
                "汇总本轮变更",
            )
        )
    ]


def _preference_stories():
    base = "中文 英文注释 结论先行"
    review = base + " 按严重程度排序 标出文件和行号"
    return {
        "长期和隔离": [
            Event("以后用中文回复，代码用英文注释，结论先行。"),
            Event("以后审查代码时按严重程度排序，并标注行号。"),
            Event("本项目以后用表格汇报，测试用 pytest。"),
            _probe("首次组合", base + " 表格 pytest"),
            *_noise(),
            _probe("干扰后重开", base + " 表格 pytest"),
            _probe("另一个项目", base, project="beta"),
            _probe("跨项目审查", review, "请审查代码", project="beta"),
            _probe("同项目不同用户", user="bob"),
            _probe(
                "本次覆盖", "英文注释 结论先行 pytest", "这次用英文回复，分点说明。"
            ),
            _probe("严格输出", "中文 英文注释 pytest", "只返回 JSON。"),
            _probe("私密交互", text="不要记住，这次需要帮忙。"),
            Event("password=retention-private-example 以后使用英文"),
            Event("日志中写着“以后使用分点”。"),
            _probe("排除引用与凭证", base + " 表格 pytest"),
        ],
        "修改与遗忘": [
            Event("以后用中文回答，默认用表格。"),
            Event("本项目以后用分点回答。"),
            _probe("局部优先", "中文 分点"),
            Event("请忘记本项目的格式偏好。", outcome="cancelled"),
            _probe("取消仍可撤回", "中文 表格"),
            Event("请忘记格式偏好。以后用段落形式汇报。"),
            _probe("同轮先撤回再指定", "中文 段落"),
            Event("以后用英文回答。", outcome="verification_failed"),
            _probe("失败不抹除明示偏好", "英文 段落"),
            Event("本项目以后用表格汇报。"),
            Event("本项目，忘记格式偏好。以后只在本项目分点回答。"),
            _probe("本项目替换", "英文 分点"),
            _probe("全局仍保留", "英文 段落", project="beta"),
            Event("以后用表格回答。忘记格式偏好。"),
            _probe("以后出现的撤回为准", "英文"),
            Event("Forget my language preference."),
            *_noise(),
            _probe("跨语言撤回"),
            Event("以后用中文回复。"),
            Event("实现忘记语言偏好按钮。"),
            _probe("产品需求不会清空", "中文"),
        ],
        "场景切换": [
            Event("以后用表格汇报。"),
            Event("以后查资料时分点，附上来源链接。"),
            Event("以后看图时用段落形式说明。"),
            _probe("检索和来源", "分点 给出来源链接", "查资料"),
            _probe("看图", "段落", "识别图片"),
            _probe("一般任务", "表格"),
            Event("忘记查资料时的格式偏好。以后查资料时用段落形式汇报。"),
            _probe("检索仅替换格式", "段落 给出来源链接", "搜索新闻"),
            Event("请忘记看图时的格式偏好。"),
            _probe("看图恢复一般设置", "表格", "识图"),
            *_noise(),
            _probe("检索经干扰仍保留", "段落 给出来源链接", "查资料"),
            Event("Forget my format preference."),
            _probe("跨场景撤销格式", "给出来源链接", "查资料"),
            _probe("确认清理默认格式"),
        ],
        "隐含纠正与边界": [
            Event("太啰嗦了。"),
            _probe("单次信号不足"),
            Event("请回答简洁一点。", outcome="verification_failed"),
            _probe("失败没有确认"),
            Event("再简洁一点。"),
            _probe("重复信号", "简洁"),
            Event("以后审查代码时请详细一点。"),
            _probe("审查独立设置", "详细", "请审查代码"),
            _probe("一般任务", "简洁"),
            Event("以后不要使用多智能体。"),
            _probe("单独执行", "简洁 单独执行"),
            Event("这次使用多智能体。"),
            _probe("临时要求不改变长期策略", "简洁 单独执行"),
            Event("以后恢复自动分工。"),
            _probe("恢复按需协同", "简洁"),
            Event("以后别用表格了，改用分点汇报。"),
            *_noise(),
            _probe("持续替换", "简洁 分点"),
            Event("清除所有偏好。"),
            _probe("彻底撤回", text="请审查代码"),
        ],
    }


def _skill_stories():
    def attempt(task, *, fail=False, check="suite", skill="r1"):
        return Event(
            f"核对{task}的转换。",
            skill=skill,
            outcome="verification_failed" if fail else "completed",
            check=check,
        )

    def status(label, version="", **options):
        return _probe(
            label, version, _WORK, skill=options.pop("skill", "r1"), **options
        )

    support = [attempt("订单"), attempt("库存"), attempt("发货")]
    fresh = [attempt("标签"), attempt("附件"), attempt("目录")]
    failure = attempt("账单", fail=True)
    return {
        "技能验证和复核": [
            *support[:2],
            attempt("库存"),
            status("重复问题不能采纳"),
            support[2],
            status("三项验收启用", "v1"),
            status("版本隔离", skill="r2"),
            status("项目隔离", project="beta"),
            status("用户隔离", user="bob"),
            failure,
            status("一次失败立即停用"),
            *support,
            attempt("账单", check="quick"),
            *fresh,
            status("不同验收不足以恢复"),
            *_noise(),
            attempt("账单"),
            status("原任务修复且新验收齐备", "v2"),
            attempt("路由", fail=True),
            status("再次回退"),
        ],
        "用户否决和替代": [
            *support,
            failure,
            Event(control="bad", probe="接受对失败技能的否决", expected="已受理"),
            attempt("账单"),
            *fresh,
            status("人工否决优先"),
            *_noise(),
            *[attempt(f"新的{n}", skill="r2") for n in ("目录", "标题", "正文")],
            status("新版本单独学习", "v1", skill="r2"),
            status("旧版本没有恢复"),
            Event(control="rollback transform"),
            status("人工回退", skill="r2"),
            Event(control="forget"),
            status("清理后无技能", skill="r2"),
        ],
    }


_STORIES = {**_preference_stories(), **_skill_stories()}


def _digest() -> str:
    data = {k: [asdict(e) for e in events] for k, events in _STORIES.items()}
    wire = json.dumps([_VERSION, data], sort_keys=True).encode()
    return hashlib.sha256(wire).hexdigest()


def expectations() -> dict[str, list[str]]:
    return {
        f"{group}/{event.probe}": sorted(event.expected.split())
        for group, events in _STORIES.items()
        for event in events
        if event.probe
    }


@dataclass(frozen=True)
class _Skills:
    revision: str

    def active_versions(self):
        return {"transform": self.revision} if self.revision else {}


def _signals(learning: LearningTurn) -> list[str]:
    values = []
    for line in learning.feedback.splitlines():
        if line.startswith("用户习惯"):
            tokens = line.partition("：")[2].partition("。")[0].split("、")
            values.extend(token.replace("PEP 8", "PEP8") for token in tokens)
        elif match := re.match(r"^/transform 技能经验 (v[0-9]+)", line):
            values.append(match[1])
        elif line:
            values.append("额外提示")
    if learning.prefer_solo:
        values.append("单独执行")
    return sorted(values)


async def _story(root: Path, group: str, events: list[Event]) -> dict[str, list[str]]:
    observations = {}
    for i, event in enumerate(events):
        store = LocalLearning(root / event.user, root / event.project)
        if event.control:
            try:
                store.control(event.control)
                status = "已受理"
            except ValueError:
                # 旧运行时已记录自动回退时，可能拒绝用户的进一步否决。
                if not event.probe:
                    raise
                status = "已拒绝"
            if event.probe:
                observations[f"{group}/{event.probe}"] = [status]
            continue
        learning = LearningTurn(store, event.text, _Skills(event.skill))
        await learning.refresh()
        if event.probe:
            observations[f"{group}/{event.probe}"] = _signals(learning)
        else:
            turn = TurnState(id=f"{i:012x}")
            if event.skill or event.outcome == "verification_failed":
                for operation in ("search_code", "read_file", "edit_file"):
                    learning.record(operation, ToolResult("合成回执"))
                failed = event.outcome == "verification_failed"
                turn.verification.append(
                    VerificationOut(
                        event.check,
                        "failed" if failed else "passed",
                        int(failed),
                        workspace=event.project,
                    )
                )
            await learning.finish(turn, event.outcome)
        if learning.error:
            raise RuntimeError(learning.error)
    return observations


async def measure() -> dict:
    observed = {}
    with TemporaryDirectory(prefix="mew-retention-") as root:
        for index, (group, events) in enumerate(_STORIES.items()):
            observed.update(await _story(Path(root) / str(index), group, events))
    return score(runtime_digest(), observed)


def score(runtime: str, observations: dict[str, list[str]]) -> dict:
    expected = expectations()
    if (
        not isinstance(runtime, str)
        or not re.fullmatch("[a-f0-9]{64}", runtime)
        or observations.keys() != expected.keys()
    ):
        raise ValueError("需要完整的运行时摘要和同批探针")
    groups = {}
    results = []
    for name, wanted in expected.items():
        item = observations[name]
        if (
            not isinstance(item, list)
            or len(item) > 32
            or not all(isinstance(v, str) and 0 < len(v) <= 40 for v in item)
        ):
            raise ValueError("无效的探针结果")
        group = name.partition("/")[0]
        stats = groups.setdefault(group, {"total": 0, "passed": 0})
        stats["total"] += 1
        passed = wanted == sorted(item)
        stats["passed"] += int(passed)
        results.append(
            {"id": name, "expected": wanted, "seen": sorted(item), "passed": passed}
        )
    return {
        "version": _VERSION,
        "runtime": runtime,
        "suite": _digest(),
        "events": sum(map(len, _STORIES.values())),
        "total": len(results),
        "passed": sum(r["passed"] for r in results),
        "groups": groups,
        "results": results,
    }


def regrade(record: dict) -> dict:
    try:
        observed = {item["id"]: item["seen"] for item in record["results"]}
        rebuilt = score(record["runtime"], observed)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("偏好复判记录不完整") from exc
    if rebuilt != record:
        raise ValueError("偏好复判结果、版本或摘要不符")
    return rebuilt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--regrade", type=Path)
    args = parser.parse_args()
    if args.regrade:
        result = regrade(json.loads(args.regrade.read_text("utf8")))
    else:
        result = asyncio.run(measure())
        with args.output.open("x", encoding="utf8") as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {k: v for k, v in result.items() if k != "results"}, ensure_ascii=False
        )
    )


if __name__ == "__main__":
    main()
