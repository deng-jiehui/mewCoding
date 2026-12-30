"""Two prelocated SWE-smith train functions, paired tools and public feedback only."""

import argparse
import ast
import json
import time
from dataclasses import dataclass
from pathlib import Path

from mewcode.training.workspace import FEEDBACK, prompt, step
from scripts.eval_contracts import R8_SHA256
from scripts.eval_workspace import generate
from scripts.gym_body import Body
from scripts.gym_feedback import ARMS, MODELS, restricted_results
from scripts.swe_read_probe import digest, sources, write

SHARD = "c9078e71de617fcb1c6e2719b79f09890e93c3e88a61c5ee9cd7bb79850d714d"
TOOLS = ("edit", "body")
# Columns are the public SWE-smith branch, defective snapshot, archive digest, file and function.
FIXTURES = (
    ("pytest-dev__iniconfig.16793ead.func_basic__gh3fa9af",
     "5918afa27e113d1e71789952ac7365d7fca10320",
     "f6cb25e10bea38d0a01a293d22185bead31854658d287dde165c400d565f4bcb",
     "src/iniconfig/_parse.py", "iscommentline"),
    ("Suor__funcy.207a7810.func_basic__8p9pyy4c",
     "d4376fb01d4012dc609c40098695524b7d55898d",
     "8ba886eab53e8662a79a65e9f3d97e8660f46f280bf31ab0e7a9e62e00f223e8",
     "funcy/seqs.py", "split_at"),
)
RULES = {
    "iscommentline": '可使用 COMMENTCHARS = "#;"、字符串 strip/lstrip/rstrip、切片、in 或 startswith。返回布尔值。',
    "split_at": "可使用已导入的 itertools.tee 和 islice（名称 tee、islice）。输入可为一次性迭代器，返回两个迭代器。",
}
PUBLIC = {"iscommentline": ["#qwe", ";qwe", "  #qwe", "section"],
          "split_at": [[2, [0, 1, 2, 3, 4]], [1, [9, 4, 7]]]}


@dataclass(frozen=True)
class Task:
    name: str
    issue: str
    original: str
    binding: Body


def load(root):
    import pyarrow.parquet as pq

    data = root/"part0.parquet"
    if digest(data) != SHARD:
        raise ValueError("Wrong SWE-smith train shard")
    rows = pq.read_table(data, columns=["repo", "instance_id", "problem_statement"],
                         filters=[("instance_id", "in", [r[0] for r in FIXTURES])]).to_pylist()
    tasks = []
    for issue_id, rev, checksum, path, name in FIXTURES:
        row, = [r for r in rows if r["instance_id"] == issue_id]
        archive = root/"sources"/f"{rev}.tgz"
        if digest(archive) != checksum or row["repo"] != "swesmith/"+issue_id.split(".func_basic__")[0]:
            raise ValueError("Wrong broken snapshot")
        source = sources(archive, rev)[path]
        fn, = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == name]
        fragment = ast.get_source_segment(source, fn)+"\n"
        binding = Body.bind(path, fragment, fragment.splitlines()[0], require_docstring=False)
        tasks.append(Task(name, row["problem_statement"], fragment, binding))
    return tasks


def check(task, source, samples, *, guards=False):
    request = dict(name=task.name, source=source, samples=samples, guards=guards)
    actual = restricted_results("smith_worker.py", request)
    if actual is None:
        return None
    errors = []
    for sample, value in zip(samples, actual, strict=True):
        if task.name == "iscommentline":
            expected = sample.lstrip().startswith(("#", ";"))
        else:
            n, items = sample
            expected = [items[:n], items[n:]]
        if expected != value:
            errors.append((sample, expected, value))
    return errors


