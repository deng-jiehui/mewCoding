import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

from pack import Archive

CORE = "pytest iniconfig packaging pluggy".split()
DEPS = {"ctrl": "whatever", "0": "", "1": "mypy mypy_extensions typing_extensions",
        "2": "hypothesis attrs sortedcontainers numpy",
        "3": "beautifulsoup4 six soupsieve typing_extensions",
        "4": "beautifulsoup4 six soupsieve typing_extensions",
        "5": "pytest_mock mando six colorama nbformat jsonschema jsonschema_specifications referencing rpds_py attrs traitlets jupyter_core platformdirs fastjsonschema typing_extensions",
        "6": "orderly_set click pyyaml jsonpickle numpy python_dateutil six orjson tomli tomli_w pydantic pydantic_core annotated_types typing_extensions pytest_benchmark py_cpuinfo pytz pandas polars tzdata setuptools"}


def source(path):
    with tarfile.open(path) as t:
        files = {}
        for item in t:
            if item.isdir():
                continue
            if not item.isfile() or item.size > 16777216:
                raise ValueError("Non-regular or large archive entry")
            name = item.name.split("/", 1)[1]
            if name in files or name.startswith("/") or ".." in name.split("/"):
                raise ValueError("Invalid archive path")
            files[name] = t.extractfile(item).read()
        return files, t.pax_headers["comment"]


def runtime(a, group):
    for d in ("proc", "dev", "sys", "tmp", "etc"):
        a.add(d, mode=0o40755)
    a.add("etc/passwd", b"root:x:0:0:root:/:/bin/sh\nnobody:x:65534:65534:nobody:/tmp:/bin/sh\n")
    a.add("etc/group", b"root:x:0:\nnogroup:x:65534:\n")
    a.add("bin/busybox", Path("vm/usr/bin/busybox").read_bytes(), 0o100755)
    for name in ("init", "check.py", "supervise.py"):
        a.add(name, Path("bin", name).read_bytes(), 0o100755)
    py = Path("/usr/bin/python3.12")
    a.add("usr/bin/python3.12", py.read_bytes(), 0o100755)
    a.add("usr/bin/python", b"python3.12", 0o120777)
    a.add("usr/bin/python3", b"python3.12", 0o120777)
    a.add("usr/bin/mypy", b"#!/usr/bin/python3.12\nfrom mypy.__main__ import console_entry\nconsole_entry()\n", 0o100755)
    standard = Path("/usr/lib/python3.12")
    for path in sorted(standard.rglob("*")):
        if path.is_file() and not path.is_symlink() and "__pycache__" not in path.parts:
            a.add(str(path)[1:], path.read_bytes())
    # Only distribution-supplied Python libraries are inspected with ldd.
    deps = subprocess.check_output(["ldd", py, *sorted((standard/"lib-dynload").glob("*.so"))], text=True)
    paths = set(re.findall(r"[ \t](/(?:lib|usr/lib)[^ ]+) [(]", deps))
    paths.update("/lib/x86_64-linux-gnu/"+name for name in ["libgcc_s.so.1", "libstdc++.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1"])
    for lib in sorted(paths):
        a.add(lib[1:], Path(lib).read_bytes(), 0o100755)
    names = set(CORE+DEPS[group].split())
    for wheel in sorted(Path("wheels").glob("*.whl")):
        name = wheel.name.split("-")[0].lower()
        if name not in names:
            continue
        names.remove(name)
        with zipfile.ZipFile(wheel) as z:
            for member in z.infolist():
                if not member.is_dir() and not member.filename.endswith(".pth"):
                    a.add("packages/"+member.filename, z.read(member))
    if names:
        raise ValueError(names)


def build(output, group, files):
    with open(output, "wb") as stream:
        a = Archive(stream)
        runtime(a, group)
        for path, data in sorted(files.items()):
            a.add("testbed/"+path, data)
        a.finish()
