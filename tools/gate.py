import argparse
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import tomllib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from fnmatch import fnmatchcase
from pathlib import Path

if __package__:
    from . import gate_proc
else:
    import gate_proc


def isolated_env(root, env_set=None, env_unset=()):
    home = root.resolve()
    for sub in ("AppData/Roaming", "AppData/Local", "tmp"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    inherited = (
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROGRAMFILES",
        "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA", "NODE_PATH",
        "USERNAME", "USERDOMAIN", "COMPUTERNAME",
    )
    env = {key: os.environ[key] for key in inherited if key in os.environ}
    # Lane overrides must never restore a caller's home or live settings.
    for name in env_unset:
        env.pop(name.upper() if os.name == "nt" else name, None)
    for key, value in (env_set or {}).items():
        env[key.upper() if os.name == "nt" else key] = value
    for name in ("CC_LIVE_PORT", "CC_WEB_USER", "CC_WEB_PASS"):
        env.pop(name, None)
    env.update(
        USERPROFILE=str(home), HOME=home.as_posix(), CC_ISO_HOME=home.as_posix(),
        HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):],
        APPDATA=str(home / "AppData/Roaming"), LOCALAPPDATA=str(home / "AppData/Local"),
        CC_GATE_CONFIG=str(home / ".cyber-controller/access_gate.json"),
        TMP=str(home / "tmp"), TEMP=str(home / "tmp"), TMPDIR=(home / "tmp").as_posix(),
        QT_QPA_PLATFORM="offscreen", QT_OPENGL="software", QTWEBENGINE_DISABLE_SANDBOX="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


@dataclass
class Lane:
    cmd: list[str]
    mode: str
    workers: int
    timeout_s: float
    memory_mb: int
    files: list[str] = field(default_factory=list)
    select: dict[str, str] = field(default_factory=dict)
    env_set: dict[str, str] = field(default_factory=dict)
    env_unset: list[str] = field(default_factory=list)
    selected: list[str] = field(init=False, default_factory=list)

    def validate(self, name, budget):
        if self.mode not in ("once", "per-file") or not self.cmd:
            raise ValueError(f"{name}: invalid mode or empty cmd")
        for items in (self.cmd, self.files, self.env_unset):
            if not isinstance(items, list) or not all(isinstance(i, str) and i for i in items):
                raise ValueError(f"{name}: expected a list of nonempty strings")
        if type(self.workers) is not int or not 1 <= self.workers <= budget:
            raise ValueError(f"{name}: workers must be within worker_budget")
        if type(self.memory_mb) is not int or not 0 < self.memory_mb < 2**43:
            raise ValueError(f"{name}: invalid memory_mb")
        if (type(self.timeout_s) not in (int, float) or not math.isfinite(self.timeout_s)
                or self.timeout_s <= 0):
            raise ValueError(f"{name}: invalid timeout_s")
        if self.mode == "per-file" and not self.files:
            raise ValueError(f"{name}: per-file needs files")
        if bool(self.files) != any(arg in ("{files}", "@{files}") for arg in self.cmd):
            raise ValueError(f"{name}: files need a matching {{files}} argument")
        if any(Path(p).anchor or ".." in Path(p).parts for p in self.files):
            raise ValueError(f"{name}: expected repository-relative globs")
        if not isinstance(self.select, dict) or (self.select and (
                set(self.select) not in ({"contains"}, {"excludes"}) or not self.files)):
            raise ValueError(f"{name}: invalid select")
        if not all(isinstance(v, str) and "\0" not in v for v in self.env_set.values()):
            raise ValueError(f"{name}: env_set values must be strings")
        for key in [*self.env_set, *self.env_unset]:
            if not key or "=" in key or "\0" in key:
                raise ValueError(f"{name}: invalid environment name")

    def paths(self, only):
        if only is None:
            return self.selected
        if not self.files:
            raise ValueError("--only needs a lane with files")
        paths = [path for path in self.selected if fnmatchcase(path, only)]
        if not paths:
            raise ValueError(f"no files matched {only}")
        return paths

    def argv(self, files, home):
        args = []
        for word in self.cmd:
            if word == "{files}":
                args.extend(files)
            elif word == "@{files}":
                # pytest reads one argument per line, beyond the Windows command-line limit.
                response = home / "files.txt"
                response.write_text("\n".join(files) + "\n", encoding="utf-8")
                args.append("@" + str(response))
            else:
                args.append(word.replace("{python}", sys.executable).replace("{home}", str(home))
                            .replace("{workers}", str(self.workers)))
        return args


