"""总控只读查询。只给事实和停止原因，不启动、批准或接管任务。"""
import argparse
from collections import Counter, defaultdict
import gzip
import json
import re
import sqlite3
import subprocess
import sys
import time

from workStatus import AUTOMATION, DATA, STATE, database, orca, inspect_item


def wakeups():
    for name, automation in (
        ("异常派工", AUTOMATION),
        ("Skill", "{{skillId}}"),
        ("{{ciLabel}}", "{{ciId}}"),
    ):
        if not automation:
            continue
        rows = orca("automations", "runs", "--id", automation, "--limit", "100")["runs"]
        counts = Counter(launched=0, metered=0)
        for run in {row["id"]: row for row in rows}.values():
            counts[run["status"]] += 1
            if run["status"] == "skipped_precheck":
                counts["exit:" + str((run.get("precheckResult") or {}).get("exitCode"))] += 1
            if not run.get("launchedAt"):
                continue
            counts["launched"] += 1
            output = run.get("outputSnapshot") or {}
            if not output.get("truncated") and (output.get("content") or "").strip() == "NO_REPLY":
                counts["silent"] += 1
            usage = run.get("usage") or {}
            if usage.get("status") == "known" and usage.get("totalTokens") is not None:
                counts["metered"] += 1
                counts["knownTokens"] += usage["totalTokens"]
                if usage.get("cacheReadTokens") is not None:
                    counts["knownCacheRead"] += usage["cacheReadTokens"]
        print(json.dumps({"name": name, "records": len(rows), **counts}, ensure_ascii=False))


def same_reads(sessions, sid, spans):
    # 同一会话、相同读取参数、相同非空输出。仅统计候选，不输出命令或内容。
    groups = defaultdict(set)
    for at, call, args, digest, size in sessions.execute("""
        SELECT json_extract(t.payload_json,'$.body.startedAt'),
               json_extract(m.payload_json,'$.body.callId'),
               json_extract(m.payload_json,'$.body.input'),
               json_extract(m.payload_json,'$.body.output.digest'),
               json_extract(m.payload_json,'$.body.output.byteLength')
        FROM journal_items m JOIN journal_items t
        ON t.session_id=m.session_id AND t.item_id=m.turn_item_id AND t.epoch=m.epoch
        WHERE m.session_id=? AND t.kind='turn' AND m.kind='tool-call'
        AND json_extract(m.payload_json,'$.body.exitCode')=0
        AND json_extract(m.payload_json,'$.body.name') IN ('read','list','shell')
    """, (sid,)):
        if not (at and call and args and digest and size and size > 0):
            continue
        command = json.loads(args).get("command")
        if not isinstance(command, str):
            continue
        command = command.removeprefix("/bin/zsh -lc ").removeprefix("/bin/bash -lc ").lstrip("\"' ")
        if not command.startswith(
            ("cat ", "head ", "tail ", "sed -n ", "rg ", "ls ", "git show ", "git diff ", "orca bot item show ")
        ):
            continue
        if sum(contains(r, at) for r in spans) == 1:
            groups[args, digest, size].add(call)
    return Counter(readCalls=sum(map(len, groups.values())),
                   sameReads=sum(len(ids)-1 for ids in groups.values()),
                   sameReadBytes=sum((len(ids)-1)*key[2] for key, ids in groups.items()))


def contains(row, at):
    return at >= row["start"] and (not row["end"] or at <= row["end"])


