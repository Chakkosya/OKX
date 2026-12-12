import json
from datetime import datetime, timezone
from decimal import Decimal as D

from backend.integrations.store import atomic_write_json


class ModalUsage:
    def __init__(self, trading):
        self.t = trading
        self.path = trading.store.data_dir / "modal_usage.json"
        self.data = json.loads(self.path.read_text("utf8")) if self.path.exists() else {}

    def view(self):
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        if self.data.get("month") != month:
            self.data = dict(month=month, reports=0, seconds=0, failures=0)
        # Estimated function runtime only, one physical CPU and 1 GiB per worker.
        cost = D(str(self.data["seconds"])) * D(".00001532")
        budget = D(str(self.t.store.state.modal_budget_usd))
        return dict(self.data, estimated_usd=str(cost), budget_usd=str(budget), exhausted=cost >= budget,
                    near_limit=cost >= budget * D(".8"), enabled=self.t.store.state.modal_enabled)

    def available(self):
        return not self.view()["exhausted"]

    def record(self, rows, failed=False):
        old = self.view()
        self.data["reports"] += len(rows)
        self.data["failures"] += int(failed)
        self.data["seconds"] += sum(r.get("cpu_seconds", 0) for r in rows)
        atomic_write_json(self.path, self.data)
        current = self.view()
        if current["exhausted"] and not old["exhausted"]:
            self.t.alert("Modal 买前计算估算已达月度预算，转为本地计算")
        elif current["near_limit"] and not old["near_limit"]:
            self.t.alert("Modal 买前计算估算已使用月度预算的 80%")
