"""Record one confirmed background launch on this computer. Does not contact servers."""
import argparse
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board
import thread_links

BASE = board.storage()


def main():
    parser = argparse.ArgumentParser(description="在本机记录当前 Codex 对话刚启动的后台任务。")
    parser.add_argument("--server", required=True, help="看板中配置的 SSH 别名")
    parser.add_argument("--project", required=True, help="输出目录下的一级实验目录名")
    parser.add_argument("--pid", required=True, type=int, help="任务主进程 PID")
    parser.add_argument("--start", type=int, help="实际启动时间，Unix 秒，默认取当前时间")
    args = parser.parse_args()
    thread = os.environ.get("CODEX_THREAD_ID")
    if not thread_links.valid(thread):
        parser.exit(1, "当前环境没有 Codex 发起对话 ID，可在看板里手动关联。\n")
    try:
        thread_links.record_launch(BASE, args.server, args.project, args.pid,
                                   args.start if args.start is not None else int(time.time()), thread)
    except (ValueError, OSError) as err:
        parser.exit(1, f"记录失败 · {err}\n")
    print("已在本机记录发起对话，下次手动查询时按服务器、项目、主进程和启动时间关联。")


if __name__ == "__main__":
    main()
