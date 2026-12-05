# messenger：消息服务与钉钉直连通道

日期：2026-11-23 · 状态：已定

接入（ADR 0057）只定了 mrouteagent 这一侧的接口：外部程序把对话送进来，再从事件流取回结果。钉钉这一侧还要有一个程序收消息、转进 mrouteagent、把回复发回去。

这次在 mrouteagent 仓库里新增一个独立程序 **messenger**（消息服务）。它自己连钉钉，自己持有机器人凭据，经接入接口把对话接进 mrouteagent，不经任何中转服务。钉钉是它的第一个**通道**，以后别的通讯软件也作为通道接进同一个程序。mrouteagent 服务端一行不改，仍然不认识钉钉，只当服务端。

## 程序形态

- 目录 `messenger/`，和 `tui/`、`desktop/` 并列，有自己的 `pyproject.toml`：包名 `mrouteagent-messenger`，模块 `mrouteagent_messenger`，命令 `mrouteagent-messenger`。
- 只经 HTTP 调 mrouteagent 的接入接口，不 import 服务端代码；mrouteagent 的安装包里也不带它。
- 不监听任何端口：钉钉的 Stream 连接和 mrouteagent 的事件流都是它主动连出去的。
- 只做前台运行，`Ctrl+C` 停止；这一期不接桌面版的自动拉起（ADR 0065），也不写看护脚本。

## 核心与通道

```mermaid
flowchart LR
    钉钉 -- Stream --> 通道[钉钉通道]
    通道 -- 统一的来信 --> 核心
    核心 -- 接入接口 --> N[mrouteagent]
    N -- 事件流 --> 核心
    核心 -- 回复、进度 --> 通道
    通道 -- sessionWebhook 或 OpenAPI --> 钉钉
```

- **核心**（和平台无关）：调接入接口送消息、开新会话、中断、压缩、查状态；订阅事件流并把处理完的编号落盘；五个指令；排队提示；超过 1 分钟的「处理中」（每会话每天最多一条）；长回复拆分；状态、结果、失败提示的文字。
- **通道**（每个平台一个）：收消息并转成统一的来信（会话标识、会话名、群聊或单聊、发送人、消息 id、正文、引用、附加字段）；按附加字段把回复发回原处；显示进度和结果（钉钉用表情）；决定怎么 @ 人、一条消息多长。
- 一个进程按配置跑多个通道，每个通道对应 mrouteagent 里的一个**来源**，各自订阅自己的事件流、各记各的事件编号。这一期只实现钉钉通道。
- 附加字段由通道生成、由通道读回，核心不看里面的内容。

## 钉钉通道

### 收消息

- 用钉钉官方的 `dingtalk-stream` SDK 连 Stream，只订阅机器人消息。SDK 跑在**单独的线程和事件循环**里：它建连接时用同步的 `requests` 且不设超时，会卡住整个事件循环；它的 `start()` 还会吞掉取消。放进单独线程后，主循环不受它影响，退出时守护线程随进程结束。
- 收到即回 ack，处理交给主循环；按 `msgId` 记最近 10 分钟收过的消息，重推的直接丢弃（mrouteagent 对重复的 `message_id` 也不会再排队，这里是为了指令不被执行两次）。
- 丢弃：没有 `senderStaffId` 的（外部联系人、其他机器人），以及 `block_users`（staffId）、`block_groups`（群 id）黑名单里的。**默认放行**：机器人在可见范围内谁都能找到、能拉进任何群，而 mrouteagent 的工具不受限制（ADR 0001），隔离靠钉钉应用的可见范围和黑名单，由部署方负责。
- 会话对应：群聊 `group-<群 id>`，全群共用一个会话，会话名取群名；单聊 `dm-<staffId>`，每人一个，会话名取昵称。
- 只收文字。引用回复时把被引用的那条文字拼在前面；图片、文件、语音、富文本回复「暂不支持图片和文件，请发文字」。

### 附加字段

