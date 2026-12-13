export type TradingMode = 'paper' | 'shadow' | 'okx_demo' | 'okx_live'
export type AiProvider = 'agy_cli' | 'gemini_api' | 'openai_compatible'
export type Effort = 'auto' | 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
export type AiExecutionMode = 'advisory' | 'auto'

export const channelNames: Record<string,string> = {telegram:'Telegram',feishu:'飞书',dingtalk:'钉钉',generic:'通用 Webhook'}
export const modes = { paper: '本地 Paper', shadow: '影子 Shadow', okx_demo: 'OKX 模拟盘', okx_live: 'OKX 实盘' }

export interface Account {
  mode: TradingMode
  auto: boolean
  voting: boolean
  feed: 'paper' | 'ws' | 'rest' | 'connecting'
  risk: { max_portfolio_risk_pct:string; max_concurrent_plans:number; profit_locked:boolean; profit_halt:boolean; daily_halt:boolean; weekly_halt:boolean; cooldown_until:number; loss_streak:number }
  control: 'RUNNING' | 'STOP_CLOSING' | 'STOPPED' | 'PAUSED'
  warning: string
  ai_configured: boolean
  ai_execution_mode: AiExecutionMode
  net_equity_usdt: string
  net_open_usdt: string
  positions: Position[]
  wake: { reason?: string; evaluated?: number }
  regime?: { light: string; state_label_zh: string; risk_score_0_100: number }
}

interface Position {
  instrument: string
  side: 'long' | 'short'
  leverage: number
  contracts: string
  base_size: string
  margin_usdt: string
  entry_price: string
  mark_price: string
  unrealized_pnl_usdt: string
  liquidation_price: string | null
  effective_stop_loss: string | null
  breakeven_protected: boolean
}

interface TimeoutBudget {
  total:number; primary:number; backup:number; tool:number; rounds:number; voters:number[]
}

export interface Monitor {
  server_time?: number
  market_macro_view?: {
    above_ema20_pct:number|null; above_ema50_pct:number|null; ema20_count:number; ema50_count:number
    btc_7d_pct:number|null; non_btc_7d_pct:number|null; btc_minus_others_pct:number|null
    avg_funding_rate_pct:number|null; avg_oi_change_24h_pct:number|null; fear_greed_index:number|null
    rotation_zh:string; crowding_level:string; crowding_warning_zh:string
  }
  news_alerts?: {id:string;source:string;title:string;severity:string;dismissed:boolean;expires_at:string}[]
  decision_stats?: Record<'24h'|'7d',{total:number;by_outcome:Record<string,number>;block_reasons:Record<string,number>}>
  onboarding_progress?: {paper_settled:number;shadow_settled:number;shadow_continuous_seconds:number;shadow_ready:boolean;live:boolean}
  setup?: {mode:TradingMode;channel_configured:boolean;ai_configured:boolean;auto_wake:boolean;allow_live_auto:boolean;notifications_enabled:boolean;channels:string[];trading_alerts:boolean}
  market?: {
    news_blackout_enabled?:boolean; news_emergency_exit?:boolean
    fresh:boolean;external:boolean;headlines?:string[];selection:{threshold?:number;freshness_limit?:number;core_gaps?:string[]}
    macro:{macro_blackout_active?:boolean;next_event?:{title:string;timestamp:string;hours_until:number}}
    stablecoins:{status?:string;usdt_price?:number;usdc_price?:number;max_deviation_pct?:number;threshold_pct?:number}
    ranking:{symbol:string;direction?:string;calibrated_confidence:number;selected?:boolean;filter_note_zh?:string;fallback_candidate?:boolean;mtf_alignment?:string}[]
  }
  running?: {audit_id:string;created_at?:string;stage:string;source:string;timeout_budget?:TimeoutBudget}
  filtered?: Record<string, number>
  shadow_run?:{continuous:number;seconds:number;interruptions:number;fresh:boolean;rest_samples:number}
  busy: boolean
  models: {role:string; model:string; provider:string; checked_at?:number; last_success?:number; latency_ms?:number; failures?:number; error?:string}[]
  gate?: {allow_new_entries:boolean; halt_reasons:string[]; caution_reasons:string[]}
  candidates: {symbol:string; direction:string; calibrated_confidence:number}[]
  scan?:string; scanned?:number; universe:number; age?:number; degraded:string[]
  exits:string[]; reserved_usdt:string
  portfolio:{beta_notional:string; alt_risk_usdt:string; btc_down_10:string; btc_up_10:string; pairs:{a:string;b:string;correlation:string}[]
             joint_samples:number; worst_joint_4h:string|null; crash_20_pct:string}
  wake:{reason?:string; retry_at?:number; pending?:string[]; evaluated?:number; retries?:number}
  modal:{month:string; reports:number; failures:number; history_misses?:number; seconds:number; estimated_usd:string; budget_usd:string; near_limit:boolean; exhausted:boolean; enabled:boolean
    last_failure?:{at:string;app:string;stage:string;reason:string}
    last_success?:{at:string;app:string;stage:string}}
}

