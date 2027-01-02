"""One Linux/x86-64 CPython test process. Start with -I -S -B and no inherited files."""

import ctypes as c
import errno
import hashlib
import json
import os
import resource
import socket
import sys
from pathlib import Path


def require(ok):
    if not ok:
        raise RuntimeError("Isolation check failed")


def confine(readable):
    require(sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode)
    require(os.uname().machine == "x86_64" and os.getuid() != 0)
    with os.scandir("/proc/self/fd") as opened:
        require(sorted(int(item.name) for item in opened) == [0, 1, 2, 3])
    for limit, value in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, 60),
                         (resource.RLIMIT_AS, 1024 << 20), (resource.RLIMIT_NOFILE, 64),
                         (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_NPROC, 0)):
        resource.setrlimit(limit, (value, value))
        require(resource.getrlimit(limit) == (value, value))
    libc = c.CDLL(None, use_errno=True)
    sec = c.CDLL("libseccomp.so.2")
    require(libc.prctl(38, 1, 0, 0, 0) == 0)  # PR_SET_NO_NEW_PRIVS
    require(libc.syscall(444, 0, 0, 1) >= 6)
    # Handle all filesystem rights through IOCTL_DEV, both TCP rights and both scopes.
    attrs = (c.c_uint64 * 3)(0xffff, 3, 3)
    rules = libc.syscall(444, c.byref(attrs), c.sizeof(attrs), 0)
    require(rules >= 0)
    for path in readable:
        fd = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
        entry = (c.c_uint64 * 2)(12, fd)  # READ_FILE | READ_DIR only
        require(libc.syscall(445, rules, 1, c.byref(entry), 0) == 0)
        os.close(fd)
    require(libc.syscall(446, rules, 0) == 0)
    os.close(rules)

    class Compare(c.Structure):
        _fields_ = [("arg", c.c_uint), ("op", c.c_uint),
                    ("mask", c.c_uint64), ("value", c.c_uint64)]

    sec.seccomp_init.restype = c.c_void_p
    ctx = c.c_void_p(sec.seccomp_init(0x50000 | errno.EPERM))
    require(ctx.value)
    for name in """read write readv writev pread64 lseek close openat fstat newfstatat
            statx getdents64 getcwd chdir
            getuid getgid geteuid getegid getpid gettid getppid
            brk mmap mprotect munmap mremap madvise futex sched_yield
            rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack
            clock_gettime clock_nanosleep nanosleep gettimeofday time getrandom
            getrusage times uname sched_getaffinity exit exit_group""".split():
        nr = sec.seccomp_syscall_resolve_name(name.encode())
        require(nr >= 0)
        # No executable mappings, writable opens or O_PATH handles.
        if name in ("mmap", "mprotect", "openat"):
            mask = (3 | os.O_CREAT | os.O_TRUNC | os.O_PATH) if name == "openat" else 4
            rule = Compare(2, 7, mask, 0)
            rc = sec.seccomp_rule_add_array(ctx, 0x7fff0000, nr, 1, c.byref(rule))
        else:
            rc = sec.seccomp_rule_add_array(ctx, 0x7fff0000, nr, 0, None)
        require(rc == 0)
    require(sec.seccomp_load(ctx) == 0)
    sec.seccomp_release(ctx)


def denied(fn, *args):
    try:
        fn(*args)
    except PermissionError:
        return
    raise RuntimeError("Unexpected permission")


def main():
    # Preload only system modules and hash-pinned dependencies before enabling the filter.
    import importlib
    for mod in ("ssl zlib _bz2 _lzma _decimal _sqlite3 _elementtree pyexpat _csv mmap "
                "_multibytecodec _codecs_cn _codecs_hk _codecs_iso2022 _codecs_jp _codecs_kr _codecs_tw "
                "unicodedata _multiprocessing _socket _pickle _struct array _heapq "
                "_datetime _bisect _random _statistics _opcode _queue _posixsubprocess "
                "_asyncio _contextvars _json _hashlib grp pwd termios fcntl select binascii").split():
        importlib.import_module(mod)
    packages, target, mode = sys.argv[1:]
    sys.path.insert(0, packages)
    import pytest
    require(pytest.__version__ == "8.3.4")
    repo = Path.cwd()
    canary = repo.parent / "private"
    require(canary.read_bytes() == b"outside")
    confine([repo, packages, "/usr/lib/python3.12"])
    for path in (canary, "/proc/self/environ", "/etc/passwd", __file__):
        denied(os.open, path, os.O_RDONLY)
    for path in (canary, repo / "new"):
        denied(os.open, path, os.O_CREAT | os.O_WRONLY)
    denied(socket.socket)
    denied(socket.socket, socket.AF_UNIX)
    denied(os.kill, os.getpid(), 0)
    denied(os.fork)
    denied(os.execv, "/usr/bin/true", ["true"])
    require(sys.path[0] == packages)
    print("LOCKED", flush=True)
    sys.path.extend([str(repo / "src"), str(repo)])
    sys.argv = ["pytest"]
    outcomes, errors, invalid = {}, [], []

    class Recorder:
        def pytest_collection_modifyitems(self, items):
            if mode == "public":
                items[:] = [i for i in items if visible(i.nodeid)]

        def pytest_runtest_logreport(self, report):
            if report.when != "call":
                if not report.passed:
                    invalid.append(report.nodeid)
                return
            key = report.nodeid
            if key in outcomes:
                invalid.append(key)
            outcomes[key] = report.outcome
            if report.failed and mode == "public":
                errors.append(str(report.longrepr).splitlines()[-1][:320])

    args = ["-q", "--capture=sys", "--tb=line", "-p", "no:cacheprovider", "-p", "no:logging", "-p", "no:faulthandler",
            "--disable-warnings", "--color=no", "--rootdir=.", "--confcutdir=."]
    if target == "result":
        args += ["-o", "addopts=", "--ignore=tests/test_pattern_matching.py", "tests"]
    else:
        args.extend(target.split(","))
    code = int(pytest.main(args, plugins=[Recorder()]))
    print("\nREPORT " + json.dumps(dict(outcomes=outcomes, errors=errors,
                                      invalid=invalid, exit=code)), flush=True)
    return code


def visible(node):
    return int(hashlib.sha256(("own-v1:" + node).encode()).hexdigest(), 16) % 5 != 0


if __name__ == "__main__":
    sys.exit(main())
