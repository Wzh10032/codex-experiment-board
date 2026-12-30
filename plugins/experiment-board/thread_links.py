"""Local, per-invocation links between board cards and Codex conversations."""
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path

import board

HOME = board.storage().parent
THREAD = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
PROJECT = re.compile(r"[\w][\w.-]{0,119}")


def valid(tid):
    return isinstance(tid, str) and THREAD.fullmatch(tid) is not None


def task_id(row):
    """Do not conflate two launches of the same project or two reused PIDs."""
    if row.get("manual"):
        raw = row["key"]
        if raw.startswith("manual:") and row.get("end"):
            raw = raw[len("manual:"):].rsplit(":", 1)[0]
        parts = ["manual", raw]
    elif row.get("pid") and row.get("start"):
        parts = ["launch", row["server"], row["project"], row["pid"], row["start"]]
    else:
        parts = ["history", row["server"], row["key"]]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def path_for(base):
    folder = base / ".state"
    path = folder / "thread-links.json"
    for part in (base, folder, path):
        if part.is_symlink() or (part.exists() and part.stat().st_uid != os.getuid()):
            raise ValueError("请检查本机看板关联文件权限。")
    return path


def load(base):
    path = path_for(base)
    if not path.exists():
        return {"links": {}, "launches": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or not isinstance(data.get("links"), dict)
            or not isinstance(data.get("launches"), list)):
        raise ValueError("本机关联记录无法读取。")
    return data


@contextmanager
def edit(base):
    path = path_for(base)
    path.parent.mkdir(exist_ok=True, mode=0o700)
    fd = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load(base)
        yield data
        board.atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def database():
    # Only read the local catalog. Never write to Codex's own database.
    names = [p for p in HOME.glob("state_*.sqlite") if re.fullmatch(r"state_\d+\.sqlite", p.name)
             and not p.is_symlink() and p.is_file() and p.stat().st_uid == os.getuid()]
    if not names:
        raise ValueError("暂时无法读取本机 Codex 对话列表。")
    db = max(names, key=lambda p: int(p.stem.split("_")[-1]))
    return sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.5)


def catalog(base, query="", ids=None):
    """Search user-facing conversation titles, never message bodies or prompts."""
    if ids is not None and not ids:
        return []
    if not isinstance(query, str) or len(query) > 160:
        raise ValueError("请填写对话名称或本机对话链接。")
    query = query.strip()
    match = re.fullmatch(r"codex://threads/([a-f0-9-]+)/?", query, re.I)
    if match:
        query = match.group(1).lower()
    if "://" in query:
        return []
    try:
        with closing(database()) as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            title = "name" if "name" in cols else "title"
            filters = ["source NOT LIKE '{%'"] if "source" in cols else []
            if "agent_path" in cols:
                filters.append("agent_path IS NULL")
            args = []
            if ids is not None:
                filters.append("id IN (" + ",".join("?" for _ in ids) + ")")
                args.extend(ids)
            elif valid(query.lower()):
                filters.append("id=?")
                args.append(query.lower())
            elif query:
                filters.append(f"(instr(lower({title}),lower(?))>0 OR instr(id, lower(?))>0)")
                args.extend([query, query])
            if not filters:
                filters.append("1=1")
            order = " ORDER BY archived,updated_at DESC" + (" LIMIT 40" if ids is None else "")
            results = db.execute(f"SELECT id,{title},cwd,updated_at,archived FROM threads WHERE "
                                 + " AND ".join(filters) + order, args)
            return [dict(id=tid, title=" ".join((name or "未命名对话").split())[:100],
                         project=Path(cwd or "").name, updated=updated, archived=bool(archived))
                    for tid, name, cwd, updated, archived in results if valid(tid)]
    except (sqlite3.Error, OSError) as err:
        raise ValueError("本机对话索引暂不可用，请稍后重试。") from err


def record_launch(base, server, project, pid, started, tid):
    """Called locally by the launching Codex thread, never by the remote job."""
    if (not valid(tid) or not isinstance(server, str) or not board.ALIAS.fullmatch(server) or not isinstance(project, str)
            or not PROJECT.fullmatch(project) or type(pid) is not int or pid <= 0
            or type(started) is not int or started <= 0):
        raise ValueError("请核对发起对话、服务器、实验目录名、主进程号和启动时间。")
    entry = dict(server=server, project=project, pid=pid, start=started, id=tid)
    board.initialize(base)
    with edit(base) as data:
        if entry not in data["launches"]:
            data["launches"].append(entry)


def resolve(data, row):
    key = task_id(row)
    saved = data["links"].get(key)
    if key in data["links"] and (saved is None or saved["source"] == "manual"):
        return saved  # Includes explicit unlinking.
    if row.get("manual") or not row.get("pid") or not row.get("start"):
        return saved
    matches = {r["id"] for r in data["launches"]
               if r["server"] == row["server"] and r["project"] == row["project"]
               and r["pid"] == row["pid"] and abs(row["start"] - r["start"]) <= 120}
    if len(matches) == 1:
        return dict(id=matches.pop(), source="launch")
    return None if matches else saved


def attach(base, rows):
    """Open/switch tabs only reads this small local map and current thread names."""
    for row in rows:
        row.pop("origin", None)
        row["linkKey"] = task_id(row)
    try:
        data = load(base)
        links = [resolve(data, row) for row in rows]
        ids = sorted({item["id"] for item in links if item and valid(item.get("id"))})
        names = {r["id"]: r for r in catalog(base, ids=ids)}
        for row, item in zip(rows, links):
            if item and valid(item.get("id")):
                target = names.get(item["id"])
                if target:
                    row["origin"] = dict(target, source=item.get("source"))
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        # A locked/unsupported local catalog must not prevent the board from loading.
        return


def card(snapshot, key):
    row = next((r for group in ("active", "services", "history") for r in snapshot[group]
                if key == r.get("linkKey")), None)
    if not row or not key:
        raise ValueError("任务已更新，请重新读取共享快照。")
    return row


def bind(base, row, tid):
    if tid != "" and (not valid(tid) or not catalog(base, ids=[tid])):
        raise ValueError("未找到这条本机对话。")
    with edit(base) as data:
        data["links"][task_id(row)] = dict(id=tid, source="manual") if tid else None


def open_thread(row, expected):
    """Only route to this exact card's verified local thread, never a caller-supplied URL."""
    tid = row.get("origin", {}).get("id")
    if not valid(tid) or tid != expected:
        raise ValueError("发起对话已变更或不可用，请同步后重新关联。")
    try:
        command = ["/usr/bin/open"] if sys.platform == "darwin" else ["xdg-open"]
        subprocess.run(command + ["codex://threads/" + tid],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=True)
    except (OSError, subprocess.SubprocessError) as err:
        raise ValueError("无法打开本机对话，请检查桌面应用或更改关联。") from err
