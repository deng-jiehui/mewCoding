import json

import pytest

from scripts import freeze_smith_panel as panel


def test_development_selection_requires_complete_strata_and_ignores_empty_issues():
    pool = [dict(instance_id=f"{repo}.abcdef12.{family}__{i}", problem_statement="text" if i else " ")
            for repo in panel.DEV for family in panel.QUOTAS for i in range(5)]
    selected = panel.select_dev(pool)
    assert panel.select_dev(list(reversed(pool))) == selected
    assert len(set(selected)) == 12
    assert not any(i.endswith("__0") for i in selected)
    for repo in panel.DEV:
        for family, count in panel.QUOTAS.items():
            assert sum(i.startswith(repo+".") and "."+family+"__" in i for i in selected) == count
    with pytest.raises(ValueError, match="Incomplete"):
        panel.select_dev([row for row in pool if not row["instance_id"].startswith(panel.DEV[0])])


def sample(repo, issue):
    return dict(repo="swesmith/"+repo+".abc", instance_id=repo+".abc.func_basic__i",
                image_name="image-"+repo, problem_statement=issue, patch="never include")


def test_metadata_only_and_resume_conflict(tmp_path):
    a, b = sample(sorted(panel.REPOS)[0], "private A"), sample(panel.DEV[0], "private B")
    data = panel.partition([(a["instance_id"], "traj")], [b["instance_id"]], [b, a])
    assert "traj_id" not in data["development"][0]
    assert all(word not in json.dumps(data) for word in ("private", "patch", "never include"))
    path = tmp_path/"panel.json"
    sha = panel.freeze(path, data)
    assert panel.freeze(path, data) == sha
    with pytest.raises(ValueError, match="refusing"):
        panel.freeze(path, dict(data, extra=True))
    assert json.loads(path.read_bytes()) == data


@pytest.mark.parametrize("problem", ["image", "issue", "repo", "missing", "trajectory", "instance"])
def test_partition_fails_closed(problem):
    a, b = sample(sorted(panel.REPOS)[0], "example a"), sample(panel.DEV[0], "example b")
    candidates = [(a["instance_id"], "t")]
    if problem == "image":
        b["image_name"] = a["image_name"]
    if problem == "issue":
        b["problem_statement"] = "  EXAMPLE\nＡ "
    if problem == "repo":
        b = sample(sorted(panel.REPOS)[1], "other")
    if problem == "trajectory":
        candidates.append(("other", "t"))
    development = [a["instance_id"] if problem == "instance" else b["instance_id"]]
    with pytest.raises(ValueError):
        panel.partition(candidates, development, [a] if problem == "missing" else [a, b])
