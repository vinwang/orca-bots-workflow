"""Orca 总控的本机预检。核对工作回合、原派工与交回结果；不接管任务。"""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time


HOME = Path(__file__).resolve().parent
STATE = HOME / "task-records" / "dispatchWake.json"
DATA = Path.home() / "Library" / "Application Support" / "Orca"
ORCA = "{{cli}}"


def orca(*args):
    response = subprocess.run(
        [ORCA, *args, "--environment", "local", "--json"],
        capture_output=True, timeout=10, check=True,
    )
    data = json.loads(response.stdout)
    if not data.get("ok"):
        raise RuntimeError("Orca read failed")
    return data["result"]


def items():
    cursor = []
    while True:
        page = orca("bot", "item", "list", "--bot", "开发总控", "--limit", "100", *cursor)
        for item in page["items"]:
            if (item.get("assignee") or {}).get("botId") == page["botId"]:
                yield item
        if not page.get("nextCursor"):
            return
        cursor = ["--cursor", page["nextCursor"]]


def database(name):
    return contextlib.closing(sqlite3.connect((DATA / name).as_uri() + "?mode=ro", uri=True, timeout=2))


AUTOMATION = "{{dispatchId}}"
RECORDS = HOME / "task-records"
MS = 60_000


def turn(session, sid):
    row = session.execute("""
        SELECT json_extract(record_json,'$.lastTurn.state'),
               json_extract(record_json,'$.lastTurn.outcome'),
               json_extract(record_json,'$.lastTurn.at')
        FROM agent_session_records WHERE session_id=?
    """, (sid,)).fetchone()
    if not row or row[:2] != ("settled", "failure") or not row[2]:
        return None
    detail = session.execute("""
        SELECT json_extract(payload_json,'$.body.failure.kind')
        FROM journal_items WHERE session_id=? ORDER BY ordinal DESC LIMIT 1
    """, (sid,)).fetchone()
    return row[2], (detail and detail[0]) or "turnFailure"


