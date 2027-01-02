"""042. Register a finite paired MBPP inference backlog or run one checkpointed cell."""
import argparse
import json
import os
from pathlib import Path
import sys

from scripts.gpu_queue import Queue, TEMPFAIL, ready_for_load
from scripts.own_eval import reserve_panel as panel
from scripts.own_eval.mbpp_run import checked, cpu, fmt, freeze

PLAN = "db254e62b7afd2ea9d42ce94eed18a5a4ea7fc732d569817f46a160f2744b3f0"
HERE = Path(__file__).resolve().parents[2]


def plan_for(root):
    plan = json.loads(checked(root / "verify.json", PLAN).read_bytes())
    if (plan["identity"] != panel.runtime() or [i["id"] for i in plan["items"]] != panel.ids()
            or sum(i["status"] == "verified" for i in plan["items"]) != 79):
        raise ValueError("Changed code or cohort")
    for model in panel.ADAPTERS:
        panel.adapter(root.parent, model)
    return plan


def jobs(root):
    runner = fmt.pilot.digest(__file__)
    for seed in panel.SEEDS:
        for model in panel.MODELS:
            yield dict(name=f"mbpp42-{model}-{seed}", kind="inference", retries=20, cwd=HERE,
                       argv=[sys.executable, "-u", "-m", "scripts.own_eval.reserve_run",
                             root, "run", model, str(seed), runner])


def prepare(root, plan):
    guard, deps, tok = cpu.setup(root)
    if guard != plan["guard"]:
        raise ValueError("Isolation controls changed")
    rows, items = panel.prepare(root, tok)
    pairs = []
    for row, raw, frozen in zip(rows, items, plan["items"], strict=True):
        if raw["status"] == "check_reference":
            controls = frozen["controls"]
            raw.update(controls=controls, status="verified" if controls == [[True]*3]*2 else "reference_unverified")
        if raw != frozen:
            raise ValueError("Eligibility changed")
        if frozen["status"] == "verified":
            pairs.append((row, frozen))
    return pairs, deps, tok


def run(root, plan, model_name, seed, runner):
    if runner != fmt.pilot.digest(__file__) or model_name not in panel.MODELS or seed not in panel.SEEDS:
        raise ValueError("Changed inference configuration")
    folder = Path(os.environ["MEW_JOB_DIR"]) / "mbpp42"
    folder.mkdir(exist_ok=True)
    freeze(folder / "context.json", dict(plan=PLAN, runner=runner, model=model_name, seed=seed))
    pairs, deps, tok = prepare(root, plan)
    if not ready_for_load("inference"):
        raise SystemExit(TEMPFAIL)
    model = fmt.pilot.load_model(root.parent.parent / "Qwen3.5-4B")
    if model_name != "base":
        from peft import PeftModel
        model = PeftModel.from_pretrained(model, panel.adapter(root.parent, model_name),
                                          local_files_only=True).eval()
    results = []
    for row, item in pairs:
        sub = folder / str(item["id"])
        result = panel.run.task(sub, item, row["text"], row["test_list"], deps, model, tok, seed)
        if (sub / "done.json").exists() and json.loads((sub / "done.json").read_bytes()) != result:
            raise ValueError("Changed completed result")
        results.append(fmt.pilot.save(sub / "done.json", result))
        print(len(results), "/", len(pairs), item["id"], result["status"], flush=True)
    report = panel.run.summary(plan["items"], results)
    report.update(model=model_name, seed=seed, totals={
        k: report["solved"] + v["repaired"] for k, v in report["arms"].items()})
    print(fmt.pilot.save(folder / "done.json", report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("register")
    actions.add_parser("check")
    job = actions.add_parser("run")
    job.add_argument("model", choices=panel.MODELS)
    job.add_argument("seed", type=int, choices=panel.SEEDS)
    job.add_argument("runner")
    args = parser.parse_args()
    root = args.root.resolve()
    plan = plan_for(root)
    if args.action == "check":
        print("verified", len(prepare(root, plan)[0]), "jobs", len(list(jobs(root))))
    elif args.action == "register":
        if root.name != "qwen35-042" or root.parent.name != "runs":
            raise ValueError("Use the 042 experiment directory")
        os.environ.update(PYTHONPATH=os.pathsep.join([str(HERE), str(HERE / "src")]),
                          HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", OMP_NUM_THREADS="1",
                          TOKENIZERS_PARALLELISM="false")
        print(Queue(root.parent.parent / "gpu-queue").reserve(jobs(root)))
    else:
        import torch
        try:
            run(root, plan, args.model, args.seed, args.runner)
        except torch.cuda.OutOfMemoryError:
            print("Yielding on GPU OOM", flush=True)
            raise SystemExit(TEMPFAIL)


if __name__ == "__main__":
    main()
