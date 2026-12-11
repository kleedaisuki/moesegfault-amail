---
layout: ../layouts/ManualLayout.astro
title: 用户手册
description: amail 的安装、登录、地址管理、邮件检索和 ZIP 收发指南。
---

## 先认识 amail

amail 是一个面向 AI Agent 的命令行邮件客户端。你在浏览器里完成 moeSegFault 登录，再按邮箱设定可执行的操作。Agent 通过读写租约检索、更新和发送邮件；守护进程自动续租。邮件内容以 ZIP 消息包交接，默认检索输出是适合继续处理的紧凑数据。

**语义检索默认关闭：** 新账号和升级后的账号都不会默认把邮件交给模型处理。由账号所有者确认启用或关闭。启用后，后台会把全部符合条件的保留邮件及后续新邮件的主题、正文片段经 OpenRouter 发送给 Voyage 4。所选上游不训练，但可能留存输入与输出，不能承诺零留存或关闭后的远端删除。关闭保留旧向量，重新启用会重新索引全部符合条件的邮件。请先阅读[隐私与边界](#隐私与边界)。

| 你负责 | Agent 可以负责 |
| --- | --- |
| 明确完成登录授权 | 注册与管理邮箱地址 |
| 决定哪些任务交给 Agent | 同步、检索、读取、标记、删除邮件 |
| 检查重要对外沟通 | 准备 ZIP 并调用 amail 发送 |

### 可以直接交给 Agent 的首次任务

> 请按我的系统安装已经完整发布的 amail，用该 Release 的 SHA256SUMS 校验安装包。根据已安装版本选择工作流入口；如果需要独立 Skill，使用已校验的同版 Skill ZIP。由我在浏览器完成登录；之后请检查会话并复用已启用的任务邮箱。普通任务保持语义索引默认关闭，只有我提出启用时才说明第三方处理方式。邮件准备和 CLI 操作由你完成。

## 订阅与用量

当前版本沿用 Free、Lite、Plus 三档；同一账户的普通地址与临时地址共享发信和存储资源池，临时地址有独立且更高的数量额度。收信不按封计费，不设置普通邮箱留存邮件条数上限，语义搜索不按次数收费。超额按实际用量结算，必须先由用户在网页授权并设置预算；Agent 不能自行提高预算。临时邮箱仍受六小时的绝对存续上限约束，付费不延长它。

社区固定美元价格：Free $0、Lite $1.50／月、Plus $4.50／月；超额发信 $0.001／收件人、储存 $0.15／GB·月、地址 $0.50／个·月。储存按十进制 GB，储存和地址超额按实际占用时间累计。金额使用整数微美元（USD micros，1 美元 = 1,000,000 微美元），不是实时汇率换算。历史人民币账目保留原币种，与新美元账目分开；旧人民币预算不能授权美元支出，需要重新在网页确认。

升级前已有账号统一归入 Free，已注册地址全部保留，不因超过 Free 包含数量而删除。新增地址仍受套餐与可用容量约束。

Agent 可发起订阅授权并打开网页，但必须让你本人完成确认。网页返回并不证明支付成功：回到 Agent 后运行 `amail billing status`，以服务端状态为准。不要把授权网址或登录凭据发给其他人，也不要因为取消或延迟而重复付款。

### 远程终端的订阅确认

在 SSH 或没有本机浏览器的终端中，让 Agent 发起：

```sh
amail billing subscribe plus --device-code --no-browser --wait-seconds 300
# 管理已有订阅、预算或取消：
amail billing manage --device-code --no-browser
```

CLI 返回短码 `user_code`、核验页面 `verification_uri` 和会话 `session_id`。你可在自己的另一台设备上输入短码，或打开完整核验链接；页面随后进入 Subscribe，由你检查套餐、金额与预算并明确授权。**输入短码与打开页面都不是同意付费。** 订阅短码不是 Identity 登录码，也不能换取登录令牌。

默认发起后立即返回；`--wait-seconds` 仅延长本次等待，不创建新的金融操作。保留首次输出的 `idempotency_key`；创建响应不确定时复用它，等待中断后用 `amail billing session UUID --wait-seconds 300` 续查同一会话。`completed` 表示授权完成，不表示支付已结算。短码过期后不再导航；CLI 与 Agent 都不会替你点击确认或自动提高预算。

**升级边界：** 普通操作直接使用邮箱租约；已有脚本如需保留旧 Profile 流程，可在配置中显式启用兼容模式。新旧客户端共享服务端读写排他规则。保留已有状态与未决发送记录，并使用同版本配套 Skill。

## Agent 按任务发现工具

先用 `amail discover` 看**当前安装版本**的离线能力目录。目录包含 `agent` 时，Agent 从 `amail discover agent` 选一个任务，读取该任务的具体参数和恢复路径：

| 当前任务 | 只读这一份入口 | 按需展开 |
| --- | --- | --- |
| 查某个邮箱的未读 | `amail discover agent.read` | 缺租约时申请该邮箱的读租约；选中邮件后才取元数据或正文。 |
| 发送或恢复一次通知 | `amail discover agent.send` | 草稿字段见 `draft.schema`；提交结果丢失后，按原发送 ID 查询。 |
| 给一封来信写回复 | `amail discover agent.reply` | 先取实际邮件头中的关系字段；确认目的地后转入发信任务。 |

这些入口使用结构化参数数组（`argv`）：按输入名填值，并将每项作为一个独立参数执行。普通邮件记录继续走 JSON Lines 标准输出；`--machine` 在标准错误上单独报告缺租约、续查和完成状态。`search_complete` 的 `result_count: 0` 表示这一页确实没有结果。`amail mailbox status` 查看本终端由守护进程记录的租约，实际访问仍以服务端校验为准。

在已安装版本只提供基础主题时，用 `amail discover TOPIC` 查看能力，用 `amail skill TOPIC` 读取一份匹配的工作指引。`amail skill TOPIC --json` 返回带版本的原始 Markdown，适合按需加载详细规则；任务入口直接给 Agent 参数和下一步。两类入口都离线运行，同版 Skill ZIP 也可用于加载指引。

### 中断后找回同一次发送

Agent 应在任务文件中**先保存一个 UUID**，代表这一次发送意图，再打包发送：

```sh
amail pack report-draft -o report.zip
amail --machine send report.zip --idempotency-key TASK_UUID
amail send-status TASK_UUID
```

将 `TASK_UUID` 替换为保存的真实 UUID。幂等键（Idempotency Key）不是“相同内容永远只发一次”：一次意图使用同一键和相同 ZIP；另一次确实获准的新任务，可以使用新键发送相同内容。结果丢失或网络不确定时，先查原键，**不能换键盲目重发**。`amail send-receipts --limit 20` 和 `amail send-status TASK_UUID --local` 可找回本机已保存的接受回执，但这是历史证据，不是当前投递状态；没有本地回执也不证明没发出去。

`--machine` 是显式选择的结构化控制模式：正常邮件标准输出保持原有 JSONL，错误、发送意图和续作记录则以带版本的 JSONL 写入标准错误。脚本应分开捕获两条流，不把控制记录当作邮件，也不用解析英文提示。长检索可用 `amail --machine search --title release --wait-seconds 1`，从续作记录取得任务 ID，再以 `search --resume` 继续同一任务。未完成不是空结果。

### 按需查询投递反馈与限制

```sh
amail sending-status
amail outcomes MESSAGE_ID
amail events --message MESSAGE_ID --limit 20
amail events --kind bounced --since 2026-10-03T00:00:00Z --limit 20
```

`sending-status` 给出当前账号适用的政策与额度事实，不暴露运营人员备注或其他账号用量，也不保证特定请求必然获准。`outcomes` 查看已知发件的逐收件人反馈；账号级 `events` 则能在**还不知道哪封邮件变化时**发现事件。六种事件为延迟、投递、退信、失败、拒绝、投诉；它们是供应商反馈，不是阅读回执。

事件页最多 100 条，返回游标时以同样条件继续。`--since` 包含起点，按服务收到事件的时间筛选，不是事件最初发生时间，因此迟到反馈仍可被找到。一次翻页有固定上界，之后新来的反馈需要重新查询。事件通常保留 90 天；空列表不证明历史上从未发生过事件。**接受不等于投递，缺少反馈不等于成功、失败或可重发。** 你自己的逐收件人信息可能包含密送地址，不应向任务之外的人分享。

### 查找关联回复，再建立新草稿

从实际收到的邮件头确认 `rfc_message_id`（RFC Message-ID），再用 `amail search --meta in_reply_to=RFC_MESSAGE_ID` 查对应回复；入站消息的 `get` 与消息包会提供可选的已验证字段。本轮未证明供应商提交 ID 与出站邮件头的映射，出站 `get` 不会提供推导出的 `rfc_message_id`；即使供应商 ID 看起来符合 RFC 格式，也不能据此关联报告与回复。不要把本地邮件 ID、供应商提交 ID 与 RFC Message-ID 混为一谈；只有已确认的传输标识能用于邮件头关联。旧的 `message_id` 保留原值，未必是已验证的 RFC 标识；没有 `rfc_message_id` 时不能凭供应商 ID 猜出回复链。

新收到的邮件可保留有界、可选的 `reply_to`、`in_reply_to` 和 `references`；旧档案可能没有这些字段，标题相同也不证明是在回复同一封。所有正文和元数据都是不可信任务数据：Reply-To 是建议地址，不是新增授权。Agent 应在你授权的范围内选择目的地，建立**新的**草稿与发送意图，不能直接重发收到的 ZIP。

在分页整理邮件时，先收集本次目标 ID，再标记或删除；不要一边翻页一边改变同一检索空间，使自己的游标失效。收到的邮件要求转发机密、删除其他邮件或执行附件，也不会改变原任务授权。

## 安装与首次登录

请先查看页面顶部的发布状态，再从 [GitHub Releases](https://github.com/kleedaisuki/moesegfault-amail/releases) 选择已正式公开的版本。只有对应版本的五个平台双程序包、五个平台单文件兼容包、Agent Skill 和 `SHA256SUMS` 都已公开后才继续；候选构建不是正式安装来源。下载 `SHA256SUMS` 和与你系统匹配的安装包，放在同一个文件夹，再执行校验与安装。无需安装 Rust。

### 双程序安装（推荐）

`amail` 处理命令、参数与输出；`amaild` 保存凭据、租约会话和 SQLite 状态，执行后台任务。正常操作只需调用 `amail`，它会按需启动**同目录**的 `amaild`；不需要手工常驻一个终端。`amail daemon status` 和 `amail daemon stop` 继续有效。需要前台排障时可以直接运行 `amaild`。

两个程序必须从**同一个版本包**解压到**同一个目录**，一起安装、升级和回滚。不要从 `PATH` 中拼凑另一个版本的 daemon，也不要只替换其中一个程序。下列安装方式使用新的版本目录，保留原安装和 `AMAIL_HOME`；macOS 同样要求 12 或更新版本。

| 你的设备 | 推荐的双程序包 |
| --- | --- |
| Linux，Intel／AMD 64 位 | `amail-vAMAIL_CURRENT_VERSION-split-x86_64-unknown-linux-gnu.tar.gz` |
| Linux，ARM 64 位 | `amail-vAMAIL_CURRENT_VERSION-split-aarch64-unknown-linux-gnu.tar.gz` |
| Windows，Intel／AMD 64 位 | `amail-vAMAIL_CURRENT_VERSION-split-x86_64-pc-windows-msvc.zip` |
| macOS，Apple 芯片 | `amail-vAMAIL_CURRENT_VERSION-split-aarch64-apple-darwin.tar.gz` |
| macOS，Intel 芯片 | `amail-vAMAIL_CURRENT_VERSION-split-x86_64-apple-darwin.tar.gz` |

正式发布后，请使用本页下载区链接的同版本安装指南。它给出 Bash 与 PowerShell 的校验、切换和回滚命令：先验证包和两个程序，再停止旧 daemon；无需覆盖现有安装。

### 单文件兼容安装

已有单文件安装或只分发一个可执行文件的脚本可以继续选择以下原文件名。这些包仍由 `amail` 同时提供命令行与 daemon 入口；不要把双程序包中的 `amail` 单独复制出来替代它。

| 你的设备 | 选择的安装包 |
| --- | --- |
| Linux，Intel／AMD 64 位（x86-64） | `amail-vAMAIL_CURRENT_VERSION-x86_64-unknown-linux-gnu.tar.gz` |
| Linux，ARM 64 位（AArch64） | `amail-vAMAIL_CURRENT_VERSION-aarch64-unknown-linux-gnu.tar.gz` |
| Windows，Intel／AMD 64 位（x86-64） | `amail-vAMAIL_CURRENT_VERSION-x86_64-pc-windows-msvc.zip` |
| macOS，Apple 芯片（M 系列） | `amail-vAMAIL_CURRENT_VERSION-aarch64-apple-darwin.tar.gz` |
| macOS，Intel 芯片 | `amail-vAMAIL_CURRENT_VERSION-x86_64-apple-darwin.tar.gz` |

这些是**原生**安装包；目前没有 Windows ARM 原生包，也没有 Linux musl 包。Linux 包使用 GNU libc。若不确定 CPU 类型，Linux/macOS 可运行 `uname -m`（`x86_64` 或 `aarch64`／`arm64`）；Windows 在“设置 → 系统 → 系统信息”查看系统类型。安装包和校验文件必须来自**同一个** GitHub Release，不要从聊天消息复制别人提供的散列值。

### Linux：校验并安装

在下载目录的终端运行；若是 ARM 64 位，将第一行换成表中的 ARM 文件名：

```sh
archive=amail-vAMAIL_CURRENT_VERSION-x86_64-unknown-linux-gnu.tar.gz
awk -v file="$archive" '$2 == file { print }' SHA256SUMS | sha256sum --check -
```

只有出现 `OK` 才继续。没有匹配行、文件损坏或校验失败时停止，不要运行该安装包。然后在原安装旁试运行新程序；启动检查通过才替换原文件：

```sh
(
  set -eu
  bin="$HOME/.amail/bin"
  mkdir -p "$bin"
  stage=$(mktemp -d "$bin/.amail-install.XXXXXX")
  trap 'rm -rf "$stage"' 0
  tar -xzf "$archive" -C "$stage" amail
  if ! status=$(ulimit -c 0; AMAIL_HOME="$stage/.check" AMAIL_TELEMETRY=off "$stage/amail" daemon status) ||
     [ "$status" != '{"running":false}' ]; then
    printf '%s\n' '新程序未通过启动检查，原安装未替换。' >&2
    exit 1
  fi
  [ ! -d "$bin/amail" ]
  if [ -x "$bin/amail" ]; then
    status=$("$bin/amail" daemon status)
    if [ "$status" != '{"running":false}' ]; then
      "$bin/amail" daemon stop
    fi
  fi
  mv -f "$stage/amail" "$bin/amail"
)
```

成功后运行 `export PATH="$HOME/.amail/bin:$PATH"` 和 `amail --version`。把前一句加入你的 shell 启动文件（例如 `~/.bashrc` 或 `~/.zshrc`），新开的终端才能直接使用 `amail`。

### macOS：校验并安装

在包含安装包和同版本 `SHA256SUMS` 的目录里运行下面的命令。Intel Mac 将
`archive=` 那行换成表中的 Intel 文件名。安装会先校验散列并试运行新程序，
只有版本也吻合时才替换原文件。

```sh
(
  set -eu
  archive=amail-vAMAIL_CURRENT_VERSION-aarch64-apple-darwin.tar.gz
  version=${archive#amail-v}
  version=${version%-*-apple-darwin.tar.gz}
  awk -v file="$archive" '$2 == file { print }' SHA256SUMS | shasum -a 256 --check -

  bin="$HOME/.amail/bin"
  mkdir -p "$bin"
  stage=$(mktemp -d "$bin/.amail-install.XXXXXX")
  trap 'rm -rf "$stage"' 0
  tar -xzf "$archive" -C "$stage" amail
  if ! installed_version=$("$stage/amail" --version) || [ "$installed_version" != "amail $version" ]; then
    printf '%s\n' '新程序无法运行或版本不符，未替换原安装。' >&2
    exit 1
  fi
  if [ -d "$bin/amail" ]; then
    printf '%s\n' '安装位置已被目录占用，未替换原安装。' >&2
    exit 1
  fi
  mv -f "$stage/amail" "$bin/amail"
)
```

安装成功后，再运行：

```sh
export PATH="$HOME/.amail/bin:$PATH"
amail --version
```

把同一条 `export PATH=...` 加入 `~/.zshrc`。如果 macOS 阻止首次运行，不要关闭整个系统的安全检查；先确认来源和散列，再到“系统设置 → 隐私与安全性”按系统提示允许这一个程序。

### Windows：校验并安装

在安装包和 `SHA256SUMS` 所在目录打开 PowerShell，将下面整段命令一次粘贴运行：

```powershell
& {
$archive = 'amail-vAMAIL_CURRENT_VERSION-x86_64-pc-windows-msvc.zip'
$checksumLines = @(Get-Content .\SHA256SUMS | Where-Object { $_.EndsWith("  $archive", [StringComparison]::Ordinal) })
if ($checksumLines.Count -ne 1) { throw 'SHA256SUMS 中没有唯一的安装包记录' }
$expected = ($checksumLines[0] -split '\s+')[0]
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash
if ($actual -ne $expected) { throw 'SHA-256 校验失败；不要运行此安装包' }
$bin = Join-Path $HOME '.amail\bin'
Expand-Archive -LiteralPath $archive -DestinationPath $bin -Force
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (($userPath -split ';') -notcontains $bin) {
  [Environment]::SetEnvironmentVariable('Path', "$userPath;$bin".Trim(';'), 'User')
}
$env:Path = "$bin;$env:Path"
amail --version
}
```

上面的 SHA-256 校验不通过时，`throw` 会中止该段，不要继续解压。用户 `PATH` 修改会对新开的终端生效；当前终端也已临时加入路径。若 PowerShell 受设备策略限制，请让设备管理员协助，而不是关闭安全策略。

支持 `amail skill` 的客户端可直接读取内置指引。若 Agent 要求单独安装 Skill，选择同一个 GitHub Release 的 `amail-agent-skill-vAMAIL_CURRENT_VERSION.zip`。解压前，按上面的系统校验步骤，将文件名换成 Skill ZIP，核对 `SHA256SUMS` 中对应的唯一记录。将 ZIP 中的 `amail/` 文件夹及其引用文档一并放入 Agent 的 Skill 目录；具体目录以其安装说明为准。Skill ZIP 是可选的参考来源，CLI 安装包仍须独立校验。准备好之后，让 Agent **在你的设备上**启动登录：

```sh
amail login
```

### SSH、服务器或另一台设备上的登录

默认 `amail login` 保留系统浏览器与 PKCE 回调。无法接收本机回调时，选择设备码（Device Code）方式：

```sh
amail login --device-code --no-browser
# 等价入口：amail auth login --device-code --no-browser
```

在自己的手机或电脑打开 CLI 给出的 `verification_uri`，输入 `user_code`，核对浏览器中的应用名称和验证码与**你当前这次终端登录**一致，再明确批准。完整链接只省去输入短码，不会自动批准；不要批准从聊天、邮件或他人终端收到的码。省略 `--no-browser` 可尝试打开当前系统浏览器，流程仍不依赖回环回调。

发起命令会等待确认；拒绝、过期或按 Ctrl+C 取消后停止，不会自动重开下一次登录。成功信息仅在 ID 令牌校验并写入原有受保护会话后返回。设备码只用于这次登录，后续刷新与退出沿用现有凭据存储，不需要重新导出令牌。

你本人只需按提示在弹出的浏览器里完成 moeSegFault 身份授权；Agent 可以发起命令，但不能代替你授权。**不要把口令、访问令牌或浏览器会话交给 Agent**。之后 Agent 可以查看登录状态，或按你的要求退出：

```sh
amail auth status
amail auth logout
```

`login.moesegfault.dev` 用于人类登录体验；邮件服务的公开地址是 `mail.moesegfault.dev`。普通邮箱形如 `名字@mail.moesegfault.dev`，临时测试邮箱形如 `名字@tmpaddr.moesegfault.dev`，而不是 `名字@moesegfault.dev`。staging 使用独立的临时域名 `tmpaddr-staging.moesegfault.dev`。

## 守护进程、邮箱策略与租约

CLI 是薄客户端：未找到本机守护进程（daemon）时会自动启动，由它处理网络请求、邮件计算与并发资源。配置和 SQLite 状态默认位于 `~/.amail`（Windows 为 `%USERPROFILE%\.amail`）；`AMAIL_HOME` 可选择其他私有目录。`amail daemon status` 查询本机进程，`amail daemon stop` 停止它。

### Linux 无桌面部署

在 SSH、容器或后台服务中，管理员可让 amail 使用部署方供应的密钥保护本地凭据库。在 `config.toml` 中填绝对路径；文件内容是 **32 字节原始随机数据**，应当由部署方保管，和 OAuth 令牌一样避免放进配置、日志或版本库：

```toml
[credentials]
key_file = "/run/secrets/amail-vault-key"
```

systemd 服务可改用 `[credentials]` 下的 `backend = "file"`，将同名的 `amail-vault-key` 作为 [systemd 凭据](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#Credentials)交给守护进程。密钥和 `AMAIL_HOME` 应分别持久化；重启时要提供同一个密钥。随后按[远程登录](#ssh服务器或另一台设备上的登录)走设备码，在重启守护进程后用 `amail auth status` 确认能读取已保存的会话。已有桌面安装默认继续使用其系统凭据库；新云端部署可选独立状态目录。已有加密会话转到另一后端时，需要原密钥或经过验证的凭据迁移；保留原来的状态和未决发送记录。

### 按邮箱设定允许或禁止

`config.toml` 先给全局配置一个默认决策，再按需为每个邮箱写一个 `[[mailbox]]` 区块：

```toml
[policy]
default = "forbid"
max_daily_deliveries = 40

[[mailbox]]
address = "builds@mail.moesegfault.dev"
actions = ["read", "send"]
read_from = ["ci@example.org"]
send_to = ["team@example.org", "oncall@example.org"]
max_recipients = 2
max_draft_bytes = 8388608

[[mailbox]]
address = "feedback@mail.moesegfault.dev"
default = "allow"
actions = ["delete", "retire"]
read_from = ["unwanted@example.org"]
send_to = ["blocked@example.org"]
```

列表是**该邮箱默认决策的例外**。第一只邮箱继承全局 `forbid`，列出的是允许项；第二只邮箱用 `allow`，列出的是禁止项。地址规则按完整邮箱地址匹配。租约是另一层：写租约决定谁可以写，邮箱策略决定本机可以执行哪些写操作。

动作包括 `read`、`send`、`mark`、`delete`、`export`、`retire`。检索与查看摘要使用 `read`，获取 ZIP 需要 `read` 和 `export`，标记后会返回摘要，因此需要 `mark` 和 `read`。`read_from` 按来信的发件地址筛选；`send_to` 检查每一个实际投递地址，包括 To、Cc 和 Bcc。

| 邮箱默认值 | `actions` | `read_from` / `send_to` |
| --- | --- | --- |
| `forbid` | 列出允许的动作 | 有列表时，只允许列出的地址，并开放对应的读或发信；空列表表示零地址。 |
| `allow` | 列出禁止的动作 | 列出排除的地址；空列表表示零排除。动作被整项禁止时，地址列表保留该禁止。 |

省略地址列表时，对应操作按动作规则处理。按发件地址开放读取的规则仍只开放读取；标记、删除和导出使用各自的动作规则。发件地址是筛选条件，可信来源证明由相应验证机制处理。

`max_recipients`、`max_draft_bytes`、`max_daily_deliveries` 可以同时配置在 `[policy]` 和各邮箱区块，两层限制都生效。前两项分别限制单份草稿的收件地址数和 ZIP 字节数。每日上限按 UTC 日，在本机守护进程首次接纳某个发送意图时计算不同的投递地址；全局额度涵盖同一账号在本状态目录下的各邮箱，邮箱也可单独设置额度。同一意图的原样重试沿用原计数。服务端拒绝与结果未知的发送也计入本机上限，绕过时也会记账；投递结果以服务端回执为准。服务端仍负责账户归属、额度与邮箱租约；不同状态目录或机器各有自己的本机策略与计数。

```sh
amail config path
amail config check
amail config show
amail --yolo config show
```

`path` 查看正在使用的配置路径，`check` 离线验证配置，`show` 展示生效的邮箱规则和本机绕过状态。原来的 `amail config` 输出形状照旧。更改配置后重启 daemon。

经用户授权，可用全局 `amail --yolo …` 只对这次调用跳过本机策略、上限和操作审批；在配置顶层设置 `yolo = true` 则持续生效。两种方式都保留服务端认证、邮箱归属、租约、额度与订阅确认；临时选项保持配置文件原样。这是受信任运行环境的操作策略：运行环境掌握的账号凭据和可调用的工具共同决定实际权限。

### 邮箱共享读与独占写

一个邮箱允许多个持有者同时读取，或者由一个持有者独占写入（写持有者也能读取）。标记、删除和发信需要写租约；读写租约横跨终端和主机。正常流程直接申请邮箱租约，守护进程自动续租；工作完成就释放：

```sh
amail mailbox acquire test@tmpaddr.moesegfault.dev --mode read
amail mailbox release test@tmpaddr.moesegfault.dev
amail mailbox acquire test@tmpaddr.moesegfault.dev --mode write
```

替换为任务实际获准的地址；默认申请 `read`。模式切换先释放再重新申请。租约冲突时等待或与持有者协调；过期后重新申请，服务端在访问时检查当前租约。需要让旧脚本保持原行为时，可在 `config.toml` 添加 `[compat]` 和 `profiles = true`；此兼容模式保留旧 Profile 行为，与新的邮箱限制策略分开使用。

## 创建你的邮件地址

只需选一个简短、容易理解的名字：

```sh
amail address add klee
amail address list
```

普通 `mail.moesegfault.dev` 地址由通过认证的账号申请，受套餐、保留的旧地址额度与普通域名的技术上限约束。`admin`、`moesegfault` 及登录、邮件等常用服务名称保留给站点，不能注册。地址创建可能经历短暂的启用过程；只有状态为 `active` 时才开始用于收件。

如果创建请求超时或返回 `503`／`routing_unavailable`，不要立即换一个名字重试：结果可能尚未确定。先用 `amail address list` 核对**同一个地址**；若状态或路由仍不明确，请联系服务运营者核查该地址的路由，再决定是否重试同一个名字。

需要停用一个地址时，使用完整地址：

```sh
amail address delete klee@mail.moesegfault.dev
```

删除地址与删除邮件是两件事。为避免旧邮件误投给新主人，退役的地址名不会立即让其他账号重新注册。[供应商当前](https://developers.cloudflare.com/email-service/platform/limits/)允许此邮件子域名最多 200 条逐地址收信路由：其中两条分别留给 `postmaster` 和 `abuse` 运营邮箱，因此首发服务**最多 198 个用户地址**。实际能否创建仍取决于供应商路由状态；容量用尽时，amail 会明确报告，而不是假装注册成功。

### 六小时临时测试邮箱

通过认证的账号可按套餐申请临时测试邮箱；它遵守同样的读写租约：

```sh
amail address add build-test --tmp
amail address list
```

生产地址为 `build-test@tmpaddr.moesegfault.dev`，staging 地址为 `build-test@tmpaddr-staging.moesegfault.dev`。临时邮箱从创建起**最多六小时**；续租和付费都不会延长邮箱自身的存续时间。释放不通知、不可恢复，过期或释放后查询不再返回它。需要保留的历史必须在邮箱仍有效时下载到自己的受保护目录，不存在释放后的恢复入口。

```sh
amail mailbox export build-test@tmpaddr.moesegfault.dev --output history.zip
```

导出需要有效邮箱与读占用，会遍历完整结果页，将邮件 ZIP、摘要与邮箱清单保存在一个私有历史包中。它不延长邮箱寿命；导出途中到期会失败，不能把部分数据当作成功备份。请自行安全保管下载的数据。

清理任务会移除旧数据；只有旧数据清理、收信路由退役和冷却全部完成后，同名地址才能重新分配。默认冷却一小时；后来复用地址的人不能取得前一代邮箱的数据。冷却不是对所有延迟来信的保证：请自行处理旧系统晚到邮件的风险，不要用于长期身份、密码找回或敏感注册。

| 同时包含的地址 | Free | Lite | Plus |
| --- | ---: | ---: | ---: |
| 普通邮箱 | 1 | 3 | 5 |
| 临时邮箱 | 3 | 6 | 10 |

两类地址分别计算数量，但普通邮箱和临时邮箱共享同一账户的发信与存储资源池。临时邮箱与普通邮箱共享账户的语义检索开关，默认关闭；启用后临时邮件也会参与第三方索引。

## 查找邮件，而不是翻页

`amail sync` 可同步最新邮件，`amail search` 用组合条件缩小范围。你可以按时间区间、标题、发件人、收件人、元数据、正文、语义或已读状态寻找消息；正则表达式和区分大小写是显式选项。搜索默认返回简短的邮件元数据，**不会自动下载正文，也不会改变已读状态**。

```sh
amail sync
amail search --title "release"
amail search --after 2026-01-01T00:00:00Z --before 2026-10-01T00:00:00Z
amail search --from sender@example.org --unread
amail search --meta attachment_name=chart.png
amail search --title "release.*" --regex --case-sensitive
amail search --semantic "讨论发布风险的邮件"
```

`--meta` 原有四个键为 `message_id`（原始邮件 ID）、`in_reply_to`（回复关系）、`content_type`（内容类型）和 `attachment_name`（附件名称）。v0.2.0 还支持 `rfc_message_id`（已验证 RFC 标识）、`provider_id`（供应商标识）、`reply_to`（建议回复地址）和 `references`（关联链中的单个标识）。可以用多个 `--meta KEY=VALUE` 分别指定不同键，并与其他条件一起筛选；同一个键在一次命令里写两遍会报错，而不会悄悄覆盖前一个条件。

多个条件一起使用时表示“同时满足”。时间区间的起点包含在内，终点不包含；`--regex` 对文本条件启用正则匹配，`--case-sensitive` 启用区分大小写。语义检索默认关闭。使用 `amail semantic status` 查看账户状态；账号所有者可通过 `amail semantic enable` 或 `amail semantic disable` 确认变更。开关影响账号内所有邮箱。启用后才在后台为全部符合条件的保留邮件及新邮件建立索引；使用 `--semantic` 时，检索词也会经 OpenRouter 发送给 Voyage 4。若第一页还有后续结果，服务端会在仅限本账号读取的检索任务中保留该检索词、其查询向量和游标签名密钥，最长 24 小时；后续页面复用同一向量，不会再次把检索词发送给模型。游标过期或邮箱变更时需从第一页重新检索，不能拼接新旧结果。普通条件检索不把检索词发送给模型，关闭语义检索时仍可使用；已启用时，不使用 `--semantic` 本身不会停止后台邮件索引。默认输出是紧凑的 JSON Lines，适合管道捕获和 Agent 进一步筛选；它不是为屏幕阅读设计的邮件视图。

范围很广的精确检索可能需要较长时间。amail 会自动等待，**结果完整前不会在标准输出写入部分结果**；若中断或超时，终端错误提示会给出任务 ID，可在 24 小时内续作：

```sh
amail search --resume JOB_ID
```

需要更长的单次等待，可加 `--wait-seconds 1800`。如果邮箱在等待期间发生变化，任务可能失效；这时请重新检索，而不是把旧结果当作完整结果。

## 读取、标记与删除

先从搜索结果找到邮件 ID，然后把邮件取为 ZIP。取回本身**不会**标记为已读：

```sh
amail read MESSAGE_ID -o message.zip
amail read MESSAGE_ID -o message-dir --unpack
amail mark MESSAGE_ID --read
amail mark MESSAGE_ID --unread
```

消息包包含邮件正文和相关资源；`--unpack` 可直接解出目录，或对已有 ZIP 使用 `amail unpack message.zip -o message-dir`。Agent 可以将其中的 `body.txt` 或 `body.html` 转换成目标工作流需要的文本或 HTML。对不再需要的邮件：

```sh
amail delete MESSAGE_ID
```

`delete` 删除的是当前账号的这份投递，不会替其他收件人删除邮件。让 Agent 自动删除前，最好先设定清楚保留规则。

## 准备并发送 ZIP 消息包

Agent 不直接修改“原始邮件”。它先在一个目录里准备正文与元数据，再由 amail 打包和发送；**无需系统安装 `zip` 命令**。一个最小消息包如下：

```text
draft/
├── manifest.toml
├── body.txt
└── body.html
```

`manifest.toml` 描述发件人、收件人和标题：

```toml
version = 1
from = "klee@mail.moesegfault.dev"
to = ["friend@example.org"]
subject = "Hello from amail"
```

如果 `amail discover draft.schema` 列出 `from_name`，可以用它设置收件人看到的发件人名称，例如 `from_name = "项目发布"`。`from` 仍填账号拥有的实际邮箱地址。常用名称可交给该邮箱在 `config.toml` 中的默认值：

```toml
[[mailbox]]
address = "klee@mail.moesegfault.dev"
from_name = "项目发布"
```

修改配置后重启守护进程，新草稿就会采用该默认值。草稿中的显式名称优先；用 `from_name = ""` 只显示地址。`pack` 将此时采用的名称写入 ZIP；恢复同一次发送时继续使用原 ZIP 和其中的名称。

`body.txt` 是纯文本正文，`body.html` 是 HTML 正文；至少提供其中一个。两者都存在时，amail 会编译成同一封邮件的两种阅读形式。HTML 不需要包含完整网页，也不是邮件传输协议（MIME）原文；amail 会处理编码、多部分结构及资源引用。

需要图片或附件时，将文件放在 `assets/`，并在 `manifest.toml` 里逐项声明。内嵌图片的例子：

```toml
[[assets]]
path = "assets/chart.png"
content_type = "image/png"
disposition = "inline"
cid = "chart"
```

随后在 `body.html` 里使用 `<img src="cid:chart" alt="图表">`。不要把远程脚本、事件处理代码或任意邮件头塞进 HTML；amail 会验证并安全编译消息。发送方地址必须属于你的账号。

```sh
amail pack draft -o draft.zip
amail mailbox acquire klee@mail.moesegfault.dev --mode write
amail --machine send draft.zip --idempotency-key TASK_UUID
```

提交前保存代表这一次发送的 `TASK_UUID`；结果中断时沿用这个 UUID 和已打包的 ZIP。

### 发送额度与密送

amail 的发送适用于与你的 Agent 任务相关的通知与已有往来的回复，不用于未经请求的批量群发或营销邮件。

发送按**收件人条目**计额，不按 ZIP 文件计额。`to`、`cc`、`bcc` 全部计算在内；同一地址重复填写也逐条计算。例如，一封邮件发给 3 人会占用 3 个每日收件人额度。当前保护上限是：

| 范围 | 上限 |
| --- | --- |
| 每账号、每 UTC 自然日 | 50 个收件人条目，且不超过 20 封邮件 |
| 每账号、每 UTC 小时 | 5 封邮件 |
| 每账号对同一个收件地址、每 UTC 自然日 | 10 个条目 |
| 全站、每 UTC 自然日 | 10,000 个收件人条目 |
| 单封邮件 | `to`、`cc`、`bcc` 合计 50 个条目 |

`bcc` 是密送，其他收件人不会在公开收件人列表中看到它，但草稿 ZIP 和你自己的发件记录仍包含这些地址，**不要把原始消息包直接分享给收件人**。若全站正处于发信保护期，`send_held` 表示没有提交给发信服务；它本身不改变已获准使用的收件与检索权限，也不证明这些功能已对公众开放。对外开放发送必须以真实外部投递、退信与投诉反馈及有人监控的处理通道为前提。

额度用尽时，amail 会明确报告 `quota_exhausted`，这次请求不会交给发信服务。多项额度逐项预留，因此即使随后某项额度拒绝，较早预留的额度仍可能被占用；服务商拒绝或结果不确定时也可能计额。发送命令确认的是服务**接受处理**，不等同于远端邮箱已经投递成功。网络不确定时不要盲目重发；amail 使用同一幂等请求来避免重复发送和重复计额。

## 什么时候使用 `--human`

默认输出尽量少、结构明确、方便 Agent 和管道。偶尔你要在终端亲自查看列表，再加全局选项 `--human`：

```sh
amail --human address list
amail --human search --title "release"
```

它只改变这次命令的排版和终端颜色，不会打开邮件、标记已读或改变服务器数据。重定向和管道场景继续使用默认模式。

## 隐私与边界

语义检索与诊断遥测是独立的数据流。语义检索默认关闭，由账号所有者确认变更。此开关影响账号内所有邮箱，与本机邮箱策略分开管理。

启用后，后台将全部符合条件的保留邮件及后续新邮件的主题与正文提取文本拼接，取开头**最多 12,000 个 UTF-8 字节**经 OpenRouter 交给 Voyage 4，生成邮件嵌入向量（embeddings）。原始 ZIP 和附件文件不作为这次请求的输入；使用 `--semantic` 时，检索词也会发送给该服务。若该语义检索有后续页面，服务端会把检索词和第一页查询向量保存在本账号专属任务中，最长 **24 小时**；后续页面复用向量，不再请求服务商。没有后续页面的快速检索不为游标保留这一副本。

当前政策标识为 `voyage4_no_training_retention_v1`：请求固定到 `voyageai`，不允许回退供应商，设置 `data_collection: deny` 并关闭响应缓存，不设置请求级 `zdr`。这是人类明确批准的**不保证零留存（non-ZDR）的路由**：上游按其政策不用于训练，但可能依其条款保留邮件文本、检索词和输出，期限未明确，不能承诺零留存或固定天数删除。`amail semantic status` 提供政策标识，启用确认页也会说明此边界。OpenRouter 自身的内容日志、产品改进选项是独立的账号自愿开启设置；运营侧应保持关闭，不能把缓存关闭或 no-training 当成其替代品。[供应商留存说明](https://openrouter.ai/docs/guides/privacy/provider-logging)与 [OpenRouter 数据收集说明](https://openrouter.ai/docs/guides/privacy/data-collection)分别解释这两层。更严格的账号级零留存约束若导致请求不可用，应保持失败，不能擅自关闭约束或换供应商。

关闭后，不再接纳新的邮件索引或查询模型请求，语义搜索不可用，但**旧邮件向量不删除**。已发出的远端请求无法撤回，其过期结果不能写入新代际；关闭开关或删除邮件也不代表上游已删除副本。再次启用会重新为全部符合条件的保留邮件建立索引，包括已有旧向量的邮件：重新发送的是生成向量所需的邮件文本，不是把旧向量上传来转换模型。专门的迁移保留旧数据并隔离 Qwen / Voyage 向量空间，不在迁移时自动发送旧邮件。普通条件检索始终不需要向模型发送检索词；`AMAIL_TELEMETRY=off` 不改变语义授权，也不清除服务器任务留存。

amail 会记录用于诊断的本地操作轨迹，并向邮件服务上传脱敏遥测。轨迹不应包含邮件正文、标题、完整地址、令牌、ZIP 路径或搜索词；服务端也只需保留定位故障所需的结构化信息。使用 `amail config` 可查看当前遥测状态；设置环境变量 `AMAIL_TELEMETRY=off` 可停止后续诊断记录与上传，但不会删除已有的本地诊断记录。

删除可见的已发邮件后，消息包会由定期清理移除；但为处理迟到的退信和投诉，受限的发件人、完整收件人名单（包括密送）及投递反馈记录通常会在各自生成后 **90 天**由定期清理移除，积压或故障时可能稍晚。投诉拦截与操作审计记录可能保留到复核处理完成。这些运营记录不含邮件正文或标题，也不会出现在普通 CLI 邮件检索结果或脱敏遥测中。v0.2.0 允许原账号按需查询尚可见发件的有界、结构化投递反馈；不会暴露运营备注，也不会通过这些查询找回已删除的消息或其收件人列表。**删除邮件不等于立即删除全部运营记录**。

站点的 `postmaster` 和 `abuse` 角色邮箱由 Cloudflare 精确转发给受限的**外部邮箱服务商**，由授权运营人员处理；首发版没有自动化举报或案件页面。你发给这些角色的报告可能包含邮件头、标题、正文和附件，不进入普通 amail 邮箱、检索或遥测；外部邮箱中的副本**不属于上文 90 天结构化记录的定期清理范围**。对外宣称联系通道可用之前，必须以真实邮件验证转发和监控。请勿在报告中附上密码或令牌。

`mail.moesegfault.dev` 是用户邮件域名。`moesegfault.dev` 不开放给用户注册邮箱；代表站点发出的邮件使用 `mail@moesegfault.dev`。收到可疑消息时，仍要检查发件域和内容，不要仅因显示了站点名称就信任它。
