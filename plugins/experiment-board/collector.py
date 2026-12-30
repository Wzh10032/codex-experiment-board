"""Read-only Linux sampler. Sent over SSH to python3 -IB -; no remote install."""
import json
import math
import os
import pwd
import re
import socket
import stat
import subprocess
import time
from collections import defaultdict
from pathlib import Path


OUTPUTS = Path.home() / "outputs"
TOKEN = re.compile(r"[\w][\w.-]{0,119}")


def use_output_folder(folder):
    global OUTPUTS
    OUTPUTS = Path(folder).expanduser().resolve()
    if not OUTPUTS.is_absolute() or OUTPUTS == Path("/"):
        raise ValueError("Invalid output path")


SERVICES = {"server.py", "uvicorn", "gunicorn", "http.server",
            "api_server.py", "web_server.py", "tensorboard", "jupyter-lab"}
PHASES = {"train": "训练", "eval": "评测", "evaluation": "评测", "training": "训练",
          "infer": "推理", "inference": "推理", "smoke": "冒烟测试", "done": "收尾",
          "score": "评分", "generate": "生成", "prepare": "准备", "test": "测试",
          "compare": "对比"}


def command(*args, timeout=6):
    return subprocess.check_output(args, timeout=timeout, text=True, errors="replace",
                                   stderr=subprocess.DEVNULL).splitlines()


def gpu_number(value, maximum=10**7):
    """N/A, permission errors and unsupported counters must not become zeros."""
    if re.fullmatch(r"[0-9]{1,8}", value) and int(value) <= maximum:
        return int(value)
    return None


def gpu_processes(pids):
    """Look up effective IDs for device-listed processes only. No foreign argv."""
    if not pids:
        return {}
    try:
        lines = command("ps", "-ww", "-p", ",".join(map(str, sorted(pids))),
                        "-o", "pid=,euid=,stat=,comm=")
    except (OSError, subprocess.SubprocessError):
        return {}
    found = {}
    for line in lines:
        fields = line.split(None, 3)
        if (len(fields) == 4 and fields[0].isdigit() and fields[1].isdigit()
                and not fields[2].startswith("Z")):
            found[int(fields[0])] = (int(fields[1]), fields[3])
    return found


def gpu_owner(process, executable):
    if not process:
        return "unknown"
    uid, comm = process
    # The host and container may use different PID namespaces. A visible but
    # unrelated process must not inherit a GPU that belongs to a hidden PID.
    name = os.path.basename(executable)
    python = r"python[0-9.]*"
    if (name[:15] != comm[:15] and not (
            re.fullmatch(python, name) and
            (re.fullmatch(python, comm) or comm in ("pt_main_thread", "pt_elastic")))):
        return "unknown"
    return "own" if uid == os.geteuid() else "other"


def gpu_username(uid):
    """Resolve a verified effective UID on the GPU host, without ps truncation."""
    try:
        name = pwd.getpwuid(uid).pw_name
    except (KeyError, OSError, ValueError, OverflowError):
        return None
    return name if re.fullmatch(r"[\w.][\w.@+-]{0,126}\$?", name) else None


GPU_SAMPLES = 10
GPU_INTERVAL = 2
CSV = "--format=csv,noheader,nounits"


def gpu_reading():
    """One driver call measures every card. Keep UUIDs on the host."""
    query = "--query-gpu=index,uuid,name,memory.used,memory.total,utilization.gpu"
    cards = {}
    for line in command("nvidia-smi", query, CSV, timeout=GPU_INTERVAL):
        fields = [part.strip() for part in line.split(",")]
        if len(fields) < 6:
            continue
        index, uuid = gpu_number(fields[0]), fields[1]
        if index is None or not uuid or uuid == "N/A":
            continue
        used, total, util = fields[-3:]
        used, total = gpu_number(used), gpu_number(total) or None
        if total is None or (used is not None and used > total):
            used = None
        cards[uuid] = dict(index=index, used=used, total=total, util=gpu_number(util, 100))
    return cards


