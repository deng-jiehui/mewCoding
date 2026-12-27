"""在百科文字摘要缺少明确字段时，从同页表格中保留有完整上下文的行。"""

from __future__ import annotations

import re
from html.parser import HTMLParser

from .passages import clean, detail_terms, terms

_HIDE = {"script", "style", "sup", "noscript", "nav", "svg", "template", "iframe"}
_VOID = {"br", "hr", "img", "input", "wbr", "source", "meta", "link", "col", "area"}


class _Tables(HTMLParser):
    def __init__(self, wanted: set[str]):
        super().__init__()
        self.wanted = wanted
        self.stack = []
        self.blocked = 0
        self.table = False
        self.row = None
        self.cell = None
        self.headers = []
        self.matches = []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            if tag == "br" and self.cell is not None:
                self.cell.append(" ")
            return
        if len(self.stack) >= 100:
            raise ValueError("表格嵌套过深")
        self.stack.append(tag)
        if self.blocked:
            return
        a = dict(attrs)
        classes = set((a.get("class") or "").lower().split())
        style = re.sub(r"\s+", "", (a.get("style") or "").lower())
        if (
            tag in _HIDE
            or "hidden" in a
            or a.get("aria-hidden") == "true"
            or "display:none" in style
            or "visibility:hidden" in style
            or classes & {"sortkey", "reference", "noprint", "navbox"}
            or tag == "table"
            and (self.table or not classes & {"wikitable", "infobox"})
        ):
            self.blocked = len(self.stack)
            return
        if tag == "table":
            self.table = True
            self.headers = []
        elif self.table and tag == "tr":
            self.row = []
        elif self.row is not None and tag in ("th", "td"):
            # 不把合并单元格强行对应到某一列。
            if (
                a.get("colspan", "1") != "1"
                or a.get("rowspan", "1") != "1"
                or len(self.row) > 16
            ):
                self.row = None
                self.headers = []
            else:
                self.cell = []

    def handle_data(self, data):
        if not self.blocked and self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            return
        self.stack.pop()
        if self.blocked:
            if self.blocked > len(self.stack):
                self.blocked = 0
            return
        if tag in ("td", "th") and self.row is not None and self.cell is not None:
            value = clean("".join(self.cell), 241)
            if not value or len(value) > 240:
                self.row = None
            else:
                self.row.append((tag, value))
            self.cell = None
        elif tag == "tr":
            if self.row and len(self.row) >= 2:
                self._finish(self.row)
            self.row = self.cell = None
        elif tag == "table":
            self.table = False
            self.row = self.cell = None
            self.headers = []

    def _finish(self, row):
        values = [value for _, value in row]
        if all(kind == "th" for kind, _ in row):
            self.headers = values
            return
        if len(self.headers) == len(row):
            line = " | ".join(
                f"{key} = {value}"
                for key, value in zip(self.headers, values, strict=True)
            )
        elif row[0][0] == "th":
            line = " | ".join(values)
        else:
            return
        if (
            len(line) <= 370
            and len(self.matches) < 2
            and line not in self.matches
            and self.wanted <= terms(line)
        ):
            self.matches.append(line)


def select_rows(html: str, wanted: set[str]) -> str:
    if not wanted or len(html) > 1_500_000:
        return ""
    parser = _Tables(wanted)
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, ValueError, RecursionError):
        return ""
    return " … ".join(parser.matches)


def missing_field(title: str, questions: list[str], text: str) -> set[str]:
    """只有标题精确在前、后面跟短字段的查询才补表格。"""
    for q in questions:
        prefix = title.casefold() + " "
        if not q.casefold().startswith(prefix) or len(q) - len(title) > 48:
            continue
        field = detail_terms(title, [q])
        if 1 <= len(field) <= 5 and not field <= terms(text):
            return field
    return set()
