# OKX 量化控制台

面向 BTC-USDT 现货的本地量化系统。控制台支持手动下单、固定与自适应网格、风控停机和 OHLC 回测。默认启动本地 Paper 账户，初始余额为 20,000 USDT，标记价为 100,000 USDT。

市场情报页面根据 BTC 大盘、宏观事件、稳定币和新闻给出开仓参考，并跟踪主流 USDT 永续合约信号的纸面表现。它可随本地控制台运行，也可单独部署到 Modal。

## 启动

使用 Python 3.12 或更新版本、uv 和 Node.js 24。在仓库根目录用 PowerShell 安装后端依赖并创建配置。

```powershell
uv sync --extra dev
Copy-Item .env.example .env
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

访问本地控制台时会直接打开「市场情报与风控」。切换到「OKX 实盘交易」，再用访问 Token 解锁交易控制台。Vite 将 `/api` 和 `/ws` 代理到后端。设置其他后端端口时，同时更新 `frontend/vite.config.ts`。[打开本地控制台](http://127.0.0.1:5173)。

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

### Modal 月度消耗估算

部署使用 `min_containers=0`，单个容器空闲 `scaledown_window=120` 秒后可缩容。按 30 天、默认三个定时任务约 7,920 次触发以及少量页面访问和回测估算，计算用量约 **1–5 美元/月**，情报引擎的 LLM 费用为 **0**。容器保温计费，长时间打开情报页或频繁运行回测会增加实际用量。Modal Starter 每月包含 **30 美元计算额度**，实际费用以工作区账单为准。[Modal 当前计价](https://modal.com/pricing)。

### 接入下游 AI

`GET /api/v1/ai-context` 返回当前市场快照。可在「傻瓜设置」复制完整 URL。本地开发时用 `http://127.0.0.1:8000/api/v1/ai-context`，Modal 上用部署输出的 URL 加同一路径。

下面的 Python 示例先查情报，再决定是否将一笔已由操作者确认并定好数量的 BTC-USDT 现货买单转发给本地交易后端。可先在默认 Paper 模式使用。

```python
import os

import httpx


def submit_confirmed_spot_buy(context_url: str, order: dict) -> dict:
    with httpx.Client(timeout=3.0) as client:
        response = client.get(context_url)
        response.raise_for_status()
        context = response.json()
        gate = context["risk_gate"]
        if (
            not context["data_freshness_ok"]
            or not gate["allow_new_entries"]
            or context["action_bias"] == "NO_TRADE"
        ):
            return {"action_bias": "NO_TRADE", "reasons": gate["halt_reasons"]}
        if order["instrument"] != "BTC-USDT" or order["side"] != "buy":
            raise ValueError("此示例仅提交已确认的 BTC-USDT 现货买单")
        # 调用者预先确认数量及限价，并按 suggested_exposure_multiplier 调整敞口。
        response = client.post(
            "http://127.0.0.1:8000/api/orders",
            headers={"Authorization": f"Bearer {os.environ['APP_ACCESS_TOKEN']}"},
            json=order,  # instrument、side、size（BTC 数量）和 price（USDT 限价）
        )
        response.raise_for_status()
        return response.json()
```