export interface Journal {
  attribution?: {
    groups:{kind:string;name:string;count:number;wins:number;reversals:number;net:string;fees:string;funding:string;forecast:string;factor?:string}[]
    models:{name:string;count:number;correct:number}[]
  }
  total_pnl_usdt: string
  total_pct: string
  daily_pnl_usdt: string
  daily_pct: string
  win_rate: number | null
  payoff_ratio: string | null
  max_drawdown_pct: string
  curve: { timestamp: number; equity: string }[]
  trades: { lesson?:Lesson; strategy_type?:string; plan_id: string; instrument: string; exit_reason: string; net_pnl_usdt: string | null
    fees_usdt: string; funding_usdt: string; closed_at: number; stop_reversal: boolean; stress: Stress }[]
}

export interface Voter {
  reasoning_effort?:Effort
  provider: AiProvider
  model: string
  base_url: string
  api_key_masked?: string
  api_key?: string
  saved_index?: number
  timeout_seconds?: number
  agy_binary_path?: string
}

export interface OkxSlotView {
  configured: boolean
  source: 'ui' | 'env' | 'none'
  api_key_masked: string
  api_secret_masked: string
  passphrase_masked: string
}

export interface ModalCheck {ok:boolean;detail:string;reason?:string;environment?:string;history_missing?:boolean}

export interface ModalLoginView {
  state:string; installed:boolean; logged_in:boolean; external:boolean; workspace:string
  running:boolean; auth_url:string; code:string; message:string; deployment_app?:string; check?:ModalCheck
}

export type Profile = 'steady'|'balanced'|'active'
export interface Lesson { source:string; verdict:string; why_pnl:string; strategy_takeaway:string }

export interface IntegrationsView {
  trading_profile?:Profile
  profiles?:Record<Profile,{limits:Record<string,number|boolean>;intel:{majors_only:boolean;min_confidence_threshold:number;ai_fallback_top_k:number};strategy_prompt:string}>
  decision_timeout_seconds:number; tool_timeout_seconds:number
  confidence_threshold:number; strategy_prompt:string; default_strategy_prompt:string; external_intel:boolean
  backup?: Voter
  review_mode: 'balanced'|'strict'
  modal_budget_usd:number
  voters: Voter[]
  auto_wake: boolean
  voting: boolean
  modal_app: string
  modal_enabled: boolean
  active_mode: TradingMode
  live_ui_locked: boolean
  persisted: boolean
  okx: {
    demo: OkxSlotView
    live: OkxSlotView
  }
  ai: {
    reasoning_effort: Effort
    provider: AiProvider
    model: string
    base_url: string
    api_key_configured: boolean
    api_key_masked: string
    agy_binary_path: string
    timeout_seconds: number
    execution_mode: AiExecutionMode
    allow_live_auto: boolean
    configured: boolean
  }
  ai_risk_gate_enabled: boolean
}

export interface OkxTestResult {
  ok: boolean
  target: 'demo' | 'live'
  cash_usdt: string | null
  latency_ms: number
  detail: string
}

export interface AiTestResult {
  ok: boolean
  provider: AiProvider
  model: string
  latency_ms: number
  reply_preview: string
  detail: string
}

export interface AgySessionView {
  state: string
  running: boolean
  auth_url: string
  message: string
}

export interface AgyStatusView {
  binary_path: string
  installed: boolean
  resolved_binary: string
  version: string
  agy_home: string
  logged_in: boolean
  session: AgySessionView
}

interface Budget {
  single_exit_fallback?:boolean; single_exit_reason?:string
  instrument: string; leverage: number; direction: string; contracts: string; margin_usdt: string
  base_size?: string; notional_usdt?: string
  max_loss_usdt: string; net_rr: string; liquidation_price: string
}

interface Stress {
  raw_ev_usdt?:string; correction?:string; single_exit_reason?:string; budget_ev_usdt?:string
  checks?:{name:string;actual:string;limit:string;passed:boolean;note:string}[]
  fallback_reason?:string
  replay?:{fallback_reason?:string}
  fill_prob?: number; partial_fill_prob?: number; unit_ev?: string; rejected?: string
  notional_usdt: string; paths: number
  engine: string; expected_value_usdt: string; cvar_99_usdt: string; hit_sl_prob: number
  tail_liquidation_prob: number; tp1_prob: number; stop_reversal_prob: number | null
}

