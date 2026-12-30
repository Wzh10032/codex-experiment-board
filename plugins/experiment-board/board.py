"""One on-demand query of configured SSH aliases, with local snapshot and history storage."""
import fcntl
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from concurrent.futures import ThreadPoolExecutor

HERE = Path(__file__).resolve().parent
# Pin the sampler for this process, just like the imported Python modules.
SAMPLER = (HERE / "collector.py").read_text(encoding="utf-8")
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
MANUAL_HELP = "# 名称 | 位置 | 开始时间（本机时间） | 预计总时长 | 备注\n"


def servers(value):
    """Accept a plain SSH host alias and a data path, never a shell command."""
    if not isinstance(value, list) or len(value) > 8:
        raise ValueError("最多可添加 8 台服务器。")
    result = {}
    for item in value:
        if not isinstance(item, dict) or set(item) != {"alias", "outputs"}:
            raise ValueError("每台服务器需要 SSH 别名和输出目录。")
        host, path = item["alias"], item["outputs"]
        if not isinstance(host, str) or not ALIAS.fullmatch(host):
            raise ValueError("请使用 SSH 配置中的主机别名，勿填写账号、端口或命令。")
        if host.lower() in {s.lower() for s in result}:
            raise ValueError("SSH 别名不能重复。")
        if (not isinstance(path, str) or len(path) > 300 or not re.fullmatch(r"~?/[\w./-]+", path)
                or ".." in path.split("/") or not path.strip("~/.")):
            raise ValueError("输出目录应为远端绝对路径或以 ~/ 开头，例如 ~/outputs。")
        result[host] = path.rstrip("/")
    return result


def storage():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    return home / "experiment-board"


def initialize(base):
    """Create an empty board on first open, without running any collector."""
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not (base / ".state/state.json").exists() or not (base / "手动补充.txt").exists():
        update(base)


def atomic(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(value)
    os.replace(f.name, path)


def load(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"hosts": {}, "history": {}, "manual": {}}


def probe(host, outputs, previous):
    ssh = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes",
           "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "ConnectionAttempts=1",
           "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=yes", "-o", "ForwardAgent=no",
           "-o", "UpdateHostKeys=no", "-o", "PermitLocalCommand=no", "-o", "RemoteCommand=none",
           "--", host, "python3", "-IB", "-"]
    # Send only observed remote identifiers, never the contents of the manual file.
    args = [{k: item[k] for k in ("root", "key", "pid", "start")} for item in previous]
    payload = json.dumps([outputs, args], ensure_ascii=True)
    source = SAMPLER + f"\nprint(json.dumps(sample(*json.loads({payload!r})), allow_nan=False))\n"
    try:
        proc = subprocess.run(ssh, input=source, encoding="utf-8", errors="replace",
                              capture_output=True, timeout=45)
    except subprocess.TimeoutExpired:
        return None, "SSH 超时"
    except OSError:
        return None, "无法启动 SSH"
    if proc.returncode == 0:
        try:
            snap = json.loads(proc.stdout)
            if not isinstance(snap["host"], str) or type(snap["uid"]) is not int:
                raise ValueError()
            if not isinstance(snap["jobs"], list) or not isinstance(snap["stamp"], int):
                raise ValueError()
            return snap, ""
        except (ValueError, KeyError, TypeError):
            return None, "采样数据无效"
    if proc.returncode != 255:
        return None, "采集器运行失败"
    if "Permission denied" in proc.stderr or "Host key" in proc.stderr or "IDENTIFICATION HAS CHANGED" in proc.stderr:
        return None, "SSH 身份验证失败"
    reason = next((msg for term, msg in [
        ("closed", "连接被关闭"), ("reset", "连接被重置"), ("timed out", "连接超时"),
        ("resolve hostname", "域名解析失败"), ("unreachable", "网络不可达"),
        ("refused", "连接被拒绝")] if term in proc.stderr.lower()), "连接失败")
    return None, "SSH " + reason


