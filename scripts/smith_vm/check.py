"""Read-only pytest worker inside the guest. No expected outcomes enter this image."""
import os
from pathlib import Path
import socket
import resource
import sys

assert __debug__ and os.getuid() == 65534 and os.getgroups() == []
assert not os.access("/testbed", os.W_OK) and not os.access("/dev/console", os.W_OK)
assert resource.getrlimit(resource.RLIMIT_NPROC)[0] == 48
assert not any("TOKEN" in k or "SECRET" in k or "PROXY" in k for k in os.environ)
with socket.socket() as s:
    s.settimeout(1)
    assert s.connect_ex(("192.0.2.1", 443)) != 0
assert not os.access("/proc/1/mem", os.R_OK)
assert {n for _, n in socket.if_nameindex()} == {"lo"}
assert not any(os.access(p, os.W_OK) for p in ("/testbed", "/check.py", "/supervise.py", "/packages"))
assert not Path("/run/docker.sock").exists()
print("MEW_USER_OK", flush=True)

import json
import pytest


class Recorder:
    def __init__(self):
        self.outcomes = {}

    def pytest_runtest_logreport(self, report):
        if report.when == "call" or not report.passed:
            self.outcomes[report.nodeid] = report.outcome


recorder = Recorder()
target = "testing" if Path("testing").is_dir() else ("radon/tests" if Path("radon/tests").is_dir() else "tests")
args = ["-q", "--tb=line", "-p", "no:cacheprovider", target]
if target == "radon/tests":
    args.extend(["-p", "pytest_mock"])
if Path("deepdiff").is_dir():
    args.extend(["-p", "pytest_benchmark.plugin", "--benchmark-disable"])
if Path("src/typeguard").is_dir():
    args.extend(["--tb=short"])
status = pytest.main(args, plugins=[recorder])
print("MEW_RESULTS", json.dumps(recorder.outcomes), flush=True)
sys.exit(status)