def gpu_window():
    """Schedule starts two seconds apart, including driver runtime in each gap."""
    history = defaultdict(list)
    devices = {}
    current = {}
    for n in range(GPU_SAMPLES):
        if n:
            time.sleep(max(0, next_start - time.monotonic()))
        next_start = time.monotonic() + GPU_INTERVAL
        try:
            current = gpu_reading()
        except FileNotFoundError:
            current = {}
            break  # CPU-only hosts do not need to wait for a missing executable.
        except (OSError, subprocess.SubprocessError):
            current = {}
        for uuid, row in current.items():
            history[uuid].append(row)
            devices[row["index"]] = uuid

    result = {}
    for index, uuid in devices.items():
        rows = history[uuid]
        if rows[-1]["index"] != index:
            continue  # A card moved to another slot during the query.
        # Do not infer that a GPU is idle from an old or averaged reading.
        last = current.get(uuid, {})
        total = next((r["total"] for r in reversed(rows) if r["total"]), None)
        used = [r["used"] for r in rows if r["used"] is not None and r["total"] == total]
        util = [r["util"] for r in rows if r["util"] is not None]
        result[uuid] = dict(index=index, total=total,
                            used=sum(used) / len(used) if used else None,
                            util=sum(util) / len(util) if util else None,
                            used_samples=len(used), util_samples=len(util),
                            last_used=last.get("used"), last_util=last.get("util"))
    return result


def quiet_gpu(device):
    # Allow a small driver baseline only with zero utilization and no clients.
    return (device["last_util"] == 0 and device["last_used"] is not None and
            device["last_used"] <= 64 and device["total"] is not None)


def gpu_map():
    """Sample load first, then resolve clients and accounts once at the end."""
    devices = gpu_window()
    if not devices:
        return {}, False, []
    clients = defaultdict(list)
    table_ok = True
    try:
        for line in command("nvidia-smi", "--query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory", CSV):
            uuid, pid, rest = line.split(",", 2)
            name, mib = rest.rsplit(",", 1)
            index = devices[uuid.strip()]["index"]
            clients[index].append((int(pid), name.strip(), gpu_number(mib.strip())))
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        # Preserve measured utilization even if ownership cannot be determined.
        table_ok = False

    # Compute-apps omits graphics clients. Only consult the summary when there
    # is activity with no matching compute client. Never guess from usage alone.
    unmatched = {d["index"] for d in devices.values() if d["index"] not in clients and not quiet_gpu(d)}
    if unmatched:
        pattern = re.compile(r"^\|\s*(\d+)\s+(?:(?:N/A|\d+)\s+(?:N/A|\d+)\s+)?"
                             r"(\d+)\s+(?:C\+G|G|C|M)\s+(.+?)\s+(\d+MiB|N/A)\s*\|")
        try:
            for line in command("nvidia-smi"):
                match = pattern.match(line)
                if match and int(match[1]) in unmatched:
                    clients[int(match[1])].append((int(match[2]), match[3], gpu_number(match[4].split("M")[0])))
        except (OSError, subprocess.SubprocessError):
            pass

    processes_by_pid = gpu_processes({pid for entries in clients.values() for pid, _, _ in entries if pid > 0})
    own = defaultdict(list)
    accounts = {}
    for device in devices.values():
        i = device["index"]
        owners, users = set(), {}
        for pid, name, mib in clients[i]:
            proc = processes_by_pid.get(pid)
            owner = gpu_owner(proc, name)
            owners.add(owner)
            if owner == "unknown":
                continue
            uid = proc[0]
            if uid not in accounts:
                accounts[uid] = gpu_username(uid)
            if accounts[uid]:
                users[accounts[uid]] = owner == "own"
            else:
                owners.add("unknown")
            if owner == "own":
                own[pid].append(dict(index=i, mib=mib, util=device["last_util"]))
        if "own" in owners and "other" in owners:
            device["owner"] = "shared"
        elif "own" in owners:
            device["owner"] = "own"
        elif "other" in owners:
            device["owner"] = "other"
        elif table_ok and not owners and quiet_gpu(device):
            device["owner"] = "idle"
        else:
            device["owner"] = "unknown"
        device["users"] = [dict(name=name, mine=users[name])
                           for name in sorted(users, key=lambda n: (not users[n], n))]
        device["partial"] = not table_ok or "unknown" in owners
    return own, table_ok, sorted(devices.values(), key=lambda d: d["index"])


def rel_project(raw, kind):
    # Only project names and clean output paths. Never emit shell commands or argv.
    directory = OUTPUTS if kind == "outputs" else OUTPUTS.parent / "code"
    prefix = str(directory) + "/"
    if raw.startswith(prefix):
        parts = raw[len(prefix):].split("/")
        if parts and all(TOKEN.fullmatch(p) for p in parts):
            return directory / parts[0]
    return None


def read_link(p):
    try:
        return os.readlink(p)
    except OSError:
        return ""


