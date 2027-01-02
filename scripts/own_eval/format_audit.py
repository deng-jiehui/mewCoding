"""Offline audit of the frozen panel. Cannot authorize inference or stage a fixture."""
import json
from pathlib import Path
import sys
import tarfile

from scripts.hero_metadata import alias
from scripts.own_eval import format_run as exp


def overlaps(tasks, previous):
    result = {}
    for key in ("instance_id", "repo", "image_name", "issue_sha256", "alias"):
        def values(records):
            if key == "alias":
                return {alias(t["repo"].rsplit(".", 1)[0]) for t in records}
            return {t[key] for t in records}
        a, b = values(tasks), values(previous)
        result[key] = [len(a), len(b), len(a & b)]
        if a & b:
            raise ValueError("Overlap in " + key)
    return result


def count_only(root, i):
    # Never unpack, import or follow links. Only the tokenizer sees these bytes.
    if i not in range(12, 16):
        raise ValueError("Unexpected stratum")
    pins = json.loads(exp.checked(exp.HERE / "format_sources.json", exp.PINS).read_bytes())
    rev, sha = pins["snapshots"][i]
    library = {}
    with tarfile.open(exp.checked(root / f"snapshots/{i}.tgz", sha)) as tar:
        if tar.pax_headers.get("comment") != rev:
            raise ValueError("Revision mismatch")
        for m in tar:
            path = m.name.split("/", 1)[-1]
            if (m.isfile() and m.size <= 512 * 1024 and path.startswith("pypinyin/")
                    and path.endswith(".py")):
                if path in library or ".." in Path(path).parts:
                    raise ValueError("Duplicate or invalid path")
                library[path] = tar.extractfile(m).read()
    return library


def audit(root, report, sha, output):
    from transformers import AutoTokenizer

    plan = json.loads(exp.checked(report, sha).read_bytes())
    if plan["identity"] != exp.runtime():
        raise ValueError("Runtime mismatch")
    _, rows = exp.inputs(root)  # Includes manifest and historical index checks.
    tasks = json.loads(exp.checked(root / "tasks.json", exp.TASKS).read_bytes())
    runs = root.parent
    prior = json.loads((runs / "qwen35-023/panel.json").read_bytes())
    old = prior["development"] + prior["candidates"]
    for batch in ("026", "029"):
        old.extend(json.loads((runs / f"qwen35-{batch}/review.json").read_bytes())["records"])
    for batch in ("031", "033"):
        old.extend(json.loads((runs / f"qwen35-{batch}/tasks.json").read_bytes()))
    print("dev", overlaps(tasks, prior["development"]), "all", overlaps(tasks, old))
    model_dir = runs.parent / "Qwen3.5-4B"
    for line in (exp.HERE / "model.sha256").read_text().splitlines():
        expected, name = line.split()
        exp.checked(model_dir / name, expected)
    tok = AutoTokenizer.from_pretrained(model_dir, local_files_only=True, padding_side="left")
    result = []
    for i, row in enumerate(rows):
        library = exp.fixtures(root, i)[2] if i < 12 else count_only(root, i)
        _, _, prompts = exp.render(tok, row["problem_statement"], library)
        if i < 12 and prompts != plan["items"][i]["prompts"]:
            raise ValueError("Changed token IDs")
        print(i, *[prompts[a]["tokens"] for a in exp.ARMS])
        result.append(prompts)
    print(exp.freeze(output, result))


if __name__ == "__main__":
    audit(Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