def inventory(lanes, flaky, excluded):
    # Discovery must also see tests outside every declared glob.
    names = ("test_*.py", "*_test.py", "*.test.*", "*.spec.*")
    scripts = ("test", "test_*", "test-*", "*_test", "*-test")
    tests = set()
    for path in Path("tests").rglob("*"):
        node = path.suffix in (".js", ".cjs", ".mjs") and any(
            fnmatchcase(path.stem, pattern) for pattern in scripts)
        if (node or any(fnmatchcase(path.name, pattern) for pattern in names)) and path.is_file():
            tests.add(path.as_posix())
    owners = defaultdict(list)
    errors = []
    for name, lane in lanes.items():
        candidates = set()
        for pattern in lane.files:
            matches = {p.as_posix() for p in Path().glob(pattern) if p.is_file()}
            if not matches:
                errors.append(f"{name}: no files matched {pattern}")
            candidates.update(matches)
        tests.update(candidates)
        if lane.select:
            source = lane.select.get("excludes", name)
            needle = lanes[source].select["contains"]
            matches = {path for path in candidates
                       if needle in Path(path).read_text(encoding="utf-8", errors="ignore")}
            candidates = matches if source == name else candidates - matches
        lane.selected = sorted(candidates)
        if lane.files and not lane.selected:
            errors.append(f"{name}: no files selected from {lane.files}")
        for path in lane.selected:
            owners[path].append(name)
    for path, reason in excluded.items():
        if path not in tests or not isinstance(reason, str) or not reason.strip():
            errors.append(f"{path}: exclusion needs an existing test and a reason")
        owners[path].append("excluded")
    for path in sorted(tests):
        if len(owners[path]) != 1:
            errors.append(f"{path}: expected one lane, found {', '.join(owners[path]) or 'none'}")
    for path in flaky:
        if path not in tests or path in excluded or not owners[path]:
            errors.append(f"{path}: flaky entry must name a selected test")
    if errors:
        raise ValueError("\n".join(errors))


def manifest():
    with Path("tests/lanes.toml").open("rb") as stream:
        data = tomllib.load(stream)
    defaults = data["gate"]
    budget = defaults.pop("worker_budget")
    if type(budget) is not int or budget < 1:
        raise ValueError("worker_budget must be a positive integer")
    lanes = {}
    for name, values in data["lane"].items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or Path(name).is_reserved():
            raise ValueError(f"invalid lane name {name!r}")
        lane = Lane(**(defaults | values))
        if "env_set" in values:
            lane.env_set = defaults.get("env_set", {}) | lane.env_set
        lane.validate(name, budget)
        lanes[name] = lane
    for name, lane in lanes.items():
        if lane.select:
            source = lane.select.get("excludes", name)
            if source not in lanes:
                raise ValueError(f"{name}: unknown lane {source}")
            needle = lanes[source].select.get("contains")
            if not isinstance(needle, str) or not needle:
                raise ValueError(f"{name}: select needs a nonempty contains rule")
    profiles = {}
    for name, profile in data["profile"].items():
        names = profile["lanes"]
        if not isinstance(names, list) or not names or len(names) != len(set(names)):
            raise ValueError(f"{name}: expected a nonempty list of distinct lanes")
        for key in names:
            if key not in lanes:
                raise ValueError(f"{name}: unknown lane {key}")
        profiles[name] = names
    if not profiles:
        raise ValueError("no profiles")
    flaky_path = Path("tests/flaky.toml")
    flaky = {}
    if flaky_path.exists():
        with flaky_path.open("rb") as stream:
            flaky = tomllib.load(stream).get("flaky", {})
        for path, entry in flaky.items():
            if not entry["reason"].strip():
                raise ValueError(f"missing reason for {path}")
            date.fromisoformat(str(entry["since"]))
    inventory(lanes, flaky, data.get("excluded", {}))
    return budget, lanes, profiles, flaky


