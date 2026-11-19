"""迁移题先验证真实行为，题目不向被测 Agent 提供参考答案。"""

import json

from scripts.skill_diagnosis_transfer import load_case, preflight, probe


def test_transfer_fixture_has_real_chunk_boundary_failure(tmp_path):
    result = preflight(tmp_path / "job")
    assert result["ascii_agrees"] and result["large_chunks_agree"]
    assert result["unicode_small_chunks_differ"] and result["same_count"]
    assert result["model_calls_added"] == 0


def test_incremental_decoding_fixes_multiple_chunk_sizes(tmp_path):
    workspace = tmp_path / "job"
    preflight(workspace)
    reader = workspace / "streamlog/reader.py"
    text = reader.read_text(encoding="utf-8")
    text = text.replace("import json", "import codecs\nimport json")
    text = text.replace("    records = []", '    records = []\n'
                        '    decoder = codecs.getincrementaldecoder("utf-8")()')
    text = text.replace("            if not chunk:\n                break",
                        '            if not chunk:\n'
                        '                pending += decoder.decode(b"", '
                        'final=True)\n                break')
    text = text.replace('chunk.decode("utf-8", errors="replace")',
                        'decoder.decode(chunk)')
    reader.write_text(text, encoding="utf-8")
    expected = probe(workspace, "streamlog.cli", "data/multilingual.jsonl")
    for size in (1, 2, 7, 8, 4096):
        assert probe(workspace, "streamlog.worker", "data/multilingual.jsonl",
                     "--chunk-bytes", str(size)) == expected


def test_primary_rubric_and_standard_answer_are_not_in_task_files():
    case, metadata = load_case()
    assert "primary_rubric" in metadata
    assert "primary_rubric" not in case.user_prompt()
    assert "codecs.getincrementaldecoder" not in case.user_prompt()
    assert case.allowed_changes == ()
    assert all("oracle" not in name for name in case.files)
    assert "evidence_ids" in case.user_prompt()
    assert "\ufffd" not in json.dumps(case.files, ensure_ascii=False)
