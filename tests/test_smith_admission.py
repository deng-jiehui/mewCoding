import hashlib
import json

import pytest

from scripts import smith_admission as admission
from scripts.freeze_smith_panel import digest, freeze


def panel():
    return dict(candidates=[dict(repo="rubik__radon.old", image_name="pilot",
                                 issue_sha256=digest("old issue"), traj_id="old")],
                development=[dict(repo="lepture__mistune.old", image_name="dev",
                                  issue_sha256=digest("hidden"))])


def task(i, repo="pallets__click.abc"):
    return dict(instance_id=f"{repo}.bug{i}", repo="swesmith/"+repo,
                image_name="click", problem_statement=f"Issue {i}")


def test_provenance_and_exclusion_across_versions():
    keep = task(1)
    rows = [keep, task(2, "rubik__radon.new"), task(3, "lepture__mistune.new"),
            task(4, "other__repo.x"), dict(task(5), image_name="dev"),
            dict(task(6), problem_statement="  OLD  Ｉssue\n"), dict(task(7), problem_statement="")]
    assert list(admission.metadata(rows, panel())) == [keep["instance_id"]]
    for bad in ([keep, keep], [dict(keep, instance_id="pallets__click.bcd.bug1")]):
        with pytest.raises(ValueError):
            admission.metadata(bad, panel())


def test_selection_is_deterministic_and_never_admits():
    tasks = admission.metadata([task(i) for i in range(10)]+[task(1, "pallets__click.xyz")], panel())
    items = [dict(row, shard=0, traj_id=str(i), edit_sha256=[str(i)])
             for i, row in enumerate(tasks.values())]
    items[4].update(edit_sha256=["0"])
    items[5].update(traj_id="old")
    items[6].update(issue_sha256=items[2]["issue_sha256"])
    items[7].update(edit_sha256=[])
    items[8].update(traj_id="2")
    items[10].update(issue_sha256=digest("other"))
    result = admission.queue(items, panel())
    assert result == admission.queue(items[::-1], panel())
    assert result["pending_by_repo"] == {"pallets__click": 5}
    assert result["max_after_repo_cap"] == 3
    assert result["training_admitted"] == result["independently_verified"] == 0
    assert result["records"][-1]["status"] == "duplicate_task_or_trace"
    with pytest.raises(ValueError):
        admission.queue([dict(items[0], repo="rubik__radon.old")], panel())


def dialogue():
    result = []
    for old, new, summary in [("a", "b", "1 failed"), ("b", "c", "2 passed")]:
        for tool, args, msg in [
            ("str_replace_editor", dict(command="str_replace", path="p.py", old_str=old, new_str=new),
             "The file p.py has been edited."),
            ("bash", dict(command="pytest"), summary),
        ]:
            fn = dict(name=tool, arguments=json.dumps(args))
            result.append(dict(role="assistant", tool_calls=[dict(id="q", function=fn)]))
            result.append(dict(role="tool", tool_call_ids=["q"],
                               content=[dict(type="text", text="OBSERVATION:\n"+msg)]))
    return result


def test_edit_overlap_requires_linked_observation():
    messages = dialogue()
    edits = admission.edit_hashes(messages)
    assert len(edits) == 2
    messages[1]["tool_call_ids"] = ["wrong"]
    assert len(admission.edit_hashes(messages)) == 1