def counts(output):
    result = Counter()
    for line in output.splitlines():
        node = re.match(r"^(?:#|ℹ) (pass|fail|skipped) (\d+)$", line)
        if node:
            key, number = node.groups()
            result[{"pass": "passed", "fail": "failed"}.get(key, key)] = int(number)
        elif re.search(r"\bin \d+(\.\d+)?s\b", line):
            for number, key in re.findall(r"(\d+) (passed|failed|skipped|errors?)\b", line):
                result["failed" if key.startswith("error") else key] += int(number)
    return result


def failed_tests(output, batch):
    files = set(batch)
    for line in output.splitlines():
        if line.startswith(("FAILED ", "ERROR ")):
            test = line.split(" ", 1)[1].partition(" - ")[0]
            path = test.partition("::")[0].replace("\\", "/")
            if path in files:
                yield {"file": path, "test": test}


def run_lane(folder, name, lane, files, flaky, scale):
    start = time.monotonic()
    directory = folder / name
    directory.mkdir()
    if lane.mode == "per-file":
        batches = [[path] for path in files]
    else:
        # A failing batch cannot say which file is eligible for a retry.
        ordinary = [p for p in files if p not in flaky]
        batches = ([ordinary] if ordinary or not files else []) + [[p] for p in files if p in flaky]

    def attempt(index, suffix=""):
        home = directory / f"{index}{suffix}"
        env = isolated_env(home, lane.env_set, lane.env_unset)
        env["CC_TEST_TIMEOUT_SCALE"] = str(scale)
        log = home / "output.log"
        try:
            return gate_proc.run(lane.argv(batches[index], home), env, log,
                                 lane.timeout_s, lane.memory_mb)
        except OSError as exc:
            with log.open("a", encoding="utf-8") as stream:
                print(exc, file=stream)
            return gate_proc.Result(1, 0, str(exc))

    with ThreadPoolExecutor(max_workers=lane.workers if lane.mode == "per-file" else 1) as pool:
        results = list(pool.map(attempt, range(len(batches))))
    peak = max(r.peak_bytes for r in results)
    retried = []
    failures = []
    totals = Counter()
    log = folder / f"{name}.log"
    with log.open("w", encoding="utf-8") as stream:
        for i, batch in enumerate(batches):
            label = batch[0] if len(batch) == 1 else name
            result = results[i]
            source = directory / str(i) / "output.log"
            if result.exit_code and len(batch) == 1 and label in flaky:
                why = result.reason or result.exit_code
                print(f"{label} failed ({why}), retrying", file=stream)
                print(source.read_text(encoding="utf-8", errors="replace"), file=stream)
                retried.append(label)
                result = results[i] = attempt(i, "-retry")
                outcome = "failed" if result.exit_code else "passed"
                print(f"{label} retry {outcome}", flush=True)
                peak = max(peak, result.peak_bytes)
                source = directory / f"{i}-retry" / "output.log"
            output = source.read_text(encoding="utf-8", errors="replace")
            print(f"{label} exit={result.exit_code} {result.reason}", file=stream)
            print(output, file=stream)
            totals.update(counts(output))
            if result.exit_code:
                tests = list(failed_tests(output, batch)) if lane.mode == "once" else []
                for failure in tests or [{"file": label}]:
                    failures.append(dict(failure, reason=result.reason or "exit",
                                         exit_code=result.exit_code))
                    target = failure.get("test", label)
                    print(f"{target} failed: {result.reason or result.exit_code}", flush=True)
    return dict(exit_code=next((r.exit_code for r in results if r.exit_code), 0),
                passed=totals["passed"], failed=totals["failed"], skipped=totals["skipped"],
                selected=files, retried=retried, failures=failures,
                peak_memory_mb=round(peak / 2**20, 2),
                seconds=round(time.monotonic() - start, 3), log=str(log))


