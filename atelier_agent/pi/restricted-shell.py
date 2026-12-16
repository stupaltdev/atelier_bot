import ctypes as c
import errno
import fcntl
import json
import os
from pathlib import Path
import platform
import resource
import signal
import stat
import subprocess
import sys


EXECUTE, WRITE, READ, LIST, RMDIR, UNLINK, MKCHR, MKDIR, MKFILE = (1 << i for i in range(9))
REFER = 1 << 13
TRUNCATE = 1 << 14
READ_ACCESS = READ | LIST
WRITE_ACCESS = WRITE | RMDIR | UNLINK | MKDIR | MKFILE | REFER | TRUNCATE
MAX_ENTRIES = 100
MAX_BYTES = 10 * 1024 * 1024
MUTATORS = {"mkdir", "touch", "cp", "mv", "rm"}
ARCH_LIB = {"x86_64": "x86_64-linux-gnu", "aarch64": "aarch64-linux-gnu"}
LIBC = c.CDLL(None, use_errno=True)


class Ruleset(c.Structure):
    _fields_ = [("handled_access_fs", c.c_uint64)]


class PathRule(c.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", c.c_uint64), ("parent_fd", c.c_int32)]


def landlock_call(number, *args):
    result = LIBC.syscall(number, *args)
    if result < 0:
        raise OSError(c.get_errno(), "Landlock unavailable")
    return result


def add_path(ruleset, path, rights):
    fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    try:
        landlock_call(445, ruleset, 1, c.byref(PathRule(rights, fd)), 0)
    finally:
        os.close(fd)


def prepare_landlock(root, executable, mutable):
    arch_lib = ARCH_LIB.get(platform.machine())
    abi = landlock_call(444, None, 0, 1) if arch_lib else 0
    if abi < 3:
        raise ValueError("restricted shell requires Linux Landlock ABI 3 or later")

    # Handle every filesystem right through TRUNCATE, plus device ioctls on ABI 5+.
    handled = (1 << (16 if abi >= 5 else 15)) - 1
    ruleset = landlock_call(444, c.byref(Ruleset(handled)), c.sizeof(Ruleset), 0)
    try:
        add_path(ruleset, root, READ_ACCESS | (WRITE_ACCESS if mutable else 0))
        add_path(ruleset, executable, EXECUTE | READ)
        for loader in Path("/usr/lib", arch_lib).glob("ld-linux*.so*"):
            add_path(ruleset, loader, EXECUTE | READ)
        for path in (
            Path("/usr/lib", arch_lib), Path("/usr/lib/locale"), Path("/etc/ld.so.cache"),
            Path("/usr/share/zoneinfo"), Path("/etc/localtime"), Path("/usr/share/misc/magic.mgc"),
        ):
            if path.exists():
                add_path(ruleset, path, READ)
        return ruleset
    except BaseException:
        os.close(ruleset)
        raise


def prepare_seccomp():
    seccomp = c.CDLL("libseccomp.so.2")
    seccomp.seccomp_init.argtypes = [c.c_uint32]
    seccomp.seccomp_init.restype = c.c_void_p
    seccomp.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
    seccomp.seccomp_load.argtypes = [c.c_void_p]
    seccomp.seccomp_release.argtypes = [c.c_void_p]
    context = seccomp.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise ValueError("could not initialize seccomp")
    deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO
    for name in (
        "socket", "socketpair", "socketcall", "io_uring_setup", "io_uring_enter", "io_uring_register",
        "clone", "clone3", "fork", "vfork", "unshare", "setns", "setsid", "setpgid",
        "kill", "tkill", "tgkill", "ptrace", "process_vm_readv", "process_vm_writev",
        "pidfd_open", "pidfd_getfd", "pidfd_send_signal", "rt_sigqueueinfo", "rt_tgsigqueueinfo",
        "mount", "umount2", "pivot_root", "chroot", "open_by_handle_at", "name_to_handle_at",
        "link", "linkat", "symlink", "symlinkat", "mknod", "mknodat", "bpf", "perf_event_open",
        "chmod", "fchmod", "fchmodat", "fchmodat2", "chown", "lchown", "fchown", "fchownat",
        "setxattr", "lsetxattr", "fsetxattr", "removexattr", "lremovexattr", "fremovexattr",
        "msgget", "msgsnd", "msgrcv", "msgctl", "semget", "semop", "semctl", "semtimedop",
        "shmget", "shmat", "shmctl", "keyctl", "add_key", "request_key", "prlimit64",
        "settimeofday", "clock_settime", "adjtimex", "clock_adjtime",
    ):
        number = seccomp.seccomp_syscall_resolve_name(name.encode())
        if number != -1 and seccomp.seccomp_rule_add(context, deny, number, 0) != 0:
            seccomp.seccomp_release(context)
            raise ValueError("could not configure seccomp")
    return seccomp, context


def restrict_child(ruleset, seccomp, context, bytes_left):
    os.umask(0o077)
    for cap, limit in (
        (resource.RLIMIT_CORE, 0), (resource.RLIMIT_AS, 128 * 1024 * 1024),
        (resource.RLIMIT_FSIZE, bytes_left), (resource.RLIMIT_CPU, 10),
        (resource.RLIMIT_NOFILE, 64),
    ):
        resource.setrlimit(cap, (limit, limit))
    # PR_SET_NO_NEW_PRIVS
    if LIBC.prctl(38, 1, 0, 0, 0) != 0:
        raise OSError("could not disable privilege escalation")
    landlock_call(446, ruleset, 0)
    os.close(ruleset)
    if seccomp.seccomp_load(context) != 0:
        raise OSError("could not apply seccomp")


def validate_workspace(root, stages):
    count = total = 0
    pending = [root]
    device = root.stat().st_dev
    while pending:
        for path in pending.pop().iterdir():
            info = path.lstat()
            count += 1
            if count > MAX_ENTRIES:
                raise ValueError("shell workspace quota exceeded")
            if info.st_dev != device or path.is_mount():
                raise ValueError("mounts are not allowed in the shell workspace")
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                total += info.st_size
                if total > MAX_BYTES:
                    raise ValueError("shell workspace quota exceeded")
            else:
                raise ValueError("links and special files are not allowed in the shell workspace")

    for _, *args in stages:
        for arg in args:
            if arg.startswith(("/", "~")) or ".." in arg.split("/"):
                raise ValueError("use relative paths inside the shell workspace")
            try:
                (root / arg).resolve().relative_to(root)
            except (ValueError, RuntimeError, OSError) as error:
                if isinstance(error, OSError) and error.errno == errno.ENAMETOOLONG:
                    continue  # A long literal, not a usable filename.
                raise ValueError("path leaves the shell workspace") from None
    return count, total


def mutation_budget(stages, count, total):
    writers = [stage for stage in stages if stage[0] in MUTATORS]
    if len(writers) > 1:
        raise ValueError("only one file-modifying command is allowed per pipeline")
    if not writers:
        return 0
    cmd, *args = writers[0]
    operands = []
    options = True
    for arg in args:
        if options and arg == "--":
            options = False
        elif not options or not arg.startswith("-") or arg == "-":
            operands.append(Path(arg))
    if cmd in {"mkdir", "touch"}:
        new_paths = {path.resolve() for path in operands if not path.exists()}
        if cmd == "mkdir":
            new_paths.update(parent for path in tuple(new_paths) for parent in path.parents if not parent.exists())
        if count + len(new_paths) > MAX_ENTRIES:
            raise ValueError("shell workspace quota exceeded")
    if cmd == "cp":
        copies = [path for path in operands[:-1] if path.is_file()]
        if count + len(copies) > MAX_ENTRIES or total + sum(path.stat().st_size for path in copies) > MAX_BYTES:
            raise ValueError("shell workspace quota exceeded")
    return MAX_BYTES - total


def run(root, timeout_ms, stages):
    # Also kill the group if the Node caller itself disappears.
    signal.signal(signal.SIGALRM, lambda *_: os.killpg(os.getpgrp(), signal.SIGKILL))
    signal.setitimer(signal.ITIMER_REAL, timeout_ms / 1000)
    if root.resolve(strict=True) != root or stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise ValueError("shell workspace must be a private directory, not a symlink")
    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError("shell workspace is busy") from None
    (root / ".tmp").mkdir(mode=0o700, exist_ok=True)
    count, total = validate_workspace(root, stages)
    bytes_left = mutation_budget(stages, count, total)
    seccomp, context = prepare_seccomp()
    processes = []
    previous = None
    try:
        for index, (command, *args) in enumerate(stages):
            executable = Path("/usr/bin", command)
            if not executable.is_file():
                raise ValueError(f"command unavailable: {command}")
            ruleset = prepare_landlock(root, executable, command in MUTATORS)
            try:
                child = subprocess.Popen(
                    [str(executable), *args],
                    stdin=previous if previous is not None else subprocess.DEVNULL,
                    stdout=None if index == len(stages) - 1 else subprocess.PIPE,
                    preexec_fn=lambda: restrict_child(ruleset, seccomp, context, bytes_left),
                )
            finally:
                os.close(ruleset)
                if previous is not None:
                    previous.close()
                    previous = None
            processes.append(child)
            previous = child.stdout
        statuses = [child.wait() for child in processes]
        status = statuses[-1] or next((status for status in statuses[:-1] if status not in (0, -signal.SIGPIPE)), 0)
        return status if status >= 0 else 128 - status
    finally:
        for child in processes:
            if child.poll() is None:
                child.kill()
            child.wait()
        seccomp.seccomp_release(context)
        os.close(lock)


if __name__ == "__main__":
    try:
        sys.exit(run(Path(sys.argv[1]), int(sys.argv[2]), json.loads(sys.argv[3])))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error) if isinstance(error, ValueError) else "restricted shell could not safely start")
