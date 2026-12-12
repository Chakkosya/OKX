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
  setup?: {mode:TradingMode;channel_configured:boolean;ai_configured:boolean;auto_wake:boolean;allow_live_auto:boolean;notifications_enabled:boolean;channels:string[];trading_alerts:boolean}
  market?: {
    fresh:boolean;external:boolean;headlines?:string[];selection:{threshold?:number;freshness_limit?:number;core_gaps?:string[]}
    macro:{macro_blackout_active?:boolean;next_event?:{title:string;timestamp:string;hours_until:number}}
    stablecoins:{status?:string;usdt_price?:number;usdc_price?:number;max_deviation_pct?:number;threshold_pct?:number}
    ranking:{symbol:string;direction?:string;calibrated_confidence:number;selected?:boolean;filter_note_zh?:string}[]
  }
  running?: {audit_id:string;stage:string;source:string;timeout_budget?:TimeoutBudget}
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
  modal:{month:string; reports:number; failures:number; seconds:number; estimated_usd:string; budget_usd:string; near_limit:boolean; exhausted:boolean; enabled:boolean}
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
  trades: { plan_id: string; instrument: string; exit_reason: string; net_pnl_usdt: string | null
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

export interface ModalLoginView {
  state:string; installed:boolean; logged_in:boolean; external:boolean; workspace:string
  running:boolean; auth_url:string; code:string; message:string
}

export interface IntegrationsView {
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
  instrument: string; leverage: number; direction: string; contracts: string; margin_usdt: string
  max_loss_usdt: string; net_rr: string; liquidation_price: string
}

interface Stress {
  fallback_reason?:string
  fill_prob?: number; partial_fill_prob?: number; unit_ev?: string; rejected?: string
  notional_usdt: string; paths: number
  engine: string; expected_value_usdt: string; cvar_99_usdt: string; hit_sl_prob: number
  tail_liquidation_prob: number; tp1_prob: number; stop_reversal_prob: number | null
}

export interface Decision {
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
  downgraded?: boolean
  analysis: {
    candidate_comparison?: Record<string,string>; market_diagnosis?: string
    bull_case?: string; bear_case?: string; key_levels?: string; tool_verification_summary?: string
  }
  budget_preview?: Budget
  stress?: Stress
  replay?: { fallback_reason?:string; samples_15m?:number; own_samples?:number; windows?: {start:number;train:number;test:number;train_mean:string;test_mean:string}[]; engine: string; sample_size: number; win_rate: number; payoff_ratio: string; max_drawdown_pct: string }
  votes: {role?:string;effort?:Effort;model: string; approve: boolean; reason: string}[]
  tools: { tool: string; args: {instrument?: string}; result: Stress | {symbol:string; score:string}[] }[]
}

export interface Plan {
  plan_id: string; instrument: string; strategy_type: string; direction: string; leverage: number
  tp1_target?:string; tp1_filled?:string; cancel_reason?:string; external_resize?:boolean
  status: string; stop: string; breakeven_protected: boolean; expires: number; budget_preview: Budget
  entry_cancel_rules: { runaway_price: string }
  legs: {type: string; price: string; contracts: string; filled_contracts?:string; state: string; trigger_price?: string}[]
  post_entry_triggers: { take_profit_partial: string; partial_fraction: string; move_sl_to_breakeven: boolean
    take_profit_final: string; time_stop: number; trailing_pct?: string; trailing_atr_mult?: string }
}

export const number = (value: string | number | undefined | null, digits = 2) =>
  value == null ? '—' : Intl.NumberFormat('en-US', { maximumFractionDigits: digits }).format(Number(value))
export const percent = (value: number | null | undefined) => value == null ? '—' : number(value * 100) + '%'
export const tone = (value?: string | null) => !Number(value) ? '' : Number(value) > 0 ? 'green' : 'red'
export const coin = (symbol: string) => symbol.split('-')[0]
export const direction = (side: string) => side === 'long' ? '多' : '空'