def inspect_dispatch(item, link, jobs, sessions, now):
    dispatch = link.get("latest") or link["ref"]
    if not re.fullmatch(r"ctx_[a-zA-Z0-9_-]+", dispatch):
        return "unconfirmed", None
    # 以每个 Dispatch 的实际归属查回件，不要求发送者来自总控本人的会话。
    row = jobs.execute("""
        SELECT creator_orca_session_id,assignee_orca_session_id,assignee_handle,
               status,run_id FROM dispatch_contexts WHERE id=?
    """, (dispatch,)).fetchone()
    if not row:
        return "unconfirmed", None
    owner, worker, handle, state, run = row
    if not owner or not worker or not handle:
        return "unconfirmed", None
    started = link.get("startedAt") or 0
    ended = link.get("settledAt")
    failure = turn(sessions, worker)
    receiver = turn(sessions, owner)
    queue_waiting = False
    if link["state"] == "working" and state == "dispatched" and not ended:
        if not failure or failure[0] < started:
            return "active_or_unknown", None
        # 只信 Orca 的结构化原派工升级记录，不从派工正文、模型输出或耗时猜测。
        event = jobs.execute("""
            SELECT json_extract(payload,'$.failureKind'),
                   json_extract(payload,'$.orcaContinues'),
                   json_extract(payload,'$.continuesAt'),json_extract(payload,'$.resetsAt'),
                   instr(body,'has not scheduled a continue')>0,
                   unixepoch(created_at)*1000
            FROM messages WHERE run_id=? AND from_handle=? AND type='escalation'
            AND json_valid(payload) AND json_extract(payload,'$.dispatchId')=?
            ORDER BY sequence DESC LIMIT 1
        """, (run, handle, dispatch)).fetchone()
        if not event or not event[5] or abs(event[5]-failure[0])>60_000:
            return "unconfirmed", None
        kind, scheduled, when, reset, no_plan, _ = event
        if scheduled or when:
            return "auto_resume_pending", None
        if kind == "usageLimitReached":
            if not no_plan and scheduled != 0:
                return "resume_unknown", None
            reason = "quota_no_auto_resume"
        else:
            reason = "failed_turn_open_dispatch"
        # 同一个原派工有排队输入不等于已续跑。仅提示用户核对，不消费邮件。
        queue_waiting = bool(sessions.execute("""
            SELECT 1 FROM journal_queue_cards
            WHERE session_id=? AND state='waiting' LIMIT 1
        """, (worker,)).fetchone())
        at = failure[0]
    elif state == link["state"] and state in ("completed", "failed") and ended:
        if not receiver or receiver[0] < ended:
            return "no_matching_failure", None
        match = sessions.execute("""
            SELECT instr(lower(json_extract(record_json,'$.lastTurn.prompt')),lower(?))
            FROM agent_session_records WHERE session_id=?
        """, (handle, owner)).fetchone()
        if not match or not match[0]:
            return "unconfirmed", None
        at = receiver[0]
        reason = "receiver_" + receiver[1]
    else:
        return "unconfirmed", None
    # 其他并行分支的评论不能掩盖仍处于失败回合的在途派工。
    if state != "dispatched" and item["lastActivityAt"] > at and not item.get("snoozedUntil"):
        return "new_activity", None
    if state != "dispatched" and item["lastActivityAt"] > at:
        eid = item["lastEventId"]
        if not re.fullmatch(r"e\d+", eid):
            return "new_activity", None
        events = orca("bot","item","show",str(item["number"]),"--after","e"+str(int(eid[1:])-1))["events"]
        if len(events)!=1 or events[0]["id"]!=eid or events[0]["kind"]!="snoozed" or events[0]["data"]["until"]>now:
            return "new_activity", None
    live = orca("orchestration", "worker-show", "--dispatch", dispatch)
    if live.get("dispatchId") != dispatch or live.get("waitingOnHuman") is True:
        return "unconfirmed", None
    if state == "dispatched":
        if live.get("liveness") != "live" or live.get("stage") == "settled":
            return "unconfirmed", None
    elif live.get("stage") != "settled" or live.get("liveness") != "exited":
        return "unconfirmed", None
    return "review", dict(dispatch=dispatch, reason=reason, failedAt=at,
                          worker=link["state"], queueWaiting=queue_waiting, receiverFailed=bool(receiver and receiver[0]>=at))


def inspect_item(item, jobs, sessions, now):
    if item["status"] != "in_progress" or item.get("wait") or item.get("question"):
        return "waiting", []
    if (item.get("snoozedUntil") or 0) > now:
        return "snoozed", []
    links = [x for x in item["links"] if x.get("kind") == "dispatch"]
    if not links:
        return "unlinked", []
    # 在途分支各看自身，已结束派工取最新交回，不用开始时间代替。
    current = [x for x in links if x.get("state") == "working"]
    ended = [x for x in links if x.get("settledAt") and x.get("state") in ("completed", "failed")]
    if ended:
        last = max(ended, key=lambda x: x["settledAt"])
        if not current or last["settledAt"] >= min(x.get("startedAt") or 0 for x in current):
            current.append(last)
    hits, state = [], "unconfirmed"
    for link in current:
        state, event = inspect_dispatch(item,link,jobs,sessions,now)
        if event and event not in hits:
            hits.append(event)
    if hits:
        return "review", hits
    if state == "no_matching_failure" and any(x.get("state") == "working" for x in current):
        state = "active_or_unknown"
    return state, []


