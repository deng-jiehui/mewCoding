"""One SWE-Gym train issue. No reference patches, package imports or submitted Python execution."""

import argparse
import ast
import json
import subprocess
import sys
import time
from pathlib import Path

from mewcode.training.workspace import FEEDBACK, prompt, step
from scripts.eval_contracts import R8_SHA256
from scripts.eval_workspace import generate
from scripts.gym_body import Body
from scripts.gym_read_probe import TRAIN
from scripts.swe_read_probe import digest, sources, write

ID = "pydantic__pydantic-8316"
REV = "20c0c6d9219e29a95f5e1cadeb05ec39d8c15c24"
FILE = "pydantic/alias_generators.py"
HEADER = "def to_snake(camel: str) -> str:"
PUBLIC = [("HTTPResponse", "http_response"), ("XMLParser", "xml_parser"),
          ("getHTTPResponse", "get_http_response")]
MODELS = ("M0", "R8")
ARMS = ("status", "feedback")


def load(root):
    import pyarrow.parquet as pq

    data = root/"train.parquet"
    if digest(data) != TRAIN:
        raise ValueError("Wrong training split")
    cols = ["instance_id", "base_commit", "problem_statement"]
    row, = pq.read_table(data, columns=cols, filters=[("instance_id", "=", ID)]).to_pylist()
    archive = root/f"{REV}.tgz"
    if (row["base_commit"] != REV or
            digest(archive) != "39c47c2eed2dcd70a872e5e7c7f1eafef1d58378dbba18b48a057864109b9447"):
        raise ValueError("Wrong training archive")
    issue = row["problem_statement"].split("### Additional Notes")[0].strip()
    return issue, sources(archive, REV)


def regressions(files):
    tests = ast.parse(files["tests/test_utils.py"])
    fn, = [n for n in tests.body if isinstance(n, ast.FunctionDef) and n.name == "test_camel2snake"]
    cases = ast.literal_eval(fn.decorator_list[0].args[1])
    if len(cases) != 17 or len(set(cases)) != 17:
        raise ValueError("Unexpected upstream regression set")
    return cases


def restricted_results(worker, request):
    if worker not in ("regex_worker.py", "smith_worker.py"):
        raise ValueError("Unknown checker")
    try:
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-W", "ignore",
                                 str(Path(__file__).with_name(worker).resolve())],
                                input=json.dumps(request), text=True, capture_output=True,
                                timeout=4, cwd="/", env={}, check=False)
    except subprocess.TimeoutExpired:
        return None
    if result.returncode == -9:  # CPU limit
        return None
    if result.returncode:
        raise RuntimeError("Restricted checker failed: " + result.stderr[-300:])
    return json.loads(result.stdout)


def check(source, cases):
    request = dict(source=source[source.index(HEADER):], values=[v for v, _ in cases])
    values = restricted_results("regex_worker.py", request)
    if values is None:
        return None
    return [(v, expected, actual) for (v, expected), actual in zip(cases, values, strict=True)
            if expected != actual]


def feedback(source):
    errors = check(source, PUBLIC)
    if errors is None:
        return "当前修改无法由受限测试器验证。"
    if not errors:
        return "公开样例全部通过。"
    v, expected, actual = errors[0]
    return f"公开样例失败。输入 {v!r}，期望 {expected!r}，实际 {actual[:80]!r}。"


def apply(source, action, body=None):
    if action["truncated"]:
        return "invalid_call", source
    text = action["text"]
    if body and text.strip() != "DONE":
        text = body.translate(source, text)
        if not text:
            return "invalid_call", source
    status, files = step({FILE: source}, text)
    updated = files[FILE]
    prefix = source[:source.index(HEADER)] + HEADER + "\n"
    if not updated.startswith(prefix) or updated.count(HEADER) != 1:
        return "rejected_edit", source
    if body and not updated.startswith(body.prefix):
        return "rejected_edit", source
    return status, updated


def query(tok, issue, source, previous=None, *, body=None):
    instruction = ("仅修复所示 to_snake，保留签名和其他功能。仅用 re.sub 依次赋值并返回小写字符串。"
                   "不要硬编码样例。\n" + issue)
    if body:
        return body.render(tok, instruction, source[source.index(HEADER):], previous)
    return prompt(tok, instruction, {FILE: source[source.index(HEADER):]}, True, previous,
                  current=previous is not None)


