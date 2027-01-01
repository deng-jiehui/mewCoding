"""Queued, inference-only collection. Scores never supply observations or select retries."""

import ast
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time

from mewcode.training.edits import parse_edit
from mewcode.training.workspace import FEEDBACK, prompt, step
from scripts.eval_workspace import generate
from scripts.gpu_queue import TEMPFAIL, ready_for_load
from scripts.own_eval.sandbox import HERE, checked, digest, packages, run
from scripts.own_eval.verify import TARGETS, controls, evaluate, fixture, identity, load
from scripts.smith_budget import ROOM, LIMIT, excerpt, feedback_tail
from scripts.smith_fold import contexts, unique

ARMS = ("H0", "H1", "blind")
BLOCK = set(("exec eval compile importlib open input globals locals dir getattr setattr delattr "
             "vars breakpoint exit quit os sys pytest inspect subprocess socket pathlib ctypes "
             "builtins shutil pickle marshal read_bytes write_bytes read_text write_text").split())


def local_change(before, after):
    """Conservative scope filter in addition to mandatory worker confinement."""
    try:
        trees = [ast.parse(s) for s in (before, after)]
        old = {ast.dump(n) for n in ast.walk(trees[0])}
        for n in ast.walk(trees[1]):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)):
                continue
            if isinstance(n, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal)) and ast.dump(n) not in old:
                return False
            if isinstance(n, (ast.Name, ast.Attribute)) and ast.dump(n) not in old:
                key = n.id if isinstance(n, ast.Name) else n.attr
                if key in BLOCK or key.startswith("__"):
                    return False
        # Removing the changed function body must leave identical modules.
        def functions(tree):
            return [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)]
        a, b = map(functions, trees)
        if len(a) != len(b):
            return False
        changed = [(x, y) for x, y in zip(a, b) if ast.dump(x) != ast.dump(y)]
        if len(changed) != 1:
            return False
        x, y = changed[0]
        x.body = y.body = []
        return ast.dump(trees[0]) == ast.dump(trees[1])
    except (SyntaxError, ValueError, RecursionError):
        return False


def apply(files, view, action):
    if action.get("overflow") or action["truncated"]:
        return "overflow" if action.get("overflow") else "truncated", files
    text = action["text"]
    edit = parse_edit(text)
    if not edit:
        return ("done" if text.strip() == "DONE" else "invalid_call"), files
    path, old, new = (edit[k] for k in ("path", "old_string", "new_string"))
    if path not in view or path not in files or Path(path).name in ("setup.py", "conftest.py"):
        return "wrong_path", files
    src = files[path].decode("utf-8", errors="replace")
    if (src.encode() != files[path] or not unique(src, view[path]) or not unique(src, old)
            or not unique(view[path], old) or not local_change(src, src.replace(old, new, 1))):
        return "rejected_edit", files
    status, result = step({path: src}, text)
    if status != "applied" or result[path] != src.replace(old, new, 1):
        return "rejected_edit", files
    return status, {**files, path: result[path].encode()}


def view_of(issue, files):
    return excerpt(issue, {p: b.decode("utf-8", errors="replace") for p, b in files.items()
                           if p.endswith(".py") and len(b) <= 512 * 1024})


def save(path, data):
    temp = path.with_suffix(".tmp")
    with temp.open("w") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)
    return data


def sample(folder, name, model, tok, text, seed):
    import torch
    from transformers import set_seed

    key = hashlib.sha256(text.encode()).hexdigest()
    path = folder / (name + ".json")
    if path.exists():
        action = json.loads(path.read_bytes())
        if (action["prompt"], action["seed"]) != (key, seed):
            raise ValueError("Checkpoint context changed")
        return action
    n = len(tok(text)["input_ids"])
    start = time.monotonic()
    if n > ROOM:
        action = dict(overflow=True, inputs=n, outputs=0)
    else:
        set_seed(seed)
        action, = generate(model, tok, [text], sampling=True, max_new_tokens=LIMIT)
        if action["inputs"] != n or not 0 < action["outputs"] <= LIMIT:
            raise ValueError("Token budget mismatch")
        torch.cuda.synchronize()
    action.update(seed=seed, prompt=key, seconds=time.monotonic()-start,
                  peak_bytes=torch.cuda.max_memory_allocated())
    return save(path, action)


def observe(tok, files, target, ids, deps):
    if not ids:
        return {"status": "no_public_tests"}
    try:
        report = run(files, deps, target, "public")
    except (ValueError, TimeoutError):
        return {"status": "unverified"}
    if (report["invalid"] or set(report["outcomes"]) != ids
            or any(v not in ("failed", "passed") for v in report["outcomes"].values())
            or report["exit"] != int("failed" in report["outcomes"].values())):
        return {"status": "unverified"}
    if not report["exit"]:
        return {"status": "passed"}
    # Only exception lines from tests in the original snapshot. No restored files.
    lines = [s for s in report["errors"] if s.startswith("E ") and not re.search(
        r"[/\\]|::|<\||<tool|[\x00-\x1f]", s)]
    return dict(status="failed", text=feedback_tail(tok, "\n".join(lines)) or "公开测试失败。")


