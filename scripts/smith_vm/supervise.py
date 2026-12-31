"""Guest supervisor, never imports the repository or third-party dependencies."""
import base64
import json
import os
from pathlib import Path
import resource
import socket
import subprocess
import zlib

env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp", "LC_ALL": "C.UTF-8",
       "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1",
       "PYTHONPATH": "/packages:/testbed/src:/testbed", "PYTHONHASHSEED": "42",
       "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "MYPY_CACHE_DIR": "/tmp/mypy",
       "HYPOTHESIS_STORAGE_DIRECTORY": "/tmp/hypothesis", "POLARS_MAX_THREADS": "1"}
for kind, limit in [(resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, 1100), (resource.RLIMIT_NPROC, 48),
                    (resource.RLIMIT_FSIZE, 16 << 20), (resource.RLIMIT_NOFILE, 256),
                    (resource.RLIMIT_AS, 1536 << 20)]:
    resource.setrlimit(kind, (limit, limit))

assert os.getuid() == 0 and {n for _, n in socket.if_nameindex()} == {"lo"}
assert not Path("/root").exists() or not list(Path("/root").iterdir())
assert not any(Path(p).exists() for p in ("/home/dev", "/var/run/docker.sock", "/run/podman", "/root/.ssh", "/root/.config"))
mounts = {fields[1]: fields for fields in map(str.split, Path("/proc/mounts").read_text().splitlines())}
assert set(mounts) <= {"/", "/proc", "/sys", "/dev", "/tmp", "/dev/shm"}
assert mounts["/dev/shm"][2] == "tmpfs"
assert {"nosuid", "nodev", "noexec"} <= set(mounts["/dev/shm"][3].split(","))
assert os.statvfs("/dev/shm").f_blocks * os.statvfs("/dev/shm").f_frsize <= 32 << 20
if Path("/testbed/src/typeguard").is_dir():
    env["PYTEST_PLUGINS"] = "typeguard._pytest_plugin"
    env["COLUMNS"] = "240"  # Preserve single-line mypy diagnostics for the CLI parser.
assert not any(p.name.isdigit() and (p/"exe").exists() and int(p.name) not in (1, os.getpid())
               for p in Path("/proc").iterdir())
print("MEW_GUEST_OK", flush=True)
with open("/report", "wb") as log:
    p = subprocess.run(["/usr/bin/python3.12", "-S", "/check.py"], cwd="/testbed",
                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                       timeout=1200, env=env, user=65534, group=65534, extra_groups=[])
raw = Path("/report").read_bytes()
summary = [x for x in raw.splitlines() if x.startswith(b"MEW_RESULTS ")]
report = dict(exit=p.returncode, log=b"\n".join(x for x in raw.splitlines() if not x.startswith(b"MEW_RESULTS "))[-3800:].decode(errors="replace"),
              isolated=raw.startswith(b"MEW_USER_OK\n"), outcomes={})
if len(summary) == 1:
    report["outcomes"] = json.loads(summary[0][12:])
print("MEW_FRAME", base64.b64encode(zlib.compress(json.dumps(report).encode())).decode(), flush=True)
