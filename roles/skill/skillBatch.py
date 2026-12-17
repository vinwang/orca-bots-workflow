"""Skill 定时批次：只跳过已明确核完且没有变化的输入。"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


cursor = Path(__file__).with_name("skillCursor-{{itemUid}}.json")
bot = "{{skillBot}}"


def read(*args):
    reply = subprocess.run(
        ["{{cli}}", "bot", "item", *args, "--environment", "local", "--json"],
        capture_output=True, timeout=15, check=True,
    )
    data = json.loads(reply.stdout)
    if not data.get("ok"):
        raise ValueError("Orca read failed")
    return data["result"]


def check(events):
    start = time.monotonic()
    if not isinstance(events, dict) or "{{item}}" not in events or not all(
        re.fullmatch(r"[1-9][0-9]*", n) and re.fullmatch(r"e[0-9]+", e) for n, e in events.items()
    ):
        raise ValueError("invalid cursor")
    page = read("list", "--bot", "Skill 沉淀", "--limit", "100")
    if page["botId"] != bot or page.get("nextCursor") or len(page["items"]) != 1:
        return "需核对入口或其他维护事项"
    item = page["items"][0]
    if (item["uid"] != "{{itemUid}}" or item["number"] != int("{{item}}") or item["title"] != "Skill 线索" or item["owner"]["botId"] != bot
            or item["assignee"]["botId"] != bot or item["status"] != "planned"
            or item.get("question") or item.get("wait") or item.get("snoozedUntil") or item.get("links")):
        return "入口状态待核"
    if item["lastEventId"] != events["{{item}}"]:
        return "线索入口变化"
    for number, event in events.items():
        if number == "{{item}}":
            continue
        if time.monotonic() - start > 60:
            return "接近预检时限，交原批次核对"
        source = read("show", number, "--after", event)["item"]
        if source["number"] != int(number) or source["lastEventId"] != event:
            return "关联来源变化"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--precheck", action="store_true", help="0 交原批次核对，1 跳过")
    mode.add_argument("--inspect", action="store_true", help="只读查看判断")
    mode.add_argument("--idle", nargs="+", metavar="事项号:e事件号", help="无剩余待办时确认已核对的入口和来源")
    args = parser.parse_args()
    try:
        previous = json.loads(cursor.read_text()) if cursor.exists() else {}
        if args.idle:
            events = dict(pair.split(":") for pair in args.idle)
            if len(events) != len(args.idle) or previous.keys() - events.keys() or check(events):
                raise ValueError("snapshot changed")
            tmp = tempfile.NamedTemporaryFile("w", dir=cursor.parent, delete=False)
            try:
                with tmp:
                    json.dump(events, tmp)
                os.replace(tmp.name, cursor)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
            return 0
        reason = check(previous) if previous else "无已核游标"
        if not reason and any(cursor.with_name(name).stat().st_mtime_ns > cursor.stat().st_mtime_ns
                              for name in ("SOUL.md", "OPERATIONS.md")):
            reason = "维护约定变化"
        if args.inspect:
            print(json.dumps({"wake": bool(reason), "reason": reason or "已核输入无变化", "cursor": previous}, ensure_ascii=False))
        return int(args.precheck and not reason)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print("Skill 游标未确认，保留原批次核对。", type(error).__name__, file=sys.stderr)
        return 0 if args.precheck else 2


if __name__ == "__main__":
    sys.exit(main())
