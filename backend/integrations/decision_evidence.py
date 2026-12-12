from decimal import Decimal as D


def explain(snapshot):
    regime = snapshot.get("global_regime", {})
    selection = snapshot.get("selection", {})
    gate = snapshot.get("risk_gate", {})
    fresh = snapshot.get("data_freshness_ok")
    pool = snapshot.get("universe", [])
    ranked = sorted((r for r in pool if r.get("calibrated_confidence") is not None),
                    key=lambda r: -r["calibrated_confidence"])
    threshold = selection.get("threshold")
    reasons = []
    if not fresh:
        gaps = selection.get("core_gaps") or []
        age = snapshot.get("data_age_seconds")
        limit = selection.get("freshness_limit")
        if not snapshot.get("timestamp"):
            reasons.append("尚未取得完整巡检快照")
        reasons.extend(gaps)
        if age is not None and limit and age > limit:
            reasons.append(f"行情已过去 {age / 60:.1f} 分钟，有效期 {limit / 60:.1f} 分钟")
        if not reasons:
            reasons.append("BTC 核心行情不完整，无法判断当前波动")
    elif regime.get("risk_score_0_100") is not None:
        risk = regime["risk_score_0_100"]
        state = regime.get("state_label_zh") or regime.get("state")
        line = f"BTC {state}，风险 {risk}/100"
        if regime.get("light") == "RED":
            line += "，达到红灯线 75，暂停开仓"
        if regime.get("high_vol_prob_24h") is not None:
            line += f"，24 小时高波动概率 {regime['high_vol_prob_24h']:.1%}"
        reasons.append(line)
        btc = snapshot.get("technical", {}).get("BTC-USDT-SWAP", {})
        h4 = btc.get("h4") or {}
        if h4.get("deviation_ema20_pct") and h4.get("rsi14"):
            reasons.append(f"BTC 相对 4H EMA20 {D(h4['deviation_ema20_pct']):+.2f}%，RSI {D(h4['rsi14']):.1f}")
    macro = snapshot.get("macro_countdown", {})
    if macro.get("macro_blackout_active"):
        event = macro.get("next_event") or {}
        reasons.append("宏观静默窗口生效，暂停新开仓" + (f"，下一事件 {event['title']}" if event.get("title") else ""))
    alerts = snapshot.get("black_swan_alerts", {})
    stable = alerts.get("stablecoin_status", {})
    if stable.get("status") == "DEPEG":
        reasons.append(f"稳定币偏离触发停开，USDT {stable.get('usdt_price')}，USDC {stable.get('usdc_price')}")
    news = [r for r in alerts.get("news_alerts", []) if r.get("severity") == "HIGH"]
    if news:
        reasons.append(f"近 24 小时命中 {len(news)} 条高危新闻规则，暂停开仓")
    comparison = {}
    for row in ranked[:5]:
        symbol = row["symbol"]
        score = row["calibrated_confidence"]
        metrics = row.get("metrics") or {}
        feature = snapshot.get("technical", {}).get(symbol, {})
        parts = [f"置信度 {score:.2%}"]
        if threshold is not None:
            gap = (score - threshold) * 100
            parts.append(f"距门槛差 {-gap:.2f} 个百分点" if gap < 0 else f"超过门槛 {gap:.2f} 个百分点" if gap else "达到门槛")
        if row.get("direction") in ("LONG", "SHORT"):
            parts.append("偏多" if row["direction"] == "LONG" else "偏空")
        for key, label in (("rs_vs_btc_7d", "7 日相对 BTC"), ("atr_pct_4h", "4H ATR 占比"), ("funding_rate_pct", "资金费率")):
            value = feature.get(key, metrics.get(key))
            if value is not None:
                parts.append(f"{label} {D(str(value)):.4f}%")
        if fresh:
            h4 = feature.get("h4") or {}
            price, ema = feature.get("price"), h4.get("ema20")
            if price and ema:
                relation = "高于" if D(str(price)) > D(str(ema)) else "低于" if D(str(price)) < D(str(ema)) else "等于"
                parts.append(f"现价 {price} {relation} 4H EMA20 {D(str(ema)):.7g}")
            support, resistance = feature.get("support_7d"), feature.get("resistance_7d")
            if support and resistance:
                parts.append(f"7 日支撑 {support}，阻力 {resistance}")
        if row.get("filter_note_zh") and not row.get("selected"):
            parts.append(row["filter_note_zh"])
        comparison[symbol] = " · ".join(parts)
    if not pool:
        reasons.append("没有取得可评估的合约，无法计算候选置信度")
    elif not ranked:
        reasons.append(f"观察池 {len(pool)} 个标的缺少有效行情或因子，尚无可比得分")
    elif threshold is not None:
        above = sum(r["calibrated_confidence"] >= threshold for r in ranked)
        leader = ranked[0]
        reasons.append(f"观察 {len(pool)} 个，有效评分 {len(ranked)} 个，达到 {threshold:.1%} 的有 {above} 个。"
                       f"最高为 {leader['symbol']} {leader['calibrated_confidence']:.2%}")
    if not fresh:
        reasons.append("恢复报价和已收盘 K 线后再判断趋势，当前信号不用于交易")
    elif ranked:
        leading = ranked[0]
        rs = (leading.get("metrics") or {}).get("rs_vs_btc_7d")
        if rs is not None and leading.get("direction") in ("LONG", "SHORT"):
            aligned = (rs > 0 and leading["direction"] == "LONG") or (rs < 0 and leading["direction"] == "SHORT")
            reasons.append(f"{leading['symbol']} 的方向与相对 BTC 强弱" +
                           ("一致" if aligned else "未形成共振，需观察相对走势能否确认方向"))
        if threshold is not None and leading["calibrated_confidence"] < threshold:
            reasons.append("当前最高分仍不足以进入压测，等待置信度改善")
        elif not gate.get("allow_new_entries"):
            reasons.append("已有标的过线，需等待市场风险限制解除")
    if not gate.get("allow_new_entries") and not reasons:
        reasons.extend(gate.get("halt_reasons", []))
    return dict(market_diagnosis="。".join(reasons), candidate_comparison=comparison,
                news=[{k: n.get(k) for k in ("title", "source", "published_at", "matched_keywords")} for n in news[:5]],
                timestamp=snapshot.get("timestamp"), scanned=snapshot.get("scanned_count"), fresh=bool(fresh),
                threshold=threshold, qualified=len(snapshot.get("top_candidates", [])), universe=len(pool),
                remaining_blocks=gate.get("halt_reasons", []), degraded=snapshot.get("degraded_sources", []))
