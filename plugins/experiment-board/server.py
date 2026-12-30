"""Local MCP App. Only the app-only board_query action contacts configured SSH hosts."""
import base64
import fcntl
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Under python -I load the sampler shipped with this plugin, never Python from the data directory.
sys.path.insert(0, str(HERE))
import board
import thread_links

BASE = board.storage()
URI = "ui://experiment-board/v1/board.html"
MIME = "text/html;profile=mcp-app"
ICON = {"src": "data:image/svg+xml;base64," + base64.b64encode(
    (HERE / "assets/board.svg").read_bytes()).decode(), "mimeType": "image/svg+xml"}
VERSION = "1.1.0"
RESOURCES = {URI: {"name": "实验看板", "uri": URI, "mimeType": MIME, "icons": [ICON]}}


def load_panel():
    # An installed version can disappear on update while its stdio session is still live.
    page = (HERE / "panel.html").read_text(encoding="utf-8")
    tag = '<script src="./panel.js"></script>'
    if page.count(tag) != 1:
        raise ValueError("缺少面板脚本入口")
    return page.replace(tag, "<script>\n" + (HERE / "panel.js").read_text(encoding="utf-8") + "\n</script>")


PANEL = load_panel()


def tool(name, title, desc, fields=None, required=None, render=False):
    meta = {"ui": {"visibility": ["app"]}}
    if render:
        meta["ui"] = {"resourceUri": URI, "visibility": ["app", "model"]}
        meta["openai/ui"] = {"entrypoints": [{"type": "thread"}]}
        meta["openai/outputTemplate"] = URI
    readonly = name not in ("board_configure", "board_add", "board_archive", "board_query", "board_set_thread", "board_open_thread")
    return {"name": name, "title": title, "description": desc, "icons": [ICON],
            "inputSchema": {"type": "object", "properties": fields or {},
                            "required": required or [], "additionalProperties": False},
            "annotations": {"title": title, "readOnlyHint": readonly, "destructiveHint": False,
                            "openWorldHint": name == "board_query", "idempotentHint": readonly},
            "_meta": meta}


THREAD_FIELDS = {"key": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                 "threadId": {"type": "string", "maxLength": 36}}
TOOLS = [
    tool("show_board", "实验看板", "打开实验看板的上次快照。只有用户点击面板内的「立即查询」才连接已配置的服务器。", render=True),
    tool("board_configure", "保存服务器设置", "仅在本机保存已确认的 SSH 别名与远程输出路径，不建立连接。",
         {"servers": {"type": "array", "maxItems": 8, "items": {
             "type": "object", "additionalProperties": False, "required": ["alias", "outputs"],
             "properties": {"alias": {"type": "string", "maxLength": 63},
                            "outputs": {"type": "string", "maxLength": 300}}}}}, ["servers"]),
    tool("board_snapshot", "读取上次快照", "仅从本机读取实验状态和备忘。"),
    tool("board_curves", "读取训练曲线", "仅从共享快照读取指定实验的数值指标。",
         {"key": {"type": "string", "maxLength": 480}}, ["key"]),
    tool("board_threads", "查找本机对话", "从本机对话列表按标题或链接查找。",
         {"query": {"type": "string", "maxLength": 160}}),
    tool("board_set_thread", "关联发起对话", "为这一次任务设置或解除本机对话关联。",
         THREAD_FIELDS, ["key", "threadId"]),
    tool("board_open_thread", "打开发起对话", "只在用户操作任务卡片时，打开该任务已关联的本机 Codex 对话。",
         THREAD_FIELDS, ["key", "threadId"]),
    tool("board_query", "立即查询", "仅供面板按钮调用。通过 SSH 只读连接已配置的服务器，每隔 2 秒采样一次 GPU 负载，共 10 次。最后核实占用账号、读取本人实验并更新本机快照。"),
    tool("board_add", "补充实验", "向本机实验看板添加手动任务，不执行任务。",
         {"name": {"type": "string", "maxLength": 64}, "place": {"type": "string", "maxLength": 63},
          "minutes": {"type": "integer", "minimum": 0, "maximum": 525600},
          "note": {"type": "string", "maxLength": 100}}, ["name"]),
    tool("board_archive", "归档手动任务", "仅为手动备忘标记完成或异常，不操作进程。",
         {"key": {"type": "string", "maxLength": 480},
          "status": {"type": "string", "enum": ["done", "issue"]}}, ["key", "status"])
]


def title(name):
    return name.replace("_", " ")


def local_file(relative):
    path = BASE / relative
    if path.resolve() != BASE.resolve() / relative or not path.is_file() or path.stat().st_uid != os.getuid():
        raise ValueError("无法读取本机快照，请检查数据目录权限。")
    return path


def read_notes():
    txt = local_file("手动补充.txt")
    if txt.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("手动补充文件较大，请先整理后再试。")
    return txt.read_text(encoding="utf-8").splitlines(keepends=True)


