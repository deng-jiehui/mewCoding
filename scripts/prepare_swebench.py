"""装配固定修订的 SWE-bench Lite 开发小样本；不调用模型。"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mewcode.evaluation.swebench import DATASET, install_dataset  # noqa: E402

REVISION = "b0dde1093fe417d83b7184254edf8199c1f0dff5"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path,
                        default=ROOT / ".mewcode/evaluation/datasets")
    parser.add_argument("--endpoint", default="https://huggingface.co")
    parser.add_argument("--revision", default=REVISION)
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--instance-ids", nargs="+", default=[
        "marshmallow-code__marshmallow-1359", "pydicom__pydicom-1256",
    ])
    parser.add_argument("--image-prefix", default="",
                        help="项目专用镜像代理前缀，例如 docker.1ms.run")
    parser.add_argument("--harness-image", default="mewcode-swebench-harness:5.0.2",
                        help="已准备的 Linux 官方评分器镜像")
    parser.add_argument("--parquet", type=Path,
                        help="可选的已下载固定修订原文件；来源仍记录 endpoint/revision")
    args = parser.parse_args()
    import pyarrow.parquet as parquet

    if (args.root / "swebench-lite/manifest.json").exists():
        raise ValueError("该目录已装配，请指定新目录")
    url = (f"{args.endpoint.rstrip('/')}/datasets/{DATASET}/resolve/"
           f"{args.revision}/data/{args.split}-00000-of-00001.parquet")
    if args.parquet:
        data = args.parquet.read_bytes()
    else:
        with urllib.request.urlopen(url, timeout=90) as response:
            data = response.read()
    import pyarrow as arrow

    rows = parquet.read_table(arrow.BufferReader(data)).to_pylist()
    selected = {r["instance_id"]: r for r in rows}
    missing = set(args.instance_ids) - selected.keys()
    if missing:
        raise ValueError(f"指定样本不属于固定数据划分: {sorted(missing)}")
    images = {}
    harness = json.loads(subprocess.check_output(
        ["docker", "image", "inspect", args.harness_image],
    ))[0]
    for ident in args.instance_ids:
        reference = selected[ident]["image"]
        pull = (args.image_prefix.rstrip('/') + "/" + reference
                if args.image_prefix else reference)
        inspect = subprocess.run(
            ["docker", "image", "inspect", pull],
            capture_output=True, check=False,
        )
        if inspect.returncode:
            subprocess.run(["docker", "pull", pull], check=True)
            inspect = subprocess.run(["docker", "image", "inspect", pull],
                                     capture_output=True, check=True)
        image = json.loads(inspect.stdout)[0]
        images[ident] = {"reference": reference, "pull_reference": pull,
                         "image_id": image["Id"],
                         "harness_image_id": harness["Id"],
                         "repo_digests": image.get("RepoDigests", [])}
    manifest = install_dataset(
        args.root, [selected[i] for i in args.instance_ids],
        revision=args.revision, split=args.split, source_url=url,
        source_sha256=hashlib.sha256(data).hexdigest(), images=images,
    )
    print(json.dumps({"path": str(args.root / "swebench-lite/manifest.json"),
                      "cases": [c["case_id"] for c in manifest["cases"]]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
