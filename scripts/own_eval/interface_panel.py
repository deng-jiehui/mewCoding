"""Freeze independent training-only tasks and first-turn tool descriptions. CPU only."""

import json
from pathlib import Path
import sys

from mewcode.training.workspace import prompt
from scripts.own_repair_preflight import PANEL, SELECTED, TRAIN, alias, checked, freeze, select

REPOS = ("Knio__dominate.9082227e", "madzak__python-json-logger.5f85723f",
         "gweis__isodate.17cb25eb", "mido__mido.a0158ff9")
OLD_RULE = "调用本工具前必须先用 read_file 读过该文件。"
NEW_RULE = "运行时会先读取并核对文件。只可替换所示片段中的原文。"
OLD_VIEW = "已读取工作区全部文件。"
NEW_VIEW = "仅展示一个文件的一个片段，未展示其他内容。"


class Interface:
    """Change only the experiment's metadata. Never alter runtime edit permissions."""

    def __init__(self, tok, *, rule, view):
        self.tok, self.rule, self.view = tok, rule, view

    def apply_chat_template(self, messages, *, tools, **kwargs):
        tool, = tools
        spec = tool["function"]
        system = messages[0]["content"]
        if (spec["name"] != "edit_file" or not spec["description"].endswith(OLD_RULE)
                or messages[0]["role"] != "system" or not system.startswith(OLD_VIEW)):
            raise ValueError("Unregistered interface")
        if self.rule:
            updated = spec["description"].removesuffix(OLD_RULE) + NEW_RULE
            tools = [dict(tool, function=dict(spec, description=updated))]
        if self.view:
            messages = [dict(messages[0], content=NEW_VIEW + system.removeprefix(OLD_VIEW)), *messages[1:]]
        return self.tok.apply_chat_template(messages, tools=tools, **kwargs)


def variants(tok, issue, files):
    if len(files) != 1:
        raise ValueError("Expected one excerpt")
    return {label: prompt(Interface(tok, rule=rule, view=view), issue, files, False)
            for label, rule, view in (("original", False, False), ("rule", True, False),
                                      ("view", False, True), ("both", True, True))}


def panel(runs):
    import pyarrow.parquet as pq

    reserved = json.loads(checked(runs / "qwen35-023/panel.json", PANEL).read_bytes())
    reserved["candidates"].extend(json.loads(checked(runs / "qwen35-031/tasks.json", SELECTED).read_bytes()))
    if len({alias(k.rsplit(".", 1)[0]) for k in REPOS}) != len(REPOS):
        raise ValueError("Repository alias overlap")
    paths = [checked(runs / "qwen35-022" / f"train-{i:05d}-of-00011.parquet", h) for i, h in TRAIN.items()]
    rows = pq.read_table(paths, columns=["instance_id", "repo", "image_name", "problem_statement"],
                         filters=[("repo", "in", ["swesmith/" + k for k in REPOS])]).to_pylist()
    result = select(rows, reserved, repos=REPOS)
    if len({r["instance_id"] for r in result}) != 16:
        raise ValueError("Incomplete or duplicate issue")
    return result


if __name__ == "__main__":
    print(freeze(Path(sys.argv[2]), panel(Path(sys.argv[1]))))
