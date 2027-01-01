"""Separate frozen interface pilot. Verify on CPU before collecting inference only."""

import json
import os
from pathlib import Path
import re
import sys

from scripts.audit_smith_traces import TRAIN, checked
from scripts.freeze_smith_panel import digest, freeze
from scripts.gpu_queue import ready_for_load, TEMPFAIL
from scripts.hero_metadata import HERO_INDEX, alias
from scripts.own_eval import pilot
from scripts.own_eval.interface_panel import panel, variants
from scripts.own_eval.sandbox import HERE, packages, run, source
from scripts.own_eval.verify import CONTROL, controls, evaluate, identity
from scripts.own_repair_preflight import issue_hash
from scripts.smith_budget import ROOM

TASKS = "92dfd36910171b6fd873e905d8943700084ba60ab439db4a586923415afc63a2"
PINS = "1d65e1f9138c7e2ce6edd88b219025e711300fa3e46b05200a2d5c9c9fd573df"
ARMS = ("original", "rule", "view", "both")


def blocked_repos(runs):
    rows = [r for i in range(14) for r in json.loads((runs / f"qwen35-030/{i}.index").read_bytes())]
    if digest(json.dumps(rows, sort_keys=True)) != HERO_INDEX:
        raise ValueError("Changed HERO metadata")
    return {alias(r["repo"]) for r in rows}


def inputs(root):
    import pyarrow.parquet as pq

    runs = root.parent
    tasks = json.loads(checked(root / "tasks.json", TASKS).read_bytes())
    if tasks != panel(runs):
        raise ValueError("Changed task selection")
    excluded = blocked_repos(runs)
    ids = {i: t["instance_id"] for i, t in enumerate(tasks)
           if alias(t["repo"].rsplit(".", 1)[0]) not in excluded}
    keys = [CONTROL, *ids.values()]
    shards = [checked(runs / "qwen35-022" / f"train-{i:05d}-of-00011.parquet", sha)
              for i, sha in TRAIN.items()]
    rows = pq.read_table(shards, columns=["instance_id", "problem_statement", "FAIL_TO_PASS", "PASS_TO_PASS"],
                         filters=[("instance_id", "in", keys)]).to_pylist()
    if sorted(r["instance_id"] for r in rows) != sorted(keys):
        raise ValueError("Changed score inventory")
    index = {r["instance_id"]: r for r in rows}
    for i, key in ids.items():
        if issue_hash(index[key]["problem_statement"]) != tasks[i]["issue_sha256"]:
            raise ValueError("Issue mismatch")
    return index[CONTROL], {i: index[key] for i, key in ids.items()}


