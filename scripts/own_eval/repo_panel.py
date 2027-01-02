"""039. Freeze public function completion tasks before inspecting test outcomes."""
import ast
import doctest
import json
from pathlib import Path
import sys

from scripts.own_eval import offline_panel, offline_upstream
from scripts.own_eval.mbpp_run import checked, digest, freeze
from scripts.own_eval.sandbox import HERE, source

PINS = "e0d5312f36d419ade6ee5a7c516cbe0f9398f38d18e131f7db8711071fe80da5"
PREFIX = ("more_itertools/", "inflection/", "src/webcolors/", "src/pydash/")


def sources(root):
    pins = json.loads(checked(HERE / "repo_sources.json", PINS).read_bytes())
    _, screen = offline_panel.panel(root.parent)
    old = json.loads(checked(root.parent / "qwen35-035/screen.json", offline_upstream.SCREEN).read_bytes())
    if old != screen:
        raise ValueError("Changed historical screen")
    historical = set(offline_panel.previous.blocked_repos(root.parent))
    historical.update(offline_panel.alias(r) for r in (*offline_panel.OLD, *offline_panel.PRIOR,
                                                       *offline_panel.DEV, *offline_panel.ALLOW))
    for batch, filename in (("023", "panel"), ("026", "review"), ("029", "review"),
                            ("031", "tasks"), ("033", "tasks"), ("034", "tasks"), ("035", "tasks")):
        data = json.loads((root.parent / f"qwen35-{batch}/{filename}.json").read_bytes())
        if filename == "panel":
            data = data["candidates"] + data["development"]
        if filename == "review":
            data = data["records"]
        historical.update(offline_panel.alias(x["repo"].rsplit(".", 1)[0]) for x in data)
    result = []
    for i, pin in enumerate(pins):
        name = offline_panel.alias(pin["repo"])
        if name in historical:
            raise ValueError("Repository overlap")
        historical.add(name)
        files = source(root / "upstream" / f"{i}.tgz", pin["sha"], pin["rev"])
        if not files.get("LICENSE.rst" if i == 3 else "LICENSE"):
            raise ValueError("Missing license")
        result.append((pin["repo"], files))
    return result


def example(doc, name):
    for ex in doctest.DocTestParser().get_examples(doc):
        try:
            expr = ast.parse(ex.source.strip(), mode="eval").body
            call = expr
            if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
                    and expr.func.id in ("list", "tuple") and len(expr.args) == 1 and not expr.keywords):
                call = expr.args[0]
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == name and call.args and not call.keywords):
                continue
            for arg in call.args:
                ast.literal_eval(arg)
            expected = ast.literal_eval(ex.want.strip())
            return ast.unparse(expr), repr(expected)
        except (SyntaxError, ValueError, TypeError):
            continue
    return None


def spec(i, repo, path, f):
    if not isinstance(f, ast.FunctionDef) or f.name.startswith("_") or f.decorator_list:
        return None
    args = f.args
    if args.vararg or args.kwarg or args.posonlyargs or args.kwonlyargs:
        return None
    try:
        defaults = [repr(ast.literal_eval(v)) for v in args.defaults]
    except ValueError:
        return None
    doc = ast.get_docstring(f) or ""
    summary = doc.split(">>>")[0].strip().split("\n\n")[0].strip()
    pair = example(doc, f.name)
    if not pair or not summary:
        return None
    names = [a.arg for a in args.args]
    sig = f"def {f.name}({', '.join(names)}):"
    module = path.removeprefix("src/").removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    return dict(repo=i, path=path, module=module, name=f.name, signature=sig, defaults=defaults,
                description=summary, example=f"assert {pair[0]} == {pair[1]}",
                rank=digest(f"mew-repo-039:{repo}/{path}/{f.name}"))


def select(repos):
    result = []
    for i, (repo, files) in enumerate(repos):
        candidates = []
        for path, data in files.items():
            if path.startswith(PREFIX[i]) and path.endswith(".py") and "/test" not in path:
                for f in ast.parse(data).body:
                    item = spec(i, repo, path, f)
                    if item:
                        candidates.append(item)
        selected = sorted(candidates, key=lambda item: item["rank"])[:4]
        print(repo, len(candidates), [x["name"] for x in selected])
        result.extend(selected)
    return result


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    print(freeze(root / "tasks.json", select(sources(root))))
