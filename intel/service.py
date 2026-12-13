import asyncio
from datetime import datetime
from math import ceil
from time import time

import httpx

from intel.backtest_engine import MAX_LOOKBACK_DAYS, BacktestParams, archive_market, empty_backtest, run_backtest
from intel.config import IntelConfig, IntelStore, MacroEvent, Preset, apply_preset, patch_config, utc_iso
from intel.data_pipeline import FOUR_HOURS, DataPipeline, Market, data_freshness
from intel.models import btc_regime, extract_factors, fit_calibrator, historical_examples, select_candidates
from intel.notifications import send_notifications
from intel.paper_tracker import record_scan, settle_records, tracker_view
from intel.risk_guards import apply_risk_gate, check_stablecoins, describe_news, fetch_macro_events, fetch_news, macro_countdown, news_blocks_entries, news_severity, stablecoin_status
from intel.universe import BTC, DAY
from intel.technical import market_macro_view, snapshot as technical_snapshot

COOLDOWN_SECONDS = 30


class IntelServiceError(Exception):
    def __init__(self, status: int, detail: str, retry_after: int | None = None):
        super().__init__(detail)
        self.status = status
        self.retry_after = retry_after


class IntelService:
    def __init__(self, store: IntelStore | None = None, *, clock=time, transport=None, map_fn=None):
        self.store = store if store is not None else IntelStore()
        self.clock = clock
        self.transport = transport
        self.map_fn = map_fn
        self.lock = asyncio.Lock()
        self.scan_lock = asyncio.Lock()
        self.backtest_running = False

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=8.0, follow_redirects=True, transport=self.transport,
                                 headers={"User-Agent": "OKX-Market-Intel/1.0"})

    def snapshot(self) -> dict:
        return self.store.read("latest_snapshot", {})

    def _context(self, snapshot: dict, config: IntelConfig, now: float) -> dict:
        age, fresh = data_freshness(snapshot.get("market_timestamp"), snapshot.get("core_market_failed", True), config, now)
        remote = []
        if snapshot.get("remote_calendar_url") == config.remote_macro_calendar_url:
            remote = [MacroEvent.model_validate(event) for event in snapshot.get("remote_events", [])]
        checked = snapshot.get("stablecoin_checked_at")
        usdt, usdc = snapshot.get("stablecoin_prices", [None, None])
        if checked is not None and now - checked > max(config.stablecoin_poll_minutes * 120, 1200):
            # Keep a reported depeg until a successful follow-up clears it.
            if stablecoin_status(usdt, usdc, config.stablecoin_depeg_threshold_pct, checked)["status"] != "DEPEG":
                usdt = usdc = None
        stablecoins = stablecoin_status(usdt, usdc, config.stablecoin_depeg_threshold_pct, checked)
        news, market_news, titles = [], [], set()
        observed = [r["symbol"] for r in snapshot.get("universe", [])]
        for item in snapshot.get("news", []):
            stamp = datetime.fromisoformat(item["published_at"]).timestamp()
            if not stamp <= now < stamp + DAY:
                continue
            severity = item["severity"] if item.get("classified") else news_severity(item["title"])
            title = " ".join(item["title"].casefold().split())
            dismissed = config.dismissed_news_ids.get(item["id"], 0) > now
            if severity != "HIGH" and not dismissed and len(market_news) < 15 and title not in titles:
                tags = describe_news(item["title"], observed)
                if tags.pop("relevant") or item.get("matched_keywords"):
                    titles.add(title)
                    market_news.append({**tags, **{k: item.get(k) for k in ("title", "source", "published_at")}})
            if stamp <= now < stamp + config.news_blackout_hours * 3600 and item.get("matched_keywords", True):
                news.append(dict(item, severity=severity, dismissed=dismissed,
                                 expires_at=utc_iso(stamp + config.news_blackout_hours * 3600)))
        degraded = set(snapshot.get("degraded_sources", ["okx_market", "alternative_fng", "etf_farside"]))
        if usdt is None or usdc is None or snapshot.get("stablecoin_degraded"):
            degraded.add("okx_stablecoin")
        if snapshot.get("news_degraded", True):
            degraded.add("crypto_rss")
        universe = [dict(r) for r in snapshot.get("universe", [])
                    if (not config.majors_only or r["symbol"] in config.major_symbols)
                    and r.get("avg_daily_volume_musd", config.min_avg_daily_volume_musd) >= config.min_avg_daily_volume_musd]
        symbols = {r["symbol"] for r in universe}
        technical = {s: r for s, r in snapshot.get("technical", {}).items() if s in symbols}
        regime = snapshot.get("regime") or btc_regime(Market(), now)
        context = {
            "schema_version": "1.0", "timestamp": utc_iso(snapshot["scanned_at"]) if "scanned_at" in snapshot else None,
            "data_freshness_ok": fresh, "data_age_seconds": age, "degraded_sources": sorted(degraded),
            "scanned_count": snapshot.get("scanned_count", 0),
            "selection": dict(threshold=config.min_confidence_threshold,
                              freshness_limit=config.data_freshness_max_age_seconds,
                              core_gaps=snapshot.get("core_gaps", []), calibration=snapshot.get("model_meta", {})),
            "market_news": market_news, "universe": universe, "technical": technical,
            "news_blackout_enabled": config.news_blackout_enabled, "news_emergency_exit": config.news_emergency_exit,
            "market_macro_view": market_macro_view(technical, regime.get("fear_greed_index"), snapshot.get("btc_7d_pct")),
            "min_avg_daily_volume_musd": config.min_avg_daily_volume_musd,
            "global_regime": regime,
            "macro_countdown": macro_countdown(config, now, remote),
            "black_swan_alerts": {"stablecoin_status": stablecoins, "news_alerts": news},
        }
        ranked = [dict(r, mtf_alignment=technical.get(r["symbol"], {}).get("mtf_alignment", "range_neutral"))
                  for r in snapshot.get("candidates", []) if r["symbol"] in symbols
                  or ("universe" not in snapshot and (not config.majors_only or r["symbol"] in config.major_symbols))]
        normal = [r for r in ranked if not r.get("reserve")][:config.max_candidates]
        if not normal and ranked:
            normal = [dict(max(ranked, key=lambda r: r["calibrated_confidence"]), reserve=False)]
        apply_risk_gate(context, normal, config.min_confidence_threshold, config.ai_fallback_top_k,
                        fallback_pool=ranked)
        active = {row["symbol"]: row for row in context["top_candidates"]}
        for row in context["universe"]:
            confidence = row.get("calibrated_confidence")
            pick = active.get(row["symbol"])
            if pick:
                row.update(selected=True, filter_note_zh=pick.get("filter_note_zh", "入选精选"),
                           fallback_candidate=pick.get("fallback_candidate", False), mtf_alignment=pick["mtf_alignment"])
            elif confidence is not None and confidence < config.min_confidence_threshold:
                row.update(selected=False, filter_note_zh="置信度未达到门槛")
            elif row.get("selected") and row["symbol"] not in active:
                row.update(selected=False, filter_note_zh="当前风控暂停新开仓" if not active else "已超出当前精选名额")
        return context

    def ai_context(self) -> dict:
        return self._context(self.snapshot(), self.store.config(), self.clock())

    async def holding_features(self, marks):
        """Refresh positions outside the ranking without adding them to the entry universe."""
        now = self.clock()
        market = Market(prices=marks)
        symbols = sorted({BTC, *marks})
        async with self._http() as http:
            pipeline = DataPipeline(http)
            bars, daily, derivatives = await asyncio.gather(
                asyncio.gather(*(pipeline.candles(s, "4H", 260, as_of=now) for s in symbols)),
                asyncio.gather(*(pipeline.candles(s, "1Dutc", 260, as_of=now) for s in marks)),
                asyncio.gather(*(pipeline.derivatives(s, float("inf")) for s in marks)))
        market.bars_4h = dict(zip(symbols, bars))
        now = self.clock()
        result = {}
        for s, days, (live, funding, oi) in zip(marks, daily, derivatives):
            market.funding[s], market.open_interest[s] = funding, oi
            if live:
                market.funding_live[s] = live
            row = extract_factors(market, s, now) or {"symbol": s}
            if len(days) >= 7:
                row["avg_daily_volume_musd"] = sum(d.quote_volume for d in days[-7:]) / 7e6
            result[s] = technical_snapshot(market, row, days)
        return result

    def dashboard(self) -> dict:
        snapshot = self.snapshot()
        now = self.clock()
        config = self.store.config()
        context = self._context(snapshot, config, now)
        universe = context["universe"]
        stamps = self.store.read("cooldowns", {})
        return {"ai_context": context, "universe": universe,
                "cooldowns": {**{f"{kind}_remaining_sec": self._remaining(stamps, kind, now)
                                 for kind in ("refresh", "backtest", "notify")},
                              "backtest_running": self.backtest_running},
                "model_meta": snapshot.get("model_meta", {"calibration_method": "heuristic", "sample_size": 0,
                                                         "fallback_used": True, "note_zh": "等待首次市场巡检"})}

    @staticmethod
    def _remaining(stamps: dict, kind: str, now: float) -> int:
        return max(0, ceil(stamps.get(kind, now - COOLDOWN_SECONDS) + COOLDOWN_SECONDS - now))

    async def _reserve(self, kind: str) -> None:
        async with self.lock:
            if kind == "backtest" and self.backtest_running:
                raise IntelServiceError(409, "回测正在运行")
            now = self.clock()
            stamps = self.store.read("cooldowns", {})
            remaining = self._remaining(stamps, kind, now)
            if remaining:
                raise IntelServiceError(429, "正在冷却，请稍后重试", remaining)
            self.store.write("cooldowns", {**stamps, kind: now})
            if kind == "backtest":
                self.backtest_running = True

    async def update_config(self, updates: dict) -> dict:
        async with self.lock:
            config = patch_config(self.store.config(), updates)
            self.store.write("config", config.model_dump(mode="json"))
            return config.public_view()

    def _prune_dismissals(self, config):
        now = self.clock()
        active = {key: end for key, end in config.dismissed_news_ids.items() if end > now}
        if active != config.dismissed_news_ids:
            config.dismissed_news_ids = active
            self.store.write("config", config.model_dump(mode="json"))

    async def dismiss_news(self, alert_id, dismissed):
        async with self.lock:
            config = self.store.config()
            now, snapshot = self.clock(), self.snapshot()
            alert = next((r for r in self._context(snapshot, config, now)["black_swan_alerts"]["news_alerts"]
                          if r["id"] == alert_id), None)
            if not alert:
                raise IntelServiceError(404, "新闻已过期或不存在")
            if dismissed:
                config.dismissed_news_ids[alert_id] = datetime.fromisoformat(alert["expires_at"]).timestamp()
            else:
                config.dismissed_news_ids.pop(alert_id, None)
            self.store.write("config", config.model_dump(mode="json"))
            return self._context(snapshot, config, now)["risk_gate"]

    async def set_preset(self, preset: Preset) -> dict:
        async with self.lock:
            config = apply_preset(self.store.config(), preset)
            self.store.write("config", config.model_dump(mode="json"))
            return config.public_view()

    async def add_macro_event(self, event: MacroEvent) -> dict:
        async with self.lock:
            config = self.store.config()
            config.custom_macro_events = [item for item in config.custom_macro_events if item.id != event.id] + [event]
            self.store.write("config", config.model_dump(mode="json"))
            return event.model_dump(mode="json")

    async def remove_macro_event(self, event_id: str) -> None:
        async with self.lock:
            config = self.store.config()
            remaining = [event for event in config.custom_macro_events if event.id != event_id]
            if len(remaining) == len(config.custom_macro_events):
                raise IntelServiceError(404, "自定义宏观事件不存在")
            config.custom_macro_events = remaining
            self.store.write("config", config.model_dump(mode="json"))

    def tracker(self) -> dict:
        return tracker_view(self.store.read("signals_ledger", []))

    def latest_backtest(self) -> dict:
        return self.store.read("backtest_latest") or empty_backtest()

    async def backtest(self, params: BacktestParams) -> dict:
        await self._reserve("backtest")
        task = asyncio.create_task(self._finish_backtest(params))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(lambda result: None if result.cancelled() else result.exception())
            raise

    async def _finish_backtest(self, params: BacktestParams) -> dict:
        try:
            history = self.store.read("market_history", {})
            result = await asyncio.to_thread(run_backtest, history, params, self.clock(), self.map_fn)
            self.store.write("backtest_latest", result)
            return result
        finally:
            self.backtest_running = False

    async def notify_test(self) -> dict:
        await self._reserve("notify")
        async with self._http() as http:
            return await send_notifications(http, self.store.config().notifications, "OKX 市场情报测试通知", test=True)

    @staticmethod
    def _save_stablecoins(snapshot: dict, prices: tuple, checked_at: float, config: IntelConfig) -> None:
        if checked_at < snapshot.get("stablecoin_checked_at", 0):
            return
        old_prices = snapshot.get("stablecoin_prices", (None, None))
        snapshot["stablecoin_degraded"] = any(price is None for price in prices)
        # An unavailable quote cannot disprove a previously observed depeg.
        snapshot["stablecoin_prices"] = [
            old if price is None and old is not None and round(abs(old - 1) * 100, 8) > config.stablecoin_depeg_threshold_pct
            else price for old, price in zip(old_prices, prices)
        ]
        snapshot["stablecoin_checked_at"] = checked_at

    @staticmethod
    def _save_news(snapshot: dict, alerts: list, degraded: bool, checked_at: float) -> None:
        if checked_at < snapshot.get("news_checked_at", 0):
            return
        old = snapshot.get("news", [])
        # A headline may leave a feed's front page before its 24-hour risk window ends.
        by_id = {item["id"]: item for item in [*old, *alerts]
                 if checked_at - DAY <= datetime.fromisoformat(item["published_at"]).timestamp() <= checked_at}
        snapshot.update(news=sorted(by_id.values(), key=lambda item: item["published_at"], reverse=True),
                        news_degraded=degraded, news_checked_at=checked_at)

    async def _notify_changes(self, http, config, previous: dict, current: dict, *, full_scan: bool = False) -> None:
        notifications = config.notifications
        if not notifications.enabled:
            return
        before, after = previous["black_swan_alerts"], current["black_swan_alerts"]
        lines = []
        if (notifications.notify_on_red_light and current["global_regime"]["light"] == "RED"
                and (previous["global_regime"]["light"] != "RED" or previous["timestamp"] is None)
                and current["timestamp"] is not None):
            lines.append("BTC 大盘红灯")
        if (notifications.notify_on_depeg and after["stablecoin_status"]["status"] == "DEPEG"
                and before["stablecoin_status"]["status"] != "DEPEG"):
            lines.append("稳定币脱锚")
        known_news = {row["id"] for row in before["news_alerts"]}
        if notifications.notify_on_black_swan:
            lines.extend(row["title"] for row in after["news_alerts"]
                         if row["severity"] == "HIGH" and not row.get("dismissed") and row["id"] not in known_news)
        if notifications.notify_on_signal and full_scan and current["action_bias"] == "SIGNAL":
            lines.extend(f"{item['symbol']} {item['direction']}，置信度 {item['calibrated_confidence']:.0%}"
                         for item in current["top_candidates"])
        if lines:
            await send_notifications(http, notifications, "\n".join(["OKX 市场情报", *lines]))

    async def quick_check(self, kind: str, *, scheduled: bool = False) -> None:
        config = self.store.config()
        now = self.clock()
        snapshot = self.snapshot()
        interval = config.stablecoin_poll_minutes if kind == "stablecoin" else config.news_poll_minutes
        checked = snapshot.get(f"{kind}_checked_at")
        if scheduled and checked is not None and now // 60 - checked // 60 < interval:
            return
        async with self._http() as http:
            pipeline = DataPipeline(http)
            if kind == "stablecoin":
                prices = await check_stablecoins(pipeline, config)
            else:
                alerts, degraded = await fetch_news(pipeline, now)
            async with self.lock:
                config = self.store.config()
                snapshot = self.snapshot()
                previous = self._context(snapshot, config, self.clock())
                if kind == "stablecoin":
                    self._save_stablecoins(snapshot, prices, now, config)
                else:
                    self._save_news(snapshot, alerts, degraded, now)
                    self._prune_dismissals(config)
                self.store.write("latest_snapshot", snapshot)
                current = self._context(snapshot, config, self.clock())
            await self._notify_changes(http, config, previous, current)

    async def refresh(self, *, scheduled: bool = False, manual_scan: bool = False) -> dict:
        if not scheduled:
            await self._reserve("refresh")
        async with self.scan_lock:
            config = self.store.config()
            now = self.clock()
            previous = self.snapshot()
            scheduled_at = previous.get("scheduled_scan_at")
            if scheduled and scheduled_at is not None and now // 60 - scheduled_at // 60 < config.full_scan_minutes:
                fresh = data_freshness(previous.get("market_timestamp"), previous.get("core_market_failed", True),
                                       config, now)[1]
                if not manual_scan or fresh or now - scheduled_at < COOLDOWN_SECONDS:
                    return self.dashboard()
            history = self.store.read("market_history", {})
            historical_symbols = {item["symbol"] for frame in history.get("frames", [])
                                  if frame["timestamp"] >= now - MAX_LOOKBACK_DAYS * DAY
                                  for item in frame["universe"]}
            calendar_url = config.remote_macro_calendar_url
            async with self._http() as http:
                pipeline = DataPipeline(http)
                pipeline.previous_oi = previous.get("all_oi", {})
                market, prices, news, macro, btc_hours = await asyncio.gather(
                    pipeline.collect(config), check_stablecoins(pipeline, config), fetch_news(pipeline, now),
                    fetch_macro_events(pipeline, calendar_url), pipeline.candles(BTC, "1H", 180),
                )
                as_of = market.as_of if market.as_of is not None else self.clock()
                mark_prices = {}
                if market.freshness(config, as_of)[1] and self._new_frame(history, as_of):
                    pending = sorted((historical_symbols & market.prices.keys()) - market.funding.keys())
                    missing = await asyncio.gather(*(pipeline.funding_history(symbol, as_of) for symbol in pending))
                    market.funding.update(zip(pending, missing))
                    symbols = list(market.funding)
                    marks, bars = await asyncio.gather(
                        asyncio.gather(*(pipeline.funding_marks(symbol, as_of) for symbol in symbols)),
                        asyncio.gather(*(pipeline.candles(symbol, "15m", 26, as_of=as_of) for symbol in symbols)))
                    market.intraday = {s: [[int(b.close_ts), b.high, b.low, b.close] for b in series]
                                       for s, series in zip(symbols, bars)}
                    mark_prices = dict(zip(symbols, marks))
                regime, factors, model = await asyncio.to_thread(analyze_market, market, as_of)
                async with self.lock:
                    config = self.store.config()
                    # Keep the ranked pool so a threshold change takes effect on the current snapshot.
                    ranking = config.model_copy(update={"min_confidence_threshold": 0, "max_candidates": 10})
                    candidates, universe = select_candidates(market.universe, factors, model, ranking, market.prices, include_reserves=True)
                    snapshot = self.snapshot()
                    observed_at = self.clock()
                    previous_context = self._context(snapshot, config, observed_at)
                    snapshot["technical"] = {r["symbol"]: technical_snapshot(market, r, market.daily.get(r["symbol"], []))
                                             for r in universe}
                    btc_bars = market.bars_4h.get(BTC, [])
                    btc_return = (btc_bars[-1].close / btc_bars[-43].close - 1) * 100 if len(btc_bars) >= 43 else None
                    snapshot.update(regime=regime, btc_7d_pct=btc_return, candidates=candidates, universe=universe,
                                    scanned_count=market.scanned_count, all_oi=market.all_oi,
                                    model_meta=model.metadata(), market_timestamp=market.market_timestamp,
                                    core_market_failed=market.core_market_failed, core_gaps=market.core_gaps,
                                    degraded_sources=market.degraded_sources,
                                    scanned_at=as_of, remote_calendar_url=calendar_url,
                                    remote_events=[event.model_dump(mode="json") for event in macro])
                    if scheduled:
                        snapshot["scheduled_scan_at"] = now
                    self._save_stablecoins(snapshot, prices, now, config)
                    self._save_news(snapshot, *news, now)
                    self._prune_dismissals(config)
                    context = self._context(snapshot, config, observed_at)
                    records = self.store.read("signals_ledger", [])
                    settle_records(records, market.prices, btc_hours, as_of, market.price_timestamps)
                    record_scan(records, context, as_of)
                    self._archive(history, market, factors, context, config, as_of, historical_symbols, mark_prices)
                    self.store.write("signals_ledger", records)
                    self.store.write("latest_snapshot", snapshot)
                await self._notify_changes(http, config, previous_context, context, full_scan=True)
        return self.dashboard()

    @staticmethod
    def _new_frame(history: dict, as_of: float) -> bool:
        last = history.get("frames", [])[-1:]
        return not last or as_of // FOUR_HOURS > last[0]["timestamp"] // FOUR_HOURS

    def _archive(self, history, market, factors, context, config, as_of, historical_symbols, mark_prices):
        if not context["data_freshness_ok"] or BTC not in market.prices or not self._new_frame(history, as_of):
            return
        alerts = context["black_swan_alerts"]
        emergency_exit = (context["global_regime"]["light"] == "RED"
                          or context["macro_countdown"]["macro_blackout_active"]
                          or alerts["stablecoin_status"]["status"] == "DEPEG")
        news_halt = news_blocks_entries(context)
        archive_prices = {symbol: price for symbol, price in market.prices.items()
                          if symbol in historical_symbols or symbol in factors or symbol == BTC}
        frame = {
            "timestamp": as_of, "regime": context["global_regime"]["state"], "prices": archive_prices, "universe": market.universe, "factors": factors,
            "intraday": market.intraday,
            "halted": emergency_exit or news_halt,
            "emergency_exit": emergency_exit or (config.news_emergency_exit and news_halt),
            "exposure_multiplier": 0.5 if (context["global_regime"]["light"] == "YELLOW"
                or alerts["stablecoin_status"]["status"] == "WARN") else 1.0,
            "selection_config": config.model_dump(include={"max_candidates", "min_confidence_threshold",
                                                          "correlation_dedup_threshold"}),
        }
        archive_market(history, frame, market.funding, mark_prices)
        self.store.write("market_history", history)


def analyze_market(market: Market, as_of: float) -> tuple:
    factors = {}
    for row in market.universe:
        symbol = row["symbol"]
        factor = extract_factors(market, symbol, as_of)
        if factor is not None:
            factors[symbol] = factor
    model = fit_calibrator(historical_examples(market, as_of), as_of)
    return btc_regime(market, as_of), factors, model