def parse_line(raw, saved, now):
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    closed = re.match(r"^\[([!xX])\]\s*", line)
    fields = [v.strip() for v in re.sub(r"^\[[ xX!]\]\s*", "", line).split("|")]
    if len(fields) > 5 or not fields[0] or any(len(x) > 150 for x in fields):
        raise ValueError()
    name, place, start, budget, note = fields + [""] * (5 - len(fields))
    key = "|".join((name, place, start))
    orig = saved.get(key, {})
    begin = int(datetime.strptime(start, "%Y-%m-%d %H:%M").timestamp()) if start else orig.get("start", now)
    m = re.fullmatch(r"(?:(\d{1,5})h)?(?:(\d{1,6})m)?", budget.lower().replace(" ", ""))
    if not m:
        raise ValueError()
    duration = int(m[1] or 0) * 3600 + int(m[2] or 0) * 60
    return dict(key=key, project=name, title=name, server=place or "手动", start=begin, duration=duration,
                note=note, manual=True, closed=bool(closed), status="异常" if closed and closed[1] == "!" else "完成")


def notes(saved, now):
    rows, bad = [], []
    keys = set()
    for idx, raw in enumerate(read_notes()):
        try:
            obj = parse_line(raw, saved, now)
            if obj is None:
                continue
            if obj["key"] in keys:
                raise ValueError()
            obj["idx"] = idx
            keys.add(obj["key"])
            rows.append(obj)
        except (ValueError, OverflowError):
            bad.append(idx + 1)
    return rows, bad


def trend(row):
    """Keep large arrays out of the opening response, especially the history tab."""
    curves = row.get("curves")
    if not curves:
        return {} if "curves" in row else None
    name = max(curves, key=lambda k: curves[k]["when"])
    stage = curves[name]
    series = stage["series"]
    loss = next((k for k in ("train/loss", "loss", "train_loss", "loss/total")
                 if k in series), None)
    reward = next((k for k in ("reward/mean", "train/reward", "reward", "reward_mean", "rewards/mean")
                   if k in series), None)
    main = [key for key in (loss, reward) if key] or [next(iter(series))]
    return dict(stage=name, when=stage["when"], keys=main, count=len(series),
                points=[series[k][-1] for k in main])


def local_curves(key):
    if not isinstance(key, str) or not 0 < len(key) <= 480:
        raise ValueError("请选择要查看的实验。")
    state = json.loads(local_file(".state/state.json").read_text(encoding="utf-8"))
    # The key only indexes the local snapshot. Never use it as a filesystem path.
    row = state["history"].get(key)
    if not row:
        row = next((job for n, host in state["hosts"].items() for job in host["jobs"]
                    if n + "-" + job["key"] == key), None)
    if not row or not row.get("curves"):
        raise ValueError("本机暂无这次训练的指标，请重新读取共享快照。")
    return {"isError": False, "content": [{"type": "text", "text": "已读取本机曲线。"}],
            "_meta": {"curves": row["curves"]}}


def snapshot():
    board.initialize(BASE)
    state = json.loads(local_file(".state/state.json").read_text(encoding="utf-8"))
    now = int(time.time())
    active, services, servers = [], [], []
    for number, h in state["hosts"].items():
        servers.append(board.server_summary(number, h, include_users=True))
        for j in h["jobs"]:
            members = [dict(pid=m["pid"], script=m["script"], log=m["log"], gpus=m["gpus"]) for m in j["members"]]
            row = {k: j[k] for k in ("project", "pid", "seen", "phase", "waiting", "start", "root", "cards", "progress")}
            row.update(key=number + "-" + j["key"], title=title(j["project"]), server=number,
                       offline=bool(h["error"] or j.get("missing")), gpuOK=h.get("gpu_ok", False),
                       members=members, service=j["service"], trend=trend(j))
            (services if j["service"] else active).append(row)
    history = []
    for ident, entry in state["history"].items():
        manual = entry.get("proof") == "手动标记"
        name = entry["project"]
        brief = {k: v for k, v in entry.items() if k != "curves"}
        history.append(dict(brief, key=ident, manual=manual, trend=trend(entry),
                            title=name if manual else title(name)))
    manual, invalid = notes(state.get("manual", {}), now)
    for m in manual:
        if not m["closed"]:
            active.append(m)
        elif not state.get("manual", {}).get(m["key"], {}).get("closed"):
            history.append(dict(m, end=None, proof="本机标记，待归档", root=""))
    history.sort(key=lambda h: h.get("end") or now, reverse=True)
    thread_links.attach(BASE, active + services + history[:500])
    return dict(stamp=state.get("stamp", 0), mode="manual", servers=servers, settings=state.get("settings", []),
                active=active, services=services, history=history[:500], totalHistory=len(history), invalid=invalid)


def field(value, limit):
    if (not isinstance(value, str) or len(value) > limit or any(c in value for c in "|\r\n")
            or not value.isprintable()):
        raise ValueError("请填写单行文字，不要包含竖线或换行。")
    return value.strip()


