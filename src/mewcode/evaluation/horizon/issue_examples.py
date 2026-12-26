"""在公开问题的示例输入上诊断已归档的补丁，绝不参与正式评分或模型反馈。"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import replace
from pathlib import Path

from mewcode.evaluation.verified import pytest_results
from mewcode.evaluation.verified.cases import LONG, Case
from mewcode.evaluation.verified.grader import execute

from .replay_verified import _read, metadata, restore
from .scoring import resolve_image

# 这些常数来自独立数值计算。只测题面中列出的点，不把等价公式的写法当作正确性标准。
_CDF = (
    ("arcsin", "Arcsin('x', 0, 3)", "1", 0.39182655203060723),
    ("dagum", "Dagum('x', S(1)/3, S(1)/5, 2)", "3", 0.80428026294334),
    ("erlang", "Erlang('x', 1, 1)", "1", 0.6321205588285577),
    ("frechet", "Frechet('x', S(4)/3, 1, 2)", "3", 0.3678794411714424),
    ("gamma", "Gamma('x', 0.1, 2)", "3", 0.9886559833621946),
    ("inverse", "GammaInverse('x', S(5)/7, 2)", "3", 0.36569000862098033),
    ("kumaraswamy", "Kumaraswamy('x', S(1)/123, 5)", "S(1)/3", 0.9999999999444088),
    ("laplace", "Laplace('x', 2, 3)", "5", 0.8160602794142788),
    ("logistic", "Logistic('x', 1, 0.1)", "2", 0.9999546021312976),
    ("nakagami", "Nakagami('x', S(7)/3, 1)", "2", 0.9983250764018898),
    ("student", "StudentT('x', 10)", "2", 0.9633059826146297),
    ("sum", "UniformSum('x', 5)", "2", 0.225),
)

_SPHINX = """
def test_public_declaration():
    declaration = "constexpr auto units::si::planck_constant = 6.62607015e-34q_J * 1q_s"
    assert str(parse("member", declaration)) == declaration
"""

_XARRAY = """
def test_public_dataset():
    import xarray as xr

    data = xr.Dataset(coords={"a": ("x", [1, 2, 3]), "b": ("x", ["a", "b", "c"])})
    result = data.set_index(z=["a", "b"]).reset_index("z", drop=True)
    assert len(result.data_vars) == len(list(result.data_vars))
    assert result._coord_names <= set(result._variables)
    assert repr(result)
"""


def _distributions():
    for name, distribution, point, expected in _CDF:
        # 分布必须提供题面要求的快速路径，避免在原版中触发无界的符号积分。
        yield f"""
def test_public_{name}():
    from sympy import Float, Integral, S
    from sympy.stats import cdf, {distribution.split("(")[0]}
    from sympy.stats.crv import SingleContinuousDistribution

    variable = {distribution}
    assert type(variable.pspace.distribution)._cdf is not SingleContinuousDistribution._cdf
    result = cdf(variable)({point})
    assert not result.has(Integral)
    if "{name}" == "erlang":
        assert not result.has(Float)
    assert abs(float(result.evalf(18)) - {expected!r}) < 1e-11
"""


def supplement(task: Case) -> Case:
    """生成独立的容器输入。保留原文件，只追加本地测试，不应用数据集的测试补丁。"""
    if task.name not in LONG or task.pin != LONG[task.name]:
        raise ValueError("只支持固定的三道长任务")
    if task.source == "sphinx":
        target = task.pin.tests
        names = [target + "::test_public_declaration"]
        code = _SPHINX
    elif task.source == "xarray":
        target = "xarray/tests/test_dataset.py"
        names = [target + "::test_public_dataset"]
        code = _XARRAY
    else:
        target = task.pin.tests
        names = [f"test_public_{name}" for name, *_ in _CDF]
        code = "\n".join(_distributions())
    return replace(
        task,
        base={**task.base, target: task.base[target] + b"\n\n" + code.encode()},
        record={"FAIL_TO_PASS": "[]", "PASS_TO_PASS": json.dumps(names)},
    )


def inspect_patch(probe, changes, image):
    code, log = execute(probe, changes, image, visible=True)
    results, _ = pytest_results.parse_report(log)
    checks = {name: results.get(name, "absent") for name in probe.keep}
    passed = sum(result == "ok" for result in checks.values())
    complete = (
        set(checks) == set(results)
        and set(checks.values()) <= {"ok", "failed"}
        and code == int(passed != len(checks))
    )
    return {
        "complete": complete,
        "passed": passed,
        "total": len(checks),
        "exit_code": code,
        "checks": checks,
    }


def run(data, batches):
    report = {}
    for folder in batches:
        root = folder.resolve(strict=True)
        manifest = metadata(root)
        image = manifest["image"]
        if resolve_image(image) != image or not set(manifest["cases"]) <= LONG.keys():
            raise ValueError("归档镜像或实例不匹配")
        predictions = [
            json.loads(line)
            for line in _read(root, "predictions.jsonl").splitlines()
            if line.strip()
        ]
        if [p["instance_id"] for p in predictions] != list(manifest["cases"]):
            raise ValueError("补丁归档缺少任务或顺序不符")
        for prediction in predictions:
            name = prediction["instance_id"]
            task = Case.load(data, name)
            probe = supplement(task)
            patch = _read(root, f"{name}/model.patch")
            if prediction["model_patch"] != patch:
                raise ValueError("补丁内容不符")
            changes = restore(task.base, patch, source=task.source)
            if name not in report:
                report[name] = {
                    "image": image,
                    "base": inspect_patch(probe, {}, image),
                    "reference": inspect_patch(probe, task.overlay("patch"), image),
                    "batches": {},
                }
            entry = report[name]
            if image != entry["image"] or root.name in entry["batches"]:
                raise ValueError("不同环境或重名批次不能混用")
            entry["batches"][root.name] = {
                "patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
                **inspect_patch(probe, changes, image),
            }
    return report


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("batches", type=Path, nargs="+")
    cli.add_argument("--data", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    options = cli.parse_args(argv)
    if options.output.exists():
        cli.error("请指定新的诊断文件")
    report = run(options.data, options.batches)
    document = {
        "schema": "public-issue-examples-1",
        "note": "事后诊断。未计入正式分数，示例点通过不代表任务解决。",
        "examples": report,
    }
    with options.output.open("x", encoding="utf-8") as writer:
        json.dump(document, writer, ensure_ascii=False, indent=2)
        writer.write("\n")
    valid = True
    for name, entry in report.items():
        tests = [entry["base"], entry["reference"], *entry["batches"].values()]
        print(name, [f"{t['passed']}/{t['total']}" for t in tests])
        valid &= all(t["complete"] for t in tests)
    return 0 if valid else 2


if __name__ == "__main__":
    raise SystemExit(main())
