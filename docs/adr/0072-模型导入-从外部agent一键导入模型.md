# 模型导入：从外部 agent 的配置一键导入供应商和模型

日期：2026-11-24 · 状态：已定

## 背景

装好 mrouteagent 后，模型设置页是空的，供应商和模型只能一个个手填：接口地址、密钥、模型 ID、上下文。人手头的其它 agent（pi、Codex、Claude Code、Qwen Code、opencode、dsh）以及 magpie 这类配置管理器里，通常已经配好了一批能用的供应商和模型。这次加上「模型导入」：选一个外部 agent，勾选它配置好的模型，导入成 mrouteagent 的供应商和模型。入口有两个：命令行 `mrouteagent import model`，以及模型设置页的「导入模型」按钮。

## 决定

### 术语

- **模型导入（Model Import）**：由人发起的一次性复制。导入后两边互不影响，外部 agent 改了配置，mrouteagent 不会跟着变。
- **外部 agent（External Agent）**：被读取配置的程序。magpie 严格说是网关加配置管理器，不是 agent，在这里也按外部 agent 对待。
- 不叫「来源」（接入已经占用）、「调用方」（MCP 已经占用），也不叫「同步」「挂载」（导入不是引用，也不会再来第二次）。

### 第一批外部 agent

| agent | 配置文件（相对主目录） | 取哪些模型 | 声明的格式 |
|---|---|---|---|
| pi | `.pi/agent/models.json` | `providers.*.models[]` | 按 `api`：`openai-completions` 为 Chat，`openai-responses` 为 Responses，`anthropic-messages` 为 Anthropic，`google-*` 为 Gemini；不写按 Chat |
| Codex | `.codex/config.toml`（本机认 `CODEX_HOME`） | 顶层 `model` 和 `profiles.*.model`，按各自的 `model_provider` 归到 `model_providers.*` | 按 `wire_api`：`responses` 为 Responses，其余为 Chat |
| Claude Code | `.claude/settings.json`（本机认 `CLAUDE_CONFIG_DIR`） | env 里的 `ANTHROPIC_MODEL`、`ANTHROPIC_DEFAULT_*_MODEL`、`ANTHROPIC_SMALL_FAST_MODEL`、`CLAUDE_CODE_SUBAGENT_MODEL`，以及顶层 `model`（不是 opus/sonnet 这类别名时）；去重，去掉 `[1m]` 这类后缀 | Anthropic |
| Qwen Code | `.qwen/settings.json` | `modelProviders.<格式>[]`，按「地址 + 密钥」归成供应商 | `openai` 为 Chat，`anthropic` 为 Anthropic，`gemini` 为 Gemini |
| opencode | `.config/opencode/` 下的 `config.json`、`opencode.json`、`opencode.jsonc`，依次合并 | `provider.*.models` 的键 | 按 `npm`：`@ai-sdk/openai-compatible` 或不写为 Chat，`@ai-sdk/openai` 为 Responses，`@ai-sdk/anthropic` 为 Anthropic，`@ai-sdk/google` 为 Gemini |
| magpie | `.config/magpie/providers.json`（本机认 `XDG_CONFIG_HOME`） | 每个**上游供应商**的 `models`（人挑出来的那些） | 有 `chat` 地址为 Chat；否则依次是 `responses`、`anthropic`、`gemini` |
| dsh（DeepSeek Harness） | `.dsh/profiles/*/cordis.patch.yml` 里 `id: llm-pi-ai` 那一条的 `config.providers`，各 profile 合成一项 | `providers.*.models[]`（`id`、`name`、`contextWindow`、`maxTokens`、`input`，没写 `input` 时取供应商的 `defaultInput`） | 按 `api`，取值和 pi 相同 |

- magpie 导入的是**上游供应商**，不经它的网关（`127.0.0.1:3425`）。导入后的模型不依赖 magpie 是否在运行，路由由 mrouteagent 自己的轮换和冷却负责。
- dsh 的每个 profile（desktop、dsh-tui、web……）各有一份供应商配置，大多重复，**同一主目录里合成一项 dsh**：同一个供应商 id 的模型取并集，字段冲突时按 desktop、dsh-tui、web、其它（按名字排序）的顺序，先出现的为准。密钥只写了变量名（`apiKeyEnv`），值从 `.dsh/.credentials.yaml` 的 `refs` 里取。`lip` 插件的 `modelGateway` 和 llm-pi-ai 里的 `lip` 供应商是同一个地址和密钥，不单独导入；dsh 内置的 DeepSeek 官方模型（`DEEPSEEK_API_KEY`）不在人的配置里，也不导入。旧版留下的 `.dsh/settings.yaml.imported` 不读。dsh 的配置是 YAML，读它要用 PyYAML（新增依赖 `pyyaml`）。
- 这次不做：Gemini CLI（只有 OAuth 登录）、CC Switch（不是 agent，库表随版本变）。
- 每个外部 agent 是 `mrouteagent/modelimport/agents/` 下的一个文件，在注册表里登记一行。以后加一个 agent 就加一个文件。