每条消息交给 mrouteagent 的附加字段：

| 字段 | 含义 |
| --- | --- |
| `via` | 固定为 `mrouteagent-messenger`，标明这一轮是本程序送进去的 |
| `chat_type` | `group` 或 `dm` |
| `conversation_id` | 钉钉的会话 id（`openConversationId`），群聊发 OpenAPI、贴表情都要用 |
| `user_id` | 发送人的 staffId，单聊发 OpenAPI、群里 @ 人要用 |
| `sender_nick` | 发送人昵称 |
| `msg_id` | 钉钉的消息 id，贴表情要用 |
| `session_webhook` | 这条消息带来的 sessionWebhook |
| `webhook_expires_at` | sessionWebhook 的过期时间（毫秒时间戳） |

- **只认自己的标记**：事件里的附加字段没有 `via = mrouteagent-messenger` 时整条跳过。两个程序用同一个来源接同一个 mrouteagent 时，不会接手对方的轮次。但两边仍会同时收到对方的事件，所以同一个来源只应该有一个程序在跑。
- sessionWebhook 存进了 mrouteagent 的数据库。它是能往这段对话发消息的地址，但钉钉给的有效期只有小时级（没给过期时间时按 90 分钟算），mrouteagent 和本程序又在同一台机器、同一个信任域里，可以接受。日志里不打印它。

### 回消息

- 通道顺序：sessionWebhook 没过期（离过期还有 60 秒以上）就先用它，失败或过期改走 OpenAPI。群聊用 `/v1.0/robot/groupMessages/send`，单聊用 `/v1.0/robot/oToMessages/batchSend`，`msgKey = sampleMarkdown`，机器人编码就是 AppKey。
- 定时任务的那一轮带的是这段对话最近一次的附加字段，sessionWebhook 多半已经过期，靠 OpenAPI 送达。
- **@ 人只在 sessionWebhook 上做**：正文末尾补 `@staffId`，请求里带 `at.atUserIds`。OpenAPI 没有 @ 字段，走它时不补，免得群里出现一串数字。
- 同一段对话的消息串行发送，「处理中」不会排到结果后面。同一个会话每天最多发一条「处理中」，按本地日期算，重启后仍有效；群里和单聊各自算一个会话。
- 结果发送失败时按 1、2、5、10、20、30、30、30 秒重试（约 2 分钟），钉钉回 4xx 不重试；「处理中」每次触发不重试，发送失败不占当天的名额。
- 每条消息都用 Markdown，标题 `mrouteagent`。

### 表情

| 时机 | 原消息上的表情 |
| --- | --- |
| 消息被 mrouteagent 收下 | 🤔思考中 |
| `progress` 事件（至多每 20 秒换一次） | ⏳3步·5工具 |
| 这一轮结束 | 🥳完成、⚠️失败、⏹已取消、⚠️超时 |

- 换表情是先撤旧的、再贴新的，同一条消息上的操作串行执行；表情接口遇到 5xx 或超时重试两次，最终失败只记日志。
- 一条消息贴上结束表情后，晚到的 🤔、⏳ 不再覆盖它。
- 表情状态只记在内存里。重启后不知道原消息上贴着什么，按「还贴着 🤔」先撤一次；撤错了只是一次失败的调用。
- 定时任务那一轮不动任何原消息的表情（附加字段里的消息 id 属于更早的一条消息）；由指令直接回复的（`/status` 等）不贴表情。

## 使用体验

和成员确认过的那套：

- `/new` `/stop` `/status` `/compact` `/help` 翻译成接入接口的开新会话、中断、查状态、压缩；其它 `/xxx` 照常交给模型。
- 上一轮还没跑完时又来消息：mrouteagent 排队，本程序回一句「已排队」。
- 由消息或 `/compact` 触发的一轮超过 1 分钟还没结束，先发一条「处理中」；每个会话每天最多一条，跨重启有效。
- 群里由消息触发的回复，第一条 @ 提问的人；定时任务的结果推回原会话，不 @ 人。
- 回复超过 6000 字拆成多条，最多 3 条，再多就截断并注明。失败回「❌ 这一轮失败：<原因>」。

