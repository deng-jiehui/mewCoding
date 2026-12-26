"""三道超过四小时的实例按发布的测试 ID 逐项记录各阶段，跳过不计成功。"""

from __future__ import annotations

import json

# 老版符号积分在相同输入下耗时仍有波动，限制每次调用以保留其余项的结果。
ITEM_SECONDS = 60

_XARRAY = "xarray/tests/test_dataset.py::TestDataset::test_setitem_using_list_errors["
# 这三个 ID 在固定数据版本中只保留到参数里的第一个空格，原始参数来自同一提交。
_SUFFIX = {
    _XARRAY + "var_list0-data0-Different": " lengths]",
    _XARRAY + "var_list1-data1-Empty": " list of variables]",
    _XARRAY + "var_list2-data2-assign": " single DataArray]",
}


def mapped(source: str, test: str) -> str:
    if source == "xarray":
        return test + _SUFFIX.get(test, "")
    if source == "sympy":
        return "sympy/stats/tests/test_continuous_rv.py::" + test
    return test


def expected(task, visible: bool) -> list[str]:
    # 该项在原仓库中不存在，随公开数据的 test_patch 新增，最终验收必须计入。
    if not visible:
        return task.fix + task.keep
    added = "xarray/tests/test_dataset.py::TestDataset::test_set_index_deindexed_coords"
    return [key for key in task.keep if task.source != "xarray" or key != added]


def selection(task, visible: bool) -> bytes:
    names = expected(task, visible)
    items = [(mapped(task.source, key), key) for key in names]
    if (
        not names
        or len(dict(items)) != len(names)
        or any(code.split("::")[0] not in task.pin.tests.split() for code, _ in items)
    ):
        raise ValueError("公开任务测试名映射冲突或缺失")
    return json.dumps(items).encode()


def parse_report(log: str):
    marker = "\n@mew-pytest@"
    if log.count(marker) != 1:
        return {}, log
    text, _, data = log.partition(marker)
    try:
        rows = json.loads(data)
    except (ValueError, RecursionError):
        return {}, text
    if not isinstance(rows, dict) or not all(
        isinstance(v, dict) for v in rows.values()
    ):
        return {}, text
    complete = {"setup": "passed", "call": "passed", "teardown": "passed"}
    results = {}
    for name, status in rows.items():
        if status.get("timeout") is True:
            results[name] = "timeout"
        elif status == complete:
            results[name] = "ok"
        elif status == {**complete, "call": "failed"}:
            results[name] = "failed"
        else:
            results[name] = "invalid"
    return results, text


# 容器内只接收标准文件。测试选择由主机传入，运行仓库代码前移除选择文件。
BOOT = r"""
import json
import os
import signal
import sys
import tarfile

# 固定解释器哈希种子以便复现实例，保留标准库和已安装依赖，预先移除当前目录。
sys.path[:] = [p for p in sys.path if p and p != "/work"]
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as data:
    for member in data:
        if not member.isfile() or member.name.startswith("/") or ".." in member.name.split("/"):
            raise ValueError("非法归档路径")
        os.makedirs(os.path.dirname(member.name) or ".", exist_ok=True)
        with open(member.name, "xb") as file:
            file.write(data.extractfile(member).read())
with open("selected.json", encoding="utf8") as file:
    lookup = dict(json.load(file))
os.unlink("selected.json")
if "%d.%d" % sys.version_info[:2] != sys.argv[1]:
    raise SystemExit(106)
import pytest

sys.path.insert(0, "/work")
records = {}
seconds = float(sys.argv[2])


class Report:
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        items[:] = [item for item in items if item.nodeid in lookup]

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        if not seconds or item.nodeid not in lookup:
            yield
            return

        def alarm(*_):
            records.setdefault(lookup[item.nodeid], {})["timeout"] = True
            pytest.fail("单项执行超时", pytrace=False)

        previous = signal.signal(signal.SIGALRM, alarm)
        try:
            signal.setitimer(signal.ITIMER_REAL, seconds)
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    def pytest_runtest_logreport(self, report):
        if report.nodeid in lookup:
            result = records.setdefault(lookup[report.nodeid], {})
            if report.when in result:
                result["duplicate"] = True
            result[report.when] = report.outcome


args = ["-q", "--tb=short", "--disable-warnings", "-o", "addopts=", "--rootdir=/work"]
args += sorted({key.split("::")[0] for key in lookup})
rc = pytest.main(args, plugins=[Report()])
print("\n@mew-pytest@" + json.dumps(records))
sys.exit(rc)
"""
