"""上线前可复跑的公开问题验收，能检出仅文案答对但资料不符的情况。"""

import pytest


def test_correct_word_requires_source_and_actual_citation():
    from mewcode.web.verify import QUESTIONS, supported

    data = {
        "answer": "Python [S1]",
        "citations": [
            {"id": "S1", "title": "FastAPI", "excerpt": "FastAPI is a web framework."},
            {"id": "S2", "title": "FastAPI", "excerpt": "FastAPI 使用 Python 实现。"},
        ],
    }
    assert not supported(QUESTIONS[0], data)
    data["answer"] = "Python [S2]"
    assert supported(QUESTIONS[0], data)
    data["answer"] = "Python [S8]"
    assert not supported(QUESTIONS[0], data)


@pytest.mark.parametrize(
    "bad",
    [
        "http://outside.example.org",
        "http://user:pass@localhost",
        "http://localhost/?a=3",
        "file:///tmp/path",
    ],
)
def test_probe_rejects_unsafe_endpoint(bad):
    from mewcode.web.verify import endpoint

    with pytest.raises(ValueError):
        endpoint(bad)
