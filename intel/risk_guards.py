import asyncio
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

from pydantic import ValidationError

from intel.config import IntelConfig, MacroEvent, utc_iso
from intel.universe import DAY

# Release dates from the Federal Reserve, BLS and BEA calendars.
RELEASE_DATES = {
    2025: {
        "FOMC": "01-29 03-19 05-07 06-18 07-30 09-17 10-29 12-10",
        "CPI": "01-15 02-12 03-12 04-10 05-13 06-11 07-15 08-12 09-11 10-24 12-18",
        "NFP": "01-10 02-07 03-07 04-04 05-02 06-06 07-03 08-01 09-05 11-20 12-16",
        "PCE": "01-31 02-28 03-28 04-30 05-30 06-27 07-31 08-29 09-26 12-05",
    },
    2026: {
        "FOMC": "01-28 03-18 04-29 06-17 07-29 09-16 10-28 12-09",
        "CPI": "01-13 02-13 03-11 04-10 05-12 06-10 07-14 08-12 09-11 10-14 11-10 12-10",
        "NFP": "01-09 02-11 03-06 04-03 05-08 06-05 07-02 08-07 09-04 10-02 11-06 12-04",
        "PCE": "01-22 02-20 03-13 04-09 04-30 05-28 06-25 07-30 08-26 09-30 10-29 11-25 12-23",
    },
    2027: {
        "FOMC": "01-27 03-17 04-28 06-09 07-28 09-15 11-17",
        "CPI": "01-13 02-11 03-10 04-13 05-12 06-10 07-14 08-11 09-14 10-14 11-10 12-10",
        "NFP": "01-08 02-05 03-05 04-02 05-07 06-04 07-02 08-06 09-03 10-08 11-05 12-03",
        "PCE": "01-28 02-25 03-31 04-29 05-27 06-25 07-29 08-25 09-30 10-28 11-24 12-22",
    },
}
DAYLIGHT_TIME = {2025: ("03-09", "11-02"), 2026: ("03-08", "11-01"), 2027: ("03-14", "11-07")}
RELEASE_TITLES = {"FOMC": "美联储利率决议", "CPI": "美国 CPI 通胀数据",
                  "NFP": "美国非农就业数据", "PCE": "美国 PCE 通胀数据"}


def _offline_calendar() -> list[MacroEvent]:
    events = []
    for year, releases in RELEASE_DATES.items():
        start, end = DAYLIGHT_TIME[year]
        for kind, dates in releases.items():
            for day in dates.split():
                hour, minute = (14, 0) if kind == "FOMC" else (8, 30)
                if (year, kind, day) in {(2025, "PCE", "12-05"), (2026, "PCE", "01-22")}:
                    hour, minute = 10, 0
                offset = 4 if start <= day < end else 5
                timestamp = datetime.fromisoformat(f"{year}-{day}T{hour + offset:02}:{minute:02}:00+00:00")
                events.append(MacroEvent(id=f"{kind}-{year}-{day}", title=RELEASE_TITLES[kind],
                                         timestamp=timestamp, source=kind))
    return events


OFFLINE_CALENDAR = _offline_calendar()


async def fetch_macro_events(pipeline, url: str) -> list[MacroEvent]:
    if not url:
        return []
    payload = await pipeline.json(url, follow_redirects=False)
    if isinstance(payload, dict):
        payload = payload.get("events")
    events = []
    for row in payload if isinstance(payload, list) else []:
        try:
            events.append(MacroEvent.model_validate(row))
        except ValidationError:
            continue
    return events


def macro_countdown(config: IntelConfig, now: float, remote_events=()) -> dict:
    before, after = config.macro_blackout_before_hours, config.macro_blackout_after_hours
    events = {event.id: event for event in [*OFFLINE_CALENDAR, *remote_events, *config.custom_macro_events]}
    upcoming = []
    active = False
    for event in sorted(events.values(), key=lambda event: event.timestamp):
        hours = (event.timestamp.timestamp() - now) / 3600
        active |= event.impact == "HIGH" and -after <= hours <= before
        if 0 <= hours <= 24 * 30:
            upcoming.append({**event.model_dump(mode="json"), "hours_until": round(hours, 3)})
    return {
        "macro_blackout_active": active, "blackout_before_hours": before, "blackout_after_hours": after,
        "next_event": next(iter(upcoming), None), "upcoming_events": upcoming,
    }


def stablecoin_status(usdt: float | None, usdc: float | None, threshold: float, now: float | None) -> dict:
    deviation = max((abs(price - 1) * 100 for price in (usdt, usdc) if price is not None), default=None)
    # Compare at the source's price precision so exactly 0.5% is still a warning.
    deviation = round(deviation, 8) if deviation is not None else None
    status = "WARN" if usdt is None or usdc is None else "OK"
    if deviation is not None:
        if deviation > threshold:
            status = "DEPEG"
        elif deviation > threshold / 2:
            status = "WARN"
    return {"status": status, "usdt_price": usdt, "usdc_price": usdc, "max_deviation_pct": deviation,
            "threshold_pct": threshold, "checked_at": utc_iso(now) if now is not None else None}


