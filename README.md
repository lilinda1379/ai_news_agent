# 每日 AI 新闻助手 Agent

一个可运行的 Function Calling Agent：用户填写身份和订阅偏好后，LLM 自主决定搜索词、工具调用顺序、调用次数和停止时机，生成带真实来源链接的 AI 新闻简报，并按设定时间保存和推送到飞书。

## 在线体验

- 应用地址：<https://iloveqwen-ai-news-agent.ms.show>
- 创空间主页：<https://www.modelscope.cn/studios/iloveqwen/ai-news-agent>
- 免费额度：每个浏览器每天 3 条简报；超出后可买次数包（¥0.01 / 1 次体验价、¥9.90 / 10 次、¥24.90 / 30 次），走支付宝 AI 网页应用收款。
- 部署形态：魔搭创空间 Docker 类型，应用端口 7860；数据库与工作区落在持久化目录 `/mnt/workspace`，密钥通过创空间 secrets 注入，不写进仓库。

![界面总览：首页、订阅设置、生成结果与历史简报](docs/images/overview.png)

> 截图取自线上版本：顶部是今日额度条（免费 3 条 / 次数包），左侧是订阅设置，右侧是「生成今日简报」按钮和带真实来源链接的历史简报。

## 核心能力

- 原生 Function Calling 循环，不是硬编码的“搜索→总结→推送”流水线。
- 题目要求的 `list_dir`、`read_file`、`search_content`、`write_file`、`bash` 五个工具全部实现。
- 额外提供 `search_news`，从量子位、IT之家、InfoQ、钛媒体 4 个国内 RSS 源抓取实时新闻（合并去重 + 关键词过滤，Google News 作兜底）。
- 单页设置身份、话题、关键词、时区和每日推送时间。
- SQLite 保存设置、成功/失败简报和完整工具调用轨迹。
- APScheduler 每日触发；飞书 Webhook 负责推送。
- 路径沙箱、命令白名单、参数校验、重复调用拦截、最大 6 轮和来源链接校验。

## 5 分钟启动

环境要求：Python 3.11+，模型接口必须兼容 OpenAI Chat Completions 和 Tool Calling。

### Windows PowerShell

```powershell
git clone <your-repository-url>
cd ai-news-agent
./scripts/setup.ps1
```

打开自动生成的 `.env`，至少填写：

```env
OPENAI_API_KEY=your-key
OPENAI_BASE_URL=https://your-openai-compatible-endpoint/v1
OPENAI_MODEL=your-tool-calling-model
FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/your-token
AGENT_MAX_STEPS=10
```

启动：

```powershell
./scripts/run.ps1
```

访问 <http://127.0.0.1:8000>。

### macOS / Linux

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

## 使用流程

1. 在首页填写身份、关注话题、关键词、时区和推送时间。
2. 是否启用飞书推送由页面开关决定，Webhook 只从环境变量读取。
3. 点击“生成今日简报”，页面会等待 Agent 完成。
4. 在历史记录中查看 Markdown 简报、运行状态、推送状态和工具调用轨迹。
5. 服务持续运行时，定时任务会按用户时区每日触发同一套 Agent。

### 工作区预置资料

`data/workspace/seed/` 里有四份 mock 资料，让 5 个文件类工具有真实使用场景：

- `history_2026-10-26.md`：昨天的简报，用来避免今天头条重复；
- `editorial_rules.md`：条数、来源、去重规则；
- `topics.md`：长期关注话题与屏蔽词；
- `README.md`：工作区说明。

Agent 生成前会 `list_dir` 看工作区、`read_file` 读规则和历史，生成后用 `write_file` 把简报写到 `digests/YYYY-MM-DD.md`。一次实测轨迹：

```
list_dir → bash → read_file ×5 → search_news ×3 → write_file
```

提示词只声明约束（新闻事实只能来自 `search_news`、编辑规范以 `seed/editorial_rules.md` 为准、简报要保存），不规定"先做什么再做什么"，顺序仍由模型决定。

## Agent Loop

```text
用户身份与偏好
      ↓
LLM（tools + tool_choice=auto）
      ↓
有 tool_calls？──否──→ 校验来源 → 保存简报 → 飞书推送
      │
      是
      ↓
校验参数 → 执行工具 → 结果以 role=tool 回填 → 下一轮 LLM
```

模型控制：

- 使用哪个工具；
- 每个工具调用几次；
- 搜索什么关键词；
- 何时停止并输出简报。

应用控制：

