import type { NewsSettings } from '../NewsPolicy'

export type Direction = 'LONG' | 'SHORT'
export type Timestamp = string | number
export type Light = 'GREEN' | 'YELLOW' | 'RED'

export interface MacroEventInput {
  title: string
  timestamp: Timestamp
  impact?: 'HIGH' | 'MEDIUM' | 'LOW'
}

export interface MacroEvent extends MacroEventInput {
  id: string
  hours_until?: number
}

export interface CandidateMetrics {
  rs_vs_btc_7d: number | null
  funding_rate_pct: number | null
  oi_change_24h_pct: number | null
  atr_pct_4h: number | null
  corr_with_btc_7d: number | null
}

export interface Candidate {
  symbol: string
  direction: Direction
  calibrated_confidence: number
  composite_score: number
  reference_price: number
  invalidation: { price: number; rule_zh: string }
  reasons_zh: string[]
  volatility_advice_zh: string
  metrics: CandidateMetrics
}

export interface EtfSummary {
  status: string
  btc_net_flow_musd_7d: number | null
  eth_net_flow_musd_7d: number | null
  trend_label_zh: string
  daily: { date: string; btc_musd: number | null; eth_musd: number | null }[]
}

export interface AiContext {
  news_blackout_enabled?: boolean
  news_emergency_exit?: boolean
  schema_version: string | number
  timestamp: Timestamp | null
  data_freshness_ok: boolean
  data_age_seconds: number | null
  degraded_sources: string[]
  global_regime: {
    light: Light
    state: 'TREND_BULL' | 'TREND_BEAR' | 'RANGE_CHOP' | 'EXTREME_RISK'
    state_label_zh: string
    risk_score_0_100: number | null
    high_vol_prob_24h: number | null
    high_vol_prob_72h: number | null
    fear_greed_index: number | null
    fear_greed_label: string
    btc_price: number | null
    etf_7d_summary: EtfSummary
  }
  risk_gate: {
    allow_new_entries: boolean
    suggested_exposure_multiplier: number
    halt_reasons: string[]
    caution_reasons: string[]
    plain_summary_zh: string
  }
  macro_countdown: {
    macro_blackout_active: boolean
    blackout_before_hours: number
    blackout_after_hours: number
    next_event: MacroEvent | null
    upcoming_events: MacroEvent[]
  }
  black_swan_alerts: {
    stablecoin_status: {
      status: 'OK' | 'WARN' | 'DEPEG'
      usdt_price: number | null
      usdc_price: number | null
      max_deviation_pct: number | null
      threshold_pct: number
      checked_at: Timestamp | null
    }
    news_alerts: {
      id: string
      title: string
      source: string
      published_at: Timestamp
      severity: string
      dismissed?: boolean
      matched_keywords: string[]
      link: string
    }[]
  }
  action_bias: 'SIGNAL' | 'NO_TRADE'
  top_candidates: Candidate[]
}

export interface UniverseRow {
  symbol: string
  direction: Direction | null
  composite_score: number | null
  calibrated_confidence: number | null
  metrics: CandidateMetrics | null
  filter_note_zh: string
}

export interface Cooldowns {
  refresh_remaining_sec: number
  backtest_remaining_sec: number
  notify_remaining_sec: number
  backtest_running: boolean
}

export interface DashboardPayload {
  ai_context: AiContext
  universe: UniverseRow[]
  cooldowns: Cooldowns
  model_meta: {
    calibration_method: string
    sample_size: number
    fallback_used: boolean
    note_zh: string
  }
}

export interface TrackerPayload {
  summary: {
    total_signals: number
    settled_24h: number
    settled_72h: number
    win_rate_24h: number | null
    win_rate_72h: number | null
    avg_return_24h_pct: number | null
    avg_return_72h_pct: number | null
    no_trade_count: number
    avoidance_accuracy_pct: number | null
  }
  equity_curve: { timestamp: Timestamp; cumulative_24h_pct: number | null; cumulative_72h_pct: number | null }[]
  records: {
    id: string
    timestamp: Timestamp
    event_type: 'SIGNAL' | 'NO_TRADE'
    symbol: string
    direction: Direction | null
    entry_price: number | null
    return_24h_pct?: number | null
    return_72h_pct?: number | null
    avoidance_correct?: boolean | null
  }[]
}

export interface BacktestParams {
  lookback_days: number
  train_days: number
  test_days: number
  holding_hours: number
  fee_bps: number
  slippage_bps: number
}

export interface BacktestResult {
  run_id: string | null
  ran_at: Timestamp | null
  params: BacktestParams
  summary: {
    total_return_pct: number
    annualized_return_pct: number
    max_drawdown_pct: number
    sharpe_ratio: number
    win_rate_pct: number
    total_trades: number
    total_fees_and_funding_pct: number
    in_sample_sharpe: number
    out_of_sample_sharpe: number
  }
  overfit_check: { level: 'LOW' | 'MEDIUM' | 'HIGH'; label_zh: string; reason_zh: string }
  plain_diagnosis_zh: string
  equity_curve: { timestamp: Timestamp; equity: number; drawdown_pct: number; btc_benchmark: number }[]
  window_reports: {
    train_start: Timestamp
    test_start: Timestamp
    test_end: Timestamp
    in_sample_return_pct: number
    out_of_sample_return_pct: number
    in_sample_sharpe: number
    out_of_sample_sharpe: number
    total_trades: number
  }[]
}

export type Preset = 'conservative' | 'balanced' | 'active'

export interface NotificationConfig {
  enabled: boolean
  telegram_bot_token: string
  telegram_chat_id: string
  feishu_webhook_url: string
  dingtalk_webhook_url: string
  generic_webhook_url: string
  has_telegram: boolean
  has_feishu: boolean
  has_dingtalk: boolean
  has_generic: boolean
  notify_on_red_light: boolean
  notify_on_depeg: boolean
  notify_on_black_swan: boolean
  notify_on_signal: boolean
}

export type NotificationPatch = Partial<Omit<NotificationConfig, 'has_telegram' | 'has_feishu' | 'has_dingtalk' | 'has_generic'>>
  & Partial<Record<'clear_telegram' | 'clear_feishu' | 'clear_dingtalk' | 'clear_generic', boolean>>

export interface IntelConfig extends NewsSettings {
  preset: Preset | 'custom'
  universe_size: number
  min_listing_days: number
  min_avg_daily_volume_musd: number
  max_candidates: number
  min_confidence_threshold: number
  correlation_dedup_threshold: number
  stablecoin_depeg_threshold_pct: number
  macro_blackout_before_hours: number
  macro_blackout_after_hours: number
  data_freshness_max_age_seconds: number
  stablecoin_poll_minutes: number
  news_poll_minutes: number
  full_scan_minutes: number
  remote_macro_calendar_url: string
  custom_macro_events: MacroEvent[]
  notifications: NotificationConfig
}

export type ConfigPatch = Partial<Omit<IntelConfig, 'custom_macro_events' | 'notifications'>> & {
  notifications?: NotificationPatch
}

export interface NotifyResult {
  ok: boolean
  results: { channel: string; ok: boolean; detail: string }[]
}
