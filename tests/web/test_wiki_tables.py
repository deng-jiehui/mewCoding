"""只补查同一百科页面的公开表格，不取表中链接、导航或隐藏内容。"""

import httpx
import pytest

from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources

BOX = """
<table class="infobox">
<tr><th>Capacity</th><td><a href="https://external.test/">72,000</a> seats
<sup class="reference">not a field</sup><script>do not run</script></td></tr>
<tr><th>Capacity</th><td hidden>430</td></tr>
<tr style="display: none"><th>Capacity</th><td>580</td></tr>
<tr><th>Capacity</th><td><span aria-hidden="true">do not send</span> 57,000 standing</td></tr>
<tr><th>Record</th><td>another value</td></tr>
</table>
<table class="navbox"><tr><th>Capacity</th><td>120</td></tr></table>
"""
WIKI = "en.wikipedia.org"


def test_matched_data_includes_its_own_label_without_hidden_fields_or_navigation():
    from mewcode.web.tables import select_rows

    text = select_rows(BOX, {"capacity"})
    assert "Capacity" in text and "72,000" in text and "57,000" in text
    for other in ("external", "field", "do not", "430", "580", "120", "another"):
        assert other not in text
    assert len(text) <= 750


def test_no_caption_or_unrelated_page_text_becomes_a_data_row():
    from mewcode.web.tables import select_rows

    assert not select_rows(BOX, {"president"})
    assert not select_rows("<p>capacity 5</p>", {"capacity"})
    assert not select_rows(
        '<table class="infobox"><tr><th>Capacity</th><td>3', {"capacity"}
    )
    assert not select_rows(BOX, set())
    assert not select_rows(
        '<table class="infobox"><tr><th>Capacity</th><td>3</td></tr></table>', {"cap"}
    )


def test_table_field_keeps_the_header_and_full_record_together():
    from mewcode.web.tables import select_rows

    markup = """
    <table class="wikitable sortable">
    <tr><th>Year</th><th>Winner</th><th>Coach</th></tr>
    <tr><td>1996</td><td>A. Hill</td><td>Kris Lake</td></tr>
    <tr><td>1997</td><td>Rivers</td><td>M. Scott</td></tr>
    </table>
    """
    text = select_rows(markup, {"winner", "1997"})
    assert all(s in text for s in ("1997", "Winner", "Rivers", "Coach"))
    assert "Hill" not in text


def serve(calls, *, wrong=False, found=False):
    def handler(req):
        calls.append(req.url)
        assert req.url.host == WIKI
        p = req.url.params
        if p.get("action") == "parse":
            assert p["prop"] == "text" and p["page"] == "City Arena"
            return httpx.Response(
                200,
                json={
                    "parse": {
                        "title": "Other Stadium" if wrong else "City Arena",
                        "text": BOX,
                    }
                },
            )
        if req.url.path.endswith("api.php"):
            text = "City Arena is a modern building."
            if found:
                text += " Capacity is already provided."
            return httpx.Response(
                200,
                json={"query": {"pages": [{"title": "City Arena", "extract": text}]}},
            )
        return httpx.Response(
            200,
            json={
                "pages": [
                    {
                        "title": "City Arena",
                        "key": "City_Arena",
                        "excerpt": "City Arena visitor guide.",
                    }
                ]
            },
        )

    return handler


@pytest.mark.parametrize(
    "case", ["table", "wrong", "found", "small", "no_scope", "snippets"]
)
async def test_same_title_and_remaining_budget_are_required(case):
    calls = []
    handler = serve(calls, wrong=case == "wrong", found=case == "found")
    query = Query(
        queries=["City Arena", "City Arena capacity"],
        domains=[] if case == "no_scope" else [WIKI],
        depth="snippets" if case == "snippets" else "deep",
    )
    budget = 4 if case == "small" else 8
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        r = await Research(Sources(c, public=True)).search(query, budget=budget)
    assert r.calls == len(calls) <= budget
    assert sum(url.params.get("action") == "parse" for url in calls) == int(
        case in {"table", "wrong"}
    )
    assert ("72,000" in r.sources[0].excerpt) == (case == "table")
    if case == "table":
        assert r.sources[0].kind == "passage" and "表格" in r.guidance
        assert "external" not in r.feedback()