def execute(args, budget, lanes, profiles, flaky):
    if args.profile is not None:
        if args.only is not None:
            raise ValueError("--only requires --lane")
        if args.profile not in profiles:
            raise ValueError(f"unknown profile {args.profile}")
        names = profiles[args.profile]
    else:
        if args.lane not in lanes:
            raise ValueError(f"unknown lane {args.lane}")
        names = [args.lane]
    batches = {k: lanes[k].paths(args.only) for k in names}
    if not math.isfinite(args.scale) or args.scale <= 0:
        raise ValueError("--scale must be positive")
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True,
                                           stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    start = datetime.now(UTC)
    folder = args.runs.resolve() / (start.strftime("%Y%m%dT%H%M%S-") + secrets.token_hex(4))
    folder.mkdir(parents=True)
    lock = folder / "run.lock"
    lock.write_text(str(os.getpid()))
    summary = dict(run_id=folder.name, revision=revision, profile=args.profile,
                   start=start.isoformat(), lanes={}, verdict="fail")
    report = folder / "gate.json"

    def checkpoint():
        pending = folder / "gate.tmp"
        pending.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        pending.replace(report)

    try:
        checkpoint()
        for name in names:
            lane = lanes[name]
            with gate_proc.slots(args.slots, budget, lane.workers, folder.name):
                inputs = f"{len(batches[name])} files" if lane.files else "standalone command"
                print(f"Running {name} ({inputs}) in {folder}", flush=True)
                result = run_lane(folder, name, lane, batches[name], flaky, args.scale)
            summary["lanes"][name] = result
            checkpoint()
            print(f"{name} exit={result['exit_code']} {result['seconds']}s "
                  f"peak={result['peak_memory_mb']} MiB", flush=True)
        if all(not r["exit_code"] for r in summary["lanes"].values()):
            summary["verdict"] = "partial" if args.lane else "pass"
    finally:
        summary["end"] = datetime.now(UTC).isoformat()
        checkpoint()
        lock.unlink()
    verdict = summary["verdict"]
    if verdict == "partial":
        print("PARTIAL: a single lane does not pass the gate")
    print(f"GATE {verdict} {folder}", flush=True)
    return {"pass": 0, "fail": 1, "partial": 3}[verdict]


def prune(runs, keep, older_than, *, now=time.time):
    if keep < 0 or older_than < 0 or not math.isfinite(older_than):
        raise ValueError("expected nonnegative retention values")
    cutoff = now() - older_than * 86400
    candidates = []
    for folder in runs.iterdir():
        if (not re.fullmatch(r"\d{8}T\d{6}-[0-9a-f]{8}", folder.name)
                or folder.is_symlink() or folder.is_junction() or not folder.is_dir()):
            continue
        marker = folder / "gate.json"
        if not marker.is_file() or marker.is_symlink():
            continue
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            if data["run_id"] == folder.name:
                stamp = data["end"] if "end" in data else data["start"]
                candidates.append((datetime.fromisoformat(stamp).timestamp(), folder))
        except (KeyError, ValueError, TypeError):
            continue
    for end, folder in sorted(candidates, reverse=True)[keep:]:
        lock = folder / "run.lock"
        if end >= cutoff or lock.is_symlink():
            continue
        if lock.exists():
            try:
                pid = int(lock.read_text())
            except (ValueError, OSError):
                continue
            if not 0 < pid <= 0x7fffffff or gate_proc.alive(pid):
                continue
        shutil.rmtree(folder)
        print(f"Pruned {folder}")


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    run = commands.add_parser("run")
    mode = run.add_mutually_exclusive_group(required=True)
    mode.add_argument("--profile")
    mode.add_argument("--lane")
    run.add_argument("--only")
    run.add_argument("--runs", type=Path, default=Path(".gate-runs"))
    run.add_argument("--slots", type=Path)
    run.add_argument("--scale", type=float, default=1)
    clean = commands.add_parser("prune")
    clean.add_argument("--runs", type=Path, required=True)
    clean.add_argument("--keep", type=int, required=True)
    clean.add_argument("--older-than", type=float, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prune":
            prune(args.runs, args.keep, args.older_than)
            return 0
        budget, lanes, profiles, flaky = manifest()
        if args.command == "list":
            for name, members in profiles.items():
                print(f"{name}: {', '.join(members)}")
            for name, lane in lanes.items():
                print(f"{name}: {lane.mode}, {lane.workers} workers")
            return 0
        return execute(args, budget, lanes, profiles, flaky)
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
