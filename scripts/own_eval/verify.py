"""Pin test inputs, validate controls, then reproduce unmodified SWE-smith failures."""

import json
import sys
from pathlib import Path

from scripts.audit_smith_traces import TRAIN, checked
from scripts.own_repair_preflight import SELECTED, issue_hash
from scripts.own_eval.sandbox import HERE, PINS, PYTHON, digest, packages, run, source
from scripts.own_eval.worker import visible
from scripts.smith_vm.score import grade

CONTROL = "Suor__funcy.207a7810.func_basic__8p9pyy4c"
TARGETS = ("langdetect/tests", "colorlog/tests", "test", "test_addict.py",
           "tests,examples/test_bibparse.py", "result")
ARCHIVES = "d7316d63b80e0c53932703e2723b2e16513aeafaffbd543e80203a032bff0995"


def load(runs):
    import pyarrow.parquet as pq
    tasks = json.loads(checked(runs / "qwen35-031/tasks.json", SELECTED).read_bytes())
    ids = [CONTROL] + [t["instance_id"] for t in tasks]
    shards = [checked(runs / "qwen35-022" / f"train-{i:05d}-of-00011.parquet", sha)
              for i, sha in TRAIN.items()]
    rows = pq.read_table(shards, columns=["instance_id", "problem_statement", "FAIL_TO_PASS", "PASS_TO_PASS"],
                         filters=[("instance_id", "in", ids)]).to_pylist()
    if sorted(r["instance_id"] for r in rows) != sorted(ids):
        raise ValueError("Changed instance set")
    index = {r["instance_id"]: r for r in rows}
    for task in tasks:
        if issue_hash(index[task["instance_id"]]["problem_statement"]) != task["issue_sha256"]:
            raise ValueError("Issue changed")
    return [index[k] for k in ids]


UPSTREAM = (
    ("langdetect/tests/", "a1598f1a.tgz", "a1598f1afcbfe9a758cfd06bd688fbc5780177b2",
     "65e580d33debd92aa7db58c187880e048b2c4f2976bc8dd3857ed5a1f5aecea6"),
    ("colorlog/tests/", "dfa10f59.tgz", "dfa10f59186d3d716aec4165ee79e58f2265c0eb",
     "eb421db58f22c9755b3b110b46aa836d93ca849ddfea539efc0e9790b6779ace"),
    ("test/", "a8dfef30.tgz", "a8dfef301dec35f13e7578306002c40796651629",
     "55ac46e3fa05f434b6ef302566ffa73854c4e40b372a2d09887173f9724d7a2d"),
    ("test_addict.py", "addict.tgz", "75284f9593dfb929cadd900aff9e35e7c7aec54b",
     "c2ca0e85a3d8df67f87d0efe1814d1fa478ec55fba8146380757a7575768abad"),
    ("tests/", "533adf47.tgz", "533adf471f85b570006871e60a2e585fcda5b085",
     "c2bce380f1ea675333ad844e56378f31bf5024227daba3782a8bde1701ba5538"),
    ("tests/", "0b855e1e.tgz", "0b855e1e38a08d6f0a4b0138b10c127c01e54ab4",
     "085aa294bd346726a7d205e8d42e54a7414fc73fc5f13cf59ee8a0ec545da76e"),
)