def change(action, args):
    # Only the local manual list can be edited. Serialize competing tabs and reject stale edits.
    target = local_file("手动补充.txt")
    with target.open("rb") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        before = os.fstat(f.fileno())
        lines = read_notes()
        now = int(time.time())
        rows, bad = notes({}, now)
        if bad:
            raise ValueError("手动补充第 " + "、".join(map(str, bad)) + " 行格式异常，请先修正。")
        if action == "board_add":
            name = field(args.get("name"), 64)
            place = field(args.get("place", ""), 63) or "本机"
            note = field(args.get("note", ""), 100)
            minutes = args.get("minutes", 0)
            if not name or name.startswith(("#", "[")) or type(minutes) is not int or not 0 <= minutes <= 525600:
                raise ValueError("请检查任务名和预计时长。")
            start = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")
            if any(r["project"] == name and r["server"] == place and
                   (not r["closed"] or r["key"].endswith("|" + start)) for r in rows):
                raise ValueError("已有同名任务，请换个名字。")
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.append(" | ".join((name, place, start, f"{minutes}m" if minutes else "", note)) + "\n")
        else:
            key, status = args.get("key"), args.get("status")
            row = next((r for r in rows if r["key"] == key and not r["closed"]), None)
            if not row or status not in ("done", "issue") or row["start"] > now:
                raise ValueError("任务已变更或尚未开始，请重新同步。")
            idx = row["idx"]
            lines[idx] = ("[x] " if status == "done" else "[!] ") + re.sub(r"^\s*\[ \]\s*", "", lines[idx])
        with tempfile.NamedTemporaryFile("w", dir=BASE, encoding="utf-8", delete=False) as tmp:
            tmp.writelines(lines)
        after = target.stat()
        if (before.st_ino, before.st_mtime_ns) != (after.st_ino, after.st_mtime_ns):
            Path(tmp.name).unlink()
            raise ValueError("其他窗口刚更新了任务，请同步后重试。")
        os.replace(tmp.name, target)


def data_tool(name, args):
    definition = next((t for t in TOOLS if t["name"] == name), None)
    if not definition or not isinstance(args, dict) or set(args) - definition["inputSchema"]["properties"].keys():
        return {"isError": True, "content": [{"type": "text", "text": "未知操作或参数。"}]}
    try:
        board.initialize(BASE)
        if name == "board_configure":
            if not isinstance(args.get("servers"), list):
                raise ValueError("缺少服务器配置。")
            board.update(BASE, settings=args["servers"])
        if name == "board_curves":
            return local_curves(args.get("key"))
        if name == "board_threads":
            matches = thread_links.catalog(BASE, args.get("query", ""))
            return {"isError": False, "content": [{"type": "text", "text": "已查找本机对话。"}],
                    "_meta": {"threads": matches}}
        if name in ("board_open_thread", "board_set_thread"):
            row = thread_links.card(snapshot(), args.get("key"))
            if name == "board_open_thread":
                thread_links.open_thread(row, args.get("threadId"))
                return {"isError": False, "content": [{"type": "text", "text": "已请求打开发起对话。"}]}
            thread_links.bind(BASE, row, args.get("threadId"))
        if name == "board_query":
            board.update(BASE, query=True)
        elif name in ("board_add", "board_archive"):
            board.update(BASE, edit=lambda: change(name, args))
        data = snapshot()
        # Private details, paths, and manual notes stay in app-only metadata.
        return {"isError": False, "content": [{"type": "text", "text": "实验看板已同步。"}],
                "_meta": {"board": data}}
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as err:
        message = "无法更新看板，请检查本机快照与目录权限。"
        if type(err) is ValueError and str(err):
            message = str(err)
        return {"isError": True, "content": [{"type": "text", "text": message}]}


def dispatch(method, params):
    if method == "initialize":
        protocol = params.get("protocolVersion")
        if protocol not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"):
            protocol = "2025-11-25"
        return {"protocolVersion": protocol, "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "experiment-board", "title": "实验看板", "version": VERSION, "icons": [ICON]}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return data_tool(params.get("name"), params.get("arguments", {}))
    if method == "resources/list":
        return {"resources": list(RESOURCES.values())}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        uri = params.get("uri")
        if uri not in RESOURCES:
            raise ValueError()
        return {"contents": [{"uri": uri, "mimeType": MIME, "text": PANEL, "_meta": {
            "ui": {"prefersBorder": False, "csp": {"connectDomains": [], "resourceDomains": []}},
            "openai/ui": {"availableDisplayModes": ["inline", "fullscreen"], "preferredDisplayMode": "fullscreen"}
        }}]}
    raise LookupError()


def main():
    for raw in sys.stdin.buffer:
        ident = None
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise ValueError()
            if "id" not in obj:
                continue
            ident = obj["id"]
            result = dispatch(obj["method"], obj.get("params", {}))
            response = {"result": result}
        except LookupError:
            response = {"error": {"code": -32601, "message": "Method not found"}}
        except (ValueError, TypeError, AttributeError):
            response = {"error": {"code": -32602, "message": "Invalid request"}}
        except Exception:
            response = {"error": {"code": -32603, "message": "Local application error"}}
        print(json.dumps(dict(response, id=ident, jsonrpc="2.0"), ensure_ascii=True, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
