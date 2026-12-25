import json
import os
import signal
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Result:
    exit_code: int
    peak_bytes: int
    reason: str = ""


if os.name == "nt":
    import ctypes as c
    import msvcrt
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPWSTR, WORD

    kernel = c.WinDLL("kernel32", use_last_error=True)
    PTR = c.c_void_p
    SIZE = c.c_size_t
    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x200
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO = 4
    JOB_OBJECT_MSG_NEW_PROCESS = 6
    JOB_OBJECT_MSG_JOB_MEMORY_LIMIT = 10
    JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_ASSOCIATE_COMPLETION_PORT_INFORMATION = 7
    PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x2000D
    PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x20002
    EXTENDED_STARTUPINFO_PRESENT = 0x80000
    CREATE_UNICODE_ENVIRONMENT = 0x400
    SYNCHRONIZE = 0x100000
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def api(name, result, *args):
        fn = getattr(kernel, name)
        fn.restype = result
        fn.argtypes = args
        return fn

    def checked(value):
        if not value:
            raise c.WinError(c.get_last_error())
        return value

    class Limits(c.Structure):
        _fields_ = [
            ("process_time", c.c_longlong), ("job_time", c.c_longlong),
            ("flags", DWORD), ("min_ws", SIZE), ("max_ws", SIZE),
            ("active", DWORD), ("affinity", SIZE), ("priority", DWORD),
            ("scheduling", DWORD), ("io", c.c_ulonglong * 6),
            ("process_memory", SIZE), ("job_memory", SIZE),
            ("peak_process", SIZE), ("peak_job", SIZE),
        ]

    class Startup(c.Structure):
        _fields_ = [
            ("cb", DWORD), ("reserved", PTR), ("desktop", PTR), ("title", PTR),
            ("position_size_and_fill", DWORD * 7), ("flags", DWORD),
            ("show", WORD), ("reserved_size", WORD), ("reserved_data", PTR),
            ("stdin", HANDLE), ("stdout", HANDLE), ("stderr", HANDLE), ("attributes", PTR),
        ]

    class ProcessInfo(c.Structure):
        _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", DWORD), ("tid", DWORD)]

    close = api("CloseHandle", BOOL, HANDLE)
    open_process = api("OpenProcess", HANDLE, DWORD, BOOL, DWORD)
    in_job = api("IsProcessInJob", BOOL, HANDLE, HANDLE, PTR)
    wait = api("WaitForSingleObject", DWORD, HANDLE, DWORD)
    create_job = api("CreateJobObjectW", HANDLE, PTR, LPWSTR)
    set_job = api("SetInformationJobObject", BOOL, HANDLE, DWORD, PTR, DWORD)
    query_job = api("QueryInformationJobObject", BOOL, HANDLE, DWORD, PTR, DWORD, PTR)
    terminate = api("TerminateJobObject", BOOL, HANDLE, DWORD)
    create_port = api("CreateIoCompletionPort", HANDLE, HANDLE, HANDLE, SIZE, DWORD)
    receive = api("GetQueuedCompletionStatus", BOOL, HANDLE, PTR, PTR, PTR, DWORD)
    init_attrs = api("InitializeProcThreadAttributeList", BOOL, PTR, DWORD, DWORD, PTR)
    free_attrs = api("DeleteProcThreadAttributeList", None, PTR)
    update = api("UpdateProcThreadAttribute", BOOL, PTR, DWORD, SIZE, PTR, SIZE, PTR, PTR)
    create_process = api("CreateProcessW", BOOL, LPWSTR, LPWSTR, PTR, PTR, BOOL, DWORD,
                         PTR, LPWSTR, PTR, PTR)
    get_exit = api("GetExitCodeProcess", BOOL, HANDLE, PTR)

    def alive(pid):
        process = open_process(SYNCHRONIZE, False, pid)
        if not process:
            return c.get_last_error() != 87
        try:
            return wait(process, 0) != 0
        finally:
            close(process)

    def launch(job, cmd, env, output):
        # Assign the job at creation so a killed runner cannot strand even a suspended child.
        job_list = (HANDLE * 1)(job)
        size = SIZE()
        init_attrs(None, 2, 0, c.byref(size))
        attrs = c.create_string_buffer(size.value)
        checked(init_attrs(attrs, 2, 0, c.byref(size)))
        try:
            handle = msvcrt.get_osfhandle(output.fileno())
            os.set_handle_inheritable(handle, True)
            handles = (HANDLE * 1)(handle)
            for key, values in ((PROC_THREAD_ATTRIBUTE_JOB_LIST, job_list),
                                (PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles)):
                checked(update(attrs, 0, key, values, c.sizeof(values), None, None))
            si = Startup(cb=c.sizeof(Startup), flags=0x100, stdout=handle, stderr=handle,
                         attributes=c.addressof(attrs))
            pi = ProcessInfo()
            block = "\0".join(f"{k}={env[k]}" for k in sorted(env, key=str.upper))
            flags = (subprocess.CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT
                     | CREATE_UNICODE_ENVIRONMENT)
            checked(create_process(None, c.create_unicode_buffer(subprocess.list2cmdline(cmd)),
                                   None, None, True, flags, c.create_unicode_buffer(block + "\0"),
                                   None, c.byref(si), c.byref(pi)))
            close(pi.thread)
            return pi.process, pi.pid
        finally:
            free_attrs(attrs)

    def job_pids(job):
        capacity = 16
        while True:
            # Two DWORD counts precede the variable-length array of pointer-sized IDs.
            header = 2 * c.sizeof(DWORD)
            data = c.create_string_buffer(header + capacity * c.sizeof(SIZE))
            if query_job(job, JOB_OBJECT_BASIC_PROCESS_ID_LIST, data, len(data), None):
                assigned, listed = (DWORD * 2).from_buffer(data)
                if listed == assigned:
                    return (SIZE * listed).from_buffer(data, header)
            elif c.get_last_error() != 234:  # ERROR_MORE_DATA
                raise c.WinError(c.get_last_error())
            capacity *= 2

    def run(cmd, env, log, timeout_s, memory_mb, *, clock=time.monotonic):
        with ExitStack() as stack:
            port = checked(create_port(-1, None, 0, 1))
            stack.callback(close, port)
            job = checked(create_job(None, None))
            stack.callback(close, job)
            flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_JOB_MEMORY
            limits = Limits(flags=flags, job_memory=memory_mb << 20)
            checked(set_job(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                            c.byref(limits), c.sizeof(limits)))
            association = (HANDLE * 2)(1, port)
            checked(set_job(job, JOB_OBJECT_ASSOCIATE_COMPLETION_PORT_INFORMATION,
                            association, c.sizeof(association)))
            deadline = clock() + timeout_s
            with log.open("wb") as output:
                process, root_pid = launch(job, cmd, env, output)
            stack.callback(close, process)
            members = {root_pid: process}

            def retain(pid):
                if pid in members:
                    return
                handle = open_process(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if not handle and c.get_last_error() == 87:
                    return  # The process has already disappeared.
                stack.callback(close, checked(handle))
                # A delayed notification can refer to a PID that has since been reused.
                belongs = BOOL()
                checked(in_job(handle, job, c.byref(belongs)))
                if belongs:
                    members[pid] = handle

            reason = ""
            done = False
            while True:
                delay = max(0, min(100, int((deadline - clock()) * 1000)))
                message = DWORD()
                pid = PTR()
                if receive(port, c.byref(message), c.byref(SIZE()), c.byref(pid), delay):
                    if message.value == JOB_OBJECT_MSG_NEW_PROCESS:
                        retain(pid.value)
                    # A denied allocation need not raise the peak to the cap, or crash the child.
                    if message.value == JOB_OBJECT_MSG_JOB_MEMORY_LIMIT:
                        reason = "memory cap"
                    if message.value == JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO:
                        break
                elif c.get_last_error() != 258:
                    raise c.WinError(c.get_last_error())
                elif done:
                    # Completion messages can be dropped. Check the active count before waiting.
                    accounting = (DWORD * 12)()
                    checked(query_job(job, 1, accounting, c.sizeof(accounting), None))
                    if not accounting[10]:
                        break
                if not done:
                    done = wait(process, 0) == 0
                    if not done and not reason and clock() >= deadline:
                        reason = "timeout"
                    if done or reason:
                        # A child can be running before its creation message reaches the port.
                        for child in job_pids(job):
                            retain(child)
                        checked(terminate(job, 1))
                        done = True
            # An empty job can still have processes whose handles are not yet signalled.
            for pid, handle in members.items():
                if (status := wait(handle, 5000)) == 258:
                    raise TimeoutError(f"PID {pid} did not signal exit within 5 seconds")
                if status != 0:
                    raise c.WinError(c.get_last_error())
            code = DWORD()
            checked(get_exit(process, c.byref(code)))
            checked(query_job(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                              c.byref(limits), c.sizeof(limits), None))
            return Result(code.value or int(bool(reason)), limits.peak_job, reason)

else:
    import fcntl
    import resource

    def alive(pid):
        try:
            os.kill(pid, 0)
            if sys.platform == "linux":
                # A killed grandchild can remain a zombie until its new parent reaps it.
                state = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1]
                return not state.startswith(b"Z ")
        except (ProcessLookupError, FileNotFoundError):
            return False
        except PermissionError:
            return True
        return True

    def run(cmd, env, log, timeout_s, memory_mb, *, clock=time.monotonic, sleep=time.sleep):
        # preexec_fn can deadlock when another worker holds a Python lock at fork.
        if hasattr(resource, "RLIMIT_AS"):
            cmd = [sys.executable, "-c",
                   "import os,resource,sys; n=int(sys.argv[1]); "
                   "resource.setrlimit(resource.RLIMIT_AS,(n,n)); "
                   "os.execvp(sys.argv[2],sys.argv[2:])", str(memory_mb << 20), *cmd]
        deadline = clock() + timeout_s
        reason = ""
        with log.open("wb") as output, subprocess.Popen(
            cmd, env=env, stdout=output, stderr=subprocess.STDOUT, start_new_session=True
        ) as proc:
            try:
                while True:
                    pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
                    if pid:
                        break
                    remaining = deadline - clock()
                    if remaining <= 0:
                        reason = "timeout"
                        break
                    sleep(min(0.05, remaining))
            finally:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            if not pid:
                _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
        if proc.returncode and not reason:
            with log.open("rb") as stream:
                if any(b"MemoryError" in line or b"Cannot allocate memory" in line
                       or b"heap out of memory" in line for line in stream):
                    reason = "memory cap"
        peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        return Result(proc.returncode or int(bool(reason)), peak, reason)


