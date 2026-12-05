# mrouteagent-messenger

消息服务：把通讯软件里的对话经「接入」（[ADR 0057](../docs/adr/0057-接入-外部系统凭访问令牌接入会话.md)）接进 mrouteagent。在钉钉里 @机器人 或单聊发文字，就是在和 mrouteagent 对话；mrouteagent 跑完一轮，结果发回原来的群或单聊，定时任务的结果也推回来。目前只有钉钉一个通道，它经 Stream 直接连钉钉，不经任何中转服务。设计与取舍见 [ADR 0070](../docs/adr/0070-messenger消息服务与钉钉直连通道.md)。

Messenger for mrouteagent: brings chat apps (DingTalk first) into mrouteagent through its integration API. It talks to DingTalk directly over Stream.

```mermaid
sequenceDiagram
    participant 钉钉
    participant M as mrouteagent-messenger
    participant N as mrouteagent
    M->>N: 订阅事件流（带最后处理的事件编号）
    M->>钉钉: 建立 Stream 连接
    钉钉->>M: @机器人 / 单聊
    M->>N: POST /api/integrations/messages
    N-->>M: turn_started / progress / turn_finished
    M->>钉钉: 回复（sessionWebhook 或 OpenAPI）、表情
```

## 用法

| 在钉钉里 | 效果 |
| --- | --- |
| 直接发文字 | 送进这段对话的 mrouteagent 会话；群里全群共用一个会话，单聊每人一个 |
| 引用一条消息再发 | 被引用的那条文字拼在前面一起送过去 |
| `/new` | 开新会话，之前的会话留在 mrouteagent 的「接入」页里 |
| `/stop` | 中断正在跑的这一轮，排队的消息一并取消 |
| `/status` | 会话、目录、模型、上下文占用、运行和排队情况 |
| `/compact [要保留什么]` | 把历史压缩成摘要 |
| `/help` | 帮助 |

- 只收文字：图片、文件、语音等回复「暂不支持图片和文件，请发文字」。
- 原消息上的表情：收下时 🤔思考中，跑的过程中换成进度（如 ⏳3步·5工具），结束后换成 🥳完成、⚠️失败、⏹已取消、⚠️超限（步数或时限用完，回复里带上模型给出的结论）。超过 1 分钟还没结束，先发一条「处理中」；同一个会话每天最多一条（按本地日期，重启后仍有效）。
- 群里的回复 @ 提问的人（只在第一条）；定时任务推送不 @。
- 回复超过 6000 字拆成几条发，最多 3 条，再多截断。
- 没有审批：mrouteagent 的工具不受限制。**谁能和机器人说话由钉钉应用的可见范围决定**，配置里只有黑名单。

## 一、建钉钉机器人

每个 messenger 用自己的机器人。同一个机器人只能被一个程序连 Stream：不要拿别的程序正在用的那个。