def save(path, payload):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(payload, tmp, ensure_ascii=False)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def local_notice(numbers, queued=False):
    # 固定文本和纯数字事项号，不包含会话、项目正文或外部消息。
    text = ("事项 " + "、".join(str(int(n)) for n in numbers) + " 需要核对，未自动重派。"
            if numbers else "本机预检读取失败，请查看预检回执。")
    if queued:
        text += " 原会话仍有待发消息，请核实是否需要点击继续，不要重复发送。"
    try:
        subprocess.run(["/usr/bin/osascript", "-e",
                        'display notification "'+text+'" with title "Orca 派工异常"'],
                       capture_output=True, check=True, timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def claim(alerts, now):
    RECORDS.mkdir(exist_ok=True)
    with STATE.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = json.loads(STATE.read_text()) if STATE.exists() else {}
        track = old.get("tracking", {})
        # 旧 seen 只证明申请过核对。新记录以调度器回执为准，未获回执不会永久静默。
        waiting = {key for key in alerts if track.get(key,{}).get("pending")}
        if waiting:
            runs = orca("automations","runs","--id",AUTOMATION)["runs"]
            for key in waiting:
                entry = track[key]
                for run in runs:
                    check = run.get("precheckResult") or {}
                    if check.get("exitCode") != 0 or not (check.get("startedAt",0)<=entry["pending"]<=check.get("completedAt",0)):
                        continue
                    if run["status"] == "completed" and run.get("launchedAt"):
                        entry["reported"] = True
                        entry.pop("pending")
                    elif run["status"] in ("running","queued","starting","launching","dispatched"):
                        entry["active"] = True
                    break
        batch, notify = {}, set()
        for key, event in alerts.items():
            entry = track.setdefault(key,{})
            if not entry.get("notified"):
                notify.add(event["item"])
            if entry.pop("active",False) or entry.get("reported"):
                continue
            if entry.get("pending",0) + 30*MS > now or entry.get("attempts",0)>=2:
                continue
            entry.update(attempts=entry.get("attempts",0)+1,pending=now)
            batch[key]=event
        # 本地状态独立于模型回复，最多两次核对请求，仍失败时保留未决记录。
        save(RECORDS/"dispatchHealth.json",{"checkedAt":now,"alerts":alerts})
        queued = any(e.get("queueWaiting") and e["item"] in notify for e in alerts.values())
        if notify and local_notice(sorted(notify), queued):
            for key in alerts:
                track[key]["notified"]=True
        # 短暂切换到待用户或交回旧结果不会给同一故障重发一轮告警。
        for key in alerts:
            track[key]["lastSeen"] = now
        keep = {key:v for key,v in track.items() if max(v.get("lastSeen",0),v.get("pending",0))>now-86400000}
        save(STATE,{"tracking":keep,"batch":batch or {k:v for k,v in old.get("batch",{}).items() if k in alerts}})
        return bool(batch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--precheck", action="store_true", help="定时入口，仅新异常或有限补报返回 0")
    mode.add_argument("--report", action="store_true", help="只读复核本批异常")
    mode.add_argument("--inspect", action="store_true", help="只读查看分类")
    args = parser.parse_args()
    now = int(time.time()*1000)
    results, alerts = {}, {}
    with database("orchestration.db") as jobs, database("agent-session-domain.db") as sessions:
        for item in items():
            n = int(item["number"])
            state, events = inspect_item(item,jobs,sessions,now)
            results[n] = [state,events]
            for e in events:
                alerts[f"{n}:{e['dispatch']}:{e['failedAt']}"] = dict(item=n,**e)
    if args.inspect:
        print(json.dumps(results, ensure_ascii=False))
        return 0
    if args.precheck:
        return 0 if claim(alerts,now) else 1
    batch = json.loads(STATE.read_text()).get("batch",{}) if STATE.exists() else {}
    print(json.dumps([e for key,e in alerts.items() if key in batch]))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (sqlite3.Error, subprocess.SubprocessError, OSError, KeyError, ValueError, TypeError, RuntimeError, AttributeError) as error:
        print("Orca 状态读取失败，跳过唤醒。",type(error).__name__,file=sys.stderr)
        if "--precheck" in sys.argv:
            path = RECORDS/"dispatchHealth.json"
            try:
                previous = json.loads(path.read_text()) if path.exists() else {}
                if not previous.get("readError"):
                    local_notice([])
                previous.update(readError=type(error).__name__,errorAt=int(time.time()*1000))
                save(path,previous)
            except (OSError,ValueError):
                pass
        sys.exit(2)