async def check_stablecoins(pipeline, config: IntelConfig) -> tuple[float | None, float | None]:
    usdt, cross = await asyncio.gather(*(pipeline.spot_price(symbol, None, config.data_freshness_max_age_seconds)
                                        for symbol in ("USDT-USD", "USDC-USDT")))
    return usdt, usdt * cross if usdt is not None and cross is not None else cross


FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "The Block": "https://www.theblock.co/rss.xml",
}
KEYWORDS = ("depeg", "hack", "exploit", "insolvency", "bankruptcy", "halt withdrawals",
            "sec lawsuit", "emergency", "peg broken", "frozen")
NEWS_RULES = {
    keyword: re.compile(r"\b" + pattern + r"\b", re.IGNORECASE)
    for keyword, pattern in zip(KEYWORDS, ("depeg(?:ged|ging|s)?", "hack(?:ed|ing|s)?",
                                           "exploit(?:ed|s)?", "insolven(?:cy|t)", "bankrupt(?:cy)?",
                                           "(?:halt|suspend|pause)(?:s|ed|ing)? (?:all )?withdrawals", "sec lawsuit", "emergency",
                                           "peg broken", "frozen"))
}


SYSTEMIC = re.compile(
    r"\b(?:binance|okx|bybit|coinbase|kraken|bitfinex|bitget|upbit|tether|circle|usdt|usdc|dai|"
    r"bitcoin|btc|ethereum|eth|solana|sol|bnb chain|arbitrum|base mainnet|stablecoins?|major exchange)\b"
    r"|币安|欧易|比特币|以太坊|稳定币", re.I)
BACKGROUND = re.compile(
    r"\b(?:how to|guide|tutorial|timeline|recap|revisits?|lessons? (?:from|learned)|anniversaries|historic|explained|anniversary|retrospective|look back|years? (?:ago|later)|"
    r"repayments?|reimbursements?|compensation|payouts?|recovery plan|victims? (?:receive|to receive)|"
    r"denies|debunks?|averted|historical|past exploits?|hack prevention)\b|教程|回顾|周年|赔付|辟谣", re.I)
DANGERS = [NEWS_RULES[key] for key in KEYWORDS if key not in ("emergency", "sec lawsuit", "frozen")]


def news_severity(title, description=""):
    for sentence in re.split(r"[.!?。！？]\s*|\n", f"{title}\n{description}"):
        if (SYSTEMIC.search(sentence) and any(pattern.search(sentence) for pattern in DANGERS)
                and not BACKGROUND.search(title) and not BACKGROUND.search(sentence)):
            return "HIGH"
    return "MEDIUM"


DRIVERS = {
    "etf_flow": r"\b(?:etfs?|inflows?|outflows?|blackrock|grayscale)\b|资金流入|资金流出",
    "regulatory": r"\b(?:sec|cftc|regulat\w*|lawsuit|legislation|ban)\b|监管|起诉",
    "macro": r"\b(?:fed|fomc|inflation|cpi|payrolls?|rate cuts?|interest rates?)\b|美联储|降息|通胀",
    "exchange_risk": r"\b(?:binance|coinbase|okx|bybit|withdrawals|exchange|hack\w*|depeg\w*)\b|交易所",
    "project": r"\b(?:upgrade|launch\w*|unlock\w*|mainnet|airdrop|fork|staking)\b|升级|解锁",
    "sentiment": r"\b(?:rally|surge\w*|slump|sell-off|crash|fear|greed|liquidations?|bitcoin|ethereum|crypto)\b",
}
ASSETS = {"BTC": "bitcoin|比特币", "ETH": "ethereum|ether|以太坊", "SOL": "solana", "BNB": "binance coin",
          "XRP": "ripple", "DOGE": "dogecoin", "ADA": "cardano", "AVAX": "avalanche"}


def describe_news(title, symbols=()):
    driver = next((key for key, words in DRIVERS.items() if re.search(words, title, re.I)), None)
    names = {s.split("-")[0] for s in symbols} | ASSETS.keys()
    related = [f"{name}-USDT-SWAP" for name in sorted(names)
               if re.search(rf"\b{name}\b", title) or name in ASSETS and
               re.search(rf"\b(?:{ASSETS[name]})\b", title, re.I)]
    up = re.search(r"\b(?:inflows?|approval|approves?|surge\w*|rally|record high|gains?|rises?|cuts?|buy\w*)\b|上涨|获批|流入", title, re.I)
    down = re.search(r"\b(?:outflows?|reject\w*|ban|falls?|drops?|crash\w*|sell-off|hack\w*|depeg\w*|lawsuit|fear|plunge\w*)\b|下跌|流出", title, re.I)
    sentiment = "neutral" if bool(up) == bool(down) else "positive" if up else "negative"
    return dict(driver=driver or ("project" if related else "sentiment"), symbols=related,
                sentiment=sentiment, relevant=bool(driver or related))


