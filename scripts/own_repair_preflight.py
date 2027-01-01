"""CPU-only transport probe on pinned training sources. No checkout, execution or optimizer."""

import argparse
import json
import unicodedata
from pathlib import Path

from mewcode.training.workspace import FEEDBACK, validate
from scripts.audit_smith_traces import TRAIN, checked
from scripts.freeze_smith_panel import digest, freeze
from scripts.hero_metadata import ALLOW, DEV, PRIOR, REPOS, alias
from scripts.smith_admission import PANEL
from scripts.smith_budget import LIMIT, ROOM, call, excerpt
from scripts.smith_fold import contexts, unique
from scripts.swe_read_probe import sources

SELECTED = "be6a793f2a6b0a088467fab9c2eff56e5942e82971e530c21ccef383d59ed8e2"
TRAIN_REPOS = (
    "Mimino666__langdetect.a1598f1a", "borntyping__python-colorlog.dfa10f59",
    "bottlepy__bottle.a8dfef30", "mewwts__addict.75284f95",
    "pyparsing__pyparsing.533adf47", "rustedpy__result.0b855e1e",
)


def issue_hash(text):
    return digest(" ".join(unicodedata.normalize("NFKC", text).casefold().split()))


def select(rows, panel, *, repos=None):
    blocked = {alias(k) for k in (*REPOS, *DEV, *PRIOR, *ALLOW)}
    held = panel["candidates"] + panel["development"]
    blocked.update(alias(r["repo"].rsplit(".", 1)[0]) for r in held)
    seen = {r["issue_sha256"] for r in held}
    images = {r["image_name"] for r in held}
    selected = []
    for repo in (TRAIN_REPOS if repos is None else repos):
        if alias(repo.rsplit(".", 1)[0]) in blocked:
            raise ValueError("Overlapping repository")
        pool = [r for r in rows if r["repo"] == "swesmith/"+repo
                and r["instance_id"].startswith(repo+".func_basic__")
                and (r["problem_statement"] or "").strip()]
        if len(pool) < 4:
            raise ValueError("Incomplete stratum")
        for r in sorted(pool, key=lambda x: digest("mew-own-v1:"+x["instance_id"]))[:4]:
            h = issue_hash(r["problem_statement"])
            if h in seen or not r["image_name"] or r["image_name"] in images:
                raise ValueError("Duplicate issue or reserved image")
            seen.add(h)
            selected.append(dict(repo=repo, instance_id=r["instance_id"], issue_sha256=h,
                                 image_name=r["image_name"]))
    return selected


def resolve_span(view, state, writable, first, last, replacement):
    """Compile a fixture range only. Runtime must still authorize and check the current file."""
    validate(view)
    if len(view) != 1:
        raise ValueError("Expected one visible file")
    path, = view
    if path not in writable or path not in state or not unique(state[path], view[path]):
        raise ValueError("Unauthorized, ambiguous or stale view")
    offset = state[path].index(view[path])
    if offset and state[path][offset-1] != "\n":
        raise ValueError("Partial first line")
    lines = view[path].splitlines(keepends=True)
    if (type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(lines)
            or not isinstance(replacement, str)):
        raise ValueError("Invalid span")
    old = "".join(lines[first-1:last])
    if not old.endswith("\n") or not unique(state[path], old) or old == replacement:
        raise ValueError("Ambiguous or incomplete span")
    return path, old, replacement


def span_prompt(tok, issue, view):
    path, = view
    schema = dict(name="replace_lines", description="在所示片段内替换连续整行，首尾均包含，从 1 开始。",
                  parameters=dict(type="object", required=["first", "last", "text"],
                                  properties=dict(first={"type": "integer"}, last={"type": "integer"},
                                                  text={"type": "string"}), additionalProperties=False))
    messages = [
        dict(role="system", content="仅显示一个可编辑片段。最多两轮，每轮只调用一次 replace_lines，完成后只回复 DONE。"),
        dict(role="user", content=issue+"\n工作区初始内容如下。\n"+path+"\n```python\n"+view[path]+"```"),
    ]
    return tok.apply_chat_template(messages, tools=[dict(type="function", function=schema)],
                                   tokenize=False, add_generation_prompt=True, enable_thinking=False)