1. [钉钉开放平台](https://open-dev.dingtalk.com/) → 应用开发 → 企业内部应用 → **创建应用**。
2. 应用能力 → **添加机器人**，消息接收模式选 **Stream 模式**，发布机器人。
3. 权限管理 → 开通 `qyapi_robot_sendmsg`（企业内机器人发送消息权限）：sessionWebhook 过期后改走 OpenAPI、贴表情都要它。
4. 凭证与基础信息 → 记下 **Client ID（AppKey）** 和 **Client Secret（AppSecret）**。企业内部应用的机器人编码就是 AppKey，不用另配。
5. 版本管理与发布 → **发布应用**，**可见范围只设给要用它的人**。配置里默认谁都放行，可见范围是第一道门。

## 二、mrouteagent 一侧

- 「设置 → 接入设置」打开「启用接入」，刷新页面后顶部出现「接入」页。
- 「设置 → 系统 → 访问令牌」新建一个令牌并勾上「外部 API 接入」，给 messenger 用。

## 三、安装与配置

```bash
pip install -e ./messenger          # 在 mrouteagent 仓库根目录
mrouteagent-messenger init              # 生成配置模板
```

配置在 mrouteagent 数据目录下的 `messenger/config.toml`（数据目录是 `MROUTEAGENT_HOME`，没设就是 `~/.mrouteagent`；Windows 是 `%USERPROFILE%\.mrouteagent`），`--config` 可以指定别的文件。模板里每项都有说明，要填的是：

| 键 | 说明 |
| --- | --- |
| `[mrouteagent] url` | mrouteagent 地址，默认 `http://127.0.0.1:8730` |
| `[mrouteagent] token` | 上面那个勾了「外部 API 接入」的令牌 |
| `[[channels]] type` | 通道类型，目前只有 `dingtalk` |
| `source` / `source_name` | 在 mrouteagent 里的来源名和显示名，默认 `dingtalk` / `钉钉`；和别的程序接同一个 mrouteagent 时来源不要重复 |
| `client_id` / `client_secret` | 钉钉应用的 AppKey 和 AppSecret |
| `block_users` / `block_groups` | 黑名单：发送人 staffId、群 conversationId |

文件里有令牌和凭据：只给本人读（`init` 生成的是 600，POSIX 上权限放宽时启动会警告）。同一目录下还有 `last_event_id.<来源>`（每个来源处理完的最后一个事件编号，重启后从它往后补；没有时只收以后的新事件）、`progress_sent.<来源>.json`（每个会话当天是否发过「处理中」，跨重启有效）和 `logs/messenger.log`。

```bash
mrouteagent-messenger check             # 查配置、用令牌问一次 mrouteagent、用 AppKey/AppSecret 取一次钉钉 accessToken
mrouteagent-messenger                   # 前台运行，Ctrl+C 停止
```

先起 mrouteagent，再起 messenger。日志里出现「钉钉 Stream 已连上」和「mrouteagent 事件流已连上」就可以在钉钉里发消息了。

## 排错

| 现象 | 看哪里 | 常见原因 |
| --- | --- | --- |
| `check` 报 mrouteagent 没有打开「接入」 | — | 「启用接入」没开（接口回 404） |
| `check` 报拒绝了接入请求 | — | 令牌不对，或没勾「外部 API 接入」（401/403） |
| `check` 报钉钉凭据不可用 | — | AppKey、AppSecret 填错，或应用没发布 |
| 钉钉里发了消息，日志里没有「收到」 | 日志里有没有「钉钉 Stream 已连上」 | 机器人不是 Stream 模式；同一个机器人还被别的程序连着，消息被分给了对方 |
| 日志里「丢弃消息」 | 原因写在同一行 | 黑名单、外部联系人、钉钉重推 |
| 收到了但钉钉里没有回复 | 日志里「结果发不出去」 | 缺 `qyapi_robot_sendmsg` 权限；mrouteagent 事件流没连上 |
| 表情没变 | 日志里 `emotion` 失败 | 权限不足、钉钉接口偶发错误（已重试两次） |
| 回复重复发了一次 | — | 处理完、编号还没落盘就重启了；宁可重复，不丢结果 |

## 代码

- `config.py`：配置文件位置、读取与校验、模板。
- `mrouteagent.py`：接入接口客户端与事件流解析。
- `channel.py`：核心与通道之间的契约。
- `inbound.py`、`events.py`、`render.py`：核心，与平台无关：送消息与指令，订阅事件流发回结果，发回去的文字。
- `dingtalk/`：钉钉通道：`message.py` 解析回调，`api.py` 出站接口，`stream.py` Stream 连接（单独线程），`channel.py` 过滤、回消息、表情。
- `runner.py`、`main.py`：装配与命令行。

开发 / Development：`pip install -e "./messenger[dev]"`，在 `messenger/` 下跑 `pytest`。`test_e2e.py` 在本进程里起一个真实的 mrouteagent（临时数据目录、假模型），没装 mrouteagent 时跳过。
