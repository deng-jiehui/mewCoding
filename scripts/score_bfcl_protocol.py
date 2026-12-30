"""Offline Python AST diagnostics, with no tool execution or training imports."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.eval_bfcl_protocol import decode, inputs

ANSWERS = {
    "simple_python": "df4ea8e08c0158f26770553eec74bf9c104006768c622bfc22695d64f8720671",
    "parallel": "e5d34e119b2058cc4dd8da478935f995ee1efeb67dcfd64b1b0898fd15f6763d",
}


EXTENSION_ANSWERS = {
    "simple_python": "54b635e0f22e5b43c04754ed541e2a9dc849a853ffeed08fcd1a43606ee3f532",
    "parallel": "776e0b58acd3608abd47d399a820399d56119c3b50eaad67e11716c1b6dee2d1",
}


def score(tasks, predictions, references, category, checker, language, model_name):
    passed = []
    for case, pred, ref in zip(tasks, predictions, references, strict=True):
        if case["id"] != ref["id"] or pred["id"] != ref["id"]:
            raise ValueError("Mismatched BFCL IDs")
        calls = decode(pred["text"], case["function"][0])
        if calls != pred["calls"] or (pred["truncated"] and pred["text"]):
            raise ValueError("Invalid BFCL prediction")
        verdict = checker(case["function"], calls, ref["ground_truth"], language, category, model_name)
        if verdict["valid"]:
            passed.append(case["id"])
    return dict(passed=passed, total=len(tasks),
                truncated=sum(r["truncated"] for r in predictions),
                empty=sum(not r["calls"] for r in predictions),
                outputs=sum(r["outputs"] for r in predictions))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "answers", "predictions"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--model-name", default="local")
    parser.add_argument("--extension", action="store_true")
    args = parser.parse_args()
    from bfcl_eval.constants.enums import Language
    from bfcl_eval.eval_checker.ast_eval.ast_checker import ast_checker

    answers = EXTENSION_ANSWERS if args.extension else ANSWERS
    arms = ("native",) if args.extension else ("native", "serial")
    for category, digest in answers.items():
        lines = (args.answers / f"{category}.jsonl").read_text("utf-8").splitlines()
        if hashlib.sha256("\n".join(lines).encode()).hexdigest() != digest:
            raise ValueError("Unexpected BFCL references")
        for arm in arms:
            path = args.predictions / f"{category}-{arm}.json"
            result = score(inputs(args.data / f"{category}.jsonl", category, args.extension),
                           json.loads(path.read_text("utf-8")), [json.loads(x) for x in lines],
                           category, ast_checker, Language.PYTHON, args.model_name)
            print(json.dumps(dict(category=category, arm=arm, **result)))


if __name__ == "__main__":
    main()
