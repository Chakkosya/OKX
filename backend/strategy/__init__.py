from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Literal

from pydantic import BaseModel, Field

from backend.okx.models import ZERO, Money

StrategyId = Literal["fixed", "adaptive"]
BPS = Decimal("10000")


class GridParams(BaseModel):
    levels: int = Field(default=3, ge=1, le=10)
    spacing_bps: int = Field(default=100, ge=10, le=500)
    order_size: Money = Decimal("0.01")


class GridPatch(BaseModel):
    levels: int | None = Field(default=None, ge=1, le=10)
    spacing_bps: int | None = Field(default=None, ge=10, le=500)
    order_size: Money | None = None


def round_down(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def round_up(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


@dataclass
class Rung:
    buy: Decimal
    sell: Decimal
    inventory: Decimal = ZERO
    order_id: str | None = None
    client_order_id: str | None = None


class FixedGridStrategy:
    id: StrategyId = "fixed"
    name = "固定网格"

    def __init__(self, params: GridParams | None = None):
        self.params = params or GridParams()
        self.running = False
        self.rungs: list[Rung] = []
        self.message: str | None = None
        self.anchor: Decimal | None = None
        self.active_spacing: Decimal | None = None

    def spacing(self, marks: list[Decimal]) -> Decimal:
        return Decimal(self.params.spacing_bps) / BPS

    def prices(self, anchor: Decimal, spacing: Decimal) -> list[tuple[Decimal, Decimal]]:
        return [
            (anchor * (1 - spacing * level), anchor * (1 - spacing * level) * (1 + spacing))
            for level in range(1, self.params.levels + 1)
        ]

    def reset_grid(self, mark: Decimal, spacing: Decimal, tick: Decimal) -> None:
        self.anchor = mark
        self.active_spacing = spacing
        self.rungs = [Rung(round_down(buy, tick), round_up(sell, tick)) for buy, sell in self.prices(mark, spacing)]

    def should_recenter(self, mark: Decimal, spacing: Decimal) -> bool:
        return False

    def view(self) -> dict:
        return {
            "id": self.id, "name": self.name, "running": self.running, "message": self.message,
            "params": self.params.model_dump(mode="json"),
            "active_spacing_bps": str(self.active_spacing * BPS) if self.active_spacing is not None else None,
            "active_orders": sum(rung.order_id is not None or rung.client_order_id is not None for rung in self.rungs),
        }


class AdaptiveGridStrategy(FixedGridStrategy):
    id = "adaptive"
    name = "自适应网格"

    def spacing(self, marks: list[Decimal]) -> Decimal:
        baseline = super().spacing(marks)
        marks = marks[-21:]
        if len(marks) < 2:
            return baseline
        average_move = sum(abs(current / previous - 1) for previous, current in zip(marks, marks[1:])) / (len(marks) - 1)
        return min(Decimal("0.05"), max(baseline, 2 * average_move))

    def should_recenter(self, mark: Decimal, spacing: Decimal) -> bool:
        if self.anchor is None or self.active_spacing is None:
            return True
        return (
            abs(mark / self.anchor - 1) >= 2 * self.active_spacing
            or abs(spacing - self.active_spacing) >= self.active_spacing / 2
        )
