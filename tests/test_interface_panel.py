import pytest

from mewcode.training.workspace import prompt
from scripts.own_eval import interface_panel as experiment
from scripts.own_repair_preflight import select


class Recorder:
    def apply_chat_template(self, messages, *, tools, **kwargs):
        return messages, tools, kwargs


def test_interventions_change_only_description_or_scope():
    tok = Recorder()
    issue = experiment.OLD_VIEW + experiment.OLD_RULE
    files = {"x.py": "x = 1\n"}
    arms = experiment.variants(tok, issue, files)
    assert arms["original"] == prompt(tok, issue, files, False)
    messages, tools, flags = arms["original"]
    for label, (conversation, schema, options) in arms.items():
        assert options == flags and conversation[1:] == messages[1:]
        assert (messages != conversation) == (label in ("view", "both"))
        assert (schema != tools) == (label in ("rule", "both"))
        assert schema[0]["function"]["parameters"] == tools[0]["function"]["parameters"]
        assert ("read_file" in schema[0]["function"]["description"]) == (label in ("original", "view"))
    assert arms["original"] == prompt(tok, issue, files, False)


def test_no_new_files_or_unregistered_protocol():
    with pytest.raises(ValueError, match="one excerpt"):
        experiment.variants(Recorder(), "issue", {"a.py": "", "b.py": ""})
    with pytest.raises(ValueError, match="Unregistered"):
        experiment.Interface(Recorder(), rule=True, view=True).apply_chat_template(
            [{"role": "system", "content": "changed"}],
            tools=[{"function": {"name": "edit_file", "description": "changed"}}])


def test_prior_repo_alias_is_blocked_in_independent_panel():
    prior = dict(repo="original__same-repo.abc", issue_sha256="prior", image_name="prior")
    with pytest.raises(ValueError, match="Overlapping"):
        select([], dict(development=[], candidates=[prior]), repos=("other__Same_Repo.xyz",))