- 工具权限和参数校验；
- 最多 6 个模型轮次；
- 同工具同参数不重复执行；
- 最终 URL 必须来自 `search_news` 结果；
- 保存、调度和推送等确定性副作用。

因此 Agent 的推理/行动顺序由 LLM 决定，但系统边界仍然可审计、可测试。

## 工具列表

| 工具 | 作用 | 主要限制 |
|---|---|---|
| `list_dir(path)` | 列出工作目录 | 仅 `data/workspace` |
| `read_file(path)` | 读取 UTF-8 文件 | 限制输出长度 |
| `search_content(keyword, dir)` | 递归搜索内容 | 最多返回 100 条 |
| `write_file(path, content)` | 写入文件 | 禁止越界路径 |
| `bash(command)` | 执行安全命令 | 仅 `pwd/ls/echo/date/git status` |
| `search_news(query, limit)` | 搜索 AI 新闻 | 4 个国内 RSS 源（量子位 / IT之家 / InfoQ / 钛媒体）合并去重 + 关键词过滤，Google News 仅作兜底，最多 20 条 |

## 数据库

SQLite 建表脚本位于 [`schema.sql`](schema.sql)：

- `settings`：默认档案（身份、偏好、时区和推送设置），每次生成时作为兜底。
- `profiles`：按浏览器访客 id 存的个性化偏好，覆盖 `settings` 的默认值。
- `digests`：正文、触发来源、状态、推送状态、错误和 Agent 轨迹；另有 `buyer_vid`（属于哪个访客）和 `quota_kind`（这条走免费额度还是扣次数）。
- `orders`：支付宝订单（商户订单号、SKU、金额、条数、状态、支付宝交易号、原始异步通知）。
- `credits`：次数流水，只追加不修改，余额 = 该访客所有流水的和。

数据库首次启动自动初始化，并对已有库做增量迁移（`digests` 的新列、索引）。默认运行文件是 `data/ai_news_agent.db`，已被 Git 忽略。

## 收费与支付（支付宝 Vibe Pay · AI 网页应用收款）

收费模型：**每天 3 条免费 + 次数包买断**，不做自动续费。

| SKU | 价格 | 条数 |
|---|---|---|
| `pack_trial` | ¥0.01 | 1 条（体验价，用于验证整条支付链路） |
| `pack_10` | ¥9.90 | 10 条 |
| `pack_30` | ¥24.90 | 30 条 |

流程：`/pricing` 选包 → `POST /pay/{sku_id}` 用 `alipay.trade.page.pay` 生成收银台表单 → 用户在支付宝完成付款 → 支付宝异步通知 `POST /pay/notify` 入账 → 回跳 `/pay/return` 只作为「支付结束」信号，真实状态以验签通知或 `alipay.trade.query` 查单为准。

要真正收钱，在 `.env` 里补四项（缺任意一项，价格页会显示「支付未配置」并禁用购买按钮，其余功能不受影响）：

```ini
ALIPAY_APP_ID=2021...
ALIPAY_APP_PRIVATE_KEY=应用私钥（粘贴密钥内容，或写成 @/绝对路径/私钥.txt）
ALIPAY_PUBLIC_KEY=支付宝公钥（沙箱/生产各不相同）
ALIPAY_SELLER_ID=2088...          # 可选，用于校验异步通知的收款方
PUBLIC_BASE_URL=https://你的域名  # 生成 notify_url / return_url 用；不填则取请求的 Host
```

沙箱自测顺序：

1. 在 <https://open.alipay.com/develop/sandbox/app> 拿沙箱 `APPID`、应用私钥、支付宝公钥，填进 `.env`，`ALIPAY_GATEWAY` 留空即默认沙箱网关。
2. 起服务后打开 `/pricing`，确认购买按钮可用；点一个包应跳到沙箱收银台（用沙箱买家账号付款）。
3. 付款后 `GET /api/orders/{out_trade_no}` 应变成 `paid`，`GET /api/balance` 的次数余额增加；重复通知不会重复加次数。
4. 正式上线前把沙箱三件套换成生产密钥，并确认 `PUBLIC_BASE_URL` 是公网 HTTPS（异步通知必须能被支付宝访问到）。

签名与安全：异步通知先验 RSA2 签名（剔除 `sign`/`sign_type` 与空值），再校验 `app_id`、商户订单号、金额、收款方；只有 `TRADE_SUCCESS`/`TRADE_FINISHED` 且不带退款字段才算付款成功；入账用「状态从非 paid 改成 paid」做幂等，重发通知不会重复加次数；失败回 `fail` 让支付宝重试。