def capacity(tok, issue, files):
    view = excerpt(issue, files)
    path, = view
    history, feedback = " a"*319, " b"*192
    prompts = contexts(tok, issue, view, view, history, FEEDBACK["invalid_call"], feedback)
    inputs = {k: len(tok(v)["input_ids"]) for k, v in prompts.items()}
    if len(tok.encode(history, add_special_tokens=False)) != 319 or len(
            tok.encode(feedback, add_special_tokens=False)) != 192:
        raise ValueError("Unexpected stress tokenization")
    result = dict(inputs=inputs, overflow=[k for k, n in inputs.items() if n > ROOM])
    lines = view[path].splitlines(keepends=True)[:8]
    new = "".join(lines)+"# capacity probe\n"
    try:
        edit = resolve_span(view, files, {path}, 1, len(lines), new)
    except ValueError:
        return dict(result, fixture="unsupported")
    native = call(*edit)
    body = "".join(f"<parameter={key}>\n{value}\n</parameter>\n"
                   for key, value in (("first", 1), ("last", len(lines)), ("text", new)))
    span = "<tool_call>\n<function=replace_lines>\n"+body+"</function>\n</tool_call>"
    for key, text, context in (("native", native, prompts["first"]), ("span", span, span_prompt(tok, issue, view))):
        length = len(tok(context)["input_ids"])
        ids = tok.encode(text, add_special_tokens=False)
        if tok.eos_token_id in ids:
            raise ValueError("Unexpected embedded stop")
        result[key] = dict(inputs=length, outputs=len(ids)+1, fits=length <= ROOM and len(ids)+1 <= LIMIT)
    return result


def audit(train_dir, panel_path, snapshots, model):
    import pyarrow.parquet as pq
    from transformers import AutoTokenizer

    panel = json.loads(checked(panel_path, PANEL).read_bytes())
    shards = [checked(train_dir/f"train-{i:05d}-of-00011.parquet", h) for i, h in TRAIN.items()]
    rows = pq.read_table(shards, columns=["instance_id", "repo", "image_name", "problem_statement"],
                         filters=[("repo", "in", ["swesmith/"+r for r in TRAIN_REPOS])]).to_pylist()
    tasks = select(rows, panel)
    if digest(json.dumps(tasks, sort_keys=True, indent=2)+"\n") != SELECTED:
        raise ValueError("Task selection changed")
    pins = json.loads(checked(Path(__file__).with_name("own_repair_sources.json"),
                              "d7316d63b80e0c53932703e2723b2e16513aeafaffbd543e80203a032bff0995").read_bytes())
    if len({v[0] for v in pins.values()}) != len(tasks) or len(pins) != len(tasks):
        raise ValueError("Repeated or missing snapshot")
    for name, h in {
        "tokenizer.json": "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42",
        "tokenizer_config.json": "316230d6a809701f4db5ea8f8fc862bc3a6f3229c937c174e674ff3ca0a64ac8",
        "chat_template.jinja": "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715",
    }.items():
        checked(model/name, h)
    tok = AutoTokenizer.from_pretrained(model, local_files_only=True, trust_remote_code=False)
    issues = {r["instance_id"]: r["problem_statement"] for r in rows}
    results = []
    for index, task in enumerate(tasks):
        rev, archive, _ = pins[str(index)]
        files = sources(checked(snapshots/f"{index}.tgz", archive), rev)
        results.append(capacity(tok, issues[task["instance_id"]], files))
    return dict(selected=SELECTED, panel=PANEL, tasks=tasks, results=results, training_admitted=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("train_dir", "panel_path", "snapshots", "model", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    print(freeze(args.output, audit(args.train_dir, args.panel_path, args.snapshots, args.model)))