def entry(proc, comm):
    try:
        args = (proc / "cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return ""
    first = os.path.basename(args[0])
    if TOKEN.fullmatch(first) and (first.endswith((".py", ".sh")) or first in SERVICES):
        return first
    if not re.fullmatch(r"python[0-9.]*|torchrun|pt_elastic|bash|sh|zsh|accelerate", comm):
        return ""
    for i, value in enumerate(args[1:10], 1):
        if value == "-m":
            return args[i + 1] if len(args) > i + 1 and TOKEN.fullmatch(args[i + 1]) else ""
        if value.startswith("-") and re.fullmatch("-[a-zA-Z]*c[a-zA-Z]*", value):
            return ""
        if value.startswith("-"):
            continue
        name = os.path.basename(value)
        return name if TOKEN.fullmatch(name) and name.endswith((".sh", ".py")) else ""
    return ""


def processes(gpus):
    """Use a kernel start time as well as a PID so recycled PIDs don't inherit history."""
    me, uid = os.getpid(), os.geteuid()
    rows = command("ps", "-ww", "-u", str(uid), "-o", "pid=,ppid=,euid=,etimes=,stat=,comm=")
    now = int(time.time())
    result = {}
    for row in rows:
        fields = row.split(None, 5)
        if len(fields) != 6:
            continue
        pid, ppid, owner, age = map(int, fields[:4])
        state, comm = fields[4:]
        if pid == me or owner != uid or state.startswith("Z") or comm in ("ps", "sshd"):
            continue
        proc = Path("/proc", str(pid))
        try:
            if proc.stat().st_uid != uid:
                continue
            tick = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
        except (OSError, IndexError, ValueError):
            continue
        script = entry(proc, comm)
        log, root = "", None
        for fd in ("1", "2"):
            raw = read_link(proc / "fd" / fd)
            folder = rel_project(raw, "outputs")
            if folder:
                root = folder
                if raw.endswith((".log", ".txt", ".out")):
                    log = raw
                    break
        cwd = read_link(proc / "cwd")
        code = rel_project(cwd, "code")
        if not root:
            root = rel_project(cwd, "outputs")
        if not root and code:
            candidate = OUTPUTS / code.name
            if candidate.is_dir() and not candidate.is_symlink():
                root = candidate
        if not (pid in gpus or (script and (root or code))):
            continue
        name = (root or code).name if root or code else script or "GPU"
        result[pid] = dict(pid=pid, ppid=ppid, tick=tick, start=now - age,
                           script=script or "GPU", project=name, root=str(root or ""),
                           log=log, gpus=gpus.get(pid, []))
    return result


def groups(rows):
    # Aggregate torchrun ranks and supervisors, never unrelated invocations of one script.
    by_parent = defaultdict(list)
    for pid, row in rows.items():
        visited = {pid}
        while rows[pid]["ppid"] in rows:
            parent = rows[pid]["ppid"]
            if parent in visited or rows[parent]["project"] != row["project"]:
                break
            visited.add(parent)
            pid = parent
        by_parent[pid].append(row)
    result = []
    for pid, items in by_parent.items():
        leader = rows[pid]
        items.sort(key=lambda r: (not r["gpus"], r["pid"]))
        root = next((r["root"] for r in items if r["root"]), "")
        result.append(dict(key=f"{pid}-{leader['tick']}", project=leader["project"], root=root,
                           start=leader["start"], pid=pid, members=items,
                           service=leader["script"] in SERVICES,
                           cards=sorted({g["index"] for r in items for g in r["gpus"]})))
    return result


def content(path, limit=65536, tail=False):
    """Bound reads. No symlinks, FIFOs, credentials, raw log lines or untrusted paths."""
    try:
        if not rel_project(str(path), "outputs") or path.resolve() != path:
            return b"", 0
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or (not tail and st.st_size > limit):
            return b"", 0
        with path.open("rb") as stream:
            if tail:
                stream.seek(max(0, st.st_size - limit))
            return stream.read(limit), st.st_mtime
    except (OSError, RuntimeError):
        return b"", 0


def decode(raw):
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, RecursionError):
        return {}


def doc(path, limit=65536):
    raw, modified = content(path, limit)
    return decode(raw), modified


def positive(n):
    return type(n) in (float, int) and 0 < n < 1e12 and math.isfinite(n)