def predict(root, model_path, adapter, output, *, compact=False):
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    issue, files = load(root)
    original = files[FILE]
    body = Body.bind(FILE, original, HEADER) if compact else None
    if digest(adapter/"adapter_model.safetensors") != R8_SHA256:
        raise ValueError("Wrong adapter")
    output.mkdir(exist_ok=False)
    set_seed(42)
    tok = AutoTokenizer.from_pretrained(model_path, local_files_only=True, padding_side="left")
    model = Qwen3_5ForCausalLM.from_pretrained(
        model_path, local_files_only=True, dtype=torch.float32, device_map={"": "cpu"})

    def ask(text):
        start = time.perf_counter()
        action, = generate(model, tok, [text], max_new_tokens=320, record_truncated=True)
        return dict(action, compact=compact, seconds=time.perf_counter()-start)

    for name in MODELS:
        if name == "R8":
            model = PeftModel.from_pretrained(model, adapter, local_files_only=True)
        model.eval()
        print("first", name, flush=True)
        first = ask(query(tok, issue, original, body=body))
        status, current = apply(original, first, body)
        write(output/f"{name}-first.json", first)
        message = FEEDBACK.get(status, "未修改文件。")
        for arm in ARMS:
            observation = message + (feedback(current) if arm == "feedback" else "")
            second = ask(query(tok, issue, current, (first["text"], observation), body=body))
            write(output/f"{name}-{arm}.json", dict(observation=observation, action=second))
            print(name, arm, first["outputs"], second["outputs"], flush=True)


def score(root, results, *, compact=False):
    saved = {name: json.loads((results/f"{name}.json").read_text("utf-8"))
             for name in (f"{m}-{a}" for m in MODELS for a in ("first", *ARMS))}
    _, files = load(root)
    body = Body.bind(FILE, files[FILE], HEADER) if compact else None
    extra = [("JSONDecoder", "json_decoder"), ("URLRequestID", "url_request_id"),
             ("_HTMLParser", "_html_parser"), ("HTTPServerError", "http_server_error"),
             ("myXMLDocument", "my_xml_document")]
    groups = dict(public=PUBLIC, regression=regressions(files), extra=extra)

    def assess(source):
        counts = {}
        for label, cases in groups.items():
            errors = check(source, cases)
            counts[label] = None if errors is None else len(cases)-len(errors)
        return dict(counts, passed=all(counts[k] == len(v) for k, v in groups.items()))

    reports = {}
    for model in MODELS:
        first = saved[model+"-first"]
        status, current = apply(files[FILE], first, body)
        baseline = assess(current)
        for arm in ARMS:
            name = model+"-"+arm
            expected = FEEDBACK.get(status, "未修改文件。") + (feedback(current) if arm == "feedback" else "")
            if saved[name]["observation"] != expected:
                raise ValueError("Unexpected tool feedback")
            second = saved[name]["action"]
            for turn in (first, second):
                if turn.get("compact", False) is not compact:
                    raise ValueError("Wrong tool protocol")
                if turn["truncated"] and (turn["text"] or turn["outputs"] != 320):
                    raise ValueError("Inconsistent truncated output")
                if not (1 <= turn["outputs"] <= 320 and 0 < turn["inputs"] <= 1728):
                    raise ValueError("Budget violation")
            final_status, final = apply(current, second, body)
            outcome = assess(final)
            reports[name] = dict(first=baseline, final=outcome, status=[status, final_status],
                                 recovered=not baseline["passed"] and outcome["passed"],
                                 regressed=baseline["passed"] and not outcome["passed"],
                                 **{k: first[k]+second[k] for k in ("inputs", "outputs", "seconds")})
            if compact:
                reports[name]["truncated"] = [a["truncated"] for a in (first, second)]
                reports[name]["changed"] = final != files[FILE]
    return reports


def preflight(root):
    _, files = load(root)
    failures = check(files[FILE], PUBLIC)
    if (not failures or failures[0] != ("HTTPResponse", "http_response", "httpresponse")
            or check(files[FILE], regressions(files)) != []):
        raise RuntimeError("Cannot reproduce the original behavior")
    return dict(public_failed=len(failures), regression_passed=17)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode, fields in (("preflight", ["root"]), ("predict", ["root", "model", "adapter", "output"]),
                         ("score", ["root", "results", "output"])):
        sub = commands.add_parser(mode)
        if mode != "preflight":
            sub.add_argument("--compact", action="store_true")
        for key in fields:
            sub.add_argument("--"+key, required=True, type=Path)
    args = parser.parse_args()
    if args.mode == "preflight":
        print(json.dumps(preflight(args.root)))
    elif args.mode == "predict":
        predict(args.root, args.model, args.adapter, args.output, compact=args.compact)
    else:
        write(args.output, score(args.root, args.results, compact=args.compact))
