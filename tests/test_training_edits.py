import json
from dataclasses import asdict

import pytest

from mewcode.training.edits import EditTask, parse_edit, verify
from mewcode.training.grpo import Rewards, load_splits

TASK = EditTask("one.py", "修正第二项", "a = 0\nb = 0\n", "a = 0\nb = 1\n")


def call(old="b = 0", new="b = 1", path="one.py"):
    return (
        "<tool_call>\n<function=edit_file>\n"
        f"<parameter=path>\n{path}\n</parameter>\n"
        f"<parameter=old_string>\n{old}\n</parameter>\n"
        f"<parameter=new_string>\n{new}\n</parameter>\n"
        "</function>\n</tool_call>"
    )


def test_edits_are_scored_by_result():
    assert verify(TASK, call())
    assert verify(TASK, call(TASK.source, TASK.expected))
    assert not verify(TASK, call("0", "1"))
    assert not verify(TASK, call("b = 0", "b = 2"))
    assert not verify(TASK, call("a = 1", "a = 2"))
    assert not verify(TASK, call("b = 0", "b = 0"))
    task = EditTask("one.py", "删除输出", "    print(a)\n    return a\n", "    return a\n")
    assert verify(task, call("    print(a)\n", ""))


@pytest.mark.parametrize("text", [
    "explanation\n" + call(), call() + call(), call().replace("edit_file", "run_command"),
    call().replace("new_string", "old_string"), call().replace("path", "unknown"),
    call()[:-3], call("", "x"), "", "{}",
])
def test_fails_closed_on_bad_output(text):
    assert parse_edit(text) is None


def test_cannot_edit_outside_the_fixture(tmp_path):
    target = tmp_path / "one.py"
    target.write_text(TASK.source)
    assert not verify(TASK, call(path=str(target)))
    assert not verify(TASK, call(path="../one.py"))
    assert target.read_text() == TASK.source
    with pytest.raises(ValueError):
        EditTask("../one.py", "test", "a", "b")


class Tokenizer:
    eos_token_id = 99

    def decode(self, ids, *, skip_special_tokens):
        assert not skip_special_tokens
        return call() if ids == [1] else call(new="b = 2")

    def apply_chat_template(self, messages, **kwargs):
        assert kwargs["tools"][0]["function"]["name"] == "edit_file"
        assert not kwargs["enable_thinking"]
        return messages[1]["content"]


def test_reward_tracks_signal_and_rejects_truncated_outputs(tmp_path):
    rewards = Rewards(Tokenizer(), [TASK], tmp_path / "samples.jsonl")
    assert rewards.score([[1, 99], [2, 99]], [0, 0]) == [1, 0]
    assert rewards.score([[1], [2, 99]], [0, 0]) == [0, 0]
    assert (rewards.groups, rewards.mixed) == (2, 1)
    assert [json.loads(row)["reward"] for row in rewards.log.read_text().splitlines()] == [1, 0, 0, 0]


def test_splits_solvable_without_leaking_targets(tmp_path):
    other = EditTask("two.py", "修正变量", "x = 0\n", "x = 2\n")
    for split, task in (("train", TASK), ("eval", other)):
        (tmp_path / f"{split}.jsonl").write_text(json.dumps(asdict(task)), encoding="utf-8")
    train, evaluation = load_splits(tmp_path)
    assert (train, evaluation) == ([TASK], [other])
    assert {t.source for t in train}.isdisjoint(t.source for t in evaluation)
    for task in train + evaluation:
        prompt = task.prompt(Tokenizer())
        assert task.source in prompt and task.expected not in prompt
        assert verify(task, call(task.source, task.expected, task.path))


def test_splits_reject_overlap_even_for_different_filenames(tmp_path):
    row = dict(path="a.py", source="n = 1", instruction="修改 n", expected="n = 2")
    (tmp_path / "train.jsonl").write_text(json.dumps(row), encoding="utf-8")
    row["path"] = "b.py"
    (tmp_path / "eval.jsonl").write_text(json.dumps(row), encoding="utf-8")
    with pytest.raises(ValueError, match="有重复源文件"):
        load_splits(tmp_path)


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_invalid_learning_rate_rejected_before_model_load(monkeypatch, tmp_path, value):
    from mewcode.training.grpo import main

    monkeypatch.setattr("sys.argv", [
        "grpo", "--output", str(tmp_path / "new"), "--learning-rate", value,
    ])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2


def test_warm_start_filters_and_revalidates():
    from mewcode.training.warm_start import verified_calls

    def sample(text, reward=1, path=TASK.path):
        return json.dumps(dict(path=path, output=text, reward=reward)).encode() + b"\n"

    raw = sample(call(TASK.source, TASK.expected)) + sample(call()) + sample("bad", 0)
    assert verified_calls([TASK], raw) == [(TASK, call())]
    for bad in (sample("bad"), sample(call(), path="heldout.py", reward=0),
                sample(call(new="b = 4")), sample(call(path="/tmp/one.py"))):
        with pytest.raises(ValueError):
            verified_calls([TASK], raw + bad)
    with pytest.raises(ValueError):
        verified_calls([TASK, TASK], raw)
    with pytest.raises(ValueError):
        verified_calls([TASK], sample("bad", 0))


def test_warm_start_labels_and_length():
    from mewcode.training.warm_start import encode_call

    class Encoder(Tokenizer):
        def encode(self, text, *, add_special_tokens):
            assert not add_special_tokens
            return [3, 4] if text == call() else [1, 2]

    assert encode_call(Encoder(), TASK, call(), 3) == ([1, 2, 3, 4, 99], [-100, -100, 3, 4, 99])
    with pytest.raises(ValueError):
        encode_call(Encoder(), TASK, call(), 2)


def test_paired_panel_checks_holdout_and_does_not_remap_paths(tmp_path):
    from scripts.eval_edit_paths import held_out, outcome, paired_prompt

    def save(name, task):
        path = tmp_path / name
        path.write_text(json.dumps(asdict(task)))
        return path

    save("train.jsonl", TASK)
    save("eval.jsonl", EditTask("two.py", "edit", "c", "d"))
    other = EditTask("new.py", "edit", "a", "b")
    assert held_out(tmp_path, save("dev", other)) == [other]
    for overlap in (EditTask("new.py", "edit", TASK.source, "other"),
                    EditTask("two.py", "edit", "e", "f")):
        with pytest.raises(ValueError):
            held_out(tmp_path, save("dev", overlap))
    assert outcome(TASK, call(path="/opt/site-packages/app/one.py")) == "wrong_path"
    assert outcome(TASK, call()) == "solved"
    assert outcome(TASK, call(new="other")) == "failed_edit"
    assert outcome(TASK, "") == "empty_or_truncated"
    assert outcome(TASK, "{}") == "invalid_call"
    assert "/opt/" in paired_prompt(Tokenizer(), TASK, True, True)
    assert "/opt/" not in paired_prompt(Tokenizer(), TASK, False, True)
