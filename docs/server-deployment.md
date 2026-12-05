# 服务端部署（Docker Compose）

目标服务器为 Ubuntu 26.04 LTS（x86_64），Compose 构建并运行 `linux/amd64` 镜像。任务队列和模型并发计数在进程内，同一数据卷只运行一个服务。

## 启动与访问

1. 服务器按 [Docker 官方 Ubuntu 安装指南](https://docs.docker.com/engine/install/ubuntu/) 安装 Docker Engine 和 Compose 插件后，进入项目根目录，启动服务并读取首次生成的管理员令牌。

   ```bash
   docker compose up -d --build --wait
   docker compose exec mrouteagent cat /var/lib/mrouteagent/token
   ```

2. 在自己的电脑上建立 SSH 隧道，将 `user@server` 换成服务器的登录地址。

   ```bash
   ssh -N -L 127.0.0.1:8730:127.0.0.1:8730 user@server
   ```

3. 打开 `http://127.0.0.1:8730/`，输入服务器上的令牌，添加并测试一个供应商和模型。新建会话时选择 `/workspace`，MCP 客户端使用 `http://127.0.0.1:8730/mcp` 和 Bearer 令牌。

部分读取接口无需令牌，任务能执行 shell 命令，请保持 8730 仅绑定服务器回环地址，只挂载允许任务读写的目录。

## 运维

- 查看状态和日志用 `docker compose ps` 和 `docker compose logs --tail=100 mrouteagent`。
- `data` 卷保存数据库、令牌和附件，`workspace` 卷保存任务文件。等待运行中的任务结束后，用 `docker compose stop` 停服并备份两个卷，备份文件按密钥保管。
- 更新源码后重跑启动命令。重启后排队任务会继续，在运行中被打断的任务需要检查已产生的文件，再决定是否重提。