## API

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/` | Web 页面 |
| GET | `/health` | 健康检查 |
| GET/PUT | `/api/settings` | 读取或保存设置 |
| POST | `/api/digests/generate` | 立即生成一次简报（免费额度用尽且无次数时返回 402） |
| GET | `/api/digests` | 历史简报 |
| GET | `/api/digests/{id}` | 简报详情和轨迹 |
| GET | `/api/balance` | 今日免费额度与次数包余额 |
| GET | `/pricing` | 价格页 |
| POST | `/pay/{sku_id}` | 下单并直接返回支付宝收银台表单 |
| GET | `/pay/return` | 支付回跳（只做查单兜底与提示） |
| POST | `/pay/notify` | 支付宝异步通知，成功回纯文本 `success` |
| GET | `/api/orders/{out_trade_no}` | 查询本地订单状态 |
| GET/POST | `/restore` | 换浏览器后用订单号把次数找回来 |

## 测试

```powershell
./scripts/test.ps1
```

或直接运行：

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
./.venv/Scripts/python.exe -m pytest -q
```

测试覆盖数据库生命周期、六个工具、路径和命令安全、RSS 去重、动态 Agent Loop、最大轮数、重复调用、来源真实性、页面 API、失败历史、飞书和定时任务，以及支付侧：免费额度与次数扣减、失败退款、402、下单落库、通知验签与幂等、金额不符、查单兜底、换浏览器恢复次数、真实 RSA 往返验签、`/pay/notify` 不被 `/pay/{sku_id}` 抢路由。

支付宝 SDK 依赖 `alipay-sdk-python`、`pycryptodome`、`rsa`、`pyasn1`；Web 表单解析依赖 `python-multipart`。缺 SDK 时应用照常启动，只是价格页提示「支付未配置」。

## 项目结构

```text
app/
├── agent/       # Function Calling 循环、提示词、工具注册
├── tools/       # 文件、搜索、命令和新闻工具
├── services/    # 简报编排、飞书、定时任务、额度
├── payments/    # 支付宝下单/验签/查单、SKU、订单与通知路由
├── templates/   # 单页前端 + 价格页
├── static/      # 页面样式
├── config.py
├── database.py
├── main.py
tests/           # 自动化测试
docs/            # 架构与录屏脚本
examples/        # 示例简报与调用轨迹
schema.sql       # 建表脚本
```

## 配置与安全

- `.env`、数据库、虚拟环境和运行工作区不会进入 Git。
- API Key 与飞书 Webhook 不会写入数据库或 Agent Trace。
- `bash` 不是无限制系统 Shell，而是白名单命令执行器。
- RSS、模型或飞书失败时会保留失败记录，便于排查。
- 飞书失败不会删除已经生成的简报。

## 加固记录（相对最初可运行版本）

| 改动 | 位置 | 原因 |
|---|---|---|
| Agent 轮数可配置，默认 10 | `app/config.py`、`app/main.py` | RSS 偶发失败会让模型多搜几轮，6 轮不够 |
| SQLite WAL + busy_timeout | `app/database.py` | 调度线程与请求线程并发写，避免 database is locked |
| RSS 网络失败重试一次 | `app/tools/news.py` | 实测 SSL EOF / 握手超时，重试显著降低失败率 |
| 生成并发锁 + 409 | `app/services/digest.py`、`app/main.py` | 手动点击与定时任务可能撞车 |
| 工具描述补充触发条件 | `app/agent/tool_registry.py` | 让模型按"能力 + 时机 + 边界"判断何时调用 |

每处都有对应测试：`tests/test_config.py`、`tests/test_database.py`、`tests/test_news_tool.py`、`tests/test_digest.py`。

代码讲解与面试追问见 [`docs/walkthrough.md`](docs/walkthrough.md)。

更完整的设计说明见 [`docs/architecture.md`](docs/architecture.md)，三分钟演示顺序见 [`docs/demo-script.md`](docs/demo-script.md)。

## 已知限制

- 访客身份用浏览器 cookie（`na_vid`）承载，没有账号密码体系；换浏览器要凭支付宝订单号在 `/restore` 找回次数。
- 新闻正文来自 RSS 摘要，不额外抓取原网页全文。
- 定时任务随 Web 进程运行，服务关闭时不会触发；定时生成的简报不占访客的免费额度。
- 当前只实现飞书推送；没有邮件、企业微信或推送重试队列。
- 退款走人工：接口层已封装 `alipay.trade.refund`，但还没有退款入口页面。