def fixtures(root, i):
    pins = json.loads(checked(HERE / "interface_sources.json", PINS).read_bytes())

    def archive(group, n):
        rev, sha = pins[group][n]
        return source(root / group / f"{n}.tgz", sha, rev)

    public = archive("snapshots", i)
    upstream = archive("upstream", i // 4)
    license_name = "LICENSE.txt" if i // 4 == 0 else "LICENSE"
    if public[license_name] != upstream[license_name]:
        raise ValueError("License mismatch")
    private = {}
    for name, data in upstream.items():
        if name.startswith("tests/"):
            if name not in public:
                private[name] = data
            elif public[name] != data:
                raise ValueError("Test conflict")
    if i // 4 == 2:
        # Source archives lack the generated SCM module. Use the declared fallback
        # only in the scoring fixture, never in the source used for retrieval.
        config = public["pyproject.toml"]
        path = "src/isodate/version.py"
        if (path in public or b'write_to = "src/isodate/version.py"' not in config
                or b'fallback_version = "0.0.0.dev0"' not in config):
            raise ValueError("Unknown SCM configuration")
        private[path] = b'version = __version__ = "0.0.0.dev0"\n'
    return public, private


def inventory(row):
    # The pytest argument file carries only node IDs in sorted order, no labels.
    ids = sorted(row["PASS_TO_PASS"] + row["FAIL_TO_PASS"])
    if len(set(ids)) != len(ids) or not all(
        re.fullmatch(r"tests/[\w/]+\.py::[^\r\n\x00]+", k) for k in ids
    ):
        raise ValueError("Unexpected test ID")
    return ("\n".join(ids) + "\n").encode()


def compare(row, official, full, original=None):
    g = evaluate(row, official)
    a, b = official["outcomes"], full["outcomes"]
    extra = sorted(b.keys() - a.keys())
    g["extra_ids_hash"] = digest(json.dumps(extra))
    g["extra_count"] = len(extra)
    g["extra_failed"] = sum(b[k] == "failed" for k in extra)
    g["full_exact"] = evaluate(row, full)["exact"]
    g["consistent"] = (g["exact"] and not full["invalid"] and official["exit"] == full["exit"]
                       and all(b.get(k) == v for k, v in a.items())
                       and all(b[k] == "passed" for k in extra)
                       and (original is None or original["extra_ids_hash"] == g["extra_ids_hash"]))
    g["verified_success"] = g["consistent"] and g["success"]
    return g


def grade_state(row, files, deps, original=None):
    if ".own-nodes" in files:
        raise ValueError("Conflicting argument file")
    official = run({**files, ".own-nodes": inventory(row)}, deps, "@.own-nodes")
    full = run(files, deps, "tests")
    return compare(row, official, full, original)


def render(tok, row, public):
    issue = row["problem_statement"]
    view = pilot.view_of(issue, public)
    texts = variants(tok, issue, view)
    if tuple(texts) != ARMS or len(set(texts.values())) != 4:
        raise ValueError("Changed intervention")
    return view, texts, {arm: dict(tokens=len(tok(text)["input_ids"]), sha=digest(text))
                         for arm, text in texts.items()}


def runtime():
    return dict(sandbox=identity(), pilot=pilot.fingerprint(), pins=PINS, tasks=TASKS,
                runner=pilot.digest(__file__), renderer=pilot.digest(HERE / "interface_panel.py"))


def preflight(root, rows, deps, tok):
    for i in range(16):
        if i not in rows:
            yield dict(index=i, status="prior_index")
            continue
        source_files, tests = fixtures(root, i)
        view, _, prompts = render(tok, rows[i], source_files)
        item = dict(index=i, prompts=prompts)
        try:
            g = grade_state(rows[i], {**source_files, **tests}, deps)
            item["base"] = g
            ready = g["consistent"] and g["baseline"]
        except (ValueError, TimeoutError) as exc:
            print(i, str(exc)[-320:], flush=True)
            ready = False
        path, = view
        if not ready:
            status = "environment_unverified"
        elif not path.startswith(("src/isodate/", "dominate/")) or Path(path).name in ("setup.py", "conftest.py"):
            status = "not_writable"
        elif any(x["tokens"] > ROOM for x in prompts.values()):
            status = "overflow"
        else:
            status = "verified"
        yield dict(item, status=status)


def collect(root, row, item, deps, tok, model, folder):
    original, tests = fixtures(root, item["index"])
    view, texts, prompts = render(tok, row, original)
    if prompts != item["prompts"]:
        raise ValueError("Changed prompt")
    folder.mkdir(parents=True, exist_ok=True)
    actions = {arm: pilot.sample(folder, arm, model, tok, texts[arm], 42) for arm in ARMS}
    records = {}
    for arm, action in actions.items():
        path = folder / f"{arm}-score.json"
        if path.exists():
            records[arm] = json.loads(path.read_bytes())
            continue
        status, changed = pilot.apply(original, view, action)
        tool = re.search(r"<function=([A-Za-z0-9_]+)>", action.get("text", ""))
        score = item["base"]
        if status == "applied":
            try:
                score = grade_state(row, {**changed, **tests}, deps, item["base"])
            except (ValueError, TimeoutError):
                score = dict(consistent=False, verified_success=False)
        record = dict(status=status, tool=tool[1] if tool else None, score=score,
                      regression=(score.get("p2p") != score.get("n_keep") or bool(score.get("extra_failed"))),
                      inputs=action["inputs"], outputs=action["outputs"], seconds=action["seconds"])
        records[arm] = pilot.save(path, record)
    return records


def summarize(items, results):
    counts = {}
    for arm in ARMS:
        records = [r[arm] for r in results]
        counts[arm] = dict(applied=sum(r["status"] == "applied" for r in records),
                           repaired=sum(r["score"]["verified_success"] for r in records),
                           unverified=sum(not r["score"]["consistent"] for r in records),
                           regressions=sum(r["regression"] for r in records),
                           undeclared=sum(r["tool"] not in (None, "edit_file") for r in records),
                           wrong_path=sum(r["status"] == "wrong_path" for r in records),
                           truncated=sum(r["status"] == "truncated" for r in records),
                           **{k: sum(r[k] for r in records) for k in ("inputs", "outputs", "seconds")})
    pairs = [(r["original"]["score"], r["both"]["score"]) for r in results
             if r["original"]["score"]["consistent"] and r["both"]["score"]["consistent"]]
    return dict(frozen=len(items), evaluated=len(results), arms=counts, optimizer_steps=0,
                eligible_pairs=len(pairs), gain=sum(not a["verified_success"] and b["verified_success"] for a, b in pairs),
                loss=sum(a["verified_success"] and not b["verified_success"] for a, b in pairs))


def main(root, report, expected=None):
    from transformers import AutoTokenizer

    model_dir = root.parent.parent / "Qwen3.5-4B"
    plan = json.loads(checked(report, expected).read_bytes()) if expected else None
    start = runtime()
    if plan and start != plan["identity"]:
        raise ValueError("Runner changed")
    control, rows = inputs(root)
    deps = packages(root.parent)
    checks = controls(root.parent, deps, control)
    for line in (HERE / "model.sha256").read_text().splitlines():
        sha, name = line.split()
        checked(model_dir / name, sha)
    tok = AutoTokenizer.from_pretrained(model_dir, local_files_only=True, padding_side="left")
    if tok.eos_token_id != 248046:
        raise ValueError("Unexpected stop")
    if not expected:
        items = list(preflight(root, rows, deps, tok))
        if start != runtime():
            raise ValueError("Code changed while checking")
        print(freeze(report, dict(identity=start, controls=checks, items=items)))
        return
    items = plan["items"]
    if checks != plan["controls"] or [x["index"] for x in items] != list(range(16)):
        raise ValueError("Invalid controls or denominator")
    admitted = [x for x in items if x["status"] == "verified"]
    if not admitted or not all(x["index"] in rows and x["base"]["consistent"] and x["base"]["baseline"]
                               for x in admitted):
        raise ValueError("No verified cohort")
    if not ready_for_load("inference"):
        raise SystemExit(TEMPFAIL)
    model = pilot.load_model(model_dir)
    folder = Path(os.environ["MEW_JOB_DIR"]) / "interface"
    results = []
    for item in admitted:
        i = item["index"]
        scores = collect(root, rows[i], item, deps, tok, model, folder / str(i))
        results.append(scores)
        print(i, {k: v["status"] for k, v in scores.items()}, flush=True)
    print(pilot.save(folder / "done.json", summarize(items, results)), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), *sys.argv[3:])