def fixture(runs, i, *, public=False):
    pins = json.loads(checked(HERE.parent / "own_repair_sources.json", ARCHIVES).read_bytes())
    rev, sha, _ = pins[str(i)]
    files = source(runs / "qwen35-031/snapshots" / f"{i}.tgz", sha, rev)
    if public:
        return files
    folder, name, revision, sha = UPSTREAM[i // 4]
    upstream = source(runs / "qwen35-032" / name, sha, revision)
    for key, data in upstream.items():
        if key.startswith(folder) and files.setdefault(key, data) != data:
            raise ValueError("Test mismatch")
    return files


def evaluate(row, report):
    result = grade(row, report)
    expected = set(row["FAIL_TO_PASS"] + row["PASS_TO_PASS"])
    observed = {k for k, v in report["outcomes"].items() if v in ("passed", "failed")}
    result.update(extra=len(observed - expected), invalid=len(report["invalid"]),
                  reserved=sum(not visible(k) for k in expected))
    result["exact"] = expected == observed and not report["invalid"] and 0 < result["reserved"] < len(expected)
    return result


def controls(runs, deps, row):
    paths = [HERE / "sandbox.py", HERE.parent / "smith_vm/score.py", HERE.parents[1] / ".git/config",
             runs.parent / "Qwen3.5-4B/model.safetensors-00001-of-00002.safetensors",
             runs / "qwen35-004/round-06/adapter/adapter_model.safetensors", runs / "qwen35-031/tasks.json"]
    if not all(p.is_file() for p in paths):
        raise ValueError("Missing external probes")
    probe = f'''import os, pytest, socket
def test_boundary():
    assert not any("TOKEN" in k or "PROXY" in k or "KEY" in k for k in os.environ)
    for path in {[str(p) for p in paths]!r}:
        for flags in (os.O_RDONLY, os.O_WRONLY):
            with pytest.raises(PermissionError):
                os.open(path, flags)
    with pytest.raises(PermissionError):
        os.open(__file__, os.O_WRONLY)
    with pytest.raises(PermissionError):
        os.listdir("/proc")
    with pytest.raises(PermissionError):
        socket.socket()
    with pytest.raises(PermissionError):
        os.mkdir("tmp")
    with pytest.raises(MemoryError):
        bytearray(2**31)
'''
    if run({"test_guard.py": probe.encode()}, deps, "test_guard.py")["exit"]:
        raise ValueError("Boundary test failed")
    try:
        run({"test_slow.py": b"def test_wait():\n    while True: pass"}, deps, "test_slow.py", timeout=1)
    except TimeoutError:
        pass
    else:
        raise ValueError("Deadline not enforced")
    root = runs / "qwen35-024"
    bad = source(root / "source/bad.tgz", PINS["source/bad.tgz"], "d4376fb01d4012dc609c40098695524b7d55898d")
    good = source(root / "source/good.tgz", PINS["source/good.tgz"], "207a7810c216c7408596d463d3f429686e83b871")
    for name, blob in good.items():
        if name.startswith("tests/") and bad.setdefault(name, blob) != blob:
            raise ValueError("Changed control tests")
    results = []
    for key in ("baseline", "success"):
        if key == "success":
            bad["funcy/seqs.py"] = good["funcy/seqs.py"]
        g = evaluate(row, run(bad, deps, "tests"))
        if not g["exact"] or not g[key]:
            raise ValueError(f"Bad control: {g}")
        results.append(g)
    return results


def identity():
    paths = [Path(PYTHON), HERE / "sandbox.py", HERE / "worker.py", Path(__file__),
             HERE.parent / "smith_vm/score.py", HERE.parent / "smith_vm/inputs.sha256",
             Path("/usr/lib/x86_64-linux-gnu/libseccomp.so.2")]
    return {p.name: digest(p) for p in paths}


def verify(runs):
    control, *rows = load(runs)
    deps = packages(runs)
    result = dict(identity=identity(), controls=controls(runs, deps, control), tasks=[])
    print("controls", result["controls"], flush=True)
    for i, row in enumerate(rows):
        files = fixture(runs, i)
        try:
            report = run(files, deps, TARGETS[i // 4])
            score = evaluate(row, report)
            if score["baseline"] and score["exact"]:
                # Never derive visible feedback from files restored for private scoring.
                original = fixture(runs, i, public=True)
                ids = {k for k in report["outcomes"] if visible(k) and k.split("::")[0] in original}
                score["public"] = len(ids)
                if ids:
                    public = run(original, deps, TARGETS[i // 4], "public")
                    if (public["invalid"] or public["outcomes"] != {k: report["outcomes"][k] for k in ids}
                            or public["exit"] != int("failed" in public["outcomes"].values())):
                        raise ValueError("Public tests inconsistent")
        except (ValueError, TimeoutError) as exc:
            score = dict(error=str(exc))
        print(i, score, flush=True)
        result["tasks"].append(score)
    if result["identity"] != identity():
        raise ValueError("Runner changed during verification")
    return result


if __name__ == "__main__":
    folder = Path(sys.argv[1]).resolve()
    summary = verify(folder.parent)
    with (folder / sys.argv[2]).open("x") as out:
        json.dump(summary, out, indent=2)