## 配置与文件

都在 mrouteagent 数据目录（`MROUTEAGENT_HOME`，没设就是 `~/.mrouteagent`）下的 `messenger/` 子目录里，和 mrouteagent 自己的文件分开：

- `config.toml`：mrouteagent 的地址和令牌（令牌要勾「外部 API 接入」），以及一个或多个 `[[channels]]`。钉钉通道写 `source`、`source_name`、`client_id`（AppKey）、`client_secret`（AppSecret）、`block_users`、`block_groups`。`mrouteagent-messenger init` 生成带注释的模板，权限 600；POSIX 上文件别人能读时，启动会打一行警告。
- `last_event_id.<来源>`：每个来源处理完的最后一个事件编号，没有这个文件时用 `after=-1` 只收以后的事件，并记下 `ready` 事件给的起点。
- `progress_sent.<来源>.json`：每个会话当天是否发过「处理中」，按本地日期；换了日期自动清空，重启后不会重复发。
- `logs/messenger.log`：日志，同时输出到终端，按大小滚动。

`--config` 可以指定别的配置文件，事件编号和日志仍放在配置文件所在的目录。`mrouteagent-messenger check` 自检：检查配置，用令牌查一次 mrouteagent 的状态接口，用 AppKey、AppSecret 取一次钉钉的 accessToken；不建 Stream 连接，也不发消息。

```mermaid
sequenceDiagram
    participant 钉钉
    participant M as messenger
    participant N as mrouteagent
    M->>N: 订阅事件流 GET /api/integrations/events
    M->>钉钉: 建立 Stream 连接
    钉钉->>M: 群里 @机器人 / 单聊
    M-->>钉钉: ack
    M->>N: POST /api/integrations/messages（附加字段带 sessionWebhook、群 id、人 id）
    M->>钉钉: 原消息贴 🤔思考中
    N-->>M: turn_started / progress
    M->>钉钉: 1 分钟还没结束：当天首条才发「处理中」；表情换成 ⏳
    N-->>M: turn_finished（带回附加字段）
    M->>钉钉: sessionWebhook 发结果并 @ 提问的人（过期则 OpenAPI），表情换成 🥳完成
```

## 机器人与来源

- 每个 messenger 用自己的机器人。同一个机器人只能被一个程序连 Stream，两个程序同时连时，钉钉会把消息随机分给其中一个。
- 来源默认 `dingtalk`。和别的接入程序接同一个 mrouteagent 时各用各的来源；接手原有的会话时用原来的来源，并先停掉原来的程序。

## 权衡

- **直连钉钉**：不经中转服务，凭据只在本机，只做 mrouteagent 用得上的部分：收文字、回 Markdown、表情、黑名单。管理指令、事件订阅、卡片回调、图片文件都不要。代价是一个机器人只能给一个 messenger 用。
- **独立包**：mrouteagent 的安装包不背 `dingtalk-stream` 这类依赖，也守住了「mrouteagent 不认识钉钉」（ADR 0057）。代价是要单独安装。
- **核心和通道现在就分开，但只写钉钉**：配置格式一开始就按多通道设计，以后加平台不用改格式。不预先写别的平台的空壳。
- **默认放行**：与成员确认后的选择，便于在可见范围内直接用；代价是安全完全靠钉钉应用的可见范围和黑名单。
- **sessionWebhook 交给 mrouteagent 保存**：本程序几乎无状态，只记一个编号；代价是 mrouteagent 库里多了短时效的 webhook 地址。
- **表情状态不落盘**：重启时偶尔多撤一次或新旧表情并存，只影响观感，不影响结果。
- **这次不做**：图片和文件；按人或按群的白名单；钉钉以外的通道；桌面版自动拉起和看护脚本；管理类指令。