def test_parquet_filter_before_decoding_and_revision_lock(tmp_path, monkeypatch):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    control = tmp_path/"panel.json"
    monkeypatch.setattr(admission, "PANEL", freeze(control, panel()))
    train = tmp_path/"train-00000-of-00011.parquet"
    source = tmp_path/"tool-00000-of-00008.parquet"
    excluded = task(2, "rubik__radon.new")
    pq.write_table(pa.Table.from_pylist([task(1), excluded]), train)
    good = dict(instance_id=task(1)["instance_id"], traj_id="a", messages=json.dumps(dialogue()),
                resolved=True, patch="unused")
    rows = [good, dict(good, resolved=False, messages="invalid"),
            dict(good, instance_id=excluded["instance_id"], messages="invalid")]
    pq.write_table(pa.Table.from_pylist(rows), source)
    monkeypatch.setattr(admission, "TRAIN", {0: sha(train)})
    monkeypatch.setattr(admission, "TOOLS", (sha(source),))
    ledger = admission.build(tmp_path, tmp_path, control)
    assert ledger["screened_by_shard"] == [1]
    assert ledger["records"][0]["status"] == "awaiting_review"
    assert "messages" not in json.dumps(ledger) and "unused" not in json.dumps(ledger)
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Wrong dataset revision"):
        admission.build(tmp_path, tmp_path, control)


def test_next_shards_exclude_entire_previous_review_before_message_parsing(tmp_path, monkeypatch):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    control = tmp_path/"panel.json"
    monkeypatch.setattr(admission, "PANEL", freeze(control, panel()))
    previous = tmp_path/"prior.json"
    old = dict(repo="pallets__click.old", issue_sha256=digest("other"), image_name="old",
               traj_id="previous", status="duplicate_issue_or_edit",
               edit_sha256=admission.edit_hashes(dialogue()))
    monkeypatch.setattr(admission, "PREVIOUS", freeze(previous, dict(records=[old])))
    train = tmp_path/"train-00000-of-00011.parquet"
    source = tmp_path/"tool-00005-of-00008.parquet"
    new = dict(task(2, "pallets__markupsafe.new"), image_name="safe")
    pq.write_table(pa.Table.from_pylist([task(1), new]), train)
    rows = [dict(instance_id=task(1)["instance_id"], traj_id="a", messages="invalid", resolved=True),
            dict(instance_id=new["instance_id"], traj_id="b", messages=json.dumps(dialogue()), resolved=True)]
    pq.write_table(pa.Table.from_pylist(rows), source)
    monkeypatch.setattr(admission, "TRAIN", {0: hashlib.sha256(train.read_bytes()).hexdigest()})
    monkeypatch.setattr(admission, "NEXT_TOOLS", {5: hashlib.sha256(source.read_bytes()).hexdigest()})
    ledger = admission.build(tmp_path, tmp_path, control, previous=previous)
    assert ledger["screened_by_shard"] == {5: 1}
    assert ledger["records"][0]["shard"] == 5
    assert ledger["records"][0]["status"] == "duplicate_issue_or_edit"
    assert ledger["max_after_repo_cap"] == 0
    previous.write_text("{}")
    with pytest.raises(ValueError, match="Wrong dataset revision"):
        admission.build(tmp_path, tmp_path, control, previous=previous)


def test_coverage_counts_repeated_ids_and_stops_before_replay(tmp_path):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    tasks = {"x": {"repo": "a.123"}, "y": {"repo": "a.456"}}
    sources = {5: tmp_path/"five", 6: tmp_path/"six"}
    for shard, ids in [(5, ["x", "y", "outside"]), (6, ["x"])]:
        pq.write_table(pa.table(dict(instance_id=ids, resolved=[True]*len(ids))), sources[shard])
    ledger = dict(records=[dict(repo="a.123", shard=5, status="awaiting_review"),
                           dict(repo="a.456", shard=5, status="awaiting_review"),
                           dict(repo="a.123", shard=6, status="duplicate_task_or_trace")],
                  pending_by_repo={"a": 2}, max_after_repo_cap=2, screened_by_shard={5: 2, 6: 1})
    result = admission.coverage(sources, tasks, ledger)
    assert result["distinct_screened"] == 2 and result["screened_repos"] == 1
    assert result["per_shard"][5]["rows"] == 3 and result["per_shard"][5]["matched"] == 2
    assert result["pending"] == 2 and result["pending_repos"] == 1
    assert result["max_after_repo_cap"] == 2 and result["stop_before_replay"]
    with pytest.raises(ValueError, match="repository cap"):
        admission.coverage(sources, tasks, dict(ledger, max_after_repo_cap=12))
