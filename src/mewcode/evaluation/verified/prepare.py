"""显式下载公开实例的材料，校验后写入全新文件，可按哈希复用。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from mewcode.evaluation.horizon.suite import encode

from .cases import CASES, LONG, WHEELS, Case, verify

DATA_REV = "c104f840cc67f8b6eec6f759ebc8b2693d585d4a"
DATA_SHA = "a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd"
DATA_URL = f"https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/resolve/{DATA_REV}/data/test-00000-of-00001.parquet"


def acquire(path: Path, sha256: str, download):
    if path.exists():
        verify(path.read_bytes(), sha256)
        return
    content = verify(download(), sha256)
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("xb") as stream:
        stream.write(content)


def record(table: Path, name: str) -> bytes:
    try:
        import duckdb
    except ImportError as exc:
        raise ValueError(
            "提取公开数据时请安装 duckdb，例如 uv run --with duckdb==1.4.4"
        ) from exc
    with duckdb.connect() as db:
        query = db.execute(
            "SELECT * FROM read_parquet(?) WHERE instance_id=?", [str(table), name]
        )
        item = dict(
            zip([d[0] for d in query.description], query.fetchone(), strict=True)
        )
    return encode(item).encode()


def download(client: httpx.Client, url: str) -> bytes:
    # 仅重试公开、无凭证的固定依赖与源码下载，不用于模型请求。
    for attempt in range(3):
        try:
            response = client.get(url)
            response.raise_for_status()
            return response.content
        except httpx.TransportError:
            if attempt == 2:
                raise


def wheel(client: httpx.Client, filename: str) -> bytes:
    project, version = filename.split("-")[:2]
    meta = json.loads(
        download(client, f"https://pypi.org/pypi/{project}/{version}/json")
    )
    for asset in meta["urls"]:
        url = urlsplit(asset["url"])
        if (
            asset["filename"] == filename
            and url.scheme == "https"
            and url.hostname == "files.pythonhosted.org"
        ):
            return download(client, asset["url"])
    raise ValueError("未找到固定版本的依赖包")


def prepare(root: Path, *, long_tasks: bool = False):
    cases = LONG if long_tasks else CASES
    with httpx.Client(timeout=90, trust_env=False, follow_redirects=True) as client:
        table = root / "verified.parquet"
        acquire(table, DATA_SHA, lambda: download(client, DATA_URL))
        for name, pin in cases.items():
            acquire(root / f"{name}.json", pin.record, lambda n=name: record(table, n))
            repo = pin.repo if long_tasks else "django/django"
            url = f"https://codeload.github.com/{repo}/tar.gz/{pin.revision}"
            acquire(
                root / f"{name}.tar.gz",
                pin.archive,
                lambda link=url: download(client, link),
            )
        if not long_tasks:
            for filename, sha in WHEELS.items():
                acquire(
                    root / "deps" / filename, sha, lambda f=filename: wheel(client, f)
                )
    for name in cases:
        Case.load(root, name)
        print(name, "已校验")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--long", action="store_true", help="准备标称超过四小时的三道实例"
    )
    args = parser.parse_args()
    try:
        prepare(args.directory, long_tasks=args.long)
    except (OSError, ValueError, httpx.HTTPError) as exc:
        parser.exit(2, f"资源准备失败：{type(exc).__name__}\n")


if __name__ == "__main__":
    main()
