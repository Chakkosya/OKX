import json
import time
from decimal import Decimal as D
from uuid import uuid4

import httpx

from backend.integrations.store import atomic_write_json
from backend.journal import Journal, rule_lesson
from backend.plan_simulator import for_budget
from backend.okx.models import Account, OrderRequest, TradingError
from backend.risk import RiskViolation, TradePlan, validate_and_size_trade_plan
from intel.universe import whitelist

OPEN = {"PENDING_APPROVAL", "ARMED", "ACTIVE", "PARTIAL_TP"}
NETWORK = (TradingError, OSError, TimeoutError, httpx.HTTPError)


def emergency(raw):
    alerts = raw.get("black_swan_alerts", {})
    return (raw.get("global_regime", {}).get("light") == "RED"
            or raw.get("macro_countdown", {}).get("macro_blackout_active")
            or alerts.get("stablecoin_status", {}).get("status") == "DEPEG"
            or bool(raw.get("news_emergency_exit") and any(
                a.get("severity") == "HIGH" and not a.get("dismissed") for a in alerts.get("news_alerts", []))))


class TradePlanEngine:
    def __init__(self, trading):
        self.t = trading
        root = trading.store.data_dir
        self.path = root / "trade_plans.json"
        self.data = json.loads(self.path.read_text("utf8")) if self.path.exists() else {}
        self.state = self.data.setdefault(trading.mode, dict(control="RUNNING", plans=[], protected={}))
        self.plans = self.state["plans"]
        self.mode = trading.mode
        self.journal = Journal(root / "trade_journal.json", trading.mode, self.enqueue_lesson)
        trading.trades = trading.risk.trades = self.journal.trades
        self.sync()
        for key, value in self.state.get("risk", {}).items():
            setattr(trading.risk, key, D(value) if key in ("opening_equity", "profit_peak") else value)
        trading.cancel_pending = self.state.get("cancel_pending", False)

    @property
    def control(self):
        return self.state["control"]

    @property
    def ex(self):
        return self.t.exchange

    def sync(self):
        self.t.active = [p for p in self.plans if p["status"] in OPEN]

    def save(self):
        self.sync()
        self.state["risk"] = {k: getattr(self.t.risk, k) for k in (
            "loss_streak", "cooldown_until", "day", "opening_equity", "peaks", "profit_peak", "profit_halt", "daily_halt", "weekly_halt", "kill_switch")}
        self.state["cancel_pending"] = self.t.cancel_pending
        atomic_write_json(self.path, self.data)
        self.t.changed()

    @staticmethod
    def event(plan, detail):
        plan.setdefault("events", []).append(dict(at=time.time(), detail=detail))

    def find(self, plan_id):
        for row in self.plans:
            if row["plan_id"] == plan_id:
                return row
        raise TradingError("未找到剧本", 404)

    async def submit(self, record, auto, raw):
        self.t.ensure_can_trade()
        if emergency(raw):
            raise TradingError("情报风险退出，已禁止入场")
        plan = TradePlan(**record["plan"])
        s = plan.instrument
        account = await self.t.reconcile()
        if any(not o.reduce_only for o in await self.ex.open_orders()):
            raise TradingError("存在未计入风险预算的开仓挂单")
        budget = validate_and_size_trade_plan(plan, rules=await self.ex.rules(s), account=account,
            context=raw, active=self.t.active, risk=self.t.risk, feature=raw.get("technical", {}).get(s, {}), stress=record["stress"])
        record["stress"] = for_budget(record["stress"], budget)
        now = time.time()
        row = {**plan.model_dump(mode="json"), "plan_id": uuid4().hex[:20], "created_at": now, "automatic": auto,
               "expires": now + plan.entry_cancel_rules.ttl_hours * 3600, "stress": record["stress"],
               "votes": record.get("votes", []), "model": record.get("model"),
               "entry_feature": {k: raw["technical"][s].get(k) for k in ("rs_vs_btc_7d", "funding_rate_pct", "bar_time")},
               "replay": record["replay"], "regime": raw["global_regime"]["state"], "budget_preview": budget,
               "status": "ARMED" if auto else "PENDING_APPROVAL", "stop": str(plan.hard_stop_loss),
               "legs": [{**e, "state": "waiting"} for e in budget["entries"]]}
        self.event(row, "自动托管启动入场监控" if auto else "等待人工审批")
        self.plans.append(row)
        record.update(proposal_id=row["plan_id"], budget_preview=budget, auto_executed=auto,
                      status="armed" if auto else "pending")
        self.save()
        status = "已启动入场监控" if auto else "待审批"
        self.t.alert(f"{s} 剧本{status}，最大预算亏损 {budget['max_loss_usdt']} USDT",
                     "position" if auto else "approval")

    async def approve(self, plan_id, raw):
        p = self.find(plan_id)
        if p["status"] != "PENDING_APPROVAL" or time.time() > p["created_at"] + 600:
            raise TradingError("剧本已执行或审批已过期")
        self.t.ensure_can_trade()
        if emergency(raw) or not raw.get("risk_gate", {}).get("allow_new_entries"):
            raise TradingError("情报禁止开仓")
        s = p["instrument"]
        plan = TradePlan(**{key: p[key] for key in TradePlan.model_fields})
        budget = validate_and_size_trade_plan(plan, rules=await self.ex.rules(s), account=await self.t.reconcile(),
            context=raw, active=[r for r in self.t.active if r != p], stress=p["stress"],
            risk=self.t.risk, feature=raw.get("technical", {}).get(s, {}))
        if D(budget["max_loss_usdt"]) > D(p["budget_preview"]["max_loss_usdt"]):
            raise TradingError("风险预算已变化，请重新评估")
        self.event(p, "审批通过，启动入场监控")
        p.update(status="ARMED", budget_preview=budget, stress=for_budget(p["stress"], budget),
                 legs=[{**e, "state": "waiting"} for e in budget["entries"]])
        self.save()

    async def cancel(self, plan_id):
        row = self.find(plan_id)
        if row["status"] not in ("ARMED", "PENDING_APPROVAL") or row.get("pending"):
            raise TradingError("仅能撤销尚未入场的剧本")
        await self.finish(row, "cancelled", "CANCELLED")

    async def finish(self, p, reason, status="CLOSED"):
        s = p["instrument"]
        if p.get("opened") or any(leg["state"] == "filled" for leg in p["legs"]):
            await self.ex.cancel_algos([a for a in await self.ex.algos() if self.owned(a, p)])
        result = {}
        if p.get("opened"):
            try:
                result = await self.ex.settlement(s, p["position_id"], p["opened"]) or {}
            except NETWORK:
                pass
        if result.get("liquidated"):
            reason = "liquidation"
        now = time.time()
        self.cancel_legs(p)
        p.update(status=status, exit_reason=reason, closed_at=now)
        if not p.get("opened"):
            self.event(p, p.get("cancel_reason") or {"expired": "等待时间已到，剧本过期", "cancelled": "手动撤销剧本",
                       "stop_and_close": "全平停机，取消入场"}.get(reason, "取消剩余入场，未成交"))
        if p.get("opened") and not any(r["plan_id"] == p["plan_id"] for r in self.t.trades):
            row = {k: p[k] for k in ("instrument", "plan_id", "strategy_type", "direction", "regime", "stress",
                                      "entry_price", "opened", "position_id", "closed_at", "exit_reason", "replay")}
            row.update(votes=p.get("votes", []), model=p.get("model"), external_shock=p.get("external_shock", False),
                       max_risk_usdt=p.get("max_risk_usdt"), stop_reversal=False if reason == "hard_stop_loss" else None,
                       net_pnl_usdt=None)
            self.settle(row, result)
            self.t.trades.append(row)
            self.t.risk.record_exit(reason in ("hard_stop_loss", "liquidation"), now)
            self.journal.observe(self.t.account.equity, force=True)
            self.t.alert(f"{s} 离场 {reason}，净损益 {row['net_pnl_usdt'] or '待结算'} USDT", "close")
        self.save()

    def settle(self, row, result):
        row.update(result)
        if result:
            net = abs(D(result["net_pnl_usdt"]))
            for key in ("fees", "funding"):
                row[key + "_pct_net"] = str(D(result[key + "_usdt"]) * 100 / net) if net else None
            row["lesson"] = rule_lesson(row)
            self.enqueue_lesson(row)

    def enqueue_lesson(self, row):
        if self.t.runtime:
            self.t.runtime.lessons.put_nowait((self.mode, row["plan_id"], dict(row)))

    @staticmethod
    def cancel_legs(p):
        for leg in p["legs"]:
            if leg["state"] == "waiting":
                leg["state"] = "cancelled"

    @staticmethod
    def owned(algo, p):
        cid = algo.get("algoClOrdId", "")
        return algo["instId"] == p["instrument"] and (cid.startswith("s" + p["plan_id"])
                or algo["algoId"] == p.get("algo_id"))

    async def protect(self, pos, price, p, *, breakeven=False):
        s = pos.instrument
        target = p if p else self.state["protected"].setdefault(s, {"instrument": s, "plan_id": uuid4().hex[:20],
                                                                    "position_id": pos.position_id})
        if target.get("position_id") != pos.position_id:
            raise TradingError("仓位已变更，请等待对账")
        if (not target.get("algo_id") or D(target.get("stop", "0")) != price
                or target.get("protected_size") != str(pos.contracts)):
            target.update(sync_pending=True, requested_stop=str(price), requested_be=breakeven)
            self.save()
        algos = [a for a in await self.ex.algos() if self.owned(a, target)]
        existing = next((a for a in algos if D(a.get("slTriggerPx") or 0) == price
                         and D(a.get("sz") or 0) == pos.contracts and a["side"] == pos.close_side), None)
        if existing:
            algo_id = existing["algoId"]
        else:
            algo_id = await self.ex.stop(pos, price, "s" + target["plan_id"] + uuid4().hex[:10])
        if p and (target.get("algo_id") != algo_id or target.get("breakeven_protected") != breakeven):
            label = "保本止损" if breakeven else "保护止损"
            self.event(p, f"{label}已确认，触发价 {price}，覆盖 {pos.contracts} 张")
        target.update(stop=str(price), algo_id=algo_id, breakeven_protected=breakeven,
                      protected_size=str(pos.contracts), sync_pending=False)
        if p and not any(leg["state"] == "waiting" for leg in p["legs"]):
            self.reprice(p, pos)
        pos.effective_stop_loss = price
        pos.breakeven_protected = breakeven
        self.save()
        await self.ex.cancel_algos([a for a in algos if a["algoId"] != algo_id])

    async def move(self, pos, plan):
        target = pos.breakeven(await self.ex.rules(pos.instrument))
        if pos.sign * (pos.mark_price - target) <= 0:
            return "仍未覆盖手续费和资金费，保留原止损"
        if pos.effective_stop_loss and pos.sign * (pos.effective_stop_loss - target) > 0:
            target = pos.effective_stop_loss
        if plan:
            self.cancel_legs(plan)
        await self.protect(pos, target, plan, breakeven=True)
        self.t.alert(f"{pos.instrument} 止损移至 {target}", "position")
        return "已保本保护"

    async def breakeven(self, symbol=None):
        if self.control == "STOP_CLOSING":
            raise TradingError("正在全平")
        account = await self.t.reconcile()
        results = []
        for s, pos in account.positions.items():
            if symbol and s != symbol:
                continue
            p = next((r for r in self.t.active if r["instrument"] == s and r.get("position_id") == pos.position_id), None)
            try:
                detail = await self.move(pos, p)
            except NETWORK:
                detail = "止损同步未确认，请核对交易所条件单"
            results.append({"instrument": s, "detail": detail})
        return {"results": results}

    def decorate(self, account):
        for s, pos in account.positions.items():
            row = next((p for p in self.t.active if p["instrument"] == s), self.state["protected"].get(s))
            if row and row.get("position_id") == pos.position_id and row.get("algo_id") and row.get("stop"):
                pos.effective_stop_loss = D(row["stop"])
                pos.breakeven_protected = row.get("breakeven_protected", False)

    def begin_stop(self):
        self.state["control"] = "STOP_CLOSING"
        self.t.risk.kill_switch = True
        self.t.generation += 1
        self.save()

    def pause(self):
        if self.control != "RUNNING":
            raise TradingError("当前已暂停或正在停机")
        self.t.generation += 1
        self.state["control"] = "PAUSED"
        for p in self.t.active:
            self.cancel_legs(p)
        self.save()

    async def adjust(self, p, decision):
        s = p["instrument"]
        pos = (await self.t.reconcile()).positions.get(s)
        if (p not in self.t.active or p.get("pending") or not pos or pos.position_id != p["position_id"]
                or pos.side != p["direction"] or p.get("exit_reason") or s in self.state.get("exits", {})):
            raise TradingError("持仓已变化，跳过复评")
        rule = await self.ex.rules(s)
        if decision.action == "exit":
            p["exit_reason"] = "review_exit"
            self.cancel_legs(p)
            self.save()
            await self.manage(p, self.t.raw, full=True)
        elif decision.action == "breakeven":
            if await self.move(pos, p) != "已保本保护":
                raise TradingError("尚未覆盖成本")
        elif decision.action == "tighten":
            price = decision.stop
            if not price or price % rule.tick or not (pos.sign * (price - D(p["stop"])) > 0
                                                       and pos.sign * (pos.mark_price - price) > 0):
                raise TradingError("禁止放宽止损或设置无效保护价")
            self.cancel_legs(p)
            await self.protect(pos, price, p, breakeven=p.get("breakeven_protected", False))
        elif decision.action == "trail":
            triggers = p["post_entry_triggers"]
            if not decision.trailing_pct or decision.trailing_pct >= D(triggers.get("trailing_pct") or 100):
                raise TradingError("移动止盈仅允许收紧")
            self.cancel_legs(p)
            triggers["trailing_pct"] = str(decision.trailing_pct)
            p.update(trail_active=True, best=str(max(D(p["best"]), pos.mark_price, key=lambda x: pos.sign*x)))
        elif decision.action == "reduce":
            qty = rule.contracts(pos.base_size * (decision.fraction or D(0)))
            if min(qty, pos.contracts - qty) < rule.minimum_size:
                raise TradingError("减仓张数不符合规格")
            self.cancel_legs(p)
            p.pop("tp1_target", None)
            p.pop("tp1_filled", None)
            if await self.send(p, "review_reduce", pos, qty):
                remaining = self.t.account.positions.get(s)
                if remaining:
                    await self.protect(remaining, D(p["stop"]), p, breakeven=p.get("breakeven_protected", False))
        self.t.alert(f"{s} 持仓复评 · {decision.action}", "position")
        self.save()

    async def exit_one(self, instrument):
        if self.control == "STOP_CLOSING":
            raise TradingError("正在全平")
        pos = (await self.t.reconcile()).positions.get(instrument)
        if not pos:
            raise TradingError("该合约已无仓位")
        self.t.generation += 1
        self.state.setdefault("exits", {})[instrument] = pos.position_id
        self.save()
        await self.tick(self.t.raw, full=True)

    async def drain(self):
        try:
            await self.ex.cancel_all()
            positions = await self.ex.positions()
            algos = await self.ex.algos(all_types=True)
            keep = [a for a in algos if a["instId"] in positions and
                    (a.get("reduceOnly") in (True, "true") or
                     a.get("slTriggerPx") and a.get("side") == positions[a["instId"]].close_side)]
            await self.ex.cancel_algos([a for a in algos if a not in keep])
            for pos in positions.values():
                try:
                    await self.ex.reduce(pos, pos.contracts, uuid4().hex)
                except NETWORK:
                    continue
            account = await self.t.reconcile()
            if account.positions:
                self.t.last_error = "仍有未平仓位，保留保护单并重试 · " + "、".join(account.positions)
                self.t.alert(self.t.last_error)
                self.t.changed()
                return
            await self.ex.cancel_algos(await self.ex.algos(all_types=True))
            if await self.ex.open_orders() or await self.ex.algos(all_types=True) or await self.ex.positions():
                return
            for p in self.t.active:
                await self.finish(p, "stop_and_close", "CLOSED" if p.get("opened") else "CANCELLED")
            self.state.update(control="STOPPED", protected={}, exits={})
            self.t.cancel_pending = False
            self.t.last_error = ""
            self.t.alert("所有合约持仓和挂单已清零，托管已停机", "position")
            self.save()
        except NETWORK:
            self.t.last_error = "全平尚未确认，自动重试中"
            self.t.alert(self.t.last_error)
            self.t.changed()

    def resume(self):
        if self.control == "STOP_CLOSING":
            raise TradingError("正在确认全平，禁止恢复")
        if self.control == "RUNNING":
            raise TradingError("当前通道已经在运行")
        risk = self.t.risk
        if risk.profit_halt:
            raise TradingError("当日利润回撤保护尚未解除")
        if risk.daily_halt:
            raise TradingError("日亏损熔断尚未解除")
        if risk.weekly_halt:
            risk.peaks.clear()
            risk.weekly_halt = False
        risk.kill_switch = False
        risk.cooldown_until = risk.loss_streak = 0
        self.state.update(control="RUNNING", wake={})
        self.t.last_error = ""
        self.t.generation += 1
        if self.t.runtime:
            self.t.runtime.scan_requested.set()
        self.save()

    async def resolve(self, p):
        pending = p["pending"]
        s = p["instrument"]
        try:
            order = await self.ex.order(s, client_order_id=pending["id"])
        except TradingError as exc:
            if exc.status != 404 or time.time() - pending["at"] < 30:
                raise
            if pending["kind"] == "entry":
                p["legs"][pending["leg"]]["state"] = "cancelled"
        else:
            if order.state == "open":
                return False
            if pending["kind"] == "entry" and order.filled_size:
                leg = p["legs"][pending["leg"]]
                leg.update(state="filled", filled_contracts=str(order.filled_size))
            if pending["kind"] == "tp1" and order.filled_size:
                self.cancel_legs(p)
                filled = D(p.get("tp1_filled", "0")) + order.filled_size
                p["tp1_filled"] = str(filled)
                if filled >= D(p.get("tp1_target", order.size)):
                    p.update(status="PARTIAL_TP", move_pending=p["post_entry_triggers"]["move_sl_to_breakeven"])
                    self.t.alert(f"{s} 已完成第一止盈", "close")
                else:
                    self.t.alert(f"{s} 第一止盈部分成交 {filled} 张", "close")
            if order.filled_size:
                label = {"entry": "入场", "tp1": "第一档止盈", "review_reduce": "复评减仓", "exit": "退出"}[pending["kind"]]
                self.event(p, f"{label}成交 {order.filled_size} 张" + (f"，均价 {order.average_price}" if order.average_price else ""))
                before = D(pending.get("before", 0))
                p["expected_size"] = str(before + order.filled_size if pending["kind"] == "entry" else before - order.filled_size)
        await self.t.reconcile()
        p.pop("pending")
        self.save()
        return True

    async def send(self, p, kind, pos=None, qty=None, index=None):
        s = p["instrument"]
        cid = p["plan_id"] + uuid4().hex[:11]
        current = self.t.account.positions.get(s)
        p["pending"] = dict(kind=kind, id=cid, at=time.time(), leg=index,
                            before=str(current.contracts if current else 0))
        self.save()
        if kind == "entry":
            leg = p["legs"][index]
            request = OrderRequest(instrument=s, side="buy" if p["direction"] == "long" else "sell",
                                   size=leg["contracts"], price=leg["price"], leverage=p["leverage"], ioc=True,
                                   stop=p["hard_stop_loss"])
            await self.ex.place(request, self.t.marks[s], client_order_id=cid)
        else:
            await self.ex.reduce(pos, qty, cid)
        return await self.resolve(p)

    async def enter(self, p, raw, mark):
        s = p["instrument"]
        if self.t.mode != "paper" and time.monotonic() - self.t.quote_times.get(s, -100) > 60:
            return
        for index, leg in enumerate(p["legs"]):
            if leg["state"] != "waiting":
                continue
            sign = 1 if p["direction"] == "long" else -1
            if leg["type"] == "stop_limit" and not leg.get("confirmed"):
                if sign * (mark - D(leg["trigger_price"])) < 0:
                    continue
                leg["confirmed"] = True
                self.save()
            if sign * (mark - D(leg["price"])) > 0 or sign * (mark - D(p["stop"])) <= 0:
                continue
            self.t.ensure_can_trade()
            account = await self.t.reconcile()
            pos = account.positions.get(s)
            if bool(pos) != bool(p.get("opened")) or pos and pos.position_id != p["position_id"]:
                return
            if pos:
                self.resized(p, pos)
                if leg["state"] != "waiting":
                    await self.protect(pos, D(p["stop"]), p)
                    return
            self.t.ensure_can_trade()
            spec = await self.ex.rules(s)
            # The approved quantities are a ceiling, even when equity has since increased.
            original = p["budget_preview"]
            try:
                reserved = pos.margin_usdt if pos else D(0)
                fresh = validate_and_size_trade_plan(
                    TradePlan(**{k: p[k] for k in TradePlan.model_fields}), rules=spec,
                    account=Account(account.cash + reserved, account.equity,
                                    {k: v for k, v in account.positions.items() if k != s}),
                    context=raw, active=[r for r in self.t.active if r is not p], risk=self.t.risk,
                    feature=raw.get("technical", {}).get(s, {}), stress=p["stress"])
                if (D(fresh["max_loss_usdt"]) > D(original["max_loss_usdt"])
                        or any(D(a["contracts"]) > D(b["contracts"]) or
                               b["state"] == "filled" and D(b.get("filled_contracts", b["contracts"])) > D(a["contracts"])
                               for a, b in zip(fresh["entries"], p["legs"]))
                        or any(spec.base(D(b["contracts"])) != D(b["base_size"]) for b in p["legs"])):
                    raise RiskViolation("额度或合约规格变化，需重新审批")
                if any(not o.reduce_only for o in await self.ex.open_orders()):
                    raise RiskViolation("存在未纳入预算的挂单")
            except RiskViolation as exc:
                self.cancel_legs(p)
                p["cancel_reason"] = str(exc)
                self.t.alert(f"{s} 撤销剩余入场 · {exc}", "position")
                self.save()
                return
            for previous, updated in zip(p["legs"], fresh["entries"]):
                if previous["state"] == "waiting":
                    previous.update(updated)
            p["budget_preview"] = fresh
            p["stress"] = for_budget(p["stress"], fresh)
            if self.t.live_feed:
                flow = await self.t.depth(s, D(leg["contracts"]), p["direction"])
                if flow.get("slippage_bps") is None or D(flow["slippage_bps"]) > self.t.risk.limits.max_entry_slippage_bps:
                    self.cancel_legs(p)
                    p["cancel_reason"] = "盘口不足、过期或预期滑点过高"
                    self.save()
                    return
                p["entry_flow"] = flow
            await self.ex.set_leverage(s, p["leverage"])
            if not await self.send(p, "entry", index=index):
                return
            pos = self.t.account.positions.get(s)
            if not pos:
                if leg["state"] == "filled":
                    await self.finish(p, "external_close", "EXTERNAL_CLOSED")
                return
            self.adopt(p, pos)
            await self.protect(pos, D(p["stop"]), p)
            return

    def adopt(self, p, pos):
        p.update(status="ACTIVE", position_id=pos.position_id, entry_price=str(pos.entry_price))
        if not p.get("opened"):
            p.update(opened=time.time(), best=str(pos.entry_price), max_risk_usdt=p["budget_preview"]["max_loss_usdt"])
            self.t.alert(f"{pos.instrument} 已入场，{pos.side} {pos.contracts} 张", "open")
        self.save()

    @staticmethod
    def reprice(p, pos):
        b = p["budget_preview"]
        value = pos.entry_price * pos.base_size
        loss = max(D(0), pos.sign * (pos.entry_price - D(p["stop"])) * pos.base_size
                   + pos.costs + D(p["stop"]) * pos.base_size * pos.taker_fee + D(b["funding_usdt"]) * value / D(b["notional_usdt"]))
        b.update(leverage=pos.leverage, liquidation_price=str(pos.liquidation_price) if pos.liquidation_price else None,
                 contracts=str(pos.contracts), base_size=str(pos.base_size), notional_usdt=str(value),
                 max_loss_usdt=str(loss), margin_usdt=str(pos.margin_usdt), entry_price=str(pos.entry_price),
                 funding_usdt=str(D(b["funding_usdt"]) * value / D(b["notional_usdt"])))

    def resized(self, p, pos):
        previous = D(p.get("expected_size", p.get("protected_size", pos.contracts)))
        leverage_changed = pos.leverage != p["leverage"]
        if pos.contracts == previous and not leverage_changed:
            return
        self.cancel_legs(p)
        p.update(external_resize=True, leverage=pos.leverage, expected_size=str(pos.contracts), entry_price=str(pos.entry_price))
        self.reprice(p, pos)
        p.pop("tp1_target", None)
        p.pop("tp1_filled", None)
        if (pos.contracts > previous or leverage_changed) and self.control == "RUNNING":
            self.pause()
        self.event(p, f"外部调仓，重新核算 {pos.contracts} 张，杠杆 {pos.leverage} 倍")
        self.t.alert(f"{pos.instrument} 检测到外部调仓，当前 {pos.contracts} 张，更新保护", "position")
        self.save()

    async def manage(self, p, raw, *, full=False):
        t, s, now = self.t, p["instrument"], time.time()
        if p.get("pending"):
            if not full or not await self.resolve(p):
                return
        pos = t.account.positions.get(s)
        if p.get("opened") and (not pos or pos.position_id != p["position_id"] or pos.side != p["direction"]):
            alerts = raw.get("black_swan_alerts", {})
            if (alerts.get("stablecoin_status", {}).get("status") == "DEPEG" or any(
                    a.get("severity") == "HIGH" and not a.get("dismissed") for a in alerts.get("news_alerts", []))):
                p["external_shock"] = True
            reason = p.get("exit_reason")
            if not reason and p.get("algo_id") and await self.ex.stop_filled(s, p["algo_id"]):
                reason = "breakeven" if p.get("breakeven_protected") else "hard_stop_loss"
            await self.finish(p, reason or "external_close", "CLOSED" if reason else "EXTERNAL_CLOSED")
            return
        if pos and not p.get("opened"):
            if not any(e["state"] == "filled" for e in p["legs"]) or pos.side != p["direction"]:
                await self.finish(p, "external_position", "CANCELLED")
                return
            self.adopt(p, pos)
            full = True
        if pos and full:
            self.resized(p, pos)
        mark = pos.mark_price if pos else t.marks.get(s)
        sign = 1 if p["direction"] == "long" else -1
        stale = not raw.get("data_freshness_ok") or not raw.get("risk_gate", {}).get("allow_new_entries")
        expired = now >= p["expires"] or p["status"] == "PENDING_APPROVAL" and now > p["created_at"] + 600
        runaway = mark and sign * (mark - D(p["entry_cancel_rules"]["runaway_price"])) >= 0
        unsafe = mark and sign * (mark - D(p["stop"])) <= 0
        config = t.store.state.ai
        revoked = p["automatic"] and (config.execution_mode != "auto" or t.mode == "okx_live" and not config.allow_live_auto)
        blocked = (expired or emergency(raw) or runaway or unsafe or t.trading_blocked or revoked
                   or s not in self.ex.allowed or stale or now < t.risk.cooldown_until)
        if p.get("status") == "PARTIAL_TP" and p.get("move_pending"):
            self.cancel_legs(p)
        if blocked and any(leg["state"] == "waiting" for leg in p["legs"]):
            self.cancel_legs(p)
            self.save()
        remaining = any(leg["state"] == "waiting" for leg in p["legs"])
        if not pos and not remaining:
            await self.finish(p, "expired" if expired else "entry_cancel", "EXPIRED" if expired else "CANCELLED")
            return
        if p["status"] == "PENDING_APPROVAL":
            return
        if pos:
            triggers = p["post_entry_triggers"]
            reason = p.get("exit_reason")
            if self.state.get("exits", {}).get(s) == pos.position_id:
                reason = "manual_exit"
            elif unsafe:
                reason = "breakeven" if p.get("breakeven_protected") else "hard_stop_loss"
            elif emergency(raw):
                reason = "intel_risk_exit"
            elif sign * (mark - D(triggers["take_profit_final"])) >= 0:
                reason = "take_profit_final"
            elif (now >= p["opened"] + triggers["time_stop"] * 3600 and
                  pos.unrealized_pnl_usdt <= pos.costs + mark * pos.base_size * pos.taker_fee):
                reason = "time_stop"
            lock = t.risk.profit_locked and pos.unrealized_pnl_usdt > pos.costs
            at_first = sign * (mark - D(triggers["take_profit_partial"])) >= 0
            single = p["budget_preview"].get("single_exit_fallback")
            if single and at_first and not p.get("trail_active"):
                p.update(trail_active=True, best=str(mark))
                self.cancel_legs(p)
                remaining = False
                self.save()
            if p["status"] == "PARTIAL_TP" or p.get("trail_active") or lock:
                if sign * (mark - D(p["best"])) > 0:
                    p["best"] = str(mark)
                peak = D(p["best"])
                distances = []
                if triggers.get("trailing_pct"):
                    distances.append(peak * D(triggers["trailing_pct"]) / 100)
                atr = (raw.get("technical", {}).get(s, {}).get("h4") or {}).get("atr14")
                if lock and atr:
                    distances.append(D(atr) * 2)
                if triggers.get("trailing_atr_mult") and atr:
                    distances.append(D(atr) * D(triggers["trailing_atr_mult"]))
                if distances and sign * (peak - mark) >= min(distances) and not reason:
                    reason = "trailing_stop"
            if reason:
                p["exit_reason"] = reason
                self.cancel_legs(p)
                if await self.send(p, "exit", pos, pos.contracts) and s not in t.account.positions:
                    await self.finish(p, reason)
                return
            if p["status"] == "ACTIVE" and at_first and not single:
                spec = await self.ex.rules(s)
                p.setdefault("tp1_target", str(spec.contracts(pos.base_size * D(triggers["partial_fraction"]))))
                qty = min(pos.contracts, D(p["tp1_target"]) - D(p.get("tp1_filled", 0)))
                if min(qty, pos.contracts - qty) >= spec.minimum_size:
                    if not await self.send(p, "tp1", pos, qty):
                        return
                    pos = t.account.positions.get(s)
                    if not pos:
                        await self.finish(p, "external_close", "EXTERNAL_CLOSED")
                        return
                    p["best"] = str(mark)
                    full = True
                    remaining = False
            if p.get("breakeven_protected") and full:
                revised = pos.breakeven(await self.ex.rules(s))
                if sign * (revised - D(p["stop"])) > 0:
                    p.update(move_pending=True, breakeven_protected=False)
                    pos.breakeven_protected = False
            if p.get("sync_pending") and not full:
                return
            if p.get("move_pending") or p.get("sync_pending") and p.get("requested_be"):
                if await self.move(pos, p) == "已保本保护":
                    p["move_pending"] = False
                    self.save()
                elif full and not p.get("breakeven_protected"):
                    await self.protect(pos, D(p["stop"]), p)
            elif full or not p.get("algo_id"):
                target = D(p["requested_stop"] if p.get("sync_pending") else p["stop"])
                await self.protect(pos, target, p, breakeven=p.get("breakeven_protected", False))
        if remaining and mark and not p.get("sync_pending") and not p.get("breakeven_protected"):
            await self.enter(p, raw, mark)

    async def tick(self, raw, *, symbol=None, full=False):
        if self.control == "STOP_CLOSING":
            return
        t = self.t
        self.ex.allowed = whitelist(raw)
        if full and self.control == "STOPPED" and (
                t.account.positions or await self.ex.open_orders() or await self.ex.algos(all_types=True)):
            self.state["control"] = "PAUSED"
            t.last_error = "停机后检测到新增仓位或挂单，请核对账户"
            t.alert(t.last_error)
            self.save()
        for p in t.active:
            if not symbol or symbol == p["instrument"]:
                try:
                    await self.manage(p, raw, full=full)
                except NETWORK as error:
                    t.last_error = str(error) if isinstance(error, TradingError) else "交易通道暂不可用"
                    self.t.alert(f"{p['instrument']} 交易确认待重试")
        if full:
            for s, pos_id in list(self.state.get("exits", {}).items()):
                pos = t.account.positions.get(s)
                if not pos or pos.position_id != pos_id:
                    del self.state["exits"][s]
                elif not any(p["instrument"] == s and p.get("opened") for p in t.active):
                    await self.ex.reduce(pos, pos.contracts, uuid4().hex)
                    await t.reconcile()
                    if s not in t.account.positions:
                        del self.state["exits"][s]
            for s, row in list(self.state["protected"].items()):
                pos = t.account.positions.get(s)
                if not pos or row["position_id"] != pos.position_id:
                    await self.ex.cancel_algos([a for a in await self.ex.algos() if self.owned(a, row)])
                    self.state["protected"].pop(s)
                elif row.get("stop") and pos.sign * (pos.mark_price - D(row["stop"])) <= 0:
                    await self.ex.reduce(pos, pos.contracts, uuid4().hex)
                else:
                    target = pos.breakeven(await self.ex.rules(s))
                    if row.get("stop") and pos.sign * (D(row["stop"]) - target) >= 0:
                        await self.protect(pos, D(row["stop"]), None, breakeven=True)
                    elif pos.sign * (pos.mark_price - target) > 0:
                        await self.protect(pos, target, None, breakeven=True)
                    elif row.get("stop"):
                        await self.protect(pos, D(row["stop"]), None)
            for row in t.trades[-20:]:
                if row.get("net_pnl_usdt") is None:
                    result = await self.ex.settlement(row["instrument"], row["position_id"], row["opened"])
                    if result:
                        self.settle(row, result)
                        self.journal.save()
            self.journal.observe(t.account.equity)
            self.save()
        if t.risk.weekly_halt or t.risk.daily_halt or t.risk.profit_halt or t.risk.loss_streak >= 3:
            if self.control == "RUNNING":
                self.state["control"] = "PAUSED"
                t.alert("亏损熔断，已暂停托管", "circuit_breaker")
                self.save()