def progress(data, phase, when, source, since=None, period=None):
    done = next((data[k] for k in ("processed", "step", "global_step", "completed", "current", "done")
                 if type(data.get(k)) is int), None)
    total = next((data[k] for k in ("total", "total_steps", "max_steps", "total_items")
                  if type(data.get(k)) is int), None)
    if done is None or total is None or not 0 <= done <= total or not 0 < total <= 10**10:
        return {}
    return dict(phase=phase, done=done, total=total, when=int(when), source=source,
                since=int(since) if positive(since) else None,
                period=period if positive(period) else None)


# Only these numeric scalars may leave the host. Raw training rows can contain
# examples, generations, token IDs and private paths.
METRICS = {
    "loss": ("loss", "train_loss", "train/loss"),
    "eval/loss": ("eval_loss", "eval/loss"), "accuracy": ("accuracy", "eval_accuracy"),
    "grad_norm": ("grad_norm", "gradient_norm"), "lr": ("lr", "learning_rate"),
    "reward": ("reward", "reward_mean", "reward/mean", "train/reward"), "kl": ("kl",), "entropy": ("entropy",),
    "seconds": ("seconds",), "rollout_seconds": ("rollout_seconds",),
    "peak_GiB": ("peak_GiB",), "tokens": ("tokens",),
}
RUN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
METRIC_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.-]+){0,3}")
PRIVATE = re.compile(r"(?:password|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)", re.I)
MAX_POINTS = 2048
MIB = 1024 * 1024


def scalar(v):
    return type(v) in (float, int) and -1e100 < v < 1e100


def training_values(row):
    result = {}
    for key, names in METRICS.items():
        for name in names:
            if scalar(row.get(name)):
                result[key] = row[name]
                break
    peaks = row.get("peak_memory_bytes_by_rank")
    if isinstance(peaks, list) and peaks and all(scalar(v) and v >= 0 for v in peaks):
        result["peak_GiB"] = max(peaks) / 2**30
    return {k: float(format(v, ".8g")) for k, v in result.items() if scalar(v)}


def training_row(data, since):
    if data.get("phase", "train") not in ("train", "training"):
        return None
    when = data.get("at", data.get("updated"))
    if positive(when) and when < since - 3:
        return None
    row = data.get("last", data)
    if not isinstance(row, dict):
        return None
    step = data.get("step", data.get("global_step", row.get("step")))
    if type(step) is not int or not 0 <= step <= 10**10 or step != row.get("step", step):
        return None
    values = training_values(row)
    return (step, values) if values else None