@contextmanager
def allocation_lock(root, sleep):
    # The OS releases this short transaction lock even if the allocator dies mid-claim.
    with (root / ".allocation").open("a+b") as lock:
        while True:
            try:
                if os.name == "nt":
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (PermissionError, BlockingIOError):
                sleep(0.05)
        yield


def available(slot):
    if not slot.exists():
        return True
    if slot.is_symlink() or slot.is_junction() or not slot.is_dir():
        return False
    owner = slot / "owner.json"
    if owner.exists():
        try:
            pid = json.loads(owner.read_text())["pid"]
        except (ValueError, KeyError, TypeError):
            return False
        if type(pid) is not int or not 0 < pid <= 0xffffffff or alive(pid):
            return False
    return not owner.is_symlink() and set(slot.iterdir()) <= {owner, slot / "owner.tmp"}


@contextmanager
def slots(root: Path | None, budget, workers, run_id, *, sleep=time.sleep):
    if root is None:
        yield
        return
    if not 1 <= workers <= budget:
        raise ValueError("workers outside slot budget")
    root.mkdir(parents=True, exist_ok=True)
    owner = json.dumps({"pid": os.getpid(), "run_id": run_id})
    while True:
        with allocation_lock(root, sleep):
            free = [p for i in range(budget) if available(p := root / f"slot-{i}")]
            if len(free) >= workers:
                claimed = free[:workers]
                for slot in claimed:
                    slot.mkdir(exist_ok=True)
                    temp = slot / "owner.tmp"
                    if temp.exists() and not temp.is_symlink():
                        temp.unlink()
                    with temp.open("x") as stream:
                        stream.write(owner)
                    temp.replace(slot / "owner.json")
                break
        sleep(0.1)
    try:
        yield
    finally:
        with allocation_lock(root, sleep):
            for slot in claimed:
                record = slot / "owner.json"
                if record.read_text() == owner:
                    record.unlink()
                    slot.rmdir()
