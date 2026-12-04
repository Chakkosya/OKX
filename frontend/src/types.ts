export interface Account {
  mode: 'paper' | 'okx_demo' | 'okx_live'
  okx_credentials_configured: boolean
  instrument: string
  cash_usdt: string
  net_equity_usdt: string
  mark_price: string
  positions: { instrument: string; size: string; notional_usdt: string }[]
}

export interface Order {
  id: string
  side: 'buy' | 'sell'
  type: 'limit' | 'market' | 'post_only'
  size: string
  filled_size: string
  price: string | null
  instrument: string
}

export interface Grid {
  levels: number
  spacing_bps: number
  order_size: string
}

export interface Strategy {
  id: 'fixed' | 'adaptive'
  name: string
  running: boolean
  message: string | null
  params: Grid
  active_spacing_bps: string | null
  active_orders: number
}

export interface Risk {
  kill_switch: boolean
  cancel_pending: boolean
  daily_halt: boolean
  daily_pnl_usdt: string
  max_order_notional_usdt: string
  max_total_exposure_usdt: string
  max_daily_loss_usdt: string
  ai_risk_gate?: {
    enabled: boolean
    allow_new_entries?: boolean
    halt_reasons?: string[]
    suggested_exposure_multiplier?: number | null
  }
}

export interface BacktestResult {
  equity: { time: string; equity_usdt: string }[]
  fills: { time: string; side: string; price: string; size: string; liquidity: string; fee_usdt: string }[]
  final_equity_usdt: string
  net_pnl_usdt: string
  max_drawdown_pct: string
  fees_usdt: string
  funding_paid_usdt: string
  slippage_cost_usdt: string
  open_position: string
}

export interface Comparison {
  initial_cash: string
  max_exposure: string
  evaluation_start: string
  evaluation_end: string
  fixed: BacktestResult
  adaptive: BacktestResult
}

export const number = (value: string | undefined | null, digits = 2) =>
  value == null ? '—' : Intl.NumberFormat('en-US', { maximumFractionDigits: digits }).format(Number(value))