### 去哪里找

规则统一为「**当前系统的主目录 + 与之互通的另一侧**」：

- **Windows**：当前用户主目录，再加每个**正在运行**的 WSL 发行版里 `/home/*` 下的目录。发行版用 `wsl.exe -l -q --running` 列出，跳过 `docker-desktop*`，经 `\\wsl.localhost\<发行版>` 读取（读不到时退回 `\\wsl$\<发行版>`）。没在运行的发行版不扫，因为访问它的路径会把它拉起来；结果里提示一句「未扫描：X」，不提供扫描它们的开关。
- **WSL 内**：Linux 主目录，再加 `/mnt/*/Users/*` 下的 Windows 用户目录（和初始复制一致）。
- **macOS、Linux**：只找当前主目录。
- `MROUTEAGENT_SEED_HOME` 指定后只找那一个目录，和初始复制一致；这时 `CODEX_HOME` 这类变量也不生效，确实只读那一个目录。

同一个外部 agent 在两个主目录都有配置时，列成两项，用主目录区分。`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`XDG_CONFIG_HOME` 这类环境变量只对本机主目录生效。

### 密钥

能解析出原文就存原文（`providers.api_key`），这样桌面版拉起的服务不依赖人的 shell 环境。解析顺序：

1. 配置里直接写的原文；
2. 配置自己带的 env（Qwen 的 `settings.json` 里的 `env`、`.qwen/.env`，dsh 的 `.credentials.yaml` 里的 `refs`）；
3. 当前进程的环境变量；在 Windows 上再查用户环境变量（注册表 `HKCU\Environment`）；
4. 外部 agent 自己的密钥文件：opencode 的 `.local/share/opencode/auth.json`，Codex 的 `.codex/auth.json`（只认其中的 `OPENAI_API_KEY`）。

都解析不出来时，把变量名存进 `api_key_env`，并标注「密钥取自环境变量 X，服务进程需要能读到」。opencode 的 `{env:X}`、`{file:路径}` 按它的写法解析。pi 用 `!命令` 形式取的密钥**不执行**，这个供应商记为「探测失败：密钥要执行命令获取」。密钥原文只在服务端和 CLI 进程内使用，返回给面板的一律打码（沿用 `mask`）。

### 探测

列出来之前，每个候选供应商都要探测一次。同一个「地址 + 密钥」只测一次，各供应商并发进行，每次请求 8 秒超时，代理的处理和面板「列出可用模型」一致。

- 请求 `GET {base}/models`，带 `Authorization: Bearer <密钥>`。返回 200 且是 `{"data": [...]}` 就判为**支持 OpenAI Chat**。
- 声明为 Anthropic 格式且地址不以 `/v1` 结尾的，再试一次 `{base}/v1/models`。通过就用带 `/v1` 的地址，比如 OpenRouter 的 `https://openrouter.ai/api`。magpie 的上游供应商没有 `chat` 地址时，依次试它的 `responses`、`anthropic` 地址。
- 不再补发 `POST /chat/completions`：探测只看列表接口，不花钱。声明格式不是 Chat、但探测通过的，标注「格式由探测推断，导入后建议测试」。
- 列表里带有 `context_window`、`context_length`、`max_output_tokens`、`top_provider.max_completion_tokens`、`modalities.input` 或 `architecture.input_modalities` 时，用来补配置里没写的上下文、最大输出和视觉。
- 某个模型不在供应商的 `/models` 列表里时照样可导入，因为不少网关不会列全。

### 状态

每个模型是下面四种之一：

| 状态 | 含义 | 能否勾选 |
|---|---|---|
| 可导入 | 所属供应商探测通过 | 可以 |
| 已存在 | mrouteagent 里已有同一供应商下的同一模型 ID | 不可以 |
| 暂不支持 | 声明为 Chat 但探测确认不是（200 却不是模型列表）；或声明为 Responses、Anthropic、Gemini 且探测不通；或配置里没有接口地址 | 不可以 |
| 探测失败 | 声明为 Chat，但连不上、超时、401/403、其它 HTTP 错误；或密钥要执行命令才能拿到；或密钥是占位符（含非 ASCII 字符，比如 `sk-…`） | 可以，带警告：「仍然导入」。CLI 默认不选 |