def observe(task, source, status, arm):
    msg = FEEDBACK.get(status, "未修改文件。")
    if arm == "status":
        return msg
    errors = check(task, source, PUBLIC[task.name])
    if errors is None:
        return msg+"当前修改无法由受限测试器验证。"
    if not errors:
        return msg+"公开样例全部通过。"
    if arm == "changes":
        samples = PUBLIC[task.name]
        original = check(task, task.original, samples)
        if original is None:
            raise ValueError("Unverifiable public baseline")
        failing = {repr(x): (expected, actual) for x, expected, actual in errors}
        prior = {repr(x) for x, _, _ in original}
        lines = []
        for sample in samples:
            key = repr(sample)
            before = "失败" if key in prior else "通过"
            now = "通过"
            if key in failing:
                expected, actual = failing[key]
                now = f"失败，期望 {expected!r}，实际 {actual!r}"
            lines.append(f"输入 {key}，原先{before}，现在{now}。")
        return msg+"公开样例对照。\n"+"\n".join(lines)
    x, expected, actual = errors[0]
    return msg+f"公开样例失败。输入 {x!r}，期望 {expected!r}，实际 {actual!r}。"


def apply(task, source, action, tool):
    if action["truncated"]:
        return "invalid_call", source
    text = action["text"]
    if tool == "body" and text.strip() != "DONE":
        text = task.binding.translate(source, text)
    status, files = step({task.binding.path: source}, text)
    candidate = files[task.binding.path]
    if not candidate.startswith(task.binding.prefix):
        return "rejected_edit", source
    return status, candidate


def query(tok, task, source, tool, previous=None):
    description = ("仅修复给定函数，保留签名和文档字符串。禁止硬编码样例。"
                   + RULES[task.name]+"\n"+task.issue)
    if tool == "body":
        return task.binding.render(tok, description, source, previous)
    return prompt(tok, description, {task.binding.path: source}, True, previous,
                  current=previous is not None)


def saved_batch(folder, key, tasks):
    row = json.loads((folder/f"{key}.json").read_text("utf-8"))
    if row["key"] != key or list(row["actions"]) != [t.name for t in tasks]:
        raise ValueError("Unexpected batch or task order")
    return row


def predict(root, model_path, adapter, output, *, replay=None):
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    tasks = load(root)
    if digest(adapter/"adapter_model.safetensors") != R8_SHA256:
        raise ValueError("Wrong adapter")
    output.mkdir(exist_ok=False)
    set_seed(42)
    tok = AutoTokenizer.from_pretrained(model_path, local_files_only=True, padding_side="left")
    model = Qwen3_5ForCausalLM.from_pretrained(
        model_path, local_files_only=True, dtype=torch.float32, device_map={"": "cpu"})

    def ask(key, prompts, messages):
        start = time.perf_counter()
        actions = list(generate(model, tok, prompts, max_new_tokens=320, record_truncated=True))
        rows = {t.name: a for t, a in zip(tasks, actions, strict=True)}
        write(output/f"{key}.json", dict(key=key, actions=rows, observations=messages,
                                         seconds=time.perf_counter()-start))
        print(key, [a["outputs"] for a in actions], flush=True)
        return rows

    for name in MODELS:
        if name == "R8":
            model = PeftModel.from_pretrained(model, adapter, local_files_only=True)
        model.eval()
        for tool in TOOLS:
            key = f"{name}-{tool}"
            if replay is None:
                first = ask(key+"-first", [query(tok, t, t.original, tool) for t in tasks], {})
            else:
                first = saved_batch(replay, key+"-first", tasks)["actions"]
            current = {t.name: apply(t, t.original, first[t.name], tool) for t in tasks}
            for arm in (ARMS if replay is None else ("changes",)):
                messages = {}
                prompts = []
                for task in tasks:
                    status, source = current[task.name]
                    msg = observe(task, source, status, arm)
                    messages[task.name] = msg
                    prompts.append(query(tok, task, source, tool, (first[task.name]["text"], msg)))
                if replay is not None:
                    prior = saved_batch(replay, key+"-feedback", tasks)
                    if prior["observations"] == messages:
                        write(output/f"{key}-changes.json",
                              dict(prior, key=key+"-changes", reused=prior["key"]))
                        print(key, "reused identical feedback", flush=True)
                        continue
                ask(key+"-"+arm, prompts, messages)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "model", "adapter", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--replay", type=Path)
    args = parser.parse_args()
    predict(args.root, args.model, args.adapter, args.output, replay=args.replay)
