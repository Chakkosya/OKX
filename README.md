# OKX 多币种量化托管

从 OKX 的 USDT 线性永续合约中筛选高流动性标的。BTC 提供大盘信号，主模型横向比较候选，执行引擎负责逐仓开平、条件止损、对账和熔断。全自动托管在后端运行，关闭浏览器后仍会执行。新安装默认使用 Paper 和审批模式。

## 启动

使用 Python 3.12 或更新版本、uv 和 Node.js 24。在仓库根目录用 PowerShell 安装后端依赖并创建配置。

```powershell
uv sync --extra dev
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

在 `.env` 中设置随机的 `APP_ACCESS_TOKEN`。本地临时使用也可设置 `APP_DEV_EPHEMERAL_TOKEN=true`，服务会将生成的 Token 写入启动日志。服务默认在 `127.0.0.1:8000` 监听。

```powershell
uv run python -m backend.main
```

在另一个 PowerShell 窗口启动控制台。

```powershell
Set-Location frontend
npm.cmd install
npm.cmd run dev
```

打开[本地控制台](http://127.0.0.1:5173)，用访问 Token 登录。Vite 将 `/api` 和 `/ws` 代理到后端。修改后端端口时同步调整 `frontend/vite.config.ts`。

## 连接模型与云端计算

打开「接入与风控设置」，顶部的「账号登录」提供两个独立入口。Docker 镜像内置 [Antigravity CLI](https://antigravity.google/docs/cli/getting-started) 和 Modal SDK。

- **登录 AGY**　点击「登录 AGY」后打开 Google 授权页，完成授权，将返回的授权码填入控制台。登录信息由 CLI 保存在数据卷的 `agy-home` 目录。选用 AGY 时模型名留空可使用默认模型。源码启动会自动查找 PATH 和本机常用安装目录。
- **登录 Modal**　点击「登录 Modal」，打开授权页并按提示确认工作区，或在「使用 Modal Token 登录」填入 Token ID 与 Secret。验证成功后凭证会加密保存。已部署应用的用户点击「检查云端应用」，确认压测和回放函数可用再启用云端计算。首次部署见下方说明。[Modal 授权说明](https://modal.com/docs/reference/cli/token)
- **思维强度**　主模型、备用模型和各评审可以单独设置。选择「模型默认」时不传强度参数。AGY 使用 `--effort`，[OpenAI](https://developers.openai.com/api/docs/guides/reasoning) 按端点传递对应参数。[Gemini](https://ai.google.dev/gemini-api/docs/thinking) 2.5 的低、中、高分别使用 1,024、4,096、8,192 个思考 token 预算，后续系列使用思考等级。可用档位由具体模型决定。
- **选币偏好**　最低置信度默认 62%，保存后在当前本地快照上重新筛选。可在「策略提示词」编辑选币、风险倾向和持仓复评要求，点「保存 AI 配置」生效。工具协议、交易授权与硬性风控独立执行。使用外部情报源时，在该服务的情报页调整门槛。

## 开启无人值守交易

1. 在「接入与风控设置」选择交易通道。首次验证可在 Paper 演练入场、止盈和停机，再用 Shadow 连续观察 7～14 天。
2. 选择主引擎，填写模型名和凭证。测试连接使用表单当前值，成功后点击「保存 AI 配置」。可选 OpenAI 兼容接口、Gemini API 或已登录的 AGY。
3. 选择评审方式。快速模式由主模型决策。均衡模式可加 1～4 个评审，主模型和评审合计须严格过半。严格模式至少配两个评审，先独立判断，再对匿名意见交叉复审。首位评审负责风险否决，第二位提出反方意见。严格模式下评审缺席或风险否决均保持观望。
4. 设置组合风险限额和通知。选「全自动托管」，勾选「事件自动唤醒」，保存后回到首页确认显示「全自动托管中」。审批模式下，主动扫描生成的剧本须在 10 分钟内批准。
5. 保持后端运行。新候选、灯色切换、触及支撑阻力带、4H 放量、平仓冷却结束会触发评估。合并 3 秒内的事件，两次评估最少间隔 5 分钟。无合格机会或风险闸门关闭时直接观望。首页的补充指令可留空。

主模型连接、超时或 JSON 解析失败时，已配置的备用模型接手当次决策。自动评估遇到临时服务故障，分别等待 15 秒和 60 秒重试，正常观望不重试。首页「运行日志与模型健康」展示各模型最近成功时间、耗时、连续失败和投票意见。精选为空时，首页汇总过滤原因。

持仓期间，大盘切换、BTC 五分钟内波动达到 2%、资金费率异动、相对强弱逆转、4H 趋势失效或浮盈明显回撤会触发复评。自动剧本可保持、减仓、退出、移保本、收紧止损或启动移动止盈。硬止损和情报紧急撤退由执行引擎直接处理。

| 通道 | 行情与执行 |
| --- | --- |
| Paper | 初始 20,000 USDT，标记价可在首页折叠栏调整。自动选币需要市场情报及合约规格。 |
| Shadow | 使用公开实时行情，本地模拟逐仓撮合，独立保存账户。 |
| OKX 模拟盘 | 使用模拟盘凭证和模拟盘订单接口。 |
| OKX 实盘 | 使用实盘凭证，切换时勾选风险确认并输入 `ENABLE LIVE`。自动执行还须单独授权「允许 OKX 实盘自动执行」。 |

使用单向持仓模式（`net`）的独立 USDT 永续账户，只授予读取和交易权限。全平停机会处理当前账户的全部合约挂单和逐仓仓位，包括在 OKX App 中创建的仓位。其他保证金或持仓模式会阻止对账确认。切换通道前需结束剧本并清空持仓和挂单。

模拟盘与实盘密钥分别保存。「测试连接」读取账户配置、USDT 余额和持仓，检查单向持仓及交易权限。`OKX_LIVE_UI_LOCKED=true` 可锁定界面切实盘。通过环境变量直接启动 OKX 时配置 `OKX_EXECUTION_MODE=okx`、`OKX_SIMULATED`、`OKX_API_KEY`、`OKX_API_SECRET` 和 `OKX_PASSPHRASE`。环境变量启动实盘还需要 `OKX_ALLOW_LIVE=true`。已保存的通道优先于环境默认值。参见 [OKX API 文档](https://www.okx.com/docs-v5/en/)。

### OpenAI 连接诊断

使用官方 Key 时，Base URL 可留空或填写 `https://api.openai.com/v1`，默认调用 [Responses API](https://developers.openai.com/api/docs/guides/migrate-to-responses)。模型名填写该项目可以访问的 API 模型。兼容服务可填服务商的 API 根路径，默认追加 `/chat/completions`，也可填完整的 `/responses` 或 `/chat/completions` 地址。切换服务商或地址时需重新填写对应密钥。