class CurveReader:
    """One bounded read budget per host per explicit query."""

    def __init__(self):
        self.remaining = 48 * MIB

    def read(self, path, limit, since, tail=True):
        if self.remaining <= 0:
            return b"", 0, False
        size = min(limit, self.remaining)
        raw, modified = content(path, size, tail)
        self.remaining -= len(raw)
        if not raw or modified < since - 3:
            return b"", 0, False
        return raw, int(modified), len(raw) == size

    def stage(self, root, paths, since):
        rows, sources, when, limited = {}, [], 0, False

        def ingest(path, label, limit, single=False):
            nonlocal when, limited
            raw, stamp, partial = self.read(path, limit, since, not single)
            if not raw:
                return False
            lines = [raw] if single else raw.rsplit(b"\n", MAX_POINTS * 2)
            if len(lines) > MAX_POINTS * 2:
                lines = lines[1:]
                partial = True
            fresh = {}
            for line in lines:
                if not line or len(line) > MIB:
                    continue
                if line.lstrip().startswith(b"{"):
                    item = training_row(decode(line), since)
                else:
                    continue
                if item:
                    step, values = item
                    if fresh and step < next(reversed(fresh)):
                        # The writer started a new sequence or resumed from a checkpoint.
                        fresh = {k: v for k, v in fresh.items() if k < step}
                    fresh[step] = values
            if not fresh:
                return False
            for step, values in fresh.items():
                rows.setdefault(step, {}).update(values)
            when = max(when, stamp)
            sources.append(label)
            limited |= partial
            return True

        for filename in ("training.jsonl", "train.jsonl", "logging.jsonl"):
            if ingest(root / filename, filename, 6 * MIB):
                break
        if not rows:
            logs = list(dict.fromkeys(p for p in paths if p.suffix in (".log", ".out", ".txt")))
            if not logs:
                logs = sorted((root / n for n in os.listdir(root)
                               if re.fullmatch(r"train(?:\.[0-9]{9,20})?\.log", n)), reverse=True)
            for path in logs[:3]:
                if ingest(path, "训练日志", 4 * MIB):
                    break
        ingest(root / "progress.json", "progress.json", 256 * 1024, single=True)
        if not rows:
            return None
        series = defaultdict(list)
        for step in sorted(rows)[-MAX_POINTS:]:
            for key, value in rows[step].items():
                series[key].append([step, value])
        return dict(series=dict(series), when=when, source=" + ".join(sources),
                    limited=limited or len(rows) > MAX_POINTS)

    def reported(self, job, root, unique):
        """Read only explicitly logged scalars from this host and invocation."""
        raw, _, partial = self.read(root / "board_metrics.jsonl", 4 * MIB, job["start"])
        if not raw:
            return {}
        host = socket.gethostname()
        pids = {m["pid"] for m in job.get("members", [])}
        stages = {}
        until = job.get("end", time.time()) + 3
        # Scan backwards to choose the newest run of each name. A checkpoint
        # with the same run_id can recover earlier progress after a restart.
        for line in reversed(raw.splitlines()):
            if len(line) > 8192:
                continue
            data = decode(line)
            name, ident = data.get("name"), data.get("run_id")
            step, stamp, values = data.get("step"), data.get("at"), data.get("metrics")
            if (data.get("board") != 1 or data.get("host") != host or not positive(stamp)
                    or stamp > until or type(step) is not int or not 0 <= step <= 10**10
                    or type(data.get("pid")) is not int or not isinstance(values, dict)
                    or not all(isinstance(k, str) and RUN_NAME.fullmatch(k) and not PRIVATE.search(k)
                               for k in (name, ident))):
                continue
            if name not in stages:
                if (stamp < job["start"] - 3 or len(stages) >= 4
                        or (not unique and data["pid"] not in pids)):
                    continue
                total = data.get("total")
                stages[name] = dict(run_id=ident, when=int(stamp), source="board_metrics.jsonl",
                                    total=total if type(total) is int and step <= total <= 10**10 else None,
                                    step=step, limited=partial, series={})
            stage = stages[name]
            if ident != stage["run_id"]:
                continue
            # Sparse evaluation at an earlier step can arrive after a newer train record.
            stage["step"] = max(stage["step"], step)
            series = stage["series"]
            for key, value in values.items():
                if (len(key) > 64 or not METRIC_NAME.fullmatch(key) or PRIVATE.search(key)
                        or not scalar(value)):
                    continue
                if key not in series and len(series) >= 24:
                    continue
                points = series.setdefault(key, {})
                if len(points) < MAX_POINTS:
                    points.setdefault(step, float(format(value, ".8g")))
                else:
                    stage["limited"] = True
        for stage in stages.values():
            stage["series"] = {k: [[i, v[i]] for i in sorted(v)] for k, v in stage["series"].items()}
        return {k: v for k, v in stages.items() if v["series"]}

    def read_job(self, job, unique=True):
        if job.get("service") or not job["root"]:
            return {}
        root = Path(job["root"])
        if rel_project(str(root), "outputs") != root or root.resolve() != root:
            return {}
        reported = self.reported(job, root, unique)
        if reported or not unique:
            return reported
        paths = [Path(m["log"]) for m in job.get("members", [])
                 if m["log"] and rel_project(m["log"], "outputs") == root]
        curves = {}
        if not job.get("waiting") and (
                "训练" in job.get("phase", "") or "训练" in job.get("progress", {}).get("phase", "")
                or any(p.name.startswith("train") for p in paths) or job.get("end")
                or (root / "training.jsonl").is_file() or (root / "train.jsonl").is_file()):
            stage = self.stage(root, paths, job["start"])
            if stage:
                curves["train"] = stage
        return curves

    def capture(self, job, unique=True):
        # Missing paths or a corrupt training log must not invalidate process status.
        try:
            curves = self.read_job(job, unique)
        except (OSError, RuntimeError, ValueError, OverflowError):
            curves = {}
        job["curves"] = curves
        if not curves or "progress" not in job or job.get("waiting"):
            return
        newest = max(curves.values(), key=lambda s: s["when"])
        if newest.get("source") != "board_metrics.jsonl":
            return
        prior = job["progress"]
        if (newest.get("total") and job["phase"] in ("运行", "训练")
                and (not prior or prior.get("source") == "日志计数")):
            candidate = progress(newest, "训练", newest["when"], newest["source"])
            if candidate:
                job.update(phase="训练", progress=candidate)
        p = job["progress"]
        if (p and p["phase"] == "训练" and p["done"] == newest["step"]
                and not p.get("period")):
            # Report time per optimizer update, even when logging every N steps.
            durations = [v for _, v in newest["series"].get("train/seconds", [])[-20:] if positive(v)]
            if durations:
                p["period"] = sum(durations) / len(durations)