def usage(rows):
    # 只归入派工窗口内启动、能唯一关联到线程和回合的 Worker 请求。
    windows = defaultdict(list)
    for row in rows:
        if row["worker"] and row["start"]:
            windows[row["worker"]].append(row)
    turns = defaultdict(set)
    totals = Counter()
    with database("agent-session-domain.db") as sessions:
        for sid, spans in windows.items():
            totals.update(same_reads(sessions, sid, spans))
            for thread, turn, at in sessions.execute("""
                SELECT DISTINCT m.codex_thread_id, m.codex_turn_id, json_extract(t.payload_json,'$.body.startedAt')
                FROM journal_items t JOIN journal_items m
                ON m.session_id=t.session_id AND m.turn_item_id=t.item_id AND m.epoch=t.epoch
                WHERE t.session_id=? AND t.kind='turn' AND t.turn_id=m.codex_turn_id
                AND m.codex_thread_id IS NOT NULL
            """, (sid,)):
                for row in spans:
                    if at and contains(row, at):
                        turns[thread, turn].add(row["id"])
    path = DATA / "orca-codex-usage-sources.json"
    raw = path.read_bytes()
    cache = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    if cache["schemaVersion"] != 7:
        raise ValueError("unsupported usage schema")
    threads = {t for t, _ in turns}
    seen, matched = set(), set()
    retries = {r["id"] for r in rows if r["retry"]}
    for source in cache["sources"]:
        if len(source["sessions"]) != 1:
            continue
        thread = source["sessions"][0]["sessionId"]
        if thread not in threads:
            continue
        for key in source["ownedEventKeys"]:
            turn, cumulative, delta = key.split("|")
            owners = turns.get((thread, turn), ())
            if len(owners) != 1 or (thread, turn, cumulative) in seen:
                continue
            inputs, cached, outputs, reasoning, total = map(int, delta.split(","))
            if not (0 <= cached <= inputs and 0 <= reasoning <= outputs and inputs + outputs == total):
                raise ValueError("invalid usage")
            seen.add((thread, turn, cumulative))
            matched.update(owners)
            totals.update(uncachedInput=inputs-cached, cachedInput=cached, output=outputs, total=total)
            if owners & retries:
                totals["ofWhichRetry"] += total
    return dict(scope="本机 Codex Worker 已匹配部分，非总账", cacheAt=int(path.stat().st_mtime),
                dispatchesWithData=len(matched), requests=len(seen), **totals)


def feature_of(row):
    match = re.match(r"^【([^】]+)】", row["title"] or "")
    return match[1] if match else None


def check_feature(args, item, rows, events, active, result, stop):
    """仅核结构与归属。授权、技术判断与跨事项额度仍由原负责人核对。"""
    same = [r for r in rows if feature_of(r) == args.feature]
    prefix = "【" + args.feature + "】"
    inflight = [r for r in same if r["id"] in active or not r["end"]]
    if args.read_role:
        # 允许独审与实测同时进行，但不重复启动同一职责。
        if any(r["title"][len(prefix):].lstrip().startswith(args.read_role) for r in inflight):
            stop.append("同功能同类核验已在途，先核原派工")
        return
    if inflight:
        stop.append("同功能尚有未结算派工，先合并回件或核对在途")
    prior = 0
    for row in same:
        match = re.match(r"第\s*(\d+)\s*轮返工", row["title"][len(prefix):].lstrip())
        if match:
            prior = max(prior, int(match[1]))
    used = args.repair[1] if args.repair else 0
    if prior > used:
        stop.append("已有更高返工轮次，不按新开发或较低计数派修")
    if not args.repair:
        return
    limit, used = args.repair
    result["repairsLeft"] = max(0, limit-used)
    if used >= limit:
        stop.append("派修已到上限")
        return
    if not used and not args.review_event:
        return
    event = next((e for e in events if e["id"] == args.review_event), None)
    assignee = (item.get("assignee") or {}).get("botId")
    if not (event and event["kind"] == "commented" and assignee and
            event["actor"].get("kind") == "bot" and event["actor"].get("botId") == assignee):
        stop.append("缺本事项负责 Bot 的重评记录，第二轮起须传 --review-event")
        return
    text = (event["data"].get("text") or "").strip()
    header = prefix + f"第{used+1}轮重评"
    facts = [v.strip() for v in text.partition("\n")[0].split("｜")]
    if len(facts) != 4 or facts[0] != header or not all(facts[1:]):
        stop.append("重评须匹配功能与轮次，写清反例依据、改法和验证")
        return
    if not event.get("at") or any(r["end"] and r["end"] > event["at"] for r in same):
        stop.append("重评后本功能又有交回，先核新证据")
        return
    result["reviewEvent"] = event["id"]


