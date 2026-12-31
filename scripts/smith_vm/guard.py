"""Linux host wrapper for local QEMU only. No elevated permissions."""
import ctypes as c
import errno
import os
from pathlib import Path
import resource
import socket
import sys


def confine(read_dirs):
    libc = c.CDLL(None, use_errno=True)
    sec = c.CDLL("libseccomp.so.2")
    sec.seccomp_init.restype = c.c_void_p
    sec.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
    sec.seccomp_load.argtypes = [c.c_void_p]

    def checked(result):
        if result < 0:
            raise OSError(c.get_errno(), "Isolation unavailable")
        return result

    checked(libc.prctl(38, 1, 0, 0, 0))  # no_new_privs
    if checked(libc.syscall(444, 0, 0, 1)) < 3:
        raise RuntimeError("Landlock v3 required")
    rules = c.c_uint64((1 << 15) - 1)
    policy = checked(libc.syscall(444, c.byref(rules), 8, 0))
    for path in read_dirs:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        access = 5 | (8 if os.path.isdir(path) else 0)
        attr = (c.c_uint64 * 2)(access, fd)
        checked(libc.syscall(445, policy, 1, c.byref(attr), 0))
        os.close(fd)
    checked(libc.syscall(446, policy, 0))
    os.close(policy)
    ctx = sec.seccomp_init(0x7fff0000)
    if not ctx:
        raise RuntimeError("Missing seccomp")
    names = b"socket connect bind listen accept accept4 ptrace process_vm_readv process_vm_writev "
    names += b"kill pidfd_open pidfd_getfd pidfd_send_signal io_uring_setup mount unshare setns"
    for name in names.split():
        nr = checked(sec.seccomp_syscall_resolve_name(name))
        checked(sec.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, nr, 0))
    checked(sec.seccomp_load(ctx))
    for probe in (lambda: open("/etc/passwd", "rb"), socket.socket):
        try:
            probe()
        except PermissionError:
            continue
        raise RuntimeError("Host guard self-check failed")


if __name__ == "__main__":
    vm = Path("vm").resolve()
    image = Path(sys.argv[1]).resolve(strict=True)
    kernel, = (vm/"boot").glob("vmlinuz-*")
    exe = vm/"usr/bin/qemu-system-x86_64"
    lib = "lib/x86_64-linux-gnu"
    env = {"QEMU_MODULE_DIR": str(vm/"usr"/lib/"qemu"), "LD_LIBRARY_PATH": f"{vm}/usr/{lib}:{vm}/{lib}", "LC_ALL": "C", "HOME": "/nonexistent"}
    args = [str(exe), "-no-user-config", "-nodefaults", "-display", "none", "-monitor", "none",
            "-serial", "stdio", "-no-reboot", "-nic", "none", "-machine", "pc,accel=tcg",
            "-cpu", "max", "-m", "2048", "-smp", "1", "-L", str(vm/"usr/share/qemu"),
            "-bios", str(vm/"usr/share/seabios/bios-256k.bin"),
            "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
            "-kernel", str(kernel), "-initrd", str(image),
            "-append", "console=ttyS0 quiet loglevel=3 panic=1 rdinit=/init mitigations=auto"]
    for kind, limit in [(resource.RLIMIT_CORE, 0), (resource.RLIMIT_AS, 6 << 30),
                        (resource.RLIMIT_CPU, 1800), (resource.RLIMIT_FSIZE, 16 << 20)]:
        resource.setrlimit(kind, (limit, limit))
    os.chdir("/")
    confine([vm, image, "/usr/lib/x86_64-linux-gnu", "/dev/urandom", "/dev/null"])
    os.execve(exe, args, env)
