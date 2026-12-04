from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from backend.okx.models import DEFAULT_RULES, MAKER_FEE, TAKER_FEE, ZERO, Money

from . import BPS, AdaptiveGridStrategy, FixedGridStrategy, GridParams, round_down, round_up


class Candle(BaseModel):
    time: AwareDatetime
    open: Money
    high: Money
    low: Money
    close: Money
    funding_rate: Annotated[Decimal, Field(ge=Decimal("-0.05"), le=Decimal("0.05"))] = ZERO

    @model_validator(mode="after")
    def check_range(self):
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("OHLC 开盘和收盘价必须位于最高价与最低价之间")
        return self


class BacktestRequest(BaseModel):
    candles: list[Candle] = Field(min_length=2, max_length=20000)
    evaluation_start: AwareDatetime
    initial_cash: Money = Decimal("20000")
    max_exposure: Money = Decimal("10000")
    grid: GridParams = Field(default_factory=GridParams)
    stop_loss_bps: int = Field(default=200, ge=1, le=9900)
    slippage_bps: int = Field(default=5, ge=0, le=1000)

    @model_validator(mode="after")
    def check_period(self):
        if any(a.time >= b.time for a, b in zip(self.candles, self.candles[1:])):
            raise ValueError("K 线时间必须严格递增")
        if not self.candles[0].time < self.evaluation_start <= self.candles[-1].time:
            raise ValueError("需要至少一根预热 K 线和一根评估 K 线")
        if self.grid.order_size < DEFAULT_RULES.minimum_size or self.grid.order_size % DEFAULT_RULES.lot:
            raise ValueError("每格数量不符合 BTC-USDT 交易规格")
        return self


@dataclass(frozen=True)
class BacktestFill:
    time: datetime
    side: str
    price: Decimal
    size: Decimal
    liquidity: str
    fee_usdt: Decimal


@dataclass(frozen=True)
class EquityPoint:
    time: datetime
    equity_usdt: Decimal


@dataclass(frozen=True)
class BacktestResult:
    equity: list[EquityPoint]
    fills: list[BacktestFill]
    final_equity_usdt: Decimal
    net_pnl_usdt: Decimal
    max_drawdown_pct: Decimal
    fees_usdt: Decimal
    funding_paid_usdt: Decimal
    slippage_cost_usdt: Decimal
    open_position: Decimal


@dataclass(frozen=True)
class Comparison:
    initial_cash: Decimal
    max_exposure: Decimal
    evaluation_start: datetime
    evaluation_end: datetime
    fixed: BacktestResult
    adaptive: BacktestResult


@dataclass
class BacktestRung:
    bid: Decimal
    ask: Decimal
    held: bool = False
    bid_open: bool = False


def trade_fee(size: Decimal, price: Decimal, *, maker: bool) -> Decimal:
    return size * price * (MAKER_FEE if maker else TAKER_FEE)


def simulate(request: BacktestRequest, strategy: FixedGridStrategy) -> BacktestResult:
    candles = request.candles
    start = next(index for index, candle in enumerate(candles) if candle.time >= request.evaluation_start)
    cash = peak = request.initial_cash
    position = drawdown = fees = funding = slippage = ZERO
    size = strategy.params.order_size
    fills: list[BacktestFill] = []
    equity: list[EquityPoint] = []
    rungs: list[BacktestRung] = []

    def transact(candle: Candle, side: str, price: Decimal, maker: bool) -> None:
        nonlocal cash, fees, position
        fee = trade_fee(size, price, maker=maker)
        notional = size * price
        fees += fee
        if side == "buy":
            position += size
            cash -= notional + fee
        else:
            position -= size
            cash += notional - fee
        fills.append(BacktestFill(candle.time, side, price, size, "maker" if maker else "taker", fee))

    def stop(candle: Candle, trigger: Decimal) -> None:
        nonlocal slippage
        raw_price = min(candle.open, trigger)
        slipped = raw_price * (1 - Decimal(request.slippage_bps) / BPS)
        slippage += (raw_price - slipped) * size
        transact(candle, "sell", slipped, False)

    for index in range(start, len(candles)):
        candle = candles[index]
        mark = candles[index - 1].close
        spacing = strategy.spacing([bar.close for bar in candles[max(0, index - 21):index]])
        if not rungs or (position == 0 and strategy.should_recenter(mark, spacing)):
            strategy.anchor, strategy.active_spacing = mark, spacing
            rungs = [BacktestRung(round_down(bid, DEFAULT_RULES.tick), round_up(ask, DEFAULT_RULES.tick))
                     for bid, ask in strategy.prices(mark, spacing)]

        # Funding events apply to inventory carried into the bar.
        payment = position * candle.open * candle.funding_rate
        funding += payment
        cash -= payment
        available_cash = cash
        available_exposure = request.max_exposure - position * mark
        bids = []
        for rung in sorted(rungs, key=lambda rung: not rung.bid_open):
            if rung.held or rung.bid <= ZERO or (not rung.bid_open and rung.bid >= mark):
                continue
            notional = size * rung.bid
            cost = notional + trade_fee(size, rung.bid, maker=True)
            rung.bid_open = cost <= available_cash and notional <= available_exposure
            if rung.bid_open:
                bids.append(rung)
                available_cash -= cost
                available_exposure -= notional

        for rung in rungs:
            if not rung.held:
                continue
            trigger = rung.bid * (1 - Decimal(request.stop_loss_bps) / BPS)
            if candle.low <= trigger:
                stop(candle, trigger)
            elif candle.high > rung.ask:
                transact(candle, "sell", rung.ask, True)
            else:
                continue
            rung.held = False

        for rung in bids:
            if candle.low < rung.bid:
                rung.bid_open = False
                transact(candle, "buy", rung.bid, True)
                trigger = rung.bid * (1 - Decimal(request.stop_loss_bps) / BPS)
                if candle.low <= trigger:
                    stop(candle, trigger)
                else:
                    rung.held = True

        nav = cash + position * candle.close
        equity.append(EquityPoint(candle.time, nav))
        peak = max(peak, nav)
        drawdown = max(drawdown, (peak - nav) / peak * 100)

    return BacktestResult(equity, fills, nav, nav - request.initial_cash, drawdown, fees, funding, slippage, position)


def compare(request: BacktestRequest) -> Comparison:
    start = next(candle.time for candle in request.candles if candle.time >= request.evaluation_start)
    return Comparison(
        request.initial_cash, request.max_exposure, start, request.candles[-1].time,
        simulate(request, FixedGridStrategy(request.grid)),
        simulate(request, AdaptiveGridStrategy(request.grid)),
    )