def log_progress(job, phase, since):
    for path in dict.fromkeys(x["log"] for x in job["members"] if x["log"]):
        raw, mtime = content(Path(path), 65536, True)
        if mtime < since - 2:
            continue
        lines = raw.decode(errors="ignore").splitlines()[-90:]
        for line in reversed(lines):
            match = re.search(r"(?:\d{1,3}%\|[^|]*\||\b(?:step|progress)\b\s*[:=]?)\s*(\d{1,10})\s*/\s*(\d{1,10})\b", line, re.I)
            if match:
                return progress(dict(step=int(match[1]), total=int(match[2])), phase, mtime, "日志计数")
    return {}


def observe(job, unique):
    entries = {r["script"] for r in job["members"]}
    phase = ("训练" if "train.py" in entries else "评测" if entries & {"eval.py", "evaluate.py"}
             else "运行")
    job.update(phase=phase, waiting=False, progress={})
    if job["service"] or not job["root"]:
        return
    root = Path(job["root"])
    pids = {m["pid"] for m in job["members"]}
    since = job["start"]
    director, dtime = doc(root / "director.json")
    launch, ltime = doc(root / "launch.json")
    linked = any(type(launch.get(k)) is int and launch[k] in pids for k in ("supervisor", "pid")) and ltime >= since - 3
    directed = type(director.get("pid")) is int and director["pid"] in pids and dtime >= since - 3
    if linked:
        job["waiting"] = launch.get("state") in ("waiting_idle", "queued", "waiting")
        phase = PHASES.get(str(launch.get("mode")), phase)
        if positive(launch.get("started")):
            since = max(since, int(launch["started"]))
    if directed:
        job["waiting"] = director.get("state") == "queued"
        stage = str(director.get("stage"))
        phase = PHASES.get(stage, phase)
        since = max(since, int(dtime))
    job["phase"] = phase
    if job["waiting"] or job["progress"]:
        return
    if unique or linked or directed:
        for filename in ("progress.json", "status.json"):
            data, when = doc(root / filename, 256 * 1024)
            if when < since - 3:
                continue
            label = PHASES.get(str(data.get("phase", data.get("stage"))), phase)
            start, period = None, None
            if label == "训练" and isinstance(data.get("counts"), dict):
                secs, step = data["counts"].get("train_seconds"), data.get("step")
                if positive(secs) and positive(step):
                    period = secs / step
            job["progress"] = progress(data, label, when, filename, start, period)
            if job["progress"]:
                return
    job["progress"] = log_progress(job, phase, since)


def receipt(root, since, pid=None):
    """Do not promote a stage-level completion to a successful pipeline exit."""
    for filename in ("director.json", "launch.json", "exit.json", "complete.json"):
        data, t = doc(root / filename)
        if not data or t < since:
            continue
        if pid and (data.get("supervisor") or data.get("pid")) not in (pid, None):
            continue
        rc = data.get("exit_code")
        if type(rc) is int or data.get("complete") is True or data.get("state") in ("failed", "paused"):
            status = ("暂停" if data.get("state") == "paused" else "异常" if rc or data.get("state") == "failed" else "完成")
            start = data.get("started") or data.get("start")
            return dict(end=int(t), status=status, start=int(start) if positive(start) and start <= t else None,
                        proof=filename, rc=rc if type(rc) is int else None)
    return None


def sample(outputs, previous):
    use_output_folder(outputs)
    cards, gpu_ok, devices = gpu_map()
    jobs = groups(processes(cards))
    reader = CurveReader()
    for job in jobs:
        unique = sum(other["root"] == job["root"] for other in jobs) == 1
        observe(job, unique)
        reader.capture(job, unique)
    live = {j["key"] for j in jobs}
    busy = {j["root"] for j in jobs}
    ended = {}
    for old in previous:
        root = old["root"]
        if (old["key"] not in live and root not in busy and root and
                str(rel_project(root, "outputs")) == root):
            proof = receipt(Path(root), old["start"] - 2, old["pid"])
            if proof and not old.get("service"):
                result = dict(root=root, start=old["start"], end=proof["end"])
                reader.capture(result)
                proof["curves"] = result["curves"]
            ended[old["key"]] = proof
    recent = []
    return dict(host=socket.gethostname(), uid=os.geteuid(), stamp=int(time.time()),
                gpu_ok=gpu_ok, devices=devices, jobs=jobs, ended=ended, recent=recent)