### 写入

- **供应商**按「规范化后的 base_url（去掉末尾 `/`，协议和主机小写）+ 有效密钥」匹配已有的供应商，匹配上就复用，不新建。有效密钥指原文，或环境变量名所解析出的值。
- **模型**按「供应商 + 模型 ID」匹配，已有就跳过，**绝不覆盖**人调过的档位、并发、思考强度等。没有「更新已有」的选项。
- 新供应商用配置里它自己的名字：pi 的键、Codex 的 `name`、magpie 的 `name`、opencode 的 `name` 或 id、dsh 的 `displayName` 或 id。配置里没有名字的（Claude Code、Qwen Code）用 agent 名；同一个 agent 导出好几个没有名字的供应商时，写成 `Qwen Code · 主机名`。和已有但地址不同的供应商重名时，写成 `名字 (pi)`；名字里本来就带 agent 名，或者加上后还重名，就在后面加序号 `2`、`3`。
- 模型字段：上下文、最大输出、视觉取配置里的，配置没写就取探测到的，都没有就用面板新建模型时的默认值（上下文 128000、最大输出不设、视觉关）。档位 99、并发 0、不设思考强度。导入后**直接启用**。label 取配置里的显示名（和模型 ID 相同时留空），截到 40 字。
- 首次启动**不自动导入**，初始复制的范围不变。

### 入口

**命令行**：`mrouteagent import model`。`import` 是命令组，以后可以加 `import skill` 等子命令。

```
mrouteagent import model                    # 在终端里交互：选外部 agent，再选模型（编号、范围、all）
mrouteagent import model --list             # 只列出，不写入
mrouteagent import model --agent pi --all   # 导入 pi 里所有可导入的模型
mrouteagent import model --agent codex --model gpt-5.6-sol --yes
mrouteagent import model --agent pi --all --include-failed   # 连探测失败的也导入
```

- `--agent` 用 agent 的 id：`pi`、`codex`、`claude-code`、`qwen-code`、`opencode`、`dsh`、`magpie`。同一个 agent 在多个主目录都有配置时，可以写成 `id@主目录` 来区分。
- 直接写数据库（`--data-dir`，默认 `~/.mrouteagent`），和 `mrouteagent token` 一样，不要求服务在跑，也不需要令牌。服务每次都从库里读模型表，写进去马上生效。
- 输出不是终端、又没给 `--agent` 时，只列出不写入。

**面板**：模型设置页的供应商卡片上加「导入模型」按钮，点开是一个两步弹窗：

1. 左栏列出发现的外部 agent：名字、所在主目录、可导入的模型数；
2. 选中后，右栏按供应商分组列出模型，带复选框和状态，每个模型显示上下文和视觉。

点「导入」后显示结果汇总：新建几个供应商、复用几个、导入几个模型、跳过几个，然后刷新列表。弹窗里不能改字段，导入后照常在模型对话框里改。

**接口**（两个都要写令牌）：

- `POST /api/import/models/scan`：发现并探测，返回外部 agent、供应商、模型和状态（密钥打码），外加一个 `scan_id`。它会读主目录里的密钥、对外发请求；而服务监听非本机地址时读接口不校验令牌，所以不做成 GET。
- `POST /api/import/models`：`{scan_id, agent, picks: [模型条目 id…], include_failed}`。只导入那次扫描结果里的条目，扫描结果在服务内存里保存 10 分钟，过期返回 409「请重新扫描」。导入时再按当前的库判断一次「已存在」。

## 后果

- 新包 `mrouteagent/modelimport/`：`homes.py`（找主目录）、`agents/`（每个外部 agent 一个解析器）、`probe.py`（探测）、`store.py`（匹配和写库），`__init__.py` 对外只给 `scan()` 和 `apply()`。CLI 和接口共用这一套。
- 面板「列出可用模型」原来的代理重试逻辑抽到 `llm.py`，和探测共用。
- 读 TOML 用标准库 `tomllib`，3.10 上用 `tomli`（新增依赖 `tomli; python_version < "3.11"`）；读 dsh 的 YAML 用 PyYAML（新增依赖 `pyyaml`，部署环境里原本就间接带着）。
- 外部 agent 的配置格式会随它们的版本变化。解析器只读认得的字段，读不懂的项跳过；整个文件读不了时，这个 agent 照样列出来并注明「配置读取失败」，不让整个扫描失败。找到了配置文件、但里面没有模型的（比如只登录了官方账号的 Claude Code），也照样列出并注明「没有配置模型」。
- 探测时单个供应商出任何异常，都只算这个供应商「探测失败」。
