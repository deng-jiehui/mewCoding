"""Frozen edit-format diagnostic. CPU admission first, then resumable inference only."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
import time
import zipfile

from scripts.freeze_smith_panel import digest, freeze
from scripts.gpu_queue import TEMPFAIL, ready_for_load
from scripts.own_eval import format_panel as panel, pilot
from scripts.own_eval.interface_run import compare
from scripts.own_eval.sandbox import HERE, checked, packages, run, source
from scripts.own_eval.verify import CONTROL, controls, identity
from scripts.own_repair_preflight import issue_hash
from scripts.smith_budget import LIMIT, ROOM

TASKS = "ee58549e849502648e16e5e32106f0d8ef29d41df67e24dd9689bd11ed762382"
PINS = "d23143955e1e65f53a169fa487f40708852d3af87a629904271eff8f342cb76e"
WHEEL = "orderedmultidict-1.0.1-py2.py3-none-any.whl"
WHEEL_SHA = "43c839a17ee3cdd62234c47deca1a8508a3f2ca1d0678a3bf791c87cf84adbf3"
ARMS = ("text", "text_min", "range", "range_min")
# Library prefix, complete suite, license. No fourth adapter for non-regular archives.
SPECS = (("h11/", "h11/tests", "LICENSE.txt"), ("chardet/", "test.py", "LICENSE"),
         ("furl/", "tests", "LICENSE.md"))


def inputs(root):
    import pyarrow.parquet as pq

    tasks = json.loads(checked(root / "tasks.json", TASKS).read_bytes())
    if tasks != panel.panel(root.parent):
        raise ValueError("Selection or exclusion set changed")
    ids = [t["instance_id"] for t in tasks]
    shards = [checked(root.parent / "qwen35-022" / f"train-{i:05d}-of-00011.parquet", sha)
              for i, sha in panel.TRAIN.items()]
    rows = pq.read_table(shards, columns=["instance_id", "problem_statement", "FAIL_TO_PASS", "PASS_TO_PASS"],
                         filters=[("instance_id", "in", [CONTROL, *ids])]).to_pylist()
    if sorted(r["instance_id"] for r in rows) != sorted([CONTROL, *ids]):
        raise ValueError("Missing or duplicated score inventory")
    index = {r["instance_id"]: r for r in rows}
    for i, t in enumerate(tasks):
        if (t["repo"] != panel.REPOS[i // 4]
                or issue_hash(index[ids[i]]["problem_statement"]) != t["issue_sha256"]):
            raise ValueError("Wrong repository or issue")
    return index[CONTROL], [index[k] for k in ids]


def dependencies(root, deps):
    extended = deps.copy()
    with zipfile.ZipFile(checked(root / WHEEL, WHEEL_SHA)) as z:
        for name in z.namelist():
            if name.startswith("orderedmultidict/") and name.endswith(".py"):
                if name in extended:
                    raise ValueError("Dependency collision")
                extended[name] = z.read(name)
    return (deps, deps, extended)


def fixtures(root, i):
    pins = json.loads(checked(HERE / "format_sources.json", PINS).read_bytes())

    def archive(group, n):
        rev, sha = pins[group][n]
        return source(root / group / f"{n}.tgz", sha, rev)

    repo = i // 4
    if not pins["upstream"][repo][0].startswith(panel.REPOS[repo].rsplit(".", 1)[1]):
        raise ValueError("Upstream revision mismatch")
    public = archive("snapshots", i)
    upstream = archive("upstream", repo)
    if repo >= len(SPECS):
        raise ValueError("Unsupported repository")
    prefix, target, license_file = SPECS[repo]
    if not public[license_file] or public[license_file] != upstream[license_file]:
        raise ValueError("License mismatch")
    private = {}
    for path, blob in upstream.items():
        if path == target or path.startswith(target + "/"):
            if path in public and public[path] != blob:
                raise ValueError("Test conflict")
            if path not in public:
                private[path] = blob
    library = {p: b for p, b in public.items() if p.startswith(prefix)
               and not p.startswith(target + "/") and Path(p).name not in ("conftest.py", "setup.py")}
    return public, private, library


def inventory(row, target):
    ids = sorted(row["FAIL_TO_PASS"] + row["PASS_TO_PASS"])
    pattern = r"test\.py" if target == "test.py" else re.escape(target) + r"/test\w*\.py"
    if len(set(ids)) != len(ids) or not ids or not all(
            re.fullmatch(pattern + r"::[^\r\n\x00]+", k) and len(k.splitlines()) == 1 for k in ids):
        raise ValueError("Unexpected node ID")
    return ("\n".join(ids) + "\n").encode()


def grade(row, files, deps, target, original=None):
    if ".own-nodes" in files:
        raise ValueError("Conflicting argument file")
    official = run({**files, ".own-nodes": inventory(row, target)}, deps, "@.own-nodes")
    full = run(files, deps, target)
    result = compare(row, official, full, original)
    result["extra_skipped"] = sum(full["outcomes"][k] == "skipped"
                                  for k in full["outcomes"].keys() - official["outcomes"].keys())
    return result


def upstream_check(root, i, deps):
    # Only summary counts and node IDs leave this independent scoring control.
    pins = json.loads(checked(HERE / "format_sources.json", PINS).read_bytes())
    rev, sha = pins["upstream"][i]
    try:
        files = source(root / "upstream" / f"{i}.tgz", sha, rev)
    except ValueError as exc:
        return dict(ok=False, error=str(exc))
    if i >= len(SPECS):
        raise ValueError("Missing control")
    report = run(files, deps[i], SPECS[i][1])
    outcomes = report["outcomes"]
    failed = sorted(k for k, v in outcomes.items() if v == "failed")
    skipped = sorted(k for k, v in outcomes.items() if v == "skipped")
    return dict(total=len(outcomes), failed=failed, skipped=skipped,
                ok=not (failed or skipped or report["invalid"] or report["exit"]))


def render(tok, issue, library):
    view = pilot.view_of(issue, library)
    path, = view
    if not view[path] or len(view[path].splitlines()) > 24 or not pilot.unique(library[path].decode(), view[path]):
        raise ValueError("Ambiguous source")
    texts, prompts = {}, {}
    for arm in ARMS:
        text = panel.render(tok, issue, view, ranges=arm.startswith("range"), minimal=arm.endswith("_min"))
        ids = tok(text)["input_ids"]
        batch = tok([text], padding=True, return_tensors="pt")
        if ids != batch.input_ids[0].tolist() or int(batch.attention_mask.sum()) != len(ids):
            raise ValueError("Tokenizer mismatch")
        texts[arm] = text
        prompts[arm] = dict(tokens=len(ids), sha=digest(text), ids=digest(json.dumps(ids)))
    if len(set(texts.values())) != 4:
        raise ValueError("Intervention missing")
    return view, texts, prompts


def preflight(root, i, row, deps, tok, upstream):
    item = dict(index=i, status="archive_unverified")
    try:
        files, tests, library = fixtures(root, i)
        item["status"] = "source_unverified"
        _, _, item["prompts"] = render(tok, row["problem_statement"], library)
        item["status"] = "environment_unverified"
        g = grade(row, {**files, **tests}, deps[i // 4], SPECS[i // 4][1])
        item["base"] = g
        if not g["baseline"]:
            item["status"] = "baseline_mismatch"
        elif not g["consistent"]:
            item["status"] = "suite_mismatch"
        elif not upstream[i // 4]["ok"]:
            item["status"] = "upstream_failed"
        else:
            item["status"] = ("verified" if all(p["tokens"] <= ROOM for p in item["prompts"].values())
                              else "overflow")
    except (ValueError, TimeoutError) as exc:
        item["error"] = str(exc)[-1200:]
    print(i, item["status"], item.get("error", "")[-220:], flush=True)
    return item


def arguments(text, ranges):
    lines = text.strip().split("\n")
    if lines[:2] != ["<tool_call>", "<function=edit_file>"] or lines[-2:] != ["</function>", "</tool_call>"]:
        raise ValueError("Expected one call")
    body = "\n".join(lines[2:-2])
    args = {}
    while body:
        match = re.match(r"<parameter=(\w+)>\n(.*?)\n</parameter>", body, re.S)
        if not match or match[1] in args or re.search(r"</?(?:parameter|function|tool_call)[=>]", match[2]):
            raise ValueError("Invalid field")
        key, value = match.groups()
        if key in ("first", "last"):
            if not re.fullmatch(r"[1-9][0-9]*", value):
                raise ValueError("Invalid line number")
            value = int(value)
        args[key] = value
        body = body[match.end():].lstrip("\n")
    if set(args) != ({"path", "new_string"} | ({"first", "last"} if ranges else {"old_string"})):
        raise ValueError("Unexpected fields")
    return args


def apply(files, view, action, ranges):
    if action["truncated"]:
        fields = re.findall(r"<parameter=(\w+)>|</parameter>", action["partial"])
        stage = (fields[-1] or "after_field") if fields else "before_field"
        return "truncated", stage, files
    try:
        args = arguments(action["text"], ranges)
    except ValueError:
        return "invalid_call", None, files
    path, = view
    if args["path"] != path:
        return "wrong_path", None, files
    try:
        if ranges:
            first, last = args["first"], args["last"]
            lines = view[path].splitlines(keepends=True)
            if not 1 <= first <= last <= len(lines):
                raise ValueError("Outside view")
            old = "".join(lines[first-1:last])
        else:
            old = args["old_string"]
        if old and old == args["new_string"] and old in view[path]:
            return "no_change", None, files
        call = panel.compile_edit(view, {path: files[path].decode()}, {path}, args, ranges=ranges)
    except ValueError:
        return "rejected_edit", None, files
    status, changed = pilot.apply(files, view, dict(text=call, truncated=False))
    return status, None, changed


def sample(path, model, tok, text, prompt, seed=42):
    import torch
    from transformers import set_seed

    if digest(text) != prompt["sha"] or prompt["tokens"] > ROOM:
        raise ValueError("Changed or oversized input")
    if path.exists():
        action = json.loads(path.read_bytes())
    else:
        set_seed(seed)
        start = time.monotonic()
        action, = pilot.generate(model, tok, [text], sampling=True, max_new_tokens=LIMIT, record_truncated=True)
        torch.cuda.synchronize()
        action.update(seed=seed, prompt=prompt, seconds=time.monotonic()-start,
                      peak_bytes=torch.cuda.max_memory_allocated())
    if (action["prompt"] != prompt or action["seed"] != seed or action["inputs"] != prompt["tokens"]
            or not 0 < action["outputs"] <= LIMIT or action["truncated"] != ("partial" in action)
            or (action["truncated"] and (action["text"] or action["outputs"] != LIMIT))):
        raise ValueError("Checkpoint or budget mismatch")
    return action if path.exists() else pilot.save(path, action)


def collect(root, row, item, deps, tok, model, folder):
    i = item["index"]
    files, tests, library = fixtures(root, i)
    view, texts, prompts = render(tok, row["problem_statement"], library)
    if prompts != item["prompts"]:
        raise ValueError("Changed prompts")
    folder.mkdir(parents=True, exist_ok=True)
    actions = {a: sample(folder / f"{a}.json", model, tok, texts[a], prompts[a]) for a in ARMS}
    results = {}
    for arm, action in actions.items():
        path = folder / f"{arm}-score.json"
        key = digest(json.dumps(action, sort_keys=True))
        if path.exists():
            results[arm] = json.loads(path.read_bytes())
            if results[arm]["action_sha"] != key:
                raise ValueError("Changed scored action")
            continue
        status, stage, changed = apply(files, view, action, arm.startswith("range"))
        g = item["base"]
        if status == "applied":
            try:
                g = grade(row, {**changed, **tests}, deps, SPECS[i // 4][1], g)
            except (ValueError, TimeoutError):
                g = dict(consistent=False, verified_success=False)
        regression = (g.get("p2p") != g.get("n_keep") or bool(g["extra_failed"])) if g["consistent"] else None
        results[arm] = pilot.save(path, dict(action_sha=key, status=status, stage=stage, score=g,
            complete=status not in ("truncated", "invalid_call"), regression=regression,
            inputs=action["inputs"], outputs=action["outputs"], seconds=action["seconds"]))
    return results


def summarize(items, results):
    counts, pairs = {}, {}
    for arm in ARMS:
        records = [r[arm] for r in results]
        counts[arm] = dict(repaired=sum(r["score"]["verified_success"] for r in records),
                           regressions=sum(r["regression"] is True for r in records),
                           unverified=sum(not r["score"]["consistent"] for r in records),
                           **{k: sum(r["status"] == k for r in records)
                              for k in ("applied", "truncated", "no_change", "invalid_call", "wrong_path", "rejected_edit")},
                           **{k: sum(r[k] for r in records) for k in ("complete", "inputs", "outputs", "seconds")})
    for a, b in (("text", "range"), ("text_min", "range_min"), ("text", "text_min"), ("range", "range_min")):
        valid = [(r[a], r[b]) for r in results if all(r[x]["score"]["consistent"] for x in (a, b))]
        wins = [(x["score"]["verified_success"], y["score"]["verified_success"]) for x, y in valid]
        pairs[a + "_to_" + b] = dict(n=len(valid), gain=sum(not x and y for x, y in wins),
            loss=sum(x and not y for x, y in wins),
            new_regressions=sum(not x["regression"] and y["regression"] for x, y in valid))
    return dict(frozen=len(items), evaluated=len(results), optimizer_steps=0, arms=counts, pairs=pairs)


def runtime():
    import tokenizers
    import transformers

    paths = [HERE / name for name in ("format_run.py", "format_panel.py", "interface_run.py",
                                      "../own_repair_preflight.py", "../hero_metadata.py")]
    return dict(sandbox=identity(), pilot=pilot.fingerprint(), pins=PINS, tasks=TASKS,
                code={p.name: pilot.digest(p) for p in paths},
                tokenizers=tokenizers.__version__, transformers=transformers.__version__)


def main(root, report, expected=None):
    from transformers import AutoTokenizer

    model_dir = root.parent.parent / "Qwen3.5-4B"
    start = runtime()
    plan = json.loads(checked(report, expected).read_bytes()) if expected else None
    if plan is not None and start != plan["identity"]:
        raise ValueError("Runtime changed")
    control, rows = inputs(root)
    deps = dependencies(root, packages(root.parent))
    checks = controls(root.parent, deps[0], control)
    for line in (HERE / "model.sha256").read_text().splitlines():
        sha, name = line.split()
        checked(model_dir / name, sha)
    tok = AutoTokenizer.from_pretrained(model_dir, local_files_only=True, padding_side="left")
    if (tok.eos_token_id, ROOM, LIMIT) != (248046, 1728, 320):
        raise ValueError("Changed EOS or budget")
    if plan is None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            upstream = list(pool.map(lambda i: upstream_check(root, i, deps), range(4)))
            items = list(pool.map(lambda i: preflight(root, i, rows[i], deps, tok, upstream), range(16)))
        if start != runtime():
            raise ValueError("Runtime changed during preflight")
        print(freeze(report, dict(identity=start, controls=checks, upstream=upstream, items=items)))
        return
    items = plan["items"]
    if checks != plan["controls"] or [x["index"] for x in items] != list(range(16)):
        raise ValueError("Changed controls or panel")
    admitted = [x for x in items if x["status"] == "verified"]
    if not admitted or not all(plan["upstream"][x["index"] // 4]["ok"] and x["base"]["consistent"] and x["base"]["baseline"]
            and set(x["prompts"]) == set(ARMS) and all(p["tokens"] <= ROOM for p in x["prompts"].values())
            for x in admitted):
        raise ValueError("Invalid cohort")
    if not ready_for_load("inference"):
        raise SystemExit(TEMPFAIL)
    model = pilot.load_model(model_dir)
    folder = Path(os.environ["MEW_JOB_DIR"]) / "format"
    results = []
    for item in admitted:
        i = item["index"]
        records = collect(root, rows[i], item, deps[i // 4], tok, model, folder / str(i))
        results.append(records)
        print(i, {k: v["status"] for k, v in records.items()}, flush=True)
    print(pilot.save(folder / "done.json", summarize(items, results)), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), *sys.argv[3:])
