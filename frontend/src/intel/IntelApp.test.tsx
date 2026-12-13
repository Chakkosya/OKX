import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { IntelApp } from './IntelApp'
import { calculatePosition } from './positionCalc'
import type { BacktestResult, Candidate, DashboardPayload, IntelConfig, TrackerPayload } from './types'

const intel = '/api/v1/intel'
const timestamp = '2026-12-04T00:00:00Z'
const metrics = {
  rs_vs_btc_7d: 3.1, funding_rate_pct: .01, oi_change_24h_pct: 2,
  atr_pct_4h: 1.5, corr_with_btc_7d: .4,
}
const candidate: Candidate = {
  symbol: 'ETH-USDT-SWAP', direction: 'LONG', calibrated_confidence: .72, composite_score: .67,
  reference_price: 100, invalidation: { price: 95, rule_zh: '跌到止损位就退出' },
  reasons_zh: ['过去一周跑赢 BTC', '资金费率处于正常区间'],
  volatility_advice_zh: '按失效位提前规划亏损', metrics,
}

function dashboard(): DashboardPayload {
  return {
    ai_context: {
      schema_version: '1.0', timestamp, data_freshness_ok: true, data_age_seconds: 138, degraded_sources: [],
      global_regime: {
        light: 'GREEN', state: 'TREND_BULL', state_label_zh: '趋势偏强', risk_score_0_100: 20,
        high_vol_prob_24h: .1, high_vol_prob_72h: .3, fear_greed_index: 54, fear_greed_label: '中性',
        btc_price: 90000, etf_7d_summary: {
          status: 'ok', btc_net_flow_musd_7d: 120, eth_net_flow_musd_7d: -25, trend_label_zh: 'BTC 持续流入',
          daily: [{ date: '2026-12-04', btc_musd: 120, eth_musd: -25 }],
        },
      },
      risk_gate: {
        allow_new_entries: true, suggested_exposure_multiplier: .5, halt_reasons: [], caution_reasons: [],
        plain_summary_zh: '缩小仓位后观察',
      },
      macro_countdown: {
        macro_blackout_active: false, blackout_before_hours: 2, blackout_after_hours: 1, next_event: null, upcoming_events: [],
      },
      black_swan_alerts: {
        stablecoin_status: { status: 'OK', usdt_price: 1, usdc_price: 1, max_deviation_pct: 0, threshold_pct: .5, checked_at: timestamp },
        news_alerts: [],
      },
      action_bias: 'SIGNAL', top_candidates: [candidate, { ...candidate, symbol: 'SOL-USDT-SWAP', direction: 'SHORT',
        reference_price: 80, invalidation: { price: 86, rule_zh: '涨到止损位就退出' } }],
    },
    universe: [{ symbol: candidate.symbol, direction: 'LONG', composite_score: .67, calibrated_confidence: .72, metrics, filter_note_zh: '入选精选' }],
    cooldowns: { refresh_remaining_sec: 0, backtest_remaining_sec: 0, notify_remaining_sec: 0, backtest_running: false },
    model_meta: { calibration_method: 'platt', sample_size: 120, fallback_used: false, note_zh: '已校准样本' },
  }
}

const settings: IntelConfig = {
  news_blackout_enabled: true, news_emergency_exit: false, news_blackout_hours: 6,
  preset: 'balanced', universe_size: 40, min_listing_days: 180, min_avg_daily_volume_musd: 20, max_candidates: 2,
  min_confidence_threshold: .62, correlation_dedup_threshold: .8, stablecoin_depeg_threshold_pct: .5,
  macro_blackout_before_hours: 2, macro_blackout_after_hours: 1, data_freshness_max_age_seconds: 5400,
  stablecoin_poll_minutes: 10, news_poll_minutes: 15, full_scan_minutes: 60, remote_macro_calendar_url: '', custom_macro_events: [],
  notifications: { enabled: true, telegram_bot_token: '***1234', telegram_chat_id: 'demo-chat', feishu_webhook_url: '',
    dingtalk_webhook_url: '', generic_webhook_url: '', has_telegram: true, has_feishu: false, has_dingtalk: false,
    has_generic: false, notify_on_red_light: true, notify_on_depeg: true, notify_on_black_swan: true, notify_on_signal: false },
}

