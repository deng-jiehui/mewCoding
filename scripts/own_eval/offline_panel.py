"""035. Freeze metadata before access to any repository test outcomes."""
from collections import Counter
import json
from pathlib import Path
import sys

from scripts.hero_metadata import ALLOW, DEV, PRIOR, REPOS as OLD
from scripts.own_eval import format_panel as previous, format_run
from scripts.own_eval.format_audit import overlaps
from scripts.own_repair_preflight import PANEL, SELECTED, TRAIN, alias, checked, freeze, select

REPOS = ("cknd__stackprinter.219fcc52", "cool-RR__PySnooper.57472b46",
         "jawah__charset_normalizer.1fdd6463", "kurtmckee__feedparser.cad965a3",
         "mahmoud__glom.fb3c4e76", "pwaller__pyfiglet.f8c5f35b")


def panel(runs):
    import pyarrow.parquet as pq

    reserved = json.loads(checked(runs / "qwen35-023/panel.json", PANEL).read_bytes())
    for batch, sha in previous.PREVIOUS.items():
        old = checked(runs / f"qwen35-{batch}/review.json", sha)
        reserved["candidates"].extend(json.loads(old.read_bytes())["records"])
    for batch, sha in (("031", SELECTED), ("033", previous.TASKS), ("034", format_run.TASKS)):
        old = checked(runs / f"qwen35-{batch}/tasks.json", sha)
        reserved["candidates"].extend(json.loads(old.read_bytes()))
    held = reserved["candidates"] + reserved["development"]
    blocked = previous.blocked_repos(runs) | {alias(r["repo"].rsplit(".", 1)[0]) for r in held}
    blocked.update(alias(r) for r in (*DEV, *PRIOR, *ALLOW, *OLD))
    previous.check_repos(REPOS, blocked)
    shards = [checked(runs / "qwen35-022" / f"train-{i:05d}-of-00011.parquet", sha)
              for i, sha in TRAIN.items()]
    rows = pq.read_table(shards, columns=["repo", "instance_id", "image_name", "problem_statement"]).to_pylist()
    counts = Counter(r["repo"].removeprefix("swesmith/") for r in rows
                     if ".func_basic__" in r["instance_id"] and (r["problem_statement"] or "").strip())
    eligible = sorted(k for k, n in counts.items() if n >= 4 and alias(k.rsplit(".", 1)[0]) not in blocked)
    tasks = select(rows, reserved, repos=REPOS)
    if not set(REPOS) <= set(eligible) or len({t["instance_id"] for t in tasks}) != 24:
        raise ValueError("Changed candidate universe")
    screen = dict(rows=len(rows), basic=sum(counts.values()), repositories=len(counts),
                  enough=sum(n >= 4 for n in counts.values()), eligible=eligible,
                  eligible_counts={k: counts[k] for k in eligible},
                  historical=overlaps(tasks, held), development=overlaps(tasks, reserved["development"]))
    return tasks, screen


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    tasks, screen = panel(root.parent)
    print(freeze(root / "tasks.json", tasks), freeze(root / "screen.json", screen))
