# messenger 钉钉 Stream 子进程看护：5 分钟未连上重建客户端

日期：2026-11-23 · 状态：已定

## 背景

线上观察到一次长时间失联：22:20:59 钉钉 Stream 报 `1011 keepalive ping timeout` 后，直到 22:33:50 手动重启才有「收到」消息，中间约 13 分钟日志完全安静；重启后立刻恢复。

查 SDK（dingtalk-stream 0.24.3，`stream.py`）源码，原因是三条叠在一起：

1. `DingTalkStreamClient.start()` 自己是无限循环 + 断线重连（失败后 `sleep(10)` / `sleep(3)` 继续），只有 `KeyboardInterrupt` 才 `break`。我们在 ADR 0070 里写的「SDK 的循环意外退出后 10 秒重来」依赖 `start()` 返回，实际上永远不会触发 —— 外层看护形同虚设，全部指望 SDK 自己重连。
2. 它重连时调用的 `open_connection()` 里是同步 `requests.post(...)`，**没有 timeout**。若 TCP 连上但服务端不回 HTTP 响应，这次调用会一直挂住，整个重连循环停摆。故障期间 `ss` 显示进程有一条到 `api.dingtalk.com:443` 的 ESTAB 连接，正符合「TCP 连着、HTTP 不返回」的状态。
3. 我们的 `_SdkLogFilter` 把 SDK 的 INFO 全丢了（包括 `open connection, url=...`），所以卡住时连「正在重连」都看不到，日志只剩断线那一条。

之前几次能自愈（21:42、22:12、22:18）是因为那次 POST 快速失败（DNS 解析失败，日志里有 `NameResolutionError`），循环得以继续；22:20:59 那次是挂住，不是失败。

## 决定

- **不改第三方 SDK**，只在 messenger 自己的代码里加看护。
- SDK 客户端放进**独立子进程**跑，父进程只收消息和看护。子进程可以 `terminate()` 后 `kill()`，因此能真正重建客户端。必须在起新的之前确认旧的已死：同一个机器人只能有一个 Stream 连接，两个同时连时钉钉会把消息随机分给两边（ADR 0070）。
- 看护规则：子进程在 **SDK 的事件循环里**每 15 秒通过管道报活，带上当前是否连上（连上状态由 SDK 的 `endpoint is` / 网络异常日志判定）。父进程 **5 分钟（300 秒）没有收到报活，或 5 分钟没有收到「连上」状态**，就结束旧子进程、退避 10 秒后起一个新的。
- 报活任务跑在 SDK 的事件循环里：`open_connection()` 挂住时事件循环也停摆，报活自然停止 —— 这正是要检测的故障；SDK 自己反复快速失败、一直连不上时，则由「5 分钟没有连上状态」兜住。
- 消息经管道回传父进程，父进程仍按原来的 `on_payload` 交回主事件循环；核心（inbound / events / render / state）一行不改。
- 断线期间钉钉推过来的消息会丢，这是 Stream 模式的固有限制；看护只保证尽快恢复，不补历史消息。

## 实现要点

- `stream.py` 保留 `_ChatbotHandler`；`_SdkLogFilter` 增加可选状态回调：`endpoint is` 报连上，`network exception` / `open connection failed` 报断开。
- 子进程入口 `_child_main`：建 client、注册 handler、起心跳任务、跑 `client.start()`；所有管道写入加锁。
- 父进程 `StreamThread`：管道读 + 看护在同一线程；判定卡死时 terminate → join → kill → `Process.close()`，日志写明「钉钉 Stream 5 分钟没连上，重建客户端」及原因（没有心跳 / 没有连上）。
- 用 `multiprocessing` 的 **spawn** 上下文，保证 Windows 也能用；因此 `python -m mrouteagent_messenger` 的入口必须加 `if __name__ == "__main__"` 守卫，否则子进程会重跑 CLI。
- `DingTalkChannel.close()` 里停掉 Stream，避免退出或测试时留下孤儿进程；`StreamLike` 协议加上可选的 `close()`。
- `check` 命令仍不建 Stream 连接，不受影响。

## 权衡

- 子进程比线程重（内存和 spawn 启动开销），但换来能强杀卡死连接的能力；「一个机器人只能有一个 Stream」这条底线不能破。
- 心跳 15 秒、判定窗口 5 分钟：网络短暂抖动交给 SDK 自己重连，不触发重建；误杀概率低。
- 看护只处理「卡住」和「一直连不上」两类故障；钉钉服务端主动发 `disconnect` 由 SDK 自己处理，不必重建。
- 日志里不再直接输出 SDK 的 `endpoint is` 原文（含 ticket），改为父进程打印固定文案，避免凭据进了带外日志。
- **这次不做**：给 SDK 的 `open_connection` 打补丁或设置全局 socket 超时；补发断线期间的消息；按消息量而不是按心跳判活。
