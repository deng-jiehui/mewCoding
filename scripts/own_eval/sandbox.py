"""Bounded parent transport and pinned, regular-file-only fixtures."""

import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import tarfile
import tempfile
import time
import zipfile

from scripts.audit_smith_traces import checked

HERE = Path(__file__).resolve().parent
WORKER = HERE / "worker.py"
PYTHON = "/usr/bin/python3.12"
EXTRA = {
    "MarkupSafe-3.0.2-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl":
        "e17c96c14e19278594aa4841ec148115f9c7615a47382ecb6b82bd8fea3ab0c8",
    "jinja2-3.1.6-py3-none-any.whl": "85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67",
    "railroad_diagrams-3.0.1-py3-none-any.whl": "d414ff2439ed53345950e197938097548721b5d097926fafeaabc2bb069b44f9",
}
PINS = {k: h for h, k in (s.split() for s in (HERE.parent / "smith_vm/inputs.sha256").read_text().splitlines())}


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def source(path, sha, rev):
    files = {}
    with tarfile.open(checked(path, sha), "r:gz") as t:
        if t.pax_headers.get("comment") != rev:
            raise ValueError("Unexpected archive revision")
        for item in t:
            if item.isdir():
                continue
            name = item.name.split("/", 1)[1]
            if not item.isfile() or item.size > 16 << 20 or name in files:
                raise ValueError("Invalid archive")
            files[name] = t.extractfile(item).read()
    return files


def populate(root, files):
    for name, data in files.items():
        if any(s in ("", ".", "..") for s in name.split("/")) or "\\" in name:
            raise ValueError("Invalid path")
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(data)


def packages(runs):
    wheels = {runs / "qwen35-025" / k: h for k, h in PINS.items() if k.startswith("wheels/")
              and Path(k).name.split("-")[0] in
              "pytest packaging iniconfig pluggy six typing_extensions colorama whatever".split()}
    if len(wheels) != 8:
        raise ValueError("Unexpected dependencies")
    wheels.update({runs / "qwen35-032" / k: h for k, h in EXTRA.items()})
    blobs = {}
    for path, sha in wheels.items():
        with zipfile.ZipFile(checked(path, sha)) as z:
            for name in z.namelist():
                if not name.endswith("/") and not name.endswith(".so"):
                    if name in blobs:
                        raise ValueError("Overlapping dependencies")
                    blobs[name] = z.read(name)
    return blobs


def receive(proc, deadline):
    data = bytearray()
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not sel.select(remaining):
                raise TimeoutError("Worker deadline")
            block = os.read(proc.stdout.fileno(), 65536)
            if not block:
                return bytes(data), proc.wait(timeout=max(0, deadline - time.monotonic()))
            data.extend(block)
            if len(data) > 2 << 20:
                raise ValueError("Worker output limit")


def run(files, deps, target, mode="full", timeout=90):
    with tempfile.TemporaryDirectory(prefix="own-", dir="/tmp") as folder:
        base = Path(folder)
        repo, libs = base / "repo", base / "packages"
        populate(repo, files)
        populate(libs, deps)
        private = base / "private"
        private.write_bytes(b"outside")
        env = dict(HOME="/nonexistent", LC_ALL="C.UTF-8", TMPDIR="/nonexistent",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", TZ="UTC")
        with subprocess.Popen([PYTHON, "-I", "-S", "-B", WORKER, libs, target, mode],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              env=env, cwd=repo, start_new_session=True, close_fds=True) as proc:
            try:
                raw, code = receive(proc, time.monotonic() + timeout)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        if private.read_bytes() != b"outside" or (repo / "new").exists():
            raise RuntimeError("Unexpected write")
        if not raw.startswith(b"LOCKED\n") or raw.count(b"\nREPORT ") != 1:
            raise ValueError(f"Missing worker report {code}: {raw[-1000:]!r}")
        output, record = raw.split(b"\nREPORT ")
        report = json.loads(record)
        if (type(report["exit"]) is not int or report["exit"] != code or code not in (0, 1)
                or not report["outcomes"] or any(v not in ("failed", "passed", "skipped")
                                                for v in report["outcomes"].values())):
            raise ValueError(f"Invalid pytest status {code}: {output[-1500:]!r}")
        return report