测试结果显示 HTTP 状态和错误代码。400 重点检查参数和端点，401 检查项目密钥，403 检查权限与地区，404 检查模型名和路径，429 区分限速与 `insufficient_quota`。网络、证书、超时及响应格式异常有独立提示。[OpenAI 错误码](https://developers.openai.com/api/docs/guides/error-codes)

## 执行与风控

- 全量巡检先筛上市天数、交易状态和流动性，默认要求 7 日平均成交额达到 2,000 万 USDT。观察池默认最多 40 个标的，包含 BTC，保守与积极预设分别为 30 和 50 个。约三分之二非 BTC 名额按成交额排序，其余兼顾放量、持仓量变化与相对 BTC 强弱。精选默认最多 8 个。情报服务默认在同一进程，也可将 `AI_CONTEXT_URL` 指向自有实例的 `/api/v1/ai-context`。
- 单次评估最多 5 轮、总计 50 秒。主模型横向比较精选标的，选择最多 3 个进行压测，可调用杠杆与止损网格及同类行情回放。通过风控的方案按单位风险净期望收益排序，依次以净盈亏比、99% CVaR 和回放样本数打破平局。只有与验算参数一致的剧本可以执行。
- 实时通道分析 50 档深度和最近 100 笔主动成交，触发入场时以计划张数重新核算可成交量和滑点。默认滑点上限 20 个基点。OKX 通道按合约费率组读取账户吃单费率，用于仓位、压测、回放和保本计算。Paper、Shadow 或费率缺失时按单边 0.05% 估算。
- 默认 BTC、ETH 最高 3 倍，其他币种最高 2 倍，大盘黄灯或 4H ATR 占比达到 4% 时降档。单币互斥，默认最多并发 2 个剧本，单笔风险上限 1%，组合上限 4%。审批和等待入场也占用预算。张数按止损距离、手续费、资金费、合约面值和步长反推。触发时重新验证额度、杠杆、合约规格和资金费。
- BTC、ETH 以外的标的合计止损预算默认不超过净值 3%。方向调整后的收益相关性达到 0.85 时拦截新增敞口。组合压力情景展示 BTC 上下波动 10%、不利变动 20% 加 0.5% 冲击成本，以及最近 42 根对齐的 4H 收益中最差的组合损益。无法估计 BTC 贝塔时按 1 估算。
- 日内利润保护默认关闭。设置非零触发比例后，当日盈利峰值达到该比例即减半新仓规模，并对盈利仓位启用两倍 ATR 跟踪保护。利润从峰值回吐达到设定比例（默认 50%）后，当日暂停新开仓。
- 净盈亏比至少 1.5。强平尾险高于 1%、预期净收益不为正或扫损概率高于 70% 时拒绝执行。连续两次止损后默认冷静 60 分钟，恢复后风险预算减半。连续三次止损或 7 日回撤达到 8% 暂停托管。日亏损按 UTC 日首次净值计算，触发后当天不能恢复。
- 入场由本地监控限价和确认价，触发后发逐仓 IOC 限价单。交易所入场单附带标记价止损，成交后按实际持仓同步保护。减仓使用 `reduceOnly`，极端价差时使用受限滑点 IOC。WebSocket 驱动触发，每 30 秒对账。断线超过 60 秒告警并使用 REST 备用行情。外部平仓会结束对应剧本并清理关联保护单。外部调仓会撤销剩余入场、重估风险并同步止损，外部加仓或变更杠杆还会暂停新开仓。第一档止盈部分成交后，只补足剩余目标张数。
- 单币或全仓保本会计入已付手续费、累计资金费用及预估平仓费。未覆盖成本的持仓保留原止损。全平停机先持久化 `STOP_CLOSING`，禁止开仓，保留未平仓位的保护单，持续对账并按剩余张数重试平仓。仅在仓位、普通挂单及条件单均为零后显示 `STOPPED`。恢复托管需手动操作，恢复时重置连亏和已触发的周回撤基准。

### 监控与复盘

打开「托管日志」，可按触发来源、持仓复评、已平仓复盘或异常筛选，支持搜索合约、模型、触发原因和记录编号。展开记录可查看当时的市场数据、置信度差距、新闻与宏观事件、模型判断、工具结果、投票、成交和净损益。数据缺失时保留具体缺口。主动扫描遇到行情有效但禁止入场时，可调用已配置的模型做只读分析。自动巡检受限时记录规则判断。

在 Shadow 通道，打开自动唤醒并配置可用模型后，首页记录有效观察时长、连续时长、行情中断和 REST 备用采样次数。情报或关键行情过期、托管暂停、采样间隔超过 90 秒会中断连续计时。长时间观察应覆盖入场、止损、止盈与停机恢复，单次扫描无法验证这些表现。

复盘按策略、大盘状态和币种等维度汇总手续费、资金费、预测收益、实际净损益和扫损后反转。模型投票统计只覆盖已执行且已结算的剧本。同一状态下某策略有至少 20 笔结算记录，最近 10 笔及此前最多 20 笔均净亏损时，后续该策略的仓位系数减半。

### 交易接口和数据

交易接口支持登录 Cookie 或 `Authorization: Bearer <token>`。浏览器写请求需同源。HTTPS 部署可设置 `APP_COOKIE_SECURE=true`。

| 接口 | 用途 |
| --- | --- |
| `GET /api/account`、`GET /api/control/status` | 账户、行情通道、托管与停机状态 |
| `POST /api/control/breakeven` | 空对象保护全部盈利仓位，也可传 `{"instrument":"SOL-USDT-SWAP"}` |
| `POST /api/control/pause` | 暂停新开仓，取消等待入场，继续管理已有仓位 |
| `POST /api/control/exit/{instrument}` | 按合约退出，保留其他仓位 |
| `GET /api/ai/monitor` | 扫描、筛选原因、模型健康、组合压力、云端估算和 Shadow 观察记录 |
| `POST /api/control/stop-and-close`、`POST /api/control/resume` | 全平停机、恢复托管 |
| `POST /api/ai/analyze`、`GET /api/ai/history` | 传 `{"background":true}` 立即返回 202 和记录编号，监控接口提供阶段，历史接口返回最近 50 条决策 |
| `GET /api/ai/logs` | 按 `kind`、`q`、`offset` 查询带执行和结算的日志，每页 10 条 |
| `GET /api/ai/plans`、`POST /api/ai/plans/{plan_id}/cancel` | 剧本状态、撤销未入场剧本 |
| `POST /api/ai/proposals/{proposal_id}/execute` | 审批后启动监控 |
| `GET /api/journal` | 净值曲线、交易统计及近期复盘 |

数据目录优先使用 `APP_DATA_DIR`，其次为 `INTEL_DATA_DIR`，默认 `.intel_data`。`trade_plans.json` 保存剧本、熔断和停机状态，`trade_journal.json` 保存曲线、费用、预测与实际结算，`ai_audit.json` 保存最近 300 条决策。交易通道分账，风险限额和引擎配置共享。接入密钥加密存放在 `integrations.json`，长期运行请固定 `APP_SESSION_SECRET`，未设置时密钥派生依赖访问 Token 或本地密钥文件。备份时保留数据目录及对应密钥。

生产构建同时生成 `frontend/dist/index.html`（完整控制台）和 `frontend/dist/intel.html`（独立情报页）。部署时将页面与 API 放在同源下。

## 市场情报与风控

- **首页看板** 查看大盘红黄绿灯、宏观静默、稳定币偏离和行情更新时间。有信号时可将参考价和止损位带入仓位计算器。有熔断时，页面列出暂停开仓的原因。
- **战绩复盘本** 查看纸面信号 24 小时和 72 小时的结算、累计收益与避险记录。
- **历史照妖镜** 用滚动窗口检验策略，查看扣除手续费、滑点和资金费后的净值、BTC 对照和过拟合风险。首次部署后，需积累足够覆盖训练窗与检验窗的真实巡检记录。
- **傻瓜设置** 可切换风控预设、维护自定义宏观事件、配置通知并复制 AI 接口 URL 或 JSON。

### 两步部署独立情报页到 Modal

1. 在仓库根目录安装项目依赖和 Modal CLI，然后在浏览器中完成账户授权。[Modal 入门指南](https://modal.com/docs/guide/getting-started)。

   ```powershell
   uv sync --extra modal
   uv run --extra modal modal setup
   ```

2. 在仓库根目录构建前端并部署。打开部署命令输出的 Web URL，即可免密码进入独立情报页。首次打开可以点击「立即刷新」获取快照。[Modal 部署命令](https://modal.com/docs/cli/latest/deploy)。

   ```powershell
   Set-Location frontend
   npm.cmd ci
   npm.cmd run build
   Set-Location ..
   uv run --extra modal modal deploy intel/modal_app.py
   ```

如果当前 Python 环境已安装项目依赖，也可直接运行 `pip install modal`、`modal setup` 和 `modal deploy intel/modal_app.py`。部署前仍需构建前端。

默认每 10 分钟检查稳定币、每 15 分钟检查新闻、每小时运行完整巡检和纸面战绩结算。Modal Volume 将快照、战绩和配置持久化到 `/data`。设置页的巡检间隔控制任务是否跳过当次执行。要改变 Modal 唤醒频率，需调整 Cron 后重新部署。

### Modal 买前计算

本地交易后端启用 Modal 时使用 `uv run --extra modal python -m backend.main`，在设置页启用云端计算，应用名默认为 `okx-market-intel`。优先使用控制台保存的工作区凭证，未保存时读取 SDK 运行环境中的授权。历史回放读取云端 Volume 的 `market_history`。

单剧本压测拆成 4 批，共 4,000 条路径。网格按参数组合并行。仅使用 CPU，`min_containers=0`、`scaledown_window=120`。云端调用不可用或超时后降级本地，单剧本计算 600 条路径。本地 `modal_usage.json` 按 UTC 月累计成功返回的函数运行时间，以每个工作进程 1 CPU 和 1 GiB 内存估算。达到预算的 80% 时提醒，达到预算后，新任务转为本地计算。止损、减仓与停机始终由交易后端和交易所执行。

## Docker 部署

已有 Compose 部署在项目目录执行下列命令更新控制台，保留原有数据卷。更新会重启后端，重启期间本地触发器暂停。

```powershell
docker compose pull okx-console
docker compose up -d --no-build okx-console
```

配置好 `.env` 后在仓库根目录执行 `docker compose up -d --build`。访问 [完整控制台](http://127.0.0.1:8000) 或[独立情报页](http://127.0.0.1:8000/intel.html)。挂载的 `/data` 保存交易和情报数据。仅运行独立情报服务可执行 `docker compose --profile intel up -d okx-intel`，默认端口 8001。

## 已知限制

- 同一交易数据目录由单进程管理。独立情报页和配置接口免登录，部署时限制为可信访问。后台进程离线期间，交易所已接受的条件单继续生效，本地触发器和停机重试待服务恢复。
- Paper 与 Shadow 按标记价模拟，强平估算使用 1% 维持保证金率。模拟资金费依赖在线采样，离线跨多个结算期不能完整还原。实际强平价、费用、滑点和可成交量取决于交易所。保本止损无法保证跳空时的成交价格。
- 同类行情回放使用最多 180 天真实巡检记录。优先按 15 分钟高低价判断触发顺序，同一根 K 线同时触及止损与止盈时先计止损。缺少细粒度数据时使用 4H 快照。滚动检验按 28 天训练、7 天样本外观察划分，样本不足时统计为空。净值变化包含账户外部出入金。
- Modal 预算估算仅覆盖成功返回的买前计算，未包含冷启动、空闲、存储、定时巡检或超时后仍在云端运行的任务。实际费用以账户账单为准，参见 [Modal 计费页](https://modal.com/pricing)。

## 验证

```powershell
uv sync --extra dev
uv run --extra dev pytest -v
Set-Location frontend
npm.cmd ci
npm.cmd test
npm.cmd run build
```
