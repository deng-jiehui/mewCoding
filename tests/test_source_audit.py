import pytest

from scripts.own_eval import source_audit as audit


@pytest.mark.parametrize("s", [
    "assert x(1) == 2", "Issue\n>>> foo('x', [0, 1])\n('x', True)\n", "assert foo(1) == -2",
])
def test_detect_literal_example(s):
    assert audit.example(s)


@pytest.mark.parametrize("s", [
    "assert x(1) == f()", "assert f(x) == 2", ">>> f()\n2", ">>> obj.m(1)\n2", "assert x(1) != 2",
    "assert x(1) == 2 == 2", "assert x(1) == 2; bad()", ">>> f(2)\n" + "1"*513, "assert x(1, b=0) == 2",
])
def test_no_unsupported_example(s):
    assert not audit.example(s)


def test_heldout_dedup_capacity_and_compatibility():
    items = [dict(instance_id=str(i), repo="org/lib", base_commit="a"*40, language="Python",
                  problem_statement=f"assert value({i}) == 1", FAIL_TO_PASS=1, PASS_TO_PASS=1,
                  install_config=dict(docker_specs=dict(python_version="3.12.0"), test_cmd="pytest -q"))
             for i in range(12)]
    items[0].update(repo="org/old-name")
    items[1].update(language="Go")
    items[2].update(base_commit="")
    items[3].update(problem_statement="   assert   value(4) == 1")
    items[5].update(PASS_TO_PASS=0)
    items[6].update(install_config=None)
    result = audit.audit(items, "v2", {"oldname"}, {audit.issue_hash(items[7]["problem_statement"])})
    assert [v["rows"] for v in result.values()] == [12, 11, 10, 9, 7, 6, 6, 5]
    assert result["python312_pytest"] == dict(rows=5, repos=1, cap=3)


def test_reserved_smith_alias():
    item = dict(instance_id="a", repo="swesmith/a__lib-name.12345678", image_name="tag",
                problem_statement="assert x(1) == 1")
    assert audit.audit([item], "smith", {"libname"}, set())["unused"]["rows"] == 0


def test_projected_metadata_excludes_solutions_and_test_values(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    source = tmp_path / "data.parquet"
    pq.write_table(pa.Table.from_pylist([dict(patch="exclude", install_config=dict(
        docker_specs=dict(python_version="3.12", extra="exclude"), test_cmd="pytest", install="exclude"),
        FAIL_TO_PASS=["only length"])]), source)
    projection = ["install_config.docker_specs.python_version", "install_config.test_cmd"]
    assert list(audit.metadata(source, projection, ["FAIL_TO_PASS"])) == [
        dict(install_config=dict(docker_specs=dict(python_version="3.12"), test_cmd="pytest"), FAIL_TO_PASS=1)]
