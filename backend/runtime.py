import asyncio
import json
import logging
import time
from datetime import datetime
from decimal import Decimal as D

import httpx
import websockets

from backend.okx.models import TradingError
from intel.data_pipeline import DataPipeline
from intel.notifications import send_notifications
from intel.universe import BTC

log = logging.getLogger("uvicorn.error")


class Runtime:
    def __init__(self, trading, intel, trader):
        self.t, self.intel, self.trader = trading, intel, trader
        self.messages = asyncio.Queue()
        self.lessons = asyncio.Queue()
        self.watches = asyncio.Queue()
        self.last_alert = {}
        self.offline_since = time.monotonic()
        self.fallback = False
        self.last_full = self.last_context = 0
        self.pending = set()
        self.scan_requested = asyncio.Event()
        self.holdings = {}
        self.holdings_at = 0

    def alert(self, text, event="error"):
        now = time.monotonic()
        if now - self.last_alert.get(text, -60) >= 60:
            self.last_alert[text] = now
            self.messages.put_nowait((event, text))

    async def review_trades(self):
        memory = self.trader.memory
        for mode, ledger in self.t.engine.journal.data.items():
            book = memory.book(mode)
            old = {c["id"]: c for c in book["cases"]}
            for row in ledger["trades"][-300:]:
                if not row.get("max_risk_usdt") or row.get("net_pnl_usdt") is None:
                    continue
                case = old.get(row["plan_id"])
                if (not case and row["closed_at"] >= book["last_batch"] or
                        case and case["stop_reversal"] != bool(row.get("stop_reversal"))):
                    self.lessons.put_nowait((mode, row["plan_id"], dict(row)))
        while True:
            mode, plan_id, row = await self.lessons.get()
            try:
                lesson = await self.trader.trade_lesson(row, mode)
                async with self.t.lock:
                    journal = self.t.engine.journal
                    trade = next((r for r in journal.data[mode]["trades"] if r["plan_id"] == plan_id), None)
                    if trade and trade.get("stop_reversal") == row.get("stop_reversal") and lesson["source"] == "ai":
                        trade["lesson"] = lesson
                        journal.save()
                        self.t.changed()
            except Exception as exc:
                log.warning("Trade attribution failed: %s", type(exc).__name__)

    async def watch_decisions(self):
        for row in reversed(self.trader._audit):
            if row.get("watch") and row["watch"]["decision_at"] >= time.time() - 72 * 3600:
                self.watches.put_nowait((row["mode"], row["watch"]))
        while True:
            mode, watch = await self.watches.get()
            try:
                await self.trader.memory.track(mode, [watch])
            except Exception as exc:
                log.warning("Watch persistence failed: %s", type(exc).__name__)

    async def verify_observations(self):
        memory = self.trader.memory
        while True:
            try:
                news = self.t.raw.get("market_news", [])
                if news:
                    await memory.track(self.t.mode, news=[n for n in news if
                                       datetime.fromisoformat(n["published_at"]).timestamp() > time.time() - 86400])
                for mode, book in memory.data.items():
                    if book["pending"]:
                        async with self.intel._http() as http:
                            calibration = self.t.engine.journal.calibration(book["cases"], mode)
                            await memory.verify(mode, DataPipeline(http), time.time(), calibration)
            except Exception as exc:
                log.warning("Market verification failed: %s", type(exc).__name__)
            await asyncio.sleep(300)

    async def consolidate_memory(self):
        memory = self.trader.memory
        while True:
            await memory.ready.wait()
            memory.ready.clear()
            for mode in memory.data.keys() | memory.requested:
                manual = mode in memory.requested
                memory.requested.discard(mode)
                memory.running_mode = mode
                try:
                    await memory.consolidate(mode, manual=manual)
                except Exception as exc:
                    log.warning("Memory consolidation failed: %s", type(exc).__name__)
                finally:
                    memory.running_mode = None

    async def notify(self):
        while True:
            event, message = await self.messages.get()
            settings = self.intel.store.config().notifications
            if settings.enabled and getattr(settings, "notify_on_" + event):
                async with httpx.AsyncClient(timeout=5) as http:
                    await send_notifications(http, settings, message)

    @property
    def auto(self):
        t = self.t
        ai = t.store.state.ai
        return (t.store.is_ai_configured() and ai.execution_mode == "auto" and t.store.state.auto_wake
                and (t.mode != "okx_live" or ai.allow_live_auto) and not t.trading_blocked)

    def symbols(self):
        t = self.t
        symbols = {BTC, *(r["instrument"] for r in t.active)}
        if t.account:
            symbols.update(t.account.positions)
        symbols.update(row["symbol"] for row in t.raw.get("top_candidates", []))
        symbols.update(r["instrument"] for r in t.trades[-10:] if r["closed_at"] > time.time() - 14400
                       and r["exit_reason"] == "hard_stop_loss")
        return symbols

    async def stream(self):
        t = self.t
        while True:
            if t.mode == "paper":
                self.offline_since = time.monotonic()
                self.fallback = False
                await asyncio.sleep(1)
                continue
            mode = t.mode
            domain = "wspap.okx.com" if mode == "okx_demo" else "ws.okx.com"
            try:
                async with websockets.connect(f"wss://{domain}/ws/v5/public", open_timeout=8) as ws:
                    current = set()
                    while mode == t.mode:
                        wanted = self.symbols()
                        for op, batch in (("subscribe", wanted - current), ("unsubscribe", current - wanted)):
                            if batch:
                                args = [dict(channel=ch, instId=s) for s in batch for ch in ("tickers", "mark-price")]
                                await ws.send(json.dumps(dict(op=op, args=args)))
                        current = wanted
                        try:
                            payload = json.loads(await asyncio.wait_for(ws.recv(), 10))
                        except TimeoutError:
                            if time.monotonic() - self.offline_since >= 30:
                                break
                            continue
                        if payload.get("event") == "error":
                            t.last_error = "行情订阅异常"
                            break
                        for item in payload.get("data", []):
                            if not item.get("markPx"):
                                if item.get("last"):
                                    t.last_prices[item["instId"]] = D(item["last"])
                                continue
                            if time.time() - int(item["ts"]) / 1000 > 60:
                                continue
                            self.offline_since = time.monotonic()
                            if self.fallback or not t.quote_times:
                                t.changed()
                            self.fallback = False
                            async with t.lock:
                                if mode == t.mode:
                                    await t.quote(item["instId"], D(item["markPx"]))
            except (websockets.WebSocketException, OSError, TimeoutError, TradingError, ValueError):
                pass
            await asyncio.sleep(2)

    async def rest_marks(self):
        t = self.t
        mode = t.mode
        path = "/api/v5/public/mark-price"
        if mode in ("okx_demo", "okx_live"):
            rows = await t.exchange.request("GET", path, params={"instType": "SWAP"}, private=False)
        else:
            async with httpx.AsyncClient(timeout=4) as http:
                result = await http.get("https://www.okx.com" + path, params={"instType": "SWAP"})
                rows = result.json()["data"]
        symbols = self.symbols()
        async with t.lock:
            if mode != t.mode:
                return
            for item in rows:
                if item["instId"] in symbols:
                    if time.time() - int(item["ts"]) / 1000 <= 60:
                        await t.quote(item["instId"], D(item["markPx"]))

    def observe_shadow(self, now, fresh):
        stats = self.t.engine.state.setdefault("shadow_run", dict(started=now, last=now, seconds=0, continuous=0,
                                                                interruptions=0, samples=0, rest_samples=0))
        elapsed = now - stats["last"]
        if not fresh or elapsed > 90:
            if stats.get("fresh"):
                stats["interruptions"] += 1
            stats["continuous"] = 0
        elif stats.get("fresh") and elapsed > 0:
            stats["seconds"] += elapsed
            stats["continuous"] += elapsed
        stats["samples"] += 1
        stats["rest_samples"] += int(self.fallback)
        stats.update(last=now, fresh=fresh)

    async def trading_loop(self):
        t = self.t
        while True:
            try:
                now = time.monotonic()
                if now - self.last_context >= 5 and not t.settings.ai_context_url:
                    t.raw = await t.context()
                    self.last_context = now
                async with t.lock:
                    if (t.engine.control == "STOP_CLOSING" or t.account is None or now - self.last_full >= 30
                            or t.cancel_pending or t.engine.state.get("exits") or any(p.get("pending") or p.get("exit_reason") or p.get("sync_pending")
                                                       for p in t.active)):
                        await t.cycle()
                        if t.mode == "shadow":
                            symbols = {BTC, *t.account.positions, *(p["instrument"] for p in t.active)}
                            fresh = (self.auto and bool(t.raw.get("data_freshness_ok")) and
                                     all(now - t.quote_times.get(s, -100) < 60 for s in symbols))
                            self.observe_shadow(time.time(), fresh)
                            t.engine.save()
                        self.last_full = now
                    elif t.active:
                        await t.engine.tick(t.raw)
                if t.mode != "paper" and t.engine.control != "STOP_CLOSING" and now - self.offline_since > 60:
                    if not self.fallback:
                        self.alert("WebSocket 行情中断，已降级至高频 REST")
                        self.fallback = True
                        t.changed()
                    await self.rest_marks()
            except (TradingError, OSError, httpx.HTTPError, ValueError, KeyError) as error:
                t.last_error = str(error) if isinstance(error, TradingError) else "交易或行情通道暂不可用"
                self.alert(t.last_error)
                t.changed()
            await asyncio.sleep(2)

    async def refresh_holdings(self):
        t = self.t
        if not t.account:
            return
        ranked = {r["symbol"] for r in t.raw.get("universe", [])}
        missing = {s: p.mark_price for s, p in t.account.positions.items() if s not in ranked}
        if not missing:
            self.holdings.clear()
        elif missing.keys() != self.holdings.keys() or time.monotonic() - self.holdings_at > 1800:
            self.holdings = await self.intel.holding_features(missing)
            self.holdings_at = time.monotonic()

    async def scan(self):
        t = self.t
        while True:
            started = time.monotonic()
            try:
                self.scan_requested.clear()
                if t.settings.ai_context_url:
                    t.raw = await t.context()
                elif (self.auto or t.mode == "shadow" or t.active) and t.intel_context == self.intel.ai_context:
                    await asyncio.gather(self.intel.refresh(scheduled=True),
                                         self.intel.quick_check("stablecoin", scheduled=True),
                                         self.intel.quick_check("news", scheduled=True))
                    t.raw = await t.context()
                if t.settings.ai_context_url or t.intel_context == self.intel.ai_context:
                    await self.refresh_holdings()
            except Exception as exc:
                if self.auto:
                    self.trader.scan_failure(exc, started)
                else:
                    log.warning("Intel scan failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self.scan_requested.wait(), timeout=30)
            except TimeoutError:
                pass

    def events(self, now):
        t = self.t
        raw = t.raw
        wake = t.engine.state.setdefault("wake", {})
        light = raw.get("global_regime", {}).get("light")
        picks = sorted(row["symbol"] for row in raw.get("top_candidates", []))
        events = set(picks) - set(wake.get("picks", []))
        if not picks and raw.get("timestamp") and wake.get("scan") != raw["timestamp"]:
            events.add("全市场巡检完成")
        wake["scan"] = raw.get("timestamp")
        if light != wake.get("light"):
            events.add("大盘切换")
        zones, spikes = [], []
        for s in picks:
            f = raw.get("technical", {}).get(s, {})
            mark = t.marks.get(s) or (D(f["price"]) if f.get("price") else None)
            if mark:
                for key in ("support_7d", "resistance_7d", "support_30d", "resistance_30d"):
                    if f.get(key) and abs(mark / D(f[key]) - 1) <= D(".003"):
                        zones.append(s + key)
            if f.get("volume_spike_4h"):
                spikes.append(s + str(f["bar_time"]))
        events.update(set(zones) - set(wake.get("zones", [])))
        events.update(set(spikes) - set(wake.get("spikes", [])))
        last = t.trades[-1]["closed_at"] if t.trades else 0
        if last > wake.get("closed", 0) and now >= max(last + 300, t.risk.cooldown_until):
            events.add("平仓冷却结束")
            wake["closed"] = last
        wake.update(picks=picks, light=light, zones=zones, spikes=spikes)
        return events

    def position_event(self, p, now):
        t, symbol = self.t, p["instrument"]
        if not p.get("opened") or not p.get("automatic") or not t.account or p.get("pending"):
            return
        pos = t.account.positions.get(symbol)
        if not pos or not t.raw.get("data_freshness_ok"):
            return
        row = t.raw.get("technical", {}).get(symbol, {})
        initial = p.get("entry_feature", {})
        regime = t.raw["global_regime"]
        btc = t.marks.get(BTC)
        if btc:
            if now - p.get("btc_at", 0) >= 300:
                p.update(btc_at=now, btc_ref=str(btc))
            elif abs(btc / D(p["btc_ref"]) - 1) >= D(".02"):
                return "BTC 五分钟异动"
        change = pos.sign * (pos.mark_price / pos.entry_price - 1)
        high = max(D(p.get("peak_change", 0)), change)
        p["peak_change"] = str(high)
        if high >= D(".03") and change <= high / 2:
            return "浮盈回撤过半"
        if regime.get("state") != p["regime"] or regime.get("light") == "YELLOW":
            return "大盘状态变化"
        for k, threshold, label in (("funding_rate_pct", D(".03"), "资金费率异动"),
                                    ("rs_vs_btc_7d", D(3), "相对强弱逆转")):
            if row.get(k) is not None and initial.get(k) is not None:
                delta = pos.sign * (D(str(row[k])) - D(str(initial[k])))
                if (delta if k == "funding_rate_pct" else -delta) >= threshold:
                    return label
        ema = (row.get("h4") or {}).get("ema20")
        if ema and row.get("bar_time") != initial.get("bar_time") and pos.sign * (pos.mark_price - D(ema)) < 0:
            return "4H 趋势失效"

    async def wake_once(self, now):
        t = self.t
        if not self.auto:
            self.pending.clear()
            return
        wake = t.engine.state.setdefault("wake", {})
        if not self.trader.busy:
            for p in t.active:
                event = self.position_event(p, now)
                if not event:
                    p.pop("review_event", None)
                elif event != p.get("review_event") and now - p.get("review_at", 0) >= 300:
                    p.update(review_event=event, review_at=now)
                    t.engine.save()
                    await self.trader.review(p, event)
                    return
        self.pending.update(wake.get("pending", []))
        if events := self.events(now):
            self.pending.update(events)
            wake.update(changed=now, pending=sorted(self.pending))
        if (not self.pending or self.trader.busy or now - wake.get("changed", 0) < 3
                or now < wake.get("retry_at", wake.get("evaluated", 0) + 300) or now < t.risk.cooldown_until
                or len(t.active) >= t.risk.limits.max_concurrent_plans):
            return
        reason = "、".join(sorted(self.pending))
        wake.update(evaluated=now, reason=reason, pending=sorted(self.pending))
        t.engine.save()
        result = await self.trader.analyze(reason, auto_execute=True)
        if wake is not t.engine.state.get("wake"):
            return
        count = wake.get("retries", 0)
        if result.get("retryable") and count < 2:
            delay = (15, 60)[count]
            wake.update(retries=count + 1, retry_at=max(now, time.time()) + delay)
            self.alert(f"自动评估服务异常，{delay} 秒后重试")
        else:
            if result.get("retryable"):
                self.alert("自动评估重试已用尽，请检查模型连接和额度")
            self.pending.clear()
            wake.pop("retry_at", None)
            wake.update(retries=0, pending=[])
        t.engine.save()

    async def decisions(self):
        while True:
            try:
                await self.wake_once(time.time())
            except (TradingError, OSError) as error:
                self.alert("自动评估未完成")
                log.warning("Evaluation failed: %s", type(error).__name__)
            await asyncio.sleep(1)

    async def supervise(self, job):
        while True:
            try:
                await job()
            except Exception as error:
                log.error("Background task %s stopped: %s", job.__name__, type(error).__name__)
                self.t.last_error = "后台任务等待重连"
                self.t.changed()
                await asyncio.sleep(2)

    async def run(self):
        async with asyncio.TaskGroup() as group:
            for job in (self.stream, self.notify, self.review_trades, self.scan, self.trading_loop, self.decisions,
                        self.watch_decisions, self.verify_observations, self.consolidate_memory):
                group.create_task(self.supervise(job))
