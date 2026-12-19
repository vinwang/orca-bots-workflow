# Orca Bots Workflow

Orca Bots Workflow 为 macOS 上的 Orca 提供一套多角色研发工作流。用 **Codex 安装**后，你只需要把需求发给 Orca 的**开发总控**。它按需安排开发、故障复现和独立评审，在同一个事项里记录进度、验证结果和待解决的问题。

你可以要求“只在本地修好，给我验证步骤”，也可以要求“创建拉取请求（PR），等我来合并”。创建 PR 和合并是两项独立授权。

## 快速开始

在 Mac 上打开 Orca，登录 Codex。把下面这段话发给 **Codex**：

```text
请从 GitHub 仓库 vinwang/orca-bots-workflow 安装 Orca 研发工作流。
按照仓库里的 AGENTS.md 先预检，再安装到这台 Mac。
不要启用自动化。完成后告诉我检查结果和备份位置。
```

也可[下载公开模板 ZIP](https://github.com/vinwang/orca-bots-workflow/archive/refs/heads/main.zip)，解压后让 Codex 从本地文件夹安装。无需手动安装 Git、Homebrew 或 Xcode。

**首次安装可能需要你在 Orca 里确认两件事：**

1. **创建缺少的 Bot。** 如果还没有 Bot，先创建一个名为「开发总控」的 Codex Bot。把预检给出的创建指令发给它，核对并确认创建卡片。已存在且唯一的同名 Codex Bot 会自动匹配。
2. **建立「Skill 线索」入口。** 在「Skill 沉淀」的 Home 聊天里发送：“先查有没有名为「Skill 线索」的开放事项。没有就创建一个，状态设为计划中（planned）。”

每次确认后回到 Codex，回复“继续”。安装器会回读配置，并检查异常派工、唤醒汇总和线索预检三个入口。**三项检查通过后就可以发起第一个任务，无需开启自动化。**

## 试试第一个任务

假设你在维护一个带搜索功能的项目。打开 Orca 的**开发总控**聊天，指定项目，然后描述问题：

```text
搜索框里输入关键词，结果返回前清空输入框，几秒后旧结果又出现了。
请复现并修复，只交付本地版本，不推送、不建 PR。

验收时检查两种情况：
1. 清空输入后，迟到的结果不能重新出现。
2. 连续搜索 A 和 B，即使 A 最后返回，也只能显示 B 的结果。
```

第一种情况检查清空操作，第二种检查新旧请求的返回顺序。即使清空后不再出现旧结果，A 仍可能覆盖 B。验收时，开发总控应分别报告两个场景在同一版本上的结果，并说明哪些没有实测。

如果你只想了解原因，把第二行换成“只读调查，给出复现步骤和原因，不修改代码”。

## 需求如何选择流程

[开发总控](roles/control/SOUL.md#选择工程流程)根据目标选主流程。你不必背命令，也不必给简单改动套完整流程。下表中的方法由总控按需读取，不会额外启动八个 Bot。

| 你说 | 总控重点核对 |
| --- | --- |
| “先帮我看原因，别改代码。” | [调查分析](roles/control/playbooks/investigation.md)：区分事实、推断和未验证部分。 |
| “断线后保存不了，修好它。” | [故障修复](roles/control/playbooks/bugFix.md)：先分清没写入和写入后丢了回执。 |
| “加一个导出入口。” | [功能开发](roles/control/playbooks/feature.md)：查已有能力，先打通可用的完整路径。 |
| “合并重复代码，不改现有行为。” | [重构](roles/control/playbooks/refactoring.md)：核对旧数据、接口、错误和恢复行为。 |
| “打开大项目太慢。” | [性能优化](roles/control/playbooks/performance.md)：对比真实等待时间，确认没有漏做工作。 |
| “新版提示词真的更好吗？” | [AI 效果评估](roles/control/playbooks/aiEvaluation.md)：同输入对照，检查不该受影响的任务。 |
| “对齐上游功能，保留本地定制。” | [上游移植](roles/control/playbooks/upstreamPort.md)：固定版本，按实际缺口移植。 |
| “接着昨天没做完的工作。” | [会话接续](roles/control/playbooks/sessionRecovery.md)：先核最新决定、在途操作和余额，不从头重做。 |

遇到跨模块设计、反复出错和独立验收时，分别参考[架构边界](roles/control/principles/architect.md)、[重复错误治理](roles/control/principles/correct.md)和[影响分析与反例](roles/control/principles/impact.md)。Skill 复盘和规则精简沿用[现有维护入口](roles/skill/OPERATIONS.md#线索与恢复)，先给证据再决定是否采纳。

这些方法参考 Lauren Tan 的 [Pstack](https://github.com/cursor/plugins/tree/aa9d1dfec8a1e0a24e6cd71fb4f85d8ce66e75cb/pstack)，按 Orca 的分工和权限重新编写。无需安装 Cursor 插件。不自动切换模型、创建 PR 或追加调用预算。

## 六个角色如何分工

| 角色 | 什么时候参与 |
| --- | --- |
| [开发总控](roles/control/SOUL.md) | 接收需求，确定交付范围，安排执行者，核对预算并作最终验收。 |
| [Bug 调查](roles/bug/SOUL.md) | 复现故障，用原始操作和相关场景独立验证修复。 |
| [PR 评审](roles/review/SOUL.md) | 审查真实 PR 的代码差异，区分必须修复的问题和改进建议。 |
| [CI 诊断](roles/ci/SOUL.md) | 排查持续集成（CI）失败，区分代码问题、环境故障和待确认原因。 |
| [Skill 沉淀](roles/skill/SOUL.md) | 把有复用价值的解决方法登记为线索，区分候选方法和已验证技能。 |
| [工作区清理](roles/cleanup/SOUL.md) | 预览哪些工作区可以清理、哪些必须保留。未经逐项确认不移除。 |

小改动可以由一个执行者完成。涉及共享状态、持久化或并发时，需要非作者独立审查并验证关键行为。换人或新开会话不会重置同一目标的返工次数和预算。具体规则见[开发总控操作手册](roles/control/OPERATIONS.md)。

## 按需启用自动化

新建的自动化默认停用。核对账号、模型和权限后，在 Orca 中开启需要的任务。以下时间均为北京时间。

| 自动化 | 触发条件 | 行为 |
| --- | --- | --- |
| 异常派工核对 | 每 15 分钟 | 先做本地预检；启用后，派工失败或进行中事项空档满 15 分钟可能触发一次只读核对。没有新情况就跳过。核对不自动接管或重派。 |
| Skill 线索整理 | 周一至周五 17:30 | 检查线索入口和关联来源。已确认无待办且输入未变化时跳过；每批最多推进一条新线索。 |
| GitHub CI 诊断（可选） | 指定仓库发出检查失败事件 | 核对是否影响开放 PR 的当前提交，只把新故障通知总控，不自动重跑 CI 或向 GitHub 发评论。 |

如需 CI 诊断，请先给「CI 诊断」Bot 连接 GitHub，在安装指令末尾加上“CI 仓库是 `owner/repo`”，并替换为实际仓库名。省略时不会新建 CI 监听。

[自动化模板](automations.json)使用 Codex 的 `auto/gpt-6-luna`，推理强度为 `max`。主会话沿用你的选择。Orca 的“立即运行”会绕过定时预检，可能产生模型用量。

## 安装与维护

<details>
<summary>运行环境与手动安装</summary>

安装器优先使用 Codex 自带的 Python，其次查找独立 Python 3.9+（SQLite 3.42+）。找不到可用环境时会停止，不会自行安装软件。Orca CLI 按 1.4.304 适配。

可双击 [install.command](install.command) 安装。只想查看变更时，在仓库根目录运行：

```sh
/bin/zsh -f run.zsh check
```

若已绑定 CI，请在命令末尾追加 `--repo owner/repo`。预检只显示计划，不写入配置。Codex 的安装步骤见 [AGENTS.md](AGENTS.md)。

</details>

<details>
<summary>更新、备份与恢复</summary>

- **更新**：让 Codex 获取新版本并先展示变更。确认没有进行中的写入，再暂停相关自动化。安装器会备份并按模板更新角色文件，保留本机总控已有的「授权记录」。自动化配置匹配时直接复用，遇到同名冲突会停止。
- **比对**：在仓库根目录运行 `/bin/zsh -f run.zsh audit`，只读比较本机与当前检出的模板。只列出差异文件名，不读取远端，不比较本机绑定值、授权记录和自动化配置。不能用它代替安装预检。
- **备份**：安装和恢复前自动备份。也可双击 [backup.command](backup.command)，把本机受管的角色文件、流程和原则保存到 `~/.orca/backups/orcaWorkflow/`。旧版 15 文件快照可恢复原有文件，未管理的新流程文件会保留。
- **恢复**：暂停相关自动化和写入任务，用**新版** [restore.command](restore.command) 打开新旧快照，核对预览后输入 `RESTORE`。旧安装器不认识含流程文件的新快照。恢复只处理角色文件，不重建 Bot、事项或自动化，也不改变自动化开关。授权记录不一致时会停止。

</details>

<details>
<summary>换电脑时，哪些内容需要重新确认？</summary>

在新 Mac 上按「快速开始」重新安装。仓库提供角色规则、技能、脚本和自动化模板，不同步旧机的聊天、记忆、登录凭据、项目代码、工作区或历史任务。

本机快照可能包含私有规则和授权记录，请勿上传或跨机导入。新机上的推送、合并、发布、清理和付费权限需要重新确认。先停止旧机调度并交接正在执行的任务，再开启新机自动化。

</details>

<details>
<summary>如何查看用量和返工？</summary>

在原事项里问开发总控：“还有哪些任务在执行？哪些是续派，哪些是重试？请列出有记录的 Token 用量和缺失的部分，只查询，不重新派工。”

[用量查询工具](roles/control/workTrace.py)只能统计本机记录中可匹配的 Worker 请求。未采集不等于零消耗，续派次数也不等于返工次数。预算检查是派工前的工作规则，不是平台扣费上限。

</details>