type Route = (options?: RequestInit) => Response
function json(payload: unknown, status = 200, headers?: HeadersInit): Response {
  return Response.json(payload, { status, headers })
}

function mockApi(data: DashboardPayload, overrides: Record<string, Route> = {}) {
  const routes: Record<string, Route> = {
    [`GET ${intel}/dashboard`]: () => json(data),
    'GET /api/v1/ai-context': () => json(data.ai_context),
    [`GET ${intel}/config`]: () => json(settings),
    ...overrides,
  }
  const fetch = vi.fn<typeof globalThis.fetch>(async (url, options) => {
    const route = routes[`${options?.method ?? 'GET'} ${url}`]
    if (!route) throw new Error(`Unexpected request ${options?.method} ${url}`)
    return route(options)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('calculatePosition', () => {
  const input = { capital: 1000, maxLossPct: 2, entry: 100, stop: 95, exposureMultiplier: .5, leverage: 2, direction: 'LONG' } as const

  it('sizes a long and a short from the scaled loss budget', () => {
    const long = calculatePosition({ ...input, target: 110, contractSize: .1 })
    expect(long).toMatchObject({ notional: 200, margin: 100, quantity: 2, riskAtStop: 10, contracts: 20, rewardToRisk: 2 })
    expect(long.liquidation).toBeCloseTo(50.251256)
    const short = calculatePosition({ ...input, direction: 'SHORT', stop: 105, target: 89, exposureMultiplier: 1 })
    expect(short).toMatchObject({ notional: 400, margin: 200, quantity: 4, riskAtStop: 20, rewardToRisk: 2.2 })
    expect(short.liquidation).toBeCloseTo(149.253731)
    expect(calculatePosition({ ...input, exposureMultiplier: 0 }).notional).toBe(0)
    expect(calculatePosition({ ...input, maxLossPct: .3, stop: 90, exposureMultiplier: 1, contractSize: .1 }).contracts).toBe(3)
  })

  it('caps margin and warns when liquidation precedes the stop', () => {
    expect(calculatePosition({ ...input, leverage: 1, stop: 99.99 }).margin).toBe(500)
    const result = calculatePosition({ ...input, stop: 90, leverage: 20 })
    expect(result.warnings).toEqual(expect.arrayContaining([expect.stringContaining('10 倍'), expect.stringContaining('先强平再触发止损')]))
    expect(calculatePosition({ ...input, stop: 101 }).error).toMatch('做多止损价必须低于入场价')
    expect(calculatePosition({ ...input, direction: 'SHORT' }).error).toMatch('做空止损价必须高于入场价')
  })
})

describe('IntelApp', () => {
  const emergencies: [string, (context: DashboardPayload['ai_context']) => void][] = [
    ['BTC 大盘红灯，波动风险过高', context => { context.global_regime.light = 'RED' }],
    ['稳定币价格偏离已超过脱锚阈值', context => {
      Object.assign(context.black_swan_alerts.stablecoin_status, { status: 'DEPEG', usdt_price: .99, max_deviation_pct: 1 })
    }],
    ['高影响宏观数据处于静默窗口', context => {
      Object.assign(context.macro_countdown, { macro_blackout_active: true, next_event: { id: 'cpi', title: '美国 CPI', timestamp, hours_until: .5 } })
    }],
    ['近 24 小时存在高危新闻告警', context => {
      context.black_swan_alerts.news_alerts = [{ id: 'one', title: '交易所冻结提现', source: 'CoinDesk', published_at: timestamp,
        severity: 'HIGH', matched_keywords: ['frozen'], link: 'https://example.org/news' }]
    }],
  ]

  it.each(emergencies)('shows the halt banner and empty position recommendation for %s', async (reason, trigger) => {
    const data = dashboard()
    const context = data.ai_context
    trigger(context)
    context.action_bias = 'NO_TRADE'
    context.top_candidates = []
    Object.assign(context.risk_gate, { allow_new_entries: false, suggested_exposure_multiplier: 0, halt_reasons: [reason] })
    mockApi(data)
    render(<IntelApp />)
    const banner = await screen.findByRole('alert')
    expect(banner).toHaveTextContent('暂停新增仓位')
    expect(banner).toHaveTextContent(reason)
    expect(screen.getByRole('heading', { name: '当前建议空仓观望' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '带入仓位计算器' })).not.toBeInTheDocument()
    if (context.black_swan_alerts.news_alerts.length) {
      expect(within(banner).getByRole('link', { name: '交易所冻结提现' })).toHaveAttribute('href', 'https://example.org/news')
    }
  })

  it('shows an advisory headline alongside eligible candidates and can re-enable the news gate', async () => {
    const data = dashboard()
    data.ai_context.news_blackout_enabled = false
    data.ai_context.black_swan_alerts.news_alerts = [{id:'one',severity:'HIGH',title:'Solana exploit',
      published_at:timestamp,source:'RSS',matched_keywords:['exploit'],link:''}]
    const patch = vi.fn<Route>(() => json(settings))
    mockApi(data, {[`GET ${intel}/config`]:()=>json({...settings,news_blackout_enabled:false}),[`PATCH ${intel}/config`]:patch})
    render(<IntelApp />)
    expect(await screen.findByText('高危新闻 · 仅提醒')).toBeVisible()
    expect(screen.queryByText(/风控警报/)).toBeNull()
    expect(screen.getAllByRole('button', { name: '带入仓位计算器' })).toHaveLength(2)
    fireEvent.click(screen.getByRole('button', { name: '傻瓜设置' }))
    const policy = await screen.findByRole('combobox',{name:'高危新闻处理'})
    expect(policy).toHaveValue('notify')
    fireEvent.change(policy, {target:{value:'pause'}})
    fireEvent.click(screen.getByRole('button', {name:'保存设置'}))
    await waitFor(()=>expect(patch).toHaveBeenCalled())
    expect(JSON.parse(String(patch.mock.calls[0][0]?.body))).toEqual({news_blackout_enabled:true,news_emergency_exit:false})
  })

  it('shows the two signals and transfers the selected direction, entry and stop to the calculator', async () => {
    mockApi(dashboard())
    render(<IntelApp />)
    const buttons = await screen.findAllByRole('button', { name: '带入仓位计算器' })
    expect(buttons).toHaveLength(2)
    fireEvent.click(buttons[1])
    expect(screen.getByLabelText('入场价')).toHaveValue(80)
    expect(screen.getByLabelText('止损价')).toHaveValue(86)
    expect(screen.getByLabelText('开仓方向')).toHaveValue('SHORT')
    expect(screen.getByText('建议名义仓位').nextElementSibling).toHaveTextContent('66.67 USDT')
    expect(screen.getByRole('img', { name: /ETF 每日净流向/ })).toBeInTheDocument()
  })

  it('counts down a successful refresh and respects Retry-After on a 429', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const data = dashboard()
    const refreshed = { ...data, cooldowns: { ...data.cooldowns, refresh_remaining_sec: 30 } }
    let count = 0
    mockApi(data, { [`POST ${intel}/refresh`]: () => ++count === 1 ? json(refreshed) : json({ detail: '巡检冷却中' }, 429, { 'Retry-After': '7' }) })
    await act(async () => { render(<IntelApp />) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即刷新' })) })
    expect(screen.getByRole('button', { name: '刷新冷却 · 30 秒' })).toBeDisabled()
    act(() => { vi.advanceTimersByTime(1000) })
    expect(screen.getByRole('button', { name: '刷新冷却 · 29 秒' })).toBeDisabled()
    act(() => { vi.advanceTimersByTime(29000) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '立即刷新' })) })
    expect(screen.getByRole('alert')).toHaveTextContent('巡检冷却中，请在 7 秒后重试')
    expect(screen.getByRole('button', { name: '刷新冷却 · 7 秒' })).toBeDisabled()
    act(() => { vi.advanceTimersByTime(7000) })
    expect(screen.getByRole('button', { name: '立即刷新' })).toBeEnabled()
  })

  it('displays and submits macro events in Beijing time across midnight', async () => {
    const added = { title: '利率决议', timestamp: '2026-12-12T16:30:00.000Z' }
    const addEvent = vi.fn<Route>(() => json(added))
    mockApi(dashboard(), {
      [`GET ${intel}/config`]: () => json({ ...settings, custom_macro_events:
        addEvent.mock.calls.length ? [{ ...added, id: 'rate' }] : [] }),
      [`POST ${intel}/macro-events`]: addEvent,
    })
    render(<IntelApp />)
    expect(await screen.findByText(/上次更新 2026\/12\/04 08:00/)).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '傻瓜设置' }))
    fireEvent.change(await screen.findByLabelText('事件名称'), { target: { value: added.title } })
    fireEvent.change(screen.getByLabelText('事件时间'), { target: { value: '2026-12-13T00:30' } })
    fireEvent.click(screen.getByRole('button', { name: '添加事件' }))
    expect(await screen.findByText('宏观事件已添加。')).toBeVisible()
    expect(addEvent).toHaveBeenCalledWith(expect.objectContaining({ body: JSON.stringify(added) }))
    expect(screen.getByText('2026/12/13 00:30')).toBeVisible()
  })

  it('applies a preset, previews the live context and sends a test notification', async () => {
    const fetch = mockApi(dashboard(), {
      [`POST ${intel}/config/preset/conservative`]: () => json({ ...settings, preset: 'conservative', universe_size: 30 }),
      [`POST ${intel}/notify/test`]: () => json({ ok: true, results: [{ channel: 'telegram', ok: true, detail: '测试已送达' }] }),
    })
    render(<IntelApp />)
    fireEvent.click(await screen.findByRole('button', { name: '傻瓜设置' }))
    const preset = await screen.findByRole('button', { name: '极度保守' })
    fireEvent.click(preset)
    await waitFor(() => expect(preset).toHaveAttribute('aria-pressed', 'true'))
    expect(screen.getByRole('slider', { name: '重点观察池大小' })).toHaveValue('30')
    const preview = screen.getByLabelText('实时 JSON 预览') as HTMLTextAreaElement
    expect(JSON.parse(preview.value).risk_gate.suggested_exposure_multiplier).toBe(.5)
    expect(fetch).toHaveBeenCalledWith('/api/v1/ai-context', expect.objectContaining({ credentials: 'omit' }))
    fireEvent.click(screen.getByRole('button', { name: '发送测试通知' }))
    expect(await screen.findByText('Telegram · 成功 · 测试已送达')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /通知冷却/ })).toBeDisabled()
  })

  it('keeps the mask out of PATCH and sends an explicit clear for a saved secret', async () => {
    const patch = vi.fn<Route>(() => json({ ...settings, notifications: { ...settings.notifications, has_telegram: false, telegram_bot_token: '' } }))
    mockApi(dashboard(), { [`PATCH ${intel}/config`]: patch })
    render(<IntelApp />)
    fireEvent.click(await screen.findByRole('button', { name: '傻瓜设置' }))
    const token = await screen.findByLabelText('Telegram Bot Token')
    expect(token).toHaveAttribute('placeholder', '***1234')
    expect(token).toHaveValue('')
    fireEvent.click(screen.getByLabelText('清空 Telegram 密钥'))
    fireEvent.click(screen.getByRole('button', { name: '保存设置' }))
    expect(await screen.findByText('设置已保存。')).toBeInTheDocument()
    expect(patch).toHaveBeenCalledWith(expect.objectContaining({ body: JSON.stringify({ notifications: { clear_telegram: true } }) }))
    expect(screen.queryByLabelText('清空 Telegram 密钥')).not.toBeInTheDocument()
  })

  it('uses the tracked entry price and exact backtest window fields', async () => {
    const tracker: TrackerPayload = {
      summary: { total_signals: 1, settled_24h: 1, settled_72h: 0, win_rate_24h: 100, win_rate_72h: null,
        avg_return_24h_pct: 7, avg_return_72h_pct: null, no_trade_count: 0, avoidance_accuracy_pct: null },
      equity_curve: [{ timestamp, cumulative_24h_pct: 7, cumulative_72h_pct: 0 }],
      records: [{ id: 'one', timestamp, event_type: 'SIGNAL', symbol: candidate.symbol, direction: 'LONG', entry_price: 100.125, return_24h_pct: 7 }],
    }
    const backtest: BacktestResult = {
      run_id: 'demo', ran_at: timestamp,
      params: { lookback_days: 90, train_days: 14, test_days: 7, holding_hours: 24, fee_bps: 5, slippage_bps: 3 },
      summary: { total_return_pct: -4, annualized_return_pct: -5, max_drawdown_pct: 6, sharpe_ratio: -.4, win_rate_pct: 45,
        total_trades: 11, total_fees_and_funding_pct: 2, in_sample_sharpe: 2, out_of_sample_sharpe: -.4 },
      overfit_check: { level: 'HIGH', label_zh: '高风险', reason_zh: '换到新数据后表现变差' }, plain_diagnosis_zh: '结果不稳定',
      equity_curve: [{ timestamp, equity: .96, drawdown_pct: -6, btc_benchmark: 1.02 }],
      window_reports: [{ train_start: timestamp, test_start: timestamp, test_end: timestamp, in_sample_return_pct: 5,
        out_of_sample_return_pct: -4, in_sample_sharpe: 2, out_of_sample_sharpe: -.4, total_trades: 11 }],
    }
    const run = vi.fn<Route>(() => json(backtest))
    mockApi(dashboard(), {
      [`GET ${intel}/tracker`]: () => json(tracker),
      [`GET ${intel}/backtest/latest`]: () => json({ ...backtest, run_id: null, ran_at: null, plain_diagnosis_zh: '需要先积累巡检历史' }),
      [`POST ${intel}/backtest`]: run,
    })
    render(<IntelApp />)
    fireEvent.click(screen.getByRole('button', { name: '战绩复盘本' }))
    expect(await screen.findByRole('cell', { name: '100.125' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '历史照妖镜' }))
    expect(await screen.findByText('需要先积累巡检历史')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '运行滚动回测' }))
    expect(await screen.findByRole('heading', { name: '过拟合体检 高风险' })).toBeInTheDocument()
    expect(run).toHaveBeenCalledWith(expect.objectContaining({ body: JSON.stringify(backtest.params) }))
    expect(within(screen.getByRole('table')).getByRole('cell', { name: '-4%' })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: '策略净值与 BTC 基准折线图' })).toBeInTheDocument()
  })

  it('blocks backtest submission when holding_hours exceeds test_days * 24', async () => {
    const run = vi.fn<Route>(() => json({}))
    mockApi(dashboard(), {
      [`GET ${intel}/backtest/latest`]: () => json({
        run_id: null, ran_at: null,
        params: { lookback_days: 90, train_days: 14, test_days: 7, holding_hours: 24, fee_bps: 5, slippage_bps: 3 },
        summary: { total_return_pct: 0, annualized_return_pct: 0, max_drawdown_pct: 0, sharpe_ratio: 0, win_rate_pct: 0,
          total_trades: 0, total_fees_and_funding_pct: 0, in_sample_sharpe: 0, out_of_sample_sharpe: 0 },
        overfit_check: { level: 'MEDIUM', label_zh: '等待回测', reason_zh: '暂无样本外结果' },
        plain_diagnosis_zh: '需要先积累真实巡检历史才能运行回测', equity_curve: [], window_reports: [],
      }),
      [`POST ${intel}/backtest`]: run,
    })
    render(<IntelApp />)
    fireEvent.click(await screen.findByRole('button', { name: '历史照妖镜' }))
    expect(await screen.findByText('需要先积累真实巡检历史才能运行回测')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('每窗检验天数'), { target: { value: '1' } })
    fireEvent.change(screen.getByLabelText('持有时间（小时）'), { target: { value: '48' } })
    fireEvent.click(screen.getByRole('button', { name: '运行滚动回测' }))
    expect(await screen.findByText('持有时间不能超过每窗检验天数对应的总小时数。')).toBeInTheDocument()
    expect(run).not.toHaveBeenCalled()
  })

  it('renders non-http news links as plain text without an anchor tag', async () => {
    const data = dashboard()
    data.ai_context.action_bias = 'NO_TRADE'
    data.ai_context.top_candidates = []
    data.ai_context.risk_gate.allow_new_entries = false
    data.ai_context.risk_gate.halt_reasons = ['近 24 小时存在高危新闻告警']
    data.ai_context.black_swan_alerts.news_alerts = [{
      id: 'xss', title: '恶意链接测试新闻', source: 'CoinDesk', published_at: timestamp,
      severity: 'HIGH', matched_keywords: ['frozen'], link: 'javascript:alert(1)',
    }]
    mockApi(data)
    render(<IntelApp />)
    const banner = await screen.findByRole('alert')
    expect(banner).toHaveTextContent('恶意链接测试新闻')
    expect(within(banner).queryByRole('link', { name: '恶意链接测试新闻' })).not.toBeInTheDocument()
  })
})
