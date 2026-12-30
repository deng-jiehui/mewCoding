"""Rank only the eight already visible paths, before opening any evaluation labels."""

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path, PurePosixPath

from scripts.swe_read_probe import IDS, digest, write

PANEL = "b2b57d7356a0f6690626d74d27dc302efea4e7d568ebce06b12bc625e7e53a1a"
FILE = re.compile(r"(?<![\w-])(?:[\w.-]+[/\\])*[\w-]+\.py\b", re.I)
TOKEN = re.compile(r"[a-z_][a-z_0-9]*")


def hints(text):
    refs = FILE.findall(text)
    return dict(filename=bool(refs), path=any("/" in p or "\\" in p for p in refs))


def rank_visible(issue, paths, lines=None):
    """Stable ties retain the original retrieval order."""
    text = issue.lower().replace("\\", "/")
    words = set(TOKEN.findall(text))
    identifiers = {p: set(TOKEN.findall(lines[p].lower())) if lines else set() for p in paths}
    df = Counter(t for terms in identifiers.values() for t in terms)

    def score(p):
        path = PurePosixPath(p.lower())
        def mentioned(term):
            return bool(re.search(r"(?<![\w-])"+re.escape(term)+r"(?![\w-])", text))
        common = identifiers[p] & words
        overlap = math.fsum(math.log((1+len(paths))/(1+df[t])) for t in sorted(common))
        return (mentioned(str(path)), mentioned(path.name), path.stem in words,
                sum(part in words for part in path.parts[:-1]), overlap)

    return sorted(paths, key=score, reverse=True)


def prepare(tasks, tok):
    def trim(text, limit):
        return tok.decode(tok.encode(text, add_special_tokens=False)[:limit])
    if [t["id"] for t in tasks] != list(IDS):
        raise ValueError("Unexpected task order")
    rows = []
    for t in tasks:
        visible = trim(t["issue"], 640)
        lines = {c["path"]: trim(c["line"], 48) for c in t["candidates"]}
        if len(lines) != 8 or len(t["candidates"]) != 8:
            raise ValueError("Expected eight distinct candidates")
        rows.append(dict(id=t["id"], visible=hints(visible), full=hints(t["issue"]),
                         lexical_paths=rank_visible(visible, list(lines)),
                         lexical_lines=rank_visible(visible, list(lines), lines)))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("tasks", "model", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    if digest(args.tasks) != PANEL:
        raise ValueError("Expected frozen development inputs")
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    write(args.output, prepare(json.loads(args.tasks.read_text("utf-8")), tok))


if __name__ == "__main__":
    main()