def forecast(job, old, now):
    p = job["progress"]
    if not p:
        return
    job["phase"] = p["phase"]
    prior = (old or {}).get("progress", {})
    points = []
    if (p["phase"], p["total"]) == (prior.get("phase"), prior.get("total")):
        if p["done"] >= prior["done"] and p["when"] >= prior["when"]:
            points = list(prior.get("points", []))
            if points and p["when"] - points[-1][1] > 3600:
                points = []
    if not points or (p["done"] > points[-1][0] and p["when"] > points[-1][1]):
        points.append([p["done"], p["when"]])
    p["points"] = points = points[-16:]
    d, t = points[0]
    seconds = p.get("period")
    basis = "近期训练步耗时" if p["source"].endswith(".jsonl") else "训练记录的平均步耗时"
    if p.get("since") and p["when"] > p["since"] and p["done"] >= 3 and not seconds:
        seconds = (p["when"] - p["since"]) / p["done"]
        basis = "当前阶段的平均速度"
    if len(points) >= 2 and points[-1][1] - t >= (600 if seconds else 60):
        seconds = (points[-1][1] - t) / (points[-1][0] - d)
        basis = "最近 %d 分钟的进度变化" % round((points[-1][1] - t) / 60)
    last = points[-1][1]
    if p["done"] == p["total"]:
        p["note"] = "计数已满，待回执"
    elif last > now + 30:
        p["note"] = "时间戳异常"
    elif now - last > max(900, 6 * (seconds or 0)):
        p["note"] = "进度已 " + str((now - last) // 60) + " 分钟" + " 未变"
    elif seconds and seconds > 0:
        remaining = (p["total"] - p["done"]) * seconds
        if 0 < remaining < 366 * 86400:
            p["finish"] = round(last + remaining)
            p["basis"] = basis
            if p["finish"] <= now:
                p.pop("finish")
                p["note"] = "等待新进度"
    else:
        p["note"] = "估时采样中"


def retain_curves(current, previous):
    """Carry observed stages through evaluation, log rotation and exit."""
    if not previous.get("curves") or previous.get("root") != current.get("root"):
        return
    series = current.setdefault("curves", {})
    for name, old in previous["curves"].items():
        if name not in series:
            series[name] = old
            continue
        latest = series[name]
        # Some older training loops only overwrite progress.json. Accumulate the
        # actual points seen on clicks, never interpolate the missing updates.
        if latest["source"] == "progress.json" and not old.get("run_id"):
            for metric, points in latest["series"].items():
                earlier = old["series"].get(metric, [])
                if earlier and earlier[-1][0] <= points[0][0]:
                    points[:0] = [p for p in earlier if p[0] < points[0][0]][-2047:]


def remember(state, number, item):
    key = f"{number}:{item['root']}:{item['end']}"
    prior = state["history"].get(key, {})
    # Independent workers in one output directory may disappear in the same query.
    if (item.get("pid") and prior.get("pid") and
            (item["pid"], item.get("start")) != (prior["pid"], prior.get("start"))):
        key += f":{item['pid']}:{item.get('start')}"
        prior = state["history"].get(key, {})
    entry = {**item, **prior, "server": number}
    # An exit receipt may have been indexed first, without the launch identity.
    if item.get("pid") and item.get("start") and not prior.get("pid"):
        entry.update(pid=item["pid"], start=item["start"])
    if item.get("curves") and not prior.get("curves"):
        entry["curves"] = item["curves"]
    state["history"][key] = entry


def merge(state, number, snap, error):
    host = state["hosts"].setdefault(number, {"jobs": [], "stamp": 0})
    host["error"] = error
    if snap is None:
        return
    old = {job["key"]: job for job in host["jobs"]}
    now = snap["stamp"]
    for job in snap["jobs"]:
        earlier = old.pop(job["key"], None)
        if earlier:
            job["start"] = earlier["start"]
            retain_curves(job, earlier)
        forecast(job, earlier, now)
        job["seen"] = now
    for item in snap["recent"]:
        remember(state, number, item)
    for key, missing in old.items():
        proof = snap["ended"].get(key)
        if not proof and not missing.get("missing"):
            missing["missing"] = now
            snap["jobs"].append(missing)
            continue
        record = dict(project=missing["project"], root=missing["root"] or key,
                      end=missing.get("missing", now), status="退出待核实",
                      proof="未见终态回执", rc=None, last_seen=missing["seen"], pid=missing["pid"])
        if proof:
            record.update(proof)
        record["start"] = missing["start"]
        retain_curves(record, missing)
        remember(state, number, record)
    host.update(stamp=now, jobs=snap["jobs"], gpu_ok=snap["gpu_ok"],
                devices=device_summary(snap.get("devices"), include_users=True), device_stamp=now)


def parse_manual(state, text, now):
    current, errors = {}, []
    for line_no, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        closed = re.match(r"^\[([xX!])\]\s*", line)
        line = re.sub(r"^\[[xX! ]\]\s*", "", line)
        fields = [x.strip() for x in line.split("|")]
        try:
            name, location, start, budget, note = fields + [""] * (5 - len(fields))
            if not name or any(len(s) > 150 for s in fields):
                raise ValueError()
            key = "|".join((name, location, start))
            if key in current:
                raise ValueError()
            first = state["manual"].get(key, {}).get("start", now)
            if start:
                first = int(datetime.strptime(start, "%Y-%m-%d %H:%M").timestamp())
            duration = 0
            if budget:
                m = re.fullmatch(r"(?:(\d{1,5})h)?(?:(\d{1,6})m)?", budget.lower().replace(" ", ""))
                if not m or not any(m.groups()):
                    raise ValueError()
                duration = int(m[1] or 0) * 3600 + int(m[2] or 0) * 60
            row = dict(project=name, server=location or "手动", start=first, duration=duration, note=note)
            if closed:
                if first > now:
                    raise ValueError()
                row["closed"] = state["manual"].get(key, {}).get("closed", now)
                state["history"]["manual:" + key + ":" + str(row["closed"])] = dict(
                    **row, end=row["closed"], status="异常" if closed[1] == "!" else "完成",
                    proof="手动标记", rc=None, root="")
            current[key] = row
        except (ValueError, OverflowError):
            errors.append(str(line_no))
    state.update(manual=current, invalid=errors)


def configure(state, settings):
    new = servers(settings)
    # Don't reuse previous paths or PIDs when the user changes a target.
    old = servers(state.get("settings", []))
    state["hosts"] = {k: v for k, v in state["hosts"].items()
                      if k in new and new[k] == old.get(k)}
    state["settings"] = [dict(alias=k, outputs=v) for k, v in new.items()]
    state["stamp"] = max((h["stamp"] for h in state["hosts"].values()), default=0)


def collect(state):
    targets = servers(state.get("settings", []))
    if not targets:
        raise ValueError("请先添加 SSH 服务器。")
    with ThreadPoolExecutor(max_workers=4) as pool:
        checks = {host: pool.submit(probe, host, path, state["hosts"].get(host, {}).get("jobs", []))
                  for host, path in targets.items()}
        for host, check in checks.items():
            snap, error = check.result()
            if snap:
                identity = [snap["host"], snap["uid"]]
                old = state["hosts"].get(host, {})
                if old.get("identity", identity) != identity:
                    state["hosts"].pop(host, None)
                    snap["ended"] = {}
                merge(state, host, snap, error)
                state["hosts"][host]["identity"] = identity
            else:
                merge(state, host, None, error)
    state["stamp"] = max((h["stamp"] for h in state["hosts"].values()), default=0)


def device_summary(devices, *, include_users=False):
    """Keep account names only in the private snapshot and app, not in file previews."""
    if not isinstance(devices, list):
        return None
    result = []
    for d in devices:
        if not isinstance(d, dict) or type(d.get("index")) is not int or not 0 <= d["index"] < 128:
            continue
        owner = d.get("owner")
        if owner not in ("own", "other", "shared", "idle"):
            owner = "unknown"
        row = dict(index=d["index"], owner=owner, partial=d.get("partial") is True)
        for field in ("used", "total", "util", "last_used", "last_util"):
            value = d.get(field)
            limit = 100 if field.endswith("util") else 10**7
            types = (int, float) if field in ("used", "util") else (int,)
            row[field] = value if type(value) in types and 0 <= value <= limit else None
        # Absence of counts identifies a single reading from an older version.
        for field in ("used_samples", "util_samples"):
            count = d.get(field)
            if type(count) is int and 0 <= count <= 10:
                row[field] = count
        if include_users and owner in ("own", "other", "shared") and isinstance(d.get("users"), list):
            row["users"] = [dict(name=u["name"], mine=u.get("mine") is True) for u in d["users"]
                            if isinstance(u, dict) and isinstance(u.get("name"), str)
                            and re.fullmatch(r"[\w.][\w.@+-]{0,126}\$?", u["name"])]
        result.append(row)
    return result


def server_summary(number, host, *, include_users=False):
    # Older open panels can write an earlier snapshot format. Do not combine
    # their new task list with stale metrics from a different query.
    current = not host.get("error") and host.get("device_stamp") == host["stamp"]
    return dict(id=number, stamp=host["stamp"], error=host["error"], gpuOK=host.get("gpu_ok", False),
                devices=device_summary(host.get("devices"), include_users=include_users) if current else None)


def update(base, *, query=False, edit=None, settings=None):
    """One writer per board. A busy tab must not queue another SSH round."""
    data = base / ".state"
    state_path = data / "state.json"
    notes = base / "手动补充.txt"
    lock_path = data / "refresh.lock"
    if not base.is_dir() or base.resolve() != base or base.stat().st_uid != os.getuid():
        raise ValueError("无法访问实验看板目录。")
    for path in (data, state_path, notes, lock_path):
        if path.is_symlink() or (path.exists() and path.stat().st_uid != os.getuid()):
            raise ValueError("请检查本机看板文件路径及权限。")
    data.mkdir(mode=0o700, exist_ok=True)
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("另一窗口正在更新看板，请稍后再试。") from None
        state = load(state_path)
        if not notes.exists():
            atomic(notes, MANUAL_HELP)
        if settings is not None:
            configure(state, settings)
        if query:
            collect(state)
        if edit is not None:
            edit()
        now = int(time.time())
        parse_manual(state, notes.read_text(encoding="utf-8"), now)
        state["mode"] = "manual"
        atomic(state_path, json.dumps(state, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
