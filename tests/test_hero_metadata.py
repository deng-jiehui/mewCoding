import hashlib
import json

import pytest

from scripts import hero_metadata as hero


def row(number, repo="org/new", dataset=hero.SOURCE):
    return dict(repo=repo, dataset=dataset, license="MIT", trajectory_id=str(number),
                instance_id=repo.replace("/", "__")+"-"+f"{number:040x}")


def parent(number):
    return dict(repo_name="new", commit_hash=f"{number:040x}")


def test_repo_cap_source_license_and_commit_join(monkeypatch):
    monkeypatch.setattr(hero, "ALLOW", ("org/new",))
    rows = [row(i) for i in range(6)] + [dict(row(0), trajectory_id="second")]
    rows += [dict(row(7), license="unknown"), row(8, dataset="nebius/SWE-rebench"),
             dict(row(9), instance_id="missing"), row(10, repo="other/new")]
    upstream = [parent(i) for i in range(11) if i != 5] + [parent(4)]
    result = hero.select(rows, upstream)
    assert result["matched_rows"] == 5
    assert result["instances_by_repo"] == {"org/new": 4}
    assert result["max_after_repo_cap"] == 3
    assert result["independently_verified"] == result["training_admitted"] == 0
    same = hero.select(rows[::-1], upstream)
    assert same["samples"][0]["trajectory_id"] == result["samples"][0]["trajectory_id"]
    with pytest.raises(ValueError, match="Ambiguous"):
        hero.select(rows+[row(1)], upstream)


@pytest.mark.parametrize("repo", ["other/xml_todict", "other/Click", "other/pan-das", "other/a-stroid"])
def test_prior_alias_exclusion_before_selection(monkeypatch, repo):
    monkeypatch.setattr(hero, "ALLOW", (repo,))
    with pytest.raises(ValueError, match="Missing stratum"):
        hero.select([row(1, repo)], [dict(parent(1), repo_name=repo.split("/")[1])])


def test_gym_overlap_no_substitution(monkeypatch):
    monkeypatch.setattr(hero, "ALLOW", ("org/new",))
    with pytest.raises(ValueError, match="Missing stratum"):
        hero.select([row(1), row(2, "other/N-ew", "SWE-Gym/SWE-Gym-Raw")], [parent(1)])


def test_projected_metadata_digest_excludes_body_and_patch(tmp_path):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    path = tmp_path/"train-00000-of-00001.parquet"
    pq.write_table(pa.Table.from_pylist([dict(row(1), trajectory="never", model_patch="unused")]), path)
    sha = hashlib.sha256(json.dumps([row(1)], sort_keys=True).encode()).hexdigest()
    assert hero.index(tmp_path, 1, hero.FIELDS, sha) == [row(1)]
    with pytest.raises(ValueError, match="projection"):
        hero.index(tmp_path, 1, hero.FIELDS, "bad")


def test_matching_commands_are_only_requests():
    from scripts.hero_format import inspect_actions

    def action(name, **params):
        fn = dict(name=name, arguments=json.dumps(params))
        return [dict(role="assistant", tool_calls=[dict(type="function", function=fn)]),
                dict(role="tool", content="untrusted")]

    edit = action("str_replace_editor", command="str_replace", path="a.py", old_str="x", new_str="y")
    view = action("str_replace_editor", command="view", path="a.py")
    check = action("execute_bash", command="pytest -q")
    assert "repeated_check_around_edit" not in inspect_actions(edit+check+view+check, True)["counts"]
    assert "repeated_check_around_edit" not in inspect_actions(edit+check+edit+check)["counts"]
    counts = inspect_actions(edit+check+edit+check, True)["counts"]
    assert counts["repeated_check_around_edit"] == 1
    assert counts["python_replace_requests"] == counts["pytest_requests"] == 2
    with pytest.raises(ValueError, match="adjacent"):
        inspect_actions(edit[:-1])


def test_visible_feedback_requires_consistent_exit_and_summary():
    from scripts.hero_format import pytest_status

    success = "1 passed\n[Command finished with exit code 0]"
    failure = "1 failed\n[Command finished with exit code 1]"
    assert pytest_status(success) == "pass"
    assert pytest_status(failure) == "fail"
    for invalid in (success+failure, success+" truncated", failure.replace("code 1", "code 0"),
                    "1 passed", "timeout"):
        assert pytest_status(invalid) == "unknown"


def test_observed_pass_to_pass_not_a_recovery():
    from scripts.hero_format import inspect_actions

    def pair(name, args, result):
        tool = dict(type="function", function=dict(name=name, arguments=json.dumps(args)))
        return [dict(role="assistant", tool_calls=[tool]), dict(role="tool", content=result)]

    change = pair("str_replace_editor", dict(command="str_replace", path="file.py",
                                             old_str="x", new_str="y"), "edited")
    passed = pair("execute_bash", dict(command="pytest -q"), "1 passed\n[Command finished with exit code 0]")
    failed = pair("execute_bash", dict(command="pytest -q"), "1 failed\n[Command finished with exit code 1]")
    status = inspect_actions(change+passed+change+passed, observations=True)["counts"]
    assert status["visible_pass_to_pass"] == 1 and "visible_fail_to_pass" not in status
    assert inspect_actions(change+failed+change+passed, observations=True)["counts"]["visible_fail_to_pass"] == 1
