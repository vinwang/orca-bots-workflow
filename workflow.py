"""本机 Orca 工作流迁移。不复制账号、事项库、工作区或运行记录。"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from urllib.parse import quote


root = Path(__file__).resolve().parent
home = Path.home() / ".orca"
backupRoot = home / "backups" / "orcaWorkflow"
roles = {"control": "开发总控", "bug": "Bug 调查", "review": "PR 评审",
         "ci": "CI 诊断", "skill": "Skill 沉淀", "cleanup": "工作区清理"}
playbooks = ("investigation", "bugFix", "feature", "refactoring", "performance",
             "aiEvaluation", "upstreamPort", "sessionRecovery")
guides = [f"playbooks/{name}.md" for name in playbooks] + [
    "principles/architect.md", "principles/correct.md", "principles/impact.md",
]
files = {
    "control": guides + ["OPERATIONS.md", "workStatus.py", "workTrace.py", "SOUL.md"],
    "skill": ["SOUL.md", "OPERATIONS.md", "skillBatch.py"],
    "ci": ["SOUL.md", "skills/ci-failure-triage/SKILL.md"],
    "bug": ["SOUL.md", "skills/bug-reproduction/SKILL.md"],
    "review": ["SOUL.md", "skills/pr-review-checklist/SKILL.md"],
    "cleanup": ["SOUL.md", "skills/workspace-hygiene/SKILL.md"],
}
cli = os.environ.get("ORCA_CLI_COMMAND") or shutil.which("orca")
python = sys.executable
authHeading = "\n## 授权记录\n"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def call(*args):
    proc = subprocess.run([cli, *args, "--environment", "local", "--json"],
                          capture_output=True, timeout=45)
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        raise ValueError("Orca 未返回有效回执，请先核对原操作：" + " ".join(args[:2])) from None
    require(not proc.returncode and data.get("ok"),
            "Orca 调用失败，请核对原操作：" + " ".join(args[:2]) + " " + str((data.get("error") or {}).get("code", "")))
    return data["result"]


def localBots():
    live = {b["id"]: b["name"] for b in call("bot", "list")["bots"]}
    paths, ids = {}, {}
    for path in (home / "bots").glob("*/bot.json"):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        info = json.loads(path.read_text())
        for role, name in roles.items():
            if info.get("name") != name or live.get(info["id"]) != name:
                continue
            require(role not in paths, "有多个同名角色：" + name)
            require(info["agent"] == "codex", name + " 不是 Codex，未替换现有 Agent。")
            paths[role], ids[role] = path.parent, info["id"]
    missing = [name for key, name in roles.items() if key not in ids]
    if missing:
        print("请把这段话发给本机 Orca 的一个 Bot（没有 Bot 时先在界面创建「开发总控」）：")
        print("只为以下缺失角色分别用 orca bot create --offer 提出 Codex 创建卡片。"
              "先核对已有名称，勿重复创建，不绑定项目、服务或权限。角色：" + "、".join(missing))
        raise ValueError("确认创建卡片后继续预检。")
    return paths, ids


def skillItem(bot):
    page = call("bot", "item", "list", "--bot", roles["skill"], "--limit", "100")
    found = []
    while True:
        require(page["botId"] == bot, "Skill 角色与入口不符")
        found.extend(i for i in page["items"] if i["title"] == "Skill 线索")
        if not page.get("nextCursor"):
            break
        page = call("bot", "item", "list", "--bot", roles["skill"], "--limit", "100",
                    "--cursor", page["nextCursor"])
    if not found:
        raise ValueError("请在「Skill 沉淀」的 Home 里发送：先查现有同名事项；如确实没有，请执行 "
                         "orca bot item add --title 'Skill 线索' --status planned --description '长期线索入口，按来源去重，不随单条关闭' --json 。完成后继续预检。")
    require(len(found) == 1, "Skill 线索不唯一，请先核对。")
    item = found[0]
    require(re.fullmatch(r"[A-Za-z0-9_-]+", item["uid"]) and
            item["owner"]["botId"] == bot and item["assignee"]["botId"] == bot
            and item["status"] == "planned" and int(item["number"]) > 0, "Skill 线索归属或状态不符。")
    return item


def bindings(paths, ids, item, repo):
    return dict(cli=cli, python=shlex.quote(python), skillBot=ids["skill"],
                item=str(item["number"]), itemUid=item["uid"], cursorName=f"skillCursor-{item['uid']}.json",
                controlSoul=quote(os.path.relpath(paths["control"] / "SOUL.md", paths["skill"])),
                statusCommand=shlex.join([python, str(paths["control"] / "workStatus.py")]),
                repository=repo, project=repo.split("/")[-1],
                ciPolicy=("只监听 " + repo + " 开放 PR 的当前版本。" if repo else "未指定监听仓库，不主动监听。"),
                dispatchId="", skillId="", ciId="", ciLabel=repo.split("/")[-1] + " CI" if repo else "CI")


def fill(text, values, code=False):
    def replace(match):
        value = values[match[1]]
        require(isinstance(value, str) and not any(c in value for c in "\r\n\0"), "绑定值无效")
        return json.dumps(value, ensure_ascii=False)[1:-1] if code else value
    return re.sub(r"\{\{(\w+)\}\}", replace, text)


def destinations(paths):
    result = {}
    for role, names in files.items():
        for name in names:
            target = paths[role] / name
            require(not target.is_symlink() and target.resolve() == target
                    and (not target.exists() or target.is_file()), "拒绝链接或异常路径：" + str(target))
            result[role + "/" + name] = target
    return result


def current(dest):
    return {k: p.read_bytes().decode() if p.exists() else None for k, p in dest.items()}


def checkGuides(content):
    soul = content["control/SOUL.md"] or ""
    for path in guides:
        text = content["control/" + path]
        require(text and text.strip(), "缺少工程流程或原则：" + path)
        if path.startswith("playbooks/"):
            require(f"]({path})" in soul, "总控没有关联流程：" + path)
        else:
            require(any(f"](../{path})" in (content["control/playbooks/" + name + ".md"] or "")
                        for name in playbooks), "没有流程引用原则：" + path)


def audit(before):
    """只比对工程内容，不导出本机绑定、项目授权或差异正文。"""
    differences = []
    for key, installed in before.items():
        template = (root / "roles" / key).read_text()
        if key == "control/SOUL.md":
            template = template.partition(authHeading)[0]
            installed = (installed or "").partition(authHeading)[0]
        parts = re.split(r"\{\{\w+\}\}", template)
        # Python 模板只在双引号内插入 JSON 转义后的字符串，不忽略相邻代码。
        binding = r'(?:[^"\\\r\n]|\\.)*' if key.endswith(".py") else r"[^\r\n]*?"
        if installed is None or "{{" in installed or not re.fullmatch(binding.join(map(re.escape, parts)), installed):
            differences.append(key)
    if differences:
        print("模板差异（未写入）：" + "、".join(differences))
        sys.exit(1)
    checkGuides(before)
    print("工作流模板与本机内容一致；未比较机器绑定、项目授权和自动化配置。")


def render(values, before):
    result = {}
    for key in before:
        text = fill((root / "roles" / key).read_text(), values, key.endswith(".py"))
        if key == "control/SOUL.md" and authHeading in (before[key] or ""):
            text = text.split(authHeading)[0] + authHeading + before[key].split(authHeading, 1)[1]
        require("{{" not in text, "模板未解析：" + key)
        if key.endswith(".py"):
            compile(text, key, "exec")
        result[key] = text
    checkGuides(result)
    return result


def schedules(values, paths):
    rules = json.loads((root / "automations.json").read_text())
    if not values["repository"]:
        del rules["ci"]
    for key, rule in rules.items():
        for field in ("name", "prompt"):
            rule[field] = fill(rule[field], values)
        rule["role"] = "control" if key == "dispatch" else key
        if key == "dispatch":
            rule["precheck"] = values["statusCommand"] + " --precheck"
        elif key == "skill":
            rule["precheck"] = shlex.join([python, "-B", str(paths["skill"] / "skillBatch.py"), "--precheck"])
    return rules


def verify(dest):
    checkGuides(current(dest))
    helpText = subprocess.run([python, "-B", str(dest["control/workTrace.py"]), "--help"],
                              capture_output=True, text=True, timeout=10, check=True).stdout
    for option in ("--feature", "--read-role", "--review-event", "--repair", "--budget", "--resume"):
        require(option in helpText.split(), "派前核对缺少能力：" + option)
    print("流程入口与派前核对参数已确认。")
    for name, flag in (("control/workStatus.py", "--inspect"),
                       ("control/workTrace.py", "--wakeups"), ("skill/skillBatch.py", "--inspect")):
        result = subprocess.run([python, "-B", str(dest[name]), flag],
                                capture_output=True, text=True, timeout=100)
        require(result.returncode == 0 and result.stdout.strip(), name + " 只读核对失败，暂勿启用。")
        for line in result.stdout.splitlines():
            require(isinstance(json.loads(line), dict), name + " 返回格式异常。")
        print("只读检查通过：", name)


def commandsMatch(record, rule, interpreter):
    expected = rule.get("precheck")
    prompt = rule["prompt"]
    if expected:
        # 只允许已知模板切换解释器；不接受其他命令、参数或投递范围的变化。
        expected = expected.replace(shlex.quote(python), interpreter, 1)
        prompt = prompt.replace(shlex.quote(python), interpreter)
        expected = {"command": expected, "timeoutSeconds": 90}
    return record.get("precheck") == expected and record.get("prompt") == prompt


def matching(rules, ids, values):
    saved = call("automations", "list")["automations"]
    if "ci" not in rules:
        require(not any((r.get("bot") or {}).get("botId") == ids["ci"] and not r.get("rrule")
                        for r in saved), "现有 CI 角色已绑定事件。请明确输入原仓库后核对，避免覆盖。")
    found = {}
    for key, rule in rules.items():
        name = rule["name"]
        bid = ids[rule["role"]]
        same = [r for r in saved if r["name"] == name or
                ((r.get("bot") or {}).get("botId") == bid and
                 (r.get("rrule") == rule["schedule"] or
                  (rule.get("precheck") and (r.get("precheck") or {}).get("command") == rule["precheck"])))]
        if not same:
            continue
        require(len(same) == 1, name + " 存在同名或同触发项，请人工核对。")
        record = same[0]
        bot = record.get("bot") or {}
        setup = bot.get("agentSetup") or {}
        launch = setup.get("launch") or {}
        require(record["name"] == name and bot.get("botId") == bid and
                bot.get("runsIn") == "new" and bot.get("resultsTo") == rule["results"] and
                setup.get("agent") == rule["agent"] and launch.get("model") == rule["model"] and
                launch.get("options", {}).get("effort") == rule["effort"] and
                record.get("timezone") == rule["timezone"] and record.get("rrule") == rule["schedule"] and
                (commandsMatch(record, rule, shlex.quote(python)) or
                 commandsMatch(record, rule, "/usr/bin/python3")),
                name + " 现有配置不同，未覆盖或重复创建。")
        if key == "ci":
            detail = call("automations", "show", record["id"])
            events = detail.get("automation", detail).get("on", [])
            require(len(events) == 1 and events[0].get("source") == "github" and
                    events[0].get("event") == "ci_failed" and len(events[0].get("in", [])) == 1 and
                    events[0].get("names", {}).get(events[0]["in"][0]) == values["repository"],
                    "CI 监听范围不同，未修改。")
        found[key] = record
        values[key + "Id"] = record["id"]
    return found


def create(rule, repo):
    args = ["automations", "create", "--bot", roles[rule["role"]], "--name", rule["name"],
            "--runs-in", "new", "--results-to", rule["results"], "--prompt", rule["prompt"],
            "--agent", rule["agent"], "--model", rule["model"], "--effort", rule["effort"],
            "--timezone", rule["timezone"], "--disabled"]
    if rule["schedule"]:
        args.extend(["--trigger", rule["schedule"], "--precheck", rule["precheck"], "--precheck-timeout", "90"])
    else:
        args.extend(["--on", "github.ci_failed in=" + repo])
    call(*args)


def snapshot(ids, before):
    backupRoot.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = backupRoot / datetime.now().strftime("%Y%m%d-%H%M%S-%f.json")
    with path.open("x") as stream:
        json.dump({"bots": ids, "files": before}, stream, ensure_ascii=False)
    print("本机备份：", path)
    return path


def writeOne(path, old, new):
    path.parent.mkdir(parents=True, exist_ok=True)
    require(not path.is_symlink() and path.resolve() == path, "路径已变化")
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(new.encode())
            tmp.flush()
            os.fsync(tmp.fileno())
        if old is None:
            os.link(tmp.name, path)
        else:
            require(path.read_bytes() == old.encode(), "文件已被修改：" + str(path))
            shutil.copymode(path, tmp.name)
            os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def apply(dest, before, after, backup):
    moved = backup.with_suffix(".saved")
    changed = []
    try:
        for key, p in dest.items():
            if before[key] == after[key]:
                continue
            if after[key] is None:
                require(not p.is_symlink() and p.resolve() == p and p.read_bytes() == before[key].encode(),
                        "文件已变化，不移出：" + key)
                archive = moved / key
                archive.parent.mkdir(parents=True, exist_ok=True)
                os.rename(p, archive)
            else:
                writeOne(p, before[key], after[key])
            changed.append(key)
        require(current(dest) == after, "安装后回读不符")
    except (Exception, KeyboardInterrupt):
        print("写入中断，仅撤回本次写入且未被他人更改的文件。备份：", backup)
        for key in reversed(changed):
            p = dest[key]
            if before[key] is None:
                if not p.is_symlink() and p.is_file() and p.read_bytes() == after[key].encode():
                    p.unlink()
            elif after[key] is None or (p.is_file() and p.read_bytes() == after[key].encode()):
                writeOne(p, after[key], before[key])
        raise


def restore(ids, dest, before):
    choices = sorted(backupRoot.glob("*.json"), reverse=True)
    require(choices, "此机没有迁移包备份")
    for i, p in enumerate(choices, 1):
        print(i, p.stem)
    choice = int(input("请输入备份编号："))
    require(1 <= choice <= len(choices), "编号不正确")
    path = choices[choice-1]
    require(not path.is_symlink() and path.resolve() == path, "不读取链接")
    data = json.loads(path.read_text())
    after = data["files"]
    # 旧版快照不含流程文件；恢复时保留它没有管理的内容。
    if isinstance(after, dict) and before.keys() - after.keys() == {"control/" + path for path in guides}:
        after = {**before, **after}
    require(data["bots"] == ids and isinstance(after, dict) and after.keys() == before.keys(),
            "仅支持对应本机角色的工作流备份")
    require(all(value is None or isinstance(value, str) for value in after.values()), "备份格式错误")
    key = "control/SOUL.md"
    savedPolicy = (after[key] or "").partition(authHeading)[2]
    currentPolicy = (before[key] or "").partition(authHeading)[2]
    if savedPolicy != currentPolicy:
        blankPolicy = (root / "roles" / key).read_text().partition(authHeading)[2]
        require((savedPolicy or blankPolicy) == (currentPolicy or blankPolicy),
                "备份与当前授权记录不一致，拒绝替换。请先人工核实。")
    print("恢复本机角色文件；备份时不存在的受管文件将移至备份区。请先暂停相关自动化。")
    print("变更：", "、".join(k for k in before if before[k] != after[k]) or "无")
    if input("确认角色、授权和文件范围后输入 RESTORE：") == "RESTORE":
        saved = call("automations", "list")["automations"]
        require(not any(r["enabled"] and (r.get("bot") or {}).get("botId") in ids.values()
                        for r in saved), "相关 Bot 尚有启用的自动化，请先暂停。")
        apply(dest, before, after, snapshot(ids, before))
        print("已恢复并回读。未改变原生自动化，请单独核对。")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "audit", "install", "backup", "restore"])
    parser.add_argument("--repo", help="明确选择的 GitHub CI 仓库 owner/name")
    parser.add_argument("--apply", action="store_true", help="确认执行安装，未指定仓库则不新建 CI 监听")
    args = parser.parse_args()
    if args.apply and args.action != "install":
        parser.error("--apply 只用于安装")
    if args.repo and args.action == "audit":
        parser.error("audit 仅比对角色内容，不读取仓库绑定")
    require(sys.platform == "darwin" and sys.version_info >= (3, 9), "需要 macOS 和 Python 3.9+")
    require(cli and os.path.isabs(cli) and os.access(cli, os.X_OK), "未找到 Orca CLI，请从 Orca 安装 CLI 后重试。")
    paths, ids = localBots()
    if args.action in ("check", "audit"):
        return run(args, paths, ids)
    require(backupRoot.resolve() == backupRoot, "备份目录不能经过链接")
    backupRoot.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(backupRoot / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args, paths, ids)


def run(args, paths, ids):
    dest = destinations(paths)
    before = current(dest)
    if args.action == "audit":
        return audit(before)
    if args.action == "backup":
        snapshot(ids, before)
        return
    if args.action == "restore":
        restore(ids, dest, before)
        return
    require(sqlite3.sqlite_version_info >= (3, 42), "需要支持 subsec 的 SQLite 3.42+")
    item = skillItem(ids["skill"])
    repo = args.repo
    if repo is None and args.action == "install" and not args.apply:
        repo = input("可选：要配置只读 CI 监听的 GitHub 仓库 owner/name（直接回车不创建）：").strip()
    repo = repo or ""
    require(not repo or re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", repo), "仓库格式不正确")
    values = bindings(paths, ids, item, repo)
    rules = schedules(values, paths)
    found = matching(rules, ids, values)
    upgrades = {k for k, record in found.items() if not commandsMatch(record, rules[k], shlex.quote(python))}
    plan = render(values, before)
    print("运行环境：", python, "SQLite", sqlite3.sqlite_version)
    print("本机六个角色已匹配，Skill 线索编号：", item["number"])
    for key, rule in rules.items():
        status = "拟新建（停用）" if key not in found else ("已启用" if found[key]["enabled"] else "已停用")
        print(rule["name"], status, "需更新旧版解释器路径" if key in upgrades else "")
    changes = [k for k in plan if plan[k] != before[k]]
    print("文件变更预览：", "、".join(changes) or "无")
    if args.action == "check":
        return
    if not changes and not upgrades and len(found) == len(rules):
        verify(dest)
        print("配置一致，无需重新安装。")
        return
    require(not any(r["enabled"] for r in found.values()), "请先暂停列出的已启用自动化，避免覆盖运行中的流程。")
    print("安装会备份后更新上述角色配置。确认目标机、角色和 CI 范围，且无在途任务。")
    if not args.apply and input("输入 INSTALL 执行，其他输入退出：") != "INSTALL":
        return
    backup = snapshot(ids, before)
    existing = matching(rules, ids, values)
    require(existing == found and current(dest) == before and skillItem(ids["skill"])["uid"] == item["uid"],
            "确认期间配置已变化，请重新检查")
    for key, rule in rules.items():
        if key not in found:
            print("登记停用的自动化：", rule["name"])
            create(rule, repo)
        elif key in upgrades:
            print("更新已停用自动化的解释器：", rule["name"])
            call("automations", "edit", found[key]["id"], "--precheck", rule["precheck"],
                 "--prompt", rule["prompt"])
    saved = matching(rules, ids, values)
    require(len(saved) == len(rules) and all(not r["enabled"] and commandsMatch(r, rules[k], shlex.quote(python))
            for k, r in saved.items()), "自动化回读不符，请在 Orca 中核对。")
    require(localBots() == (paths, ids) and skillItem(ids["skill"])["uid"] == item["uid"],
            "登记期间角色或线索入口已变化，保持自动化停用。")
    apply(dest, before, render(values, before), backup)
    verify(dest)
    print("已安装并回读。自动化保持停用。请核实账号、授权及旧机已停，再在 Orca 中启用。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, SyntaxError, subprocess.SubprocessError, EOFError, KeyboardInterrupt) as exc:
        print("未完成：", exc if isinstance(exc, ValueError) else type(exc).__name__,
              "\n如已登记部分自动化，请先核对回执；不要手动重复创建。", file=sys.stderr)
        sys.exit(1)
