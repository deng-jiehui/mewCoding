"""Read pinned metadata only. Never use model patches, outcomes, or issue text for sampling."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from scripts.audit_smith_traces import REPOS
from scripts.freeze_smith_panel import DEV, freeze

HERO = "150bc119e52c647216fce285fd801f16b6fd745b"
PARENT = "2e8108ff942f24fcb5686badfaf7f9a8808566d5"
HERO_INDEX = "ae1914bdef242b12522aee98847907ba0118b25917d6a28a2ec6c25891f2c3de"
PARENT_INDEX = "3f7f300a0b580e16d232a26cf9c8262172c2632c42f33d46797bcd65e51b6fd0"
SOURCE = "R2E-Gym/R2E-Gym-Subset"
# Closed list after checking prior repository names. Ignore all other data sources.
ALLOW = ("numpy/numpy", "aio-libs/aiohttp", "tornadoweb/tornado", "scrapy/scrapy",
         "Pylons/pyramid", "datalad/datalad", "nedbat/coveragepy")
LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause"}
FIELDS = ["instance_id", "repo", "license", "trajectory_id", "dataset"]


def index(root, count, fields, expected):
    import pyarrow.parquet as pq

    rows = []
    for i in range(count):
        path = root/f"train-{i:05d}-of-{count:05d}.parquet"
        rows.extend(pq.read_table(path, columns=fields, use_threads=False).to_pylist())
    if hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest() != expected:
        raise ValueError("Unexpected metadata projection")
    return rows


def rank(key):
    return hashlib.sha256(("mew-hero-format-v1:"+key).encode()).hexdigest()


def alias(repo):
    return re.sub("[^a-z0-9]", "", repo.casefold().replace("__", "/").split("/")[-1])


# Include the frozen evaluation repositories, prior function pilots, and known old names.
PRIOR = """
pandas-dev/pandas marshmallow-code/marshmallow pvlib/pvlib-python pydicom/pydicom
pylint-dev/astroid pyvista/pyvista sqlfluff/sqlfluff astropy/astropy django/django
matplotlib/matplotlib mwaskom/seaborn pallets/flask psf/requests pydata/xarray
pylint-dev/pylint pytest-dev/pytest scikit-learn/scikit-learn sphinx-doc/sphinx sympy/sympy
pytest-dev/iniconfig Suor/funcy jd/tenacity pdfminer/pdfminer.six
""".split()


def select(rows, parent):
    blocked = {alias(r) for r in (*REPOS, *DEV, *PRIOR)}
    blocked.update(alias(r["repo"]) for r in rows if r["dataset"].startswith("SWE-Gym/"))
    versions = Counter((r["repo_name"], r["commit_hash"]) for r in parent)
    pools = {repo: [] for repo in ALLOW}
    seen = set()
    for offset, r in enumerate(rows):
        repo, tid, key = r["repo"], r["trajectory_id"], r["instance_id"]
        if not tid or tid in seen:
            raise ValueError("Ambiguous trajectory ID")
        seen.add(tid)
        if (r["dataset"] != SOURCE or repo not in pools or alias(repo) in blocked
                or r["license"] not in LICENSES):
            continue
        sha = key[-40:]
        if (not re.fullmatch("[0-9a-f]{40}", sha) or key != repo.replace("/", "__")+"-"+sha
                or versions[repo.split("/")[1], sha] != 1):
            continue
        pools[repo].append(offset)
    counts, samples = {}, []
    for repo, pool in pools.items():
        if not pool:
            raise ValueError("Missing stratum, do not backfill")
        counts[repo] = len({rows[i]["instance_id"] for i in pool})
        chosen = min(pool, key=lambda i: (rank(rows[i]["instance_id"]), rank(rows[i]["trajectory_id"])))
        samples.append(dict(offset=chosen, **rows[chosen]))
    return dict(hero=HERO, parent=PARENT, source_counts=dict(Counter(r["dataset"] for r in rows)),
                total_issues=len({r["instance_id"] for r in rows}),
                matched_rows=sum(map(len, pools.values())), instances_by_repo=counts,
                max_after_repo_cap=sum(min(3, n) for n in counts.values()), samples=samples,
                independently_verified=0, training_admitted=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("hero", "parent", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    hero = index(args.hero, 14, FIELDS, HERO_INDEX)
    parent = index(args.parent, 8, ["repo_name", "commit_hash"], PARENT_INDEX)
    print(freeze(args.output, select(hero, parent)))
