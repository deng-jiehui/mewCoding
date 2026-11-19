"""在独立进程中调用固定官方单实例评分，零模型请求。"""

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", type=Path, required=True)
    parser.add_argument("--patch", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    if os.name != "posix":
        raise RuntimeError("官方评分请通过 Linux 评分容器执行，避免换行格式改变")
    if importlib.metadata.version("swebench") != "5.0.2":
        raise RuntimeError("官方评分器必须为 swebench==5.0.2")
    import docker
    from swebench.harness.run_evaluation import run_instance
    from swebench.harness.utils import make_test_spec

    row = json.loads(args.instance.read_text(encoding="utf-8"))
    row["image"] = args.image
    client = docker.from_env()
    client.images.get(args.image)
    spec = make_test_spec(row)
    patch = args.patch.read_text(encoding="utf-8")
    prediction = {"instance_id": row["instance_id"],
                  "model_name_or_path": "mewcode", "model_patch": patch}
    args.output.mkdir(parents=True, exist_ok=True)
    os.chdir(args.output)
    run_id = "mew-" + uuid4().hex
    (args.output / "invocation.json").write_text(json.dumps({
        "harness_version": "5.0.2", "run_id": run_id,
        "instance_id": row["instance_id"], "image_id": args.image,
        "mode": "prediction" if patch.strip() else "no-patch-control",
    }, indent=2), encoding="utf-8")
    result = run_instance(spec, prediction, client, run_id,
                          timeout=args.timeout, skip_patch=not patch.strip())
    report = result[1] if result else {}
    (args.output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    if not result:
        raise RuntimeError("官方评分未生成结果，查看 harness.log 和官方日志")


if __name__ == "__main__":
    main()