export interface Decision {
  outcome?:string
  funnel?:{name:string;status:'pass'|'warn'|'block'|'skip';note:string}[]
  diagnostics?:{stage:string;error_detail:string;raw_preview:string}
  format_retry?:{turn:number;model:string;issues:string}
  review_context?:Record<string,string|null>
  timeout_budget?:TimeoutBudget;failover_reason?:string;failure_at?:string
  audit_id?: string; source?:'automatic'|'review'|'manual'; provider?:string; model_called?:boolean; reasoning_effort?:Effort
  latency_ms?:number; stage?:string; proposal_id?:string; plan_status?:string; cancel_reason?:string
  events?: {at:number;detail:string}[]
  trade?: Journal['trades'][number] & {entry_price:string; exit_price?:string; strategy_type:string; direction:string}
  evidence?: {market_diagnosis:string;candidate_comparison:Record<string,string>;news:{title:string;source:string;published_at:string;matched_keywords?:string[]}[]
    fresh:boolean; timestamp?:string;threshold?:number;scanned:number;universe:number;qualified:number;remaining_blocks:string[];degraded:string[]}
  action: 'hold' | 'create_trade_plan' | 'exit' | 'reduce' | 'trail' | 'tighten' | 'breakeven'
  instruction?:string; model?:string; failover?:boolean; status?:string; instrument?:string
  independent?:{role:string;model:string;reason:string;approve:boolean}[]
  summary: string
  created_at: string
  completed_at?: string
  downgraded?: boolean
  analysis: {
    re_evaluate_trigger?:string
    plain_brief?:{big_picture:string;why_this_coin:string;battle_plan:string;risk_reward_plain:string;lesson_takeaway:string}
    candidate_comparison?: Record<string,string>; market_diagnosis?: string
    bull_case?: string; bear_case?: string; key_levels?: string; tool_verification_summary?: string
  }
  budget_preview?: Budget
  stress?: Stress
  replay?: { fallback_reason?:string; samples_15m?:number; own_samples?:number; windows?: {start:number;train:number;test:number;train_mean:string;test_mean:string}[]; engine: string; sample_size: number; win_rate: number; payoff_ratio: string; max_drawdown_pct: string }
  votes: {weight?:number;abstain?:boolean;role?:string;effort?:Effort;model: string; approve: boolean; reason: string}[]
  tools: { turn?:number;tool: string; args: {instrument?: string; strategy_type?:string;entries?:{price:string}[];hard_stop_loss?:string;tp1?:string;tp2?:string;leverage?:number;direction?:string}; result: Stress | {symbol:string; score:string}[] }[]
}

export interface Plan {
  plan_id: string; instrument: string; strategy_type: string; direction: string; leverage: number
  tp1_target?:string; tp1_filled?:string; cancel_reason?:string; external_resize?:boolean
  status: string; stop: string; breakeven_protected: boolean; expires: number; budget_preview: Budget
  entry_cancel_rules: { runaway_price: string }
  legs: {type: string; price: string; contracts: string; base_size?: string; filled_contracts?:string; state: string; trigger_price?: string}[]
  post_entry_triggers: { take_profit_partial: string; partial_fraction: string; move_sl_to_breakeven: boolean
    take_profit_final: string; time_stop: number; trailing_pct?: string; trailing_atr_mult?: string }
}

export const number = (value: string | number | undefined | null, digits = 2) =>
  value == null ? '—' : Intl.NumberFormat('en-US', { maximumFractionDigits: digits }).format(Number(value))
export const percent = (value: number | null | undefined) => value == null ? '—' : number(value * 100) + '%'
export const tone = (value?: string | null) => !Number(value) ? '' : Number(value) > 0 ? 'green' : 'red'
export const coin = (symbol: string) => symbol.split('-')[0]
export const contractQuantity = (instrument: string, contracts: string, baseSize?: string) =>
  contracts + ' 张' + (baseSize ? ' = ' + number(baseSize, 12) + ' ' + coin(instrument) : '')
export const direction = (side: string) => side === 'long' ? '多' : '空'

export const strategies: Record<string,[string,string]> = {
  trend_pullback:['顺势回踩','跟随大趋势，等价格回调再入场，避免追高。'],
  relative_strength_breakout:['强势领涨突破','挑选跑赢大盘的标的，等价格突破关键位。'],
  range_swing:['箱体区间波段','在反复验证的支撑和阻力之间交易，区间失效就退出。'],
  right_confirmation:['右侧确认跟进','等价格确认趋势，再跟随入场。'],
  left_rebound:['左侧企稳反弹','在大跌后寻找企稳迹象，用小仓位尝试反弹。'],
}
export function translateStrategy(text:string) {
  return Object.entries(strategies).reduce((s,[id,[name]])=>s.split(id).join(name),text)
}
export const outcomes:Record<string,string> = {
  plan_created:'剧本已创建',rule_blocked:'规则拦截',no_candidates:'无候选',ai_hold:'主动观望',
  stress_rejected:'压测未通过',vote_rejected:'评审未通过',downgraded:'异常降级',
  review_hold:'复评维持',review_adjusted:'复评调整',
}
export const alignment:Record<string,string> = {
  aligned_bull:'多周期向上',pullback_in_uptrend:'上涨中回踩',aligned_bear:'多周期向下',
  bounce_in_downtrend:'下跌中反弹',range_neutral:'震荡待确认',counter_trend:'逆大周期',
}