def trace(args):
    # 默认第一页是最早的事件。一次读到引用的重评及当前事项头，不翻查完整历史。
    cursor = ["--after", "e" + str(int(args.review_event[1:])-1)] if args.review_event else []
    snapshot = orca("bot", "item", "show", str(args.item), *cursor)
    item = snapshot["item"]
    if item["number"] != args.item or not item["uid"]:
        raise ValueError("item mismatch")
    with database("orchestration.db") as jobs:
        jobs.row_factory = sqlite3.Row
        rows = jobs.execute("""
            SELECT d.id, d.run_id, d.status, d.task_id, t.status AS task_status, t.task_title AS title,
                   d.assignee_orca_session_id AS worker,
                   retry_of_dispatch_id AS retry, follow_up_of_dispatch_id AS follow,
                   unixepoch(d.dispatched_at)*1000 AS start, unixepoch(d.completed_at,'subsec')*1000 AS end
            FROM dispatch_contexts d LEFT JOIN tasks t ON t.id=d.task_id
            WHERE d.origin_ref=? ORDER BY d.dispatched_at,d.id
        """, ("bot-item:" + item["uid"],)).fetchall()
    active = {r["id"] for r in rows if r["status"] == "dispatched"}
    active.update(link.get("latest") or link["ref"] for link in item["links"]
                  if link.get("kind") == "dispatch" and link.get("state") == "working")
    pending = json.loads(STATE.read_text())["batch"] if STATE.exists() else {}
    tasks = {r["task_id"]: r["task_status"] for r in rows if r["task_id"]}
    # Worker 交回和总控更新事项是两件事，期间事件号可能没有变化。
    fresh = [x for x in item["links"] if x.get("kind")=="dispatch" and (x.get("settledAt") or 0)>item["lastActivityAt"]]
    result = dict(item=args.item, event=item["lastEventId"], status=item["status"],
                  waits=bool(item.get("question") or item.get("wait")), snoozedUntil=item.get("snoozedUntil"),
                  runs=Counter(r["run_id"] for r in rows), dispatches=len(rows),
                  tasks=len(tasks), taskStates=Counter(tasks.values()), progressBasis="按功能验收，非 Task 结案数",
                  reportsAfterEvent=[(x.get("latest") or x["ref"], x["state"], (x.get("report") or {}).get("subject")) for x in fresh],
                  followUps=sum(bool(r["follow"]) for r in rows), retries=sum(bool(r["retry"]) for r in rows),
                  states=Counter(r["status"] for r in rows), active=sorted(active),
                  recent=[(r["id"], r["run_id"], r["status"]) for r in rows[-3:]],
                  lastBatch=[(e["dispatch"], e["reason"]) for e in pending.values() if e["item"] == args.item])
    checkpoint = STATE.parent / f"item{args.item}Progress.json"
    if checkpoint.is_file():
        saved = json.loads(checkpoint.read_text())
        if saved["uid"] != item["uid"] or saved["item"] != args.item:
            raise ValueError("progress item mismatch")
        stale = item["lastEventId"] != saved["event"]
        result["featureCheckpoint"] = dict(event=saved["event"], path=str(checkpoint), newerEvents=stale,
                                           features={} if stale else saved["features"])
    closed = item["status"] in ("canceled", "cancelled", "done")
    if closed:
        result.update(health=item["status"], alerts=[])
    elif not active:
        with database("orchestration.db") as jobs, database("agent-session-domain.db") as sessions:
            state, alerts = inspect_item(item, jobs, sessions, int(time.time()*1000))
            result.update(health=state, alerts=alerts)
    stop = []
    if args.expect:
        if item["lastEventId"] != args.expect:
            stop.append("事项已变化，先读增量")
        if closed:
            stop.append("事项已取消或已结案，不接续")
        elif item["status"] != "in_progress" or result["waits"] or (result["snoozedUntil"] or 0) > time.time()*1000:
            stop.append("非执行中或正在等待")
    if args.resume:
        target = next((r for r in rows if r["id"] == args.resume), None)
        if not target or not target["end"] or target["status"] not in ("completed", "failed") or args.resume in active:
            stop.append("原派工未确认结算，不重复启动")
        if target and feature_of(target) != args.feature:
            stop.append("功能不同或标识缺失，保留成果并用短交接，不跨功能续派")
        elif target:
            action = target["title"].partition("】")[2].lstrip()
            role = next((name for name in ("独审", "独验", "调查") if action.startswith(name)), None)
            if role != args.read_role:
                stop.append("职责不同，不复用原执行会话")
        if any(args.resume in (r["follow"], r["retry"]) for r in rows):
            stop.append("已有后续派工，先核原回执")
    if args.feature:
        check_feature(args, item, rows, snapshot["events"], active, result, stop)
    if args.budget:
        limit, spent, reserved, request = args.budget
        result["available"] = limit-spent-reserved
        if request > result["available"]:
            stop.append("剩余额度不足")
    if args.usage:
        result["usage"] = usage(rows)
    if not stop and args.repair:
        assert result["repairsLeft"] > 0 and (not args.repair[1] or result.get("reviewEvent"))
    print(json.dumps(dict(result, stop=stop), ensure_ascii=False))
    return int(bool(stop))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--wakeups", action="store_true", help="按自动化汇总最近最多 100 条原生记录")
    mode.add_argument("--item", type=int, help="总控事项号")
    parser.add_argument("--usage", action="store_true", help="附带可核 Codex 用量")
    parser.add_argument("--expect", help="派前核对已读的事项事件号")
    parser.add_argument("--resume", help="拟续派的已结算 Dispatch 编号，只读查重")
    parser.add_argument("--budget", type=int, nargs=4, metavar=("上限","已用","在途","本次"))
    parser.add_argument("--repair", type=int, nargs=2, metavar=("上限","已派修"))
    parser.add_argument("--feature", help="本次开发的稳定功能名，与任务标题开头的【功能名】一致")
    parser.add_argument("--read-role", choices=("独审", "独验", "调查"), help="只读任务的职责；不可用于开发或返工")
    parser.add_argument("--review-event", help="原事项中本轮重评的评论事件号，如 e123")
    args = parser.parse_args()
    if args.feature is not None and (not args.expect or args.feature != args.feature.strip()
                                     or not re.fullmatch(r"[^【】｜\r\n]{2,28}", args.feature)):
        parser.error("--feature 须配合 --expect 并提供 2 至 28 字功能名（不含括号和分隔符）")
    if args.read_role and (args.repair or not args.feature):
        parser.error("只读职责须指定 --feature，不可与 --repair 合用")
    if (args.resume or args.repair) and not args.feature:
        parser.error("续派或派修须指定 --feature，继承原功能计数")
    if args.review_event is not None and (not args.repair or not re.fullmatch(r"e[1-9][0-9]{0,17}", args.review_event)):
        parser.error("--review-event 须为配合 --repair 的原事项事件号")
    if args.wakeups:
        if args.usage or args.expect is not None or args.resume is not None or args.budget or args.repair:
            parser.error("汇总不接受事项参数")
        wakeups()
        return 0
    if args.item < 1 or args.expect == "" or args.resume == "" or ((args.budget or args.repair or args.resume) and not args.expect):
        parser.error("派前核对须指定正整数事项号和 --expect")
    if min((args.budget or []) + (args.repair or []) + [0]) < 0 or args.budget and not args.budget[-1]:
        parser.error("数值不得为负，本次额度须为正")
    return trace(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, sqlite3.Error, subprocess.SubprocessError, KeyError, TypeError, ValueError, AttributeError) as error:
        print("记录无法核实，不按零用量或已放行处理：", type(error).__name__, file=sys.stderr)
        sys.exit(2)
