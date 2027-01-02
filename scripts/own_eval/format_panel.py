"""CPU-only registration of independent whole-line editing format comparisons."""

import json
from pathlib import Path
import sys

from scripts.own_eval.interface_run import TASKS, blocked_repos
from scripts.own_repair_preflight import PANEL, SELECTED, TRAIN, alias, checked, freeze, resolve_span, select
from scripts.smith_budget import call

REPOS = ("python-hyper__h11.bed0dd4a", "chardet__chardet.9630f238",
         "gruns__furl.da386f68", "mozillazg__python-pinyin.e42dede5")
PREVIOUS = {
    "026": "3d32e64111947944a0eb89c39fc1af71a3d72b45ff11d4c2487a91313949ab5e",
    "029": "363bed2d2c2bb1bc024a52d525821e5518db95d48c86180cdbbaae53511cb378",
}


def check_repos(repos, blocked):
    names = {alias(repo.rsplit(".", 1)[0]) for repo in repos}
    if len(names) != len(repos) or names & blocked:
        raise ValueError("Overlapping repository or prior index")


def panel(runs):
    import pyarrow.parquet as pq

    check_repos(REPOS, blocked_repos(runs))
    reserved = json.loads(checked(runs / "qwen35-023/panel.json", PANEL).read_bytes())
    for batch, sha in PREVIOUS.items():
        old = checked(runs / f"qwen35-{batch}/review.json", sha)
        reserved["candidates"].extend(json.loads(old.read_bytes())["records"])
    for batch, sha in (("031", SELECTED), ("033", TASKS)):
        old = checked(runs / f"qwen35-{batch}/tasks.json", sha)
        reserved["candidates"].extend(json.loads(old.read_bytes()))
    shards = [checked(runs / "qwen35-022" / f"train-{i:05d}-of-00011.parquet", sha)
              for i, sha in TRAIN.items()]
    rows = pq.read_table(shards, columns=["instance_id", "repo", "image_name", "problem_statement"],
                         filters=[("repo", "in", ["swesmith/" + r for r in REPOS])]).to_pylist()
    selected = select(rows, reserved, repos=REPOS)
    if len({t["instance_id"] for t in selected}) != 16:
        raise ValueError("Duplicate or missing instance")
    return selected


def render(tok, issue, view, *, ranges, minimal):
    path, = view
    fields = {"path": {"type": "string", "enum": [path]}}
    if ranges:
        fields.update(first={"type": "integer"}, last={"type": "integer"})
        locate = "用 first 和 last 指定起止行号，包含两端。"
    else:
        fields.update(old_string={"type": "string"})
        locate = "用 old_string 指定待替换整行原文，保留换行，不含行号和竖线。"
    fields["new_string"] = {"type": "string"}
    schema = dict(name="edit_file", description="运行时读取并核对文件。仅替换片段内唯一的连续整行。" +
                  locate + "用 new_string 给出替换文本，保留换行，不含行号和竖线。",
                  parameters=dict(type="object", properties=fields, required=list(fields), additionalProperties=False))
    instruction = "只显示一个文件片段，行号从 1 开始。只调用一次 edit_file。"
    if minimal:
        instruction += "只替换完成修复所需的最短唯一整行范围。"
    numbered = "".join(f"{n}|{line}" for n, line in enumerate(view[path].splitlines(keepends=True), 1))
    messages = [dict(role="system", content=instruction), dict(role="user", content=issue+"\n"+path+"\n"+numbered)]
    return tok.apply_chat_template(messages, tools=[dict(type="function", function=schema)],
                                   tokenize=False, add_generation_prompt=True, enable_thinking=False)


def compile_edit(view, state, writable, args, *, ranges):
    """Compile validated fields to the existing action. The caller still runs pilot.apply."""
    keys = {"path", "new_string"} | ({"first", "last"} if ranges else {"old_string"})
    if set(args) != keys or len(view) != 1 or args["path"] != next(iter(view)):
        raise ValueError("Unexpected arguments or target")
    if ranges:
        first, last = args["first"], args["last"]
    else:
        text = view[args["path"]]
        old = args["old_string"]
        if not isinstance(old, str) or not old or old not in text:
            raise ValueError("Missing preimage")
        first = text[:text.index(old)].count("\n") + 1
        last = first + old.count("\n") - 1
    path, old, new = resolve_span(view, state, writable, first, last, args["new_string"])
    if not ranges and args["old_string"] != old:
        raise ValueError("Partial lines")
    return call(path, old, new)


if __name__ == "__main__":
    print(freeze(Path(sys.argv[2]), panel(Path(sys.argv[1]))))