def task(runs, i, row, baseline, folder, deps, model, tok):
    issue, target = row["problem_statement"], TARGETS[i // 4]
    original = fixture(runs, i, public=True)
    initial = view_of(issue, original)
    first_prompt = prompt(tok, issue, initial, False)
    first = sample(folder, "first", model, tok, first_prompt, 42)
    status, current = apply(original, initial, first)
    actions, states, statuses = {"first": first}, {"first": current}, {"first": status}
    observation = {"status": "no_edit"}
    if status == "applied":
        ids = set(run(original, deps, target, "public")["outcomes"]) if baseline["public"] else set()
        if len(ids) != baseline["public"]:
            raise ValueError("Public inventory changed")
        obs = folder / "observation.json"
        observation = (json.loads(obs.read_bytes()) if obs.exists() else
                       save(obs, observe(tok, current, target, ids, deps)))
        if observation["status"] == "failed":
            post = view_of(issue, current)
            texts = contexts(tok, issue, initial, post, first["text"], FEEDBACK[status], observation["text"])
            texts["blind"] = first_prompt
            for arm in ARMS:
                actions[arm] = sample(folder, arm, model, tok, texts[arm], 43)
                source, view = (original, initial) if arm == "blind" else (current, post)
                statuses[arm], states[arm] = apply(source, view, actions[arm])
    # Only now overlay the independently restored tests for offline scoring.
    complete = fixture(runs, i)
    grades = {}
    for arm, state in states.items():
        if state == original:
            grades[arm] = baseline
        else:
            try:
                grades[arm] = evaluate(row, run({**complete, **state}, deps, target))
            except (ValueError, TimeoutError):
                grades[arm] = {"exact": False}
    def passed(arm):
        g = grades.get(arm, grades["first"])
        return g["exact"] and g["success"]
    prior = grades["first"]
    kind = None
    if (prior["exact"] and prior["confirmed_failure"] and statuses.get("H1") == "applied"
            and passed("H1") and all(g["exact"] for g in grades.values())):
        kind = "regression" if prior["p2p"] < prior["n_keep"] else "residual"
    return dict(index=i, status=statuses, public=observation["status"], scores=grades, correction=kind,
                wins={a: passed(a) for a in ARMS}, calls=len(actions),
                tokens={k: sum(a[k] for a in actions.values()) for k in ("inputs", "outputs", "seconds")})


def fingerprint():
    parts = [HERE / "pilot.py", HERE / "model.sha256", HERE.parent / "eval_workspace.py",
             HERE.parent / "smith_budget.py", HERE.parent / "smith_fold.py",
             HERE.parent / "swe_read_probe.py", HERE.parent / "gpu_queue.py",
             *sorted((HERE.parents[1] / "src/mewcode/training").glob("*.py"))]
    return hashlib.sha256("".join(map(digest, parts)).encode()).hexdigest()


def summary(results, blocked):
    pairs = {}
    for arm in ("H0", "blind"):
        paired = [t for t in results if all(g["exact"] for g in t["scores"].values())]
        gain = sum(t["wins"]["H1"] and not t["wins"][arm] for t in paired)
        loss = sum(not t["wins"]["H1"] and t["wins"][arm] for t in paired)
        n = gain + loss
        p = min(1, 2 * sum(math.comb(n, k) for k in range(min(gain, loss)+1)) / 2**n)
        pairs[arm] = dict(n=len(paired), gain=gain, loss=loss, exact_p=p)
    return dict(frozen=24, evaluated=len(results), environment_unverified=24-len(results)-len(blocked),
                not_writable=blocked, public_retries=sum(t["calls"] > 1 for t in results),
                successes={a: sum(t["wins"][a] for t in results) for a in ARMS},
                corrections={k: sum(t["correction"] == k for t in results) for k in ("regression", "residual")},
                pairs=pairs, calls=sum(t["calls"] for t in results), optimizer_steps=0)


def load_model(model_dir, device=0):
    import torch
    from transformers import Qwen3_5ForCausalLM

    # local_files_only covers the model, but optional Hub kernels resolve separately.
    return Qwen3_5ForCausalLM.from_pretrained(
        model_dir, local_files_only=True, use_kernels=False,
        dtype=torch.bfloat16, device_map={"": device},
    ).eval()


def main(manifest, expected, program):
    from transformers import AutoTokenizer

    if fingerprint() != program:
        raise ValueError("Collector changed")
    result = json.loads(checked(manifest, expected).read_bytes())
    runs = manifest.parent.parent
    model_dir = runs.parent / "Qwen3.5-4B"
    folder = Path(os.environ["MEW_JOB_DIR"]) / "pilot"
    folder.mkdir(exist_ok=True)
    if len(result["tasks"]) != 24 or result["identity"] != identity():
        raise ValueError("Unverified test runner")
    control, *rows = load(runs)
    deps = packages(runs)
    if controls(runs, deps, control) != result["controls"]:
        raise ValueError("Acceptance changed")
    for line in (HERE / "model.sha256").read_text().splitlines():
        sha, name = line.split()
        checked(model_dir / name, sha)
    tok = AutoTokenizer.from_pretrained(model_dir, local_files_only=True, padding_side="left")
    if tok.eos_token_id != 248046:
        raise ValueError("Unexpected stop")
    if not ready_for_load("inference"):
        print("Insufficient free memory after verification, yielding the card.", flush=True)
        raise SystemExit(TEMPFAIL)
    model = load_model(model_dir)
    results, blocked = [], []
    for i, (row, base) in enumerate(zip(rows, result["tasks"], strict=True)):
        if not (base.get("baseline") and base.get("exact")):
            print(i, "unverified_environment", flush=True)
            continue
        view = view_of(row["problem_statement"], fixture(runs, i, public=True))
        if Path(next(iter(view))).name in ("setup.py", "conftest.py"):
            blocked.append(i)
            print(i, "not_writable", flush=True)
            continue
        root = folder / str(i)
        root.mkdir(exist_ok=True)
        path = root / "score.json"
        if not path.exists():
            save(path, task(runs, i, row, base, root, deps, model, tok))
        results.append(json.loads(path.read_bytes()))
        print(i, results[-1]["status"], results[-1]["public"], flush=True)
    print(save(folder / "done.json", summary(results, blocked)), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), *sys.argv[2:])