def parse_news_feed(source: str, xml: str, now: float, *, include_market=False) -> list[dict]:
    root = ElementTree.fromstring(xml)
    alerts = []
    for node in [*root.iter("item"), *root.iter("{*}entry")]:
        title = node.findtext("{*}title", "").strip()
        description = node.findtext("{*}description") or node.findtext("{*}summary", "")
        matched = [word for word, pattern in NEWS_RULES.items() if pattern.search(f"{title} {description}")]
        if not title or not matched and not include_market:
            continue
        tags = describe_news(title)
        if not matched and not tags["relevant"] and not re.search(r"\b[A-Z]{2,8}\b", title):
            continue
        raw_date = node.findtext("{*}pubDate") or node.findtext("{*}published") or node.findtext("{*}updated")
        if not raw_date:
            continue
        try:
            try:
                date = parsedate_to_datetime(raw_date)
            except ValueError:
                date = datetime.fromisoformat(raw_date)
            timestamp = date.replace(tzinfo=date.tzinfo or UTC).timestamp()
        except (ValueError, OverflowError):
            continue
        if not now - DAY <= timestamp <= now:
            continue
        link_node = node.find("{*}link")
        link = (link_node.get("href") or link_node.text or "").strip() if link_node is not None else ""
        alerts.append({**tags, "id": link or f"{source}:{timestamp}:{title}", "title": title, "source": source,
                       "published_at": utc_iso(timestamp), "severity": news_severity(title, description),
                       "matched_keywords": matched, "classified": True,
                       "link": link if link.startswith(("https://", "http://")) else ""})
    return alerts


async def fetch_news(pipeline, now: float, feeds=None) -> tuple[list[dict], bool]:
    feeds = FEEDS if feeds is None else feeds
    responses = await asyncio.gather(*(pipeline.get(url) for url in feeds.values()))
    alerts = {}
    degraded = False
    for source, response in zip(feeds, responses):
        if response is None:
            degraded = True
            continue
        try:
            for alert in parse_news_feed(source, response.text, now, include_market=True):
                alerts[alert["id"]] = alert
        except ElementTree.ParseError:
            degraded = True
    return sorted(alerts.values(), key=lambda alert: alert["published_at"], reverse=True), degraded


def news_blocks_entries(context: dict) -> bool:
    return context.get("news_blackout_enabled", True) and any(
        item.get("severity") == "HIGH" and not item.get("dismissed")
        for item in context.get("black_swan_alerts", {}).get("news_alerts", [])
    )


def apply_risk_gate(context: dict, candidates: list[dict], threshold: float, fallback_top_k: int = 0,
                    *, fallback_pool: list[dict] | None = None) -> None:
    regime = context["global_regime"]
    stablecoins = context["black_swan_alerts"]["stablecoin_status"]
    news = context["black_swan_alerts"]["news_alerts"]
    qualified = [item for item in candidates if item["calibrated_confidence"] >= threshold]
    stops, cautions = [], []
    if regime["light"] == "RED":
        stops.append("BTC 大盘红灯，波动风险过高")
    if not context["data_freshness_ok"]:
        stops.append("核心行情未就绪、已过期或失联")
    if context["macro_countdown"]["macro_blackout_active"]:
        stops.append("高影响宏观数据处于静默窗口")
    if stablecoins["status"] == "DEPEG":
        stops.append("稳定币价格偏离已超过脱锚阈值")
    active = [item for item in news if not item.get("dismissed")]
    if news_blocks_entries(context):
        stops.append("静默窗口内存在高危新闻告警")
    elif any(item["severity"] == "HIGH" for item in active):
        cautions.append("高危新闻仅提醒，不触发停开或平仓")
    if any(item["severity"] == "MEDIUM" for item in active):
        cautions.append("有常规新闻风险提示，请核对相关标的")
    if not stops and not qualified and fallback_top_k:
        ranked = sorted(fallback_pool or candidates, key=lambda r: -r["calibrated_confidence"])
        for row in ranked[:fallback_top_k]:
            gap = round(max(0, threshold - row["calibrated_confidence"]) * 100, 2)
            note = f"保底入围 · 距门槛差 {gap:g} 个百分点"
            qualified.append(dict(row, fallback_candidate=True, confidence_gap_pct=gap,
                                  filter_note_zh=note, reasons_zh=[note, *row.get("reasons_zh", [])]))
    if not qualified and not stops:
        stops.append("当前没有达到置信度门槛的标的")
    if regime["light"] == "YELLOW":
        cautions.append("大盘黄灯，建议缩小仓位")
    if stablecoins["status"] == "WARN":
        cautions.append("稳定币报价暂缺或偏离正常范围")
    if context["degraded_sources"]:
        cautions.append("部分数据来源暂不可用")
    context["action_bias"] = "NO_TRADE" if stops else "SIGNAL"
    context["top_candidates"] = [] if stops else qualified
    context["risk_gate"] = {
        "allow_new_entries": not stops,
        "suggested_exposure_multiplier": 0.0 if stops else 0.5 if (
            regime["light"] == "YELLOW" or stablecoins["status"] == "WARN") else 1.0,
        "halt_reasons": stops, "caution_reasons": cautions,
        "plain_summary_zh": "当前建议空仓观望" if stops else "允许参考精选信号，按建议系数控制仓位",
    }