在 OpenClaw 或其他 MCP 客户端中，可将这段指令作为交易工作流的前置步骤。配置本地交易后端或官方 `okx-trade-mcp` 后，将占位 URL 换成实际部署地址。[OKX Agent Trade Kit 文档](https://www.okx.com/docs-v5/agent_en/)。

```text
每次打算新增仓位前，先向 https://<情报域名>/api/v1/ai-context 发起 GET 请求。
请求失败、data_freshness_ok 为 false、risk_gate.allow_new_entries 为 false，
或 action_bias 为 NO_TRADE 时，停止开仓流程并说明 halt_reasons。
允许开仓时，核对候选的合约、方向、失效价和当前报价，
按 suggested_exposure_multiplier 调整敞口，并请操作者确认订单。
确认后的 BTC-USDT 现货单可提交给本地交易后端，
永续合约单可交给已配置的 OKX MCP swap 模块，先在 demo profile 验证。
撤单、减仓和紧急停止按原有流程处理。
```

### 实盘交易、官方 Agent Trade Kit 与情报联动

本仓库的 `OkxRestClient` 适用于使用现货控制台及其网格、敞口限制和紧急停止。要改用 OKX 实盘，在本地服务的 `.env` 填写实盘 API 凭证并重启服务，再用 `APP_ACCESS_TOKEN` 解锁交易控制台。

```dotenv
OKX_EXECUTION_MODE=okx
OKX_SIMULATED=false
OKX_ALLOW_LIVE=true
OKX_API_KEY=<实盘 API Key>
OKX_API_SECRET=<实盘 Secret>
OKX_PASSPHRASE=<实盘 Passphrase>
```

如果需要从 OpenClaw 等 MCP 客户端访问 OKX，或需要本地现货控制台以外的永续合约，请使用官方 `okx-trade-mcp`。例如，用 `okx-trade-mcp --profile demo --modules market,swap` 启动模拟盘 MCP 服务。官方工具直接访问 OKX，其开仓前的情报检查由调用方执行。[官方 Agent Trade Kit 安装及配置](https://github.com/okx/agent-trade-kit)。

本地交易后端可额外启用情报闸门。默认关闭。启用后，手动买入和启动网格前会检查闸门，可在 `GET /api/risk` 查看状态。撤单、卖出减仓和紧急停止可继续使用。

```dotenv
AI_RISK_GATE_ENABLED=true
AI_CONTEXT_URL=https://<情报域名>/api/v1/ai-context
AI_RISK_GATE_TIMEOUT_SECONDS=3.0
```

将 `AI_CONTEXT_URL` 留空即可读取同进程情报。启用远程联动时，使用由你控制访问的情报实例。

## Docker 部署

仓库内置多阶段 `Dockerfile`（自动构建前端并打包后端）与 `docker-compose.yml`，推送到 GitHub 后由 GitHub Actions 自动构建并发布镜像到 GitHub Container Registry（`ghcr.io/chakkosya/okx:latest`）。

- **拉取或本地构建运行完整控制台**（包含交易后端与情报页）：

  先在 `.env` 中设置 `APP_ACCESS_TOKEN`（临时测试也可设置 `APP_DEV_EPHEMERAL_TOKEN=true`）。

  ```powershell
  docker pull ghcr.io/chakkosya/okx:latest
  docker compose up -d
  ```

  如需从当前源码本地构建镜像：

  ```powershell
  docker compose up -d --build
  ```

  启动后访问 `http://127.0.0.1:8000`（完整控制台）或 `http://127.0.0.1:8000/intel.html`（情报页），情报数据通过 Docker Volume 持久化在 `/data`。

- **仅运行独立市场情报与风控服务**（无需访问 Token）：

  ```powershell
  docker compose --profile intel up -d okx-intel
  ```

  启动后访问 `http://127.0.0.1:8001`。

## 交易与风控

- **Paper** 使用内存余额和持仓。市价单与可立即成交的限价单按当前标记价成交，静置限价单在标记价触及报价时按限价成交。控制台的「Paper 标记价」可以驱动撮合及策略接续。
- **OKX 模拟盘** 使用 `OKX_EXECUTION_MODE=okx`、`OKX_SIMULATED=true` 和模拟盘的 API Key、Secret、Passphrase。账户和行情从 OKX v5 REST 拉取，模拟盘请求携带 `x-simulated-trading: 1`。实盘通道需要同时设置 `OKX_SIMULATED=false` 与 `OKX_ALLOW_LIVE=true`。参见 [OKX API 文档](https://www.okx.com/docs-v5/en/)。
- **固定网格** 在启动价下方按固定间距部署买单，成交后用对应的卖单退出。**自适应网格** 用近期标记价变化调整间距，空仓且未部分成交时可重新布网。停止策略会撤销其挂单，成交所得 BTC 留在账户。手动撤销运行中策略的挂单后，策略仍可按计划重新挂单。
- **风控** 使用持仓市值与剩余买单名义金额计算总敞口。最大日亏损按服务当日首次取得的 UTC 净值计算，触发后锁定到下一个 UTC 日。Kill Switch 和紧急全撤会停止策略并撤销 BTC-USDT 挂单，BTC 持仓继续留在账户。撤单未确认时，停止状态保留并重试撤单。

浏览器使用 `HttpOnly`、`SameSite=Strict` Cookie。Cookie 鉴权的写请求校验 `Origin`，缺少该请求头时检查 `Referer`。默认允许同源访问，`APP_CORS_ORIGINS` 可添加受信任的来源。同一主机的不同端口属于不同来源。HTTPS 环境可启用 `APP_COOKIE_SECURE=true`。REST 客户端可使用 `Authorization: Bearer <token>`，WebSocket 客户端可在握手请求头携带 Cookie 或 Bearer。

## 回测

控制台预置可编辑的示例 K 线。在「保守回测」粘贴按时间递增的 JSON 数组，每根 K 线提供带时区的 `time`、`open`、`high`、`low`、`close`，以及可选的 `funding_rate`。评估起点之前的 K 线提供预热，起点之后的 K 线用于对照。两种策略使用同一组预设参数、初始资金和敞口上限。实测历史策略时，由操作者预留独立于调参的评估区间。

回测使用 BTC-USDT 现货规格。报价步长为 0.1 USDT，最小下单数量为 0.00001 BTC，数量步长为 0.00000001 BTC。网格买价向下取整、卖价向上取整。

Maker 要求价格穿过限价，触价未穿价的买单继续挂在网格上。跳空穿过买入限价时，仍按该限价成交，不计入更低开盘价带来的价格改善。入场当根 K 线检查止损，禁用止盈。止损优先于同根 K 线的止盈，使用开盘价和触发价中较低者，并计入滑点。Maker 费率为 0.02%，Taker 费率为 0.05%。资金费在持仓跨入对应 K 线时按开盘名义金额计入，现货默认费率为零。最大回撤按收盘净值计算，期末持仓按最后收盘价计量。

## 已知限制

- 服务以单进程运行。重启会使既有浏览器会话失效，并清空本地 Paper 账户、网格跟踪和风控状态。OKX 上的挂单随交易所状态保留，可在控制台活动挂单中查看和撤销。
- OKX 市价单的风控名义金额按提交前的标记价估算。回测按 OHLC 撮合，无订单队列或逐笔深度数据。
- 自适应网格在线每 2 秒轮询标记价，连续相同的标记价只计一次。回测按固定时间周期采样每根 K 线的收盘价，连续平盘会逐步降低波动估计。
- 独立情报页和设置接口免密，能访问该 URL 的人可以修改情报配置、触发刷新或回测。公开分享时使用独立的情报实例。
- 仓位计算按逐仓与 0.5% 维持保证金率估算。实际强平价取决于交易所的保证金档位和费用。

## 验证

```powershell
uv sync --extra dev
uv run pytest -v
Set-Location frontend
npm.cmd install
npm.cmd test
npm.cmd run build
```

后端测试使用 Paper 和 OKX HTTP 测试替身。前端测试覆盖交易会话、风险告警、仓位计算、刷新冷却、复盘与回测字段、预设和通知密钥处理。
