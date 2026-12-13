import { useEffect, useState } from 'react'
import { actionCooldownSeconds, errorMessage, IntelApiError, intelApi } from './api'
import { BacktestTab } from './BacktestTab'
import { dateTime, num, pct, probability, timestampMs } from './format'
import { OverviewTab } from './OverviewTab'
import { SettingsTab } from './SettingsTab'
import { TrackerTab } from './TrackerTab'
import type { AiContext, Cooldowns, DashboardPayload } from './types'

type Operation = 'refresh' | 'backtest' | 'notify'
const noDeadlines: Record<Operation, number> = { refresh: 0, backtest: 0, notify: 0 }
const lightLabel = { GREEN: '绿灯', YELLOW: '黄灯', RED: '红灯' }
const stableLabel = { OK: '正常', WARN: '偏离', DEPEG: '脱锚' }
const stableTone = { OK: 'green', WARN: 'yellow', DEPEG: 'red' }
const tabs = { overview: '首页看板', tracker: '战绩复盘本', backtest: '历史照妖镜', settings: '傻瓜设置' }
type Tab = keyof typeof tabs

function RiskOverview({ context }: { context: AiContext }) {
  const { global_regime: regime, risk_gate: gate, macro_countdown: macro, black_swan_alerts: alerts } = context
  const stable = alerts.stablecoin_status
  const highRiskNews = alerts.news_alerts.filter(news => news.severity === 'HIGH' && !news.dismissed)
  const newsHalt = highRiskNews.length > 0 && context.news_blackout_enabled !== false
  const halted = !gate.allow_new_entries || regime.light === 'RED' || macro.macro_blackout_active
    || stable.status === 'DEPEG' || newsHalt
  const headlines = highRiskNews.length > 0 && <ul className="intel-reasons intel-news">
    {highRiskNews.map(news => <li key={news.id}>
      <span>{news.source} · {dateTime(news.published_at)}</span>
      {/^https?:\/\//i.test(news.link) ? <a href={news.link} target="_blank" rel="noreferrer">{news.title}</a> : news.title}
    </li>)}
  </ul>
  const next = macro.next_event
  const until = next ? Math.max(0, next.hours_until ?? (timestampMs(next.timestamp) - Date.now()) / 3_600_000) : 0
  return <>
    <div className="intel-panorama" aria-label="全景风控">
      <section className={`intel-panoramic-cell intel-tone-${regime.light.toLowerCase()}`}>
        <span className="intel-kicker">BTC 大盘风险</span>
        <strong className="intel-signal"><i />{lightLabel[regime.light]} <span>{regime.state_label_zh}</span></strong>
        <small>风险分 {num(regime.risk_score_0_100, 0)} / 100 · BTC {num(regime.btc_price)} USDT</small>
        <small>大波动概率 24 小时 {probability(regime.high_vol_prob_24h)} / 72 小时 {probability(regime.high_vol_prob_72h)}</small>
      </section>
      <section className={`intel-panoramic-cell${macro.macro_blackout_active ? ' intel-tone-red' : ''}`}>
        <span className="intel-kicker">宏观事件倒计时</span>
        <strong>{macro.macro_blackout_active ? '宏观静默中' : next ? `约 ${num(until, 1)} 小时后` : '暂无近期事件'}</strong>
        {next && <small>{next.title} · {dateTime(next.timestamp)}</small>}
        <small>事件前 {num(macro.blackout_before_hours)} 小时 / 后 {num(macro.blackout_after_hours)} 小时暂停开仓</small>
      </section>
      <section className={`intel-panoramic-cell intel-tone-${stableTone[stable.status]}`}>
        <span className="intel-kicker">稳定币健康</span>
        <strong>{stable.usdt_price == null && stable.usdc_price == null ? '等待报价' : stableLabel[stable.status]}</strong>
        <small>USDT {num(stable.usdt_price, 4)} · USDC {num(stable.usdc_price, 4)}</small>
        <small>最大偏离 {pct(stable.max_deviation_pct)} · 阈值 {pct(stable.threshold_pct)}</small>
      </section>
      <section className={`intel-panoramic-cell${context.data_freshness_ok ? '' : ' intel-tone-yellow'}`}>
        <span className="intel-kicker">数据新鲜度</span>
        <strong>{context.data_freshness_ok ? '行情新鲜' : '行情过期或待巡检'}</strong>
        <small>上次更新 {dateTime(context.timestamp)}（北京时间）</small>
        <small>数据已过去 {context.data_age_seconds == null ? '—' : `${num(context.data_age_seconds / 60, 1)} 分钟`}</small>
      </section>
    </div>
    {halted && <div className="intel-banner intel-tone-red" role="alert">
      <div>
        <h2>风控警报 · 暂停新增仓位</h2>
        {gate.halt_reasons.length > 0
          ? <ul className="intel-reasons">{gate.halt_reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>
          : <p>{gate.plain_summary_zh}</p>}
      </div>
      {newsHalt && headlines}
    </div>}
    {!newsHalt && headlines && <div className="intel-banner intel-tone-yellow">
      <strong>高危新闻 · 仅提醒</strong>{headlines}
    </div>}
    {context.degraded_sources.length > 0 && <p className="muted intel-sources">暂不可用的数据源 · {context.degraded_sources.join('、')}</p>}
  </>
}

export function IntelApp() {
  const [tab, setTab] = useState<Tab>('overview')
  const [visited, setVisited] = useState<Set<Tab>>(() => new Set(['overview']))
  const [dashboard, setDashboard] = useState<DashboardPayload | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [dashboardRevision, setDashboardRevision] = useState(0)
  const [deadline, setDeadline] = useState(noDeadlines)
  const [now, setNow] = useState(Date.now)
  const [backtestRunning, setBacktestRunning] = useState(false)

  function applyCooldowns(cooldowns: Cooldowns) {
    const time = Date.now()
    setDeadline(current => ({
      refresh: Math.max(current.refresh, time + cooldowns.refresh_remaining_sec * 1000),
      backtest: Math.max(current.backtest, time + cooldowns.backtest_remaining_sec * 1000),
      notify: Math.max(current.notify, time + cooldowns.notify_remaining_sec * 1000),
    }))
    setNow(time)
    setBacktestRunning(cooldowns.backtest_running)
  }

  function acceptDashboard(payload: DashboardPayload) {
    setDashboard(payload)
    applyCooldowns(payload.cooldowns)
  }

  function lockFor(operation: Operation, seconds: number) {
    const time = Date.now()
    setNow(time)
    setDeadline(current => ({ ...current, [operation]: time + seconds * 1000 }))
  }

  const remaining = (operation: Operation) => Math.max(0, Math.ceil((deadline[operation] - now) / 1000))
  const hasCooldown = remaining('refresh') > 0 || remaining('backtest') > 0 || remaining('notify') > 0

  useEffect(() => {
    if (refreshing) return
    const controller = new AbortController()
    let reading = false
    function read() {
      if (reading) return
      reading = true
      void intelApi.dashboard(controller.signal).then(payload => {
        if (!controller.signal.aborted) { acceptDashboard(payload); setLoadError('') }
      }).catch(error => {
        if (!controller.signal.aborted) setLoadError(errorMessage(error))
      }).finally(() => {
        reading = false
        if (!controller.signal.aborted) setLoading(false)
      })
    }
    function readWhenVisible() {
      if (document.visibilityState === 'visible') read()
    }
    read()
    const timer = window.setInterval(readWhenVisible, backtestRunning ? 5000 : 60_000)
    document.addEventListener('visibilitychange', readWhenVisible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', readWhenVisible)
      controller.abort()
    }
  }, [refreshing, backtestRunning, dashboardRevision])

  useEffect(() => {
    if (!hasCooldown) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [hasCooldown])

  async function refresh() {
    if (refreshing || loading || remaining('refresh') > 0) return
    setRefreshing(true)
    setRefreshError('')
    try {
      const payload = await intelApi.refresh()
      acceptDashboard(payload)
    } catch (error) {
      if (error instanceof IntelApiError && error.status === 429) lockFor('refresh', error.retryAfter ?? actionCooldownSeconds)
      setRefreshError(errorMessage(error))
    } finally {
      setRefreshing(false)
    }
  }

  function selectTab(next: Tab) {
    if (!visited.has(next)) setVisited(new Set([...visited, next]))
    setTab(next)
  }

  const refreshRemaining = remaining('refresh')
  return <main className="workspace intel-app">
    <header className="intel-heading">
      <div><h1>市场情报与风控</h1><p>先看风险，再决定今天要不要开仓。</p></div>
      <button className="primary" type="button" onClick={() => void refresh()} disabled={loading || refreshing || refreshRemaining > 0}>
        {refreshing ? '正在巡检…' : refreshRemaining > 0 ? `刷新冷却 · ${refreshRemaining} 秒` : '立即刷新'}
      </button>
    </header>
    {loadError && <p className="notice error" role="alert">{loadError}</p>}
    {refreshError && <p className="notice error" role="alert">{refreshError}</p>}
    {dashboard ? <RiskOverview context={dashboard.ai_context} /> : <p className="notice" role="status">
      {loading ? '正在读取市场情报…' : '尚未取得情报快照。服务恢复后可点击「立即刷新」。'}
    </p>}
    <nav className="intel-nav" aria-label="市场情报页签">
      {(Object.entries(tabs) as [Tab, string][]).map(([key, label]) => (
        <button type="button" key={key} aria-pressed={tab === key} aria-controls={`intel-tab-${key}`} onClick={() => selectTab(key)}>
          {label}
        </button>
      ))}
    </nav>
    <div id="intel-tab-overview" hidden={tab !== 'overview'}>
      {dashboard && <OverviewTab dashboard={dashboard} />}
    </div>
    <div id="intel-tab-tracker" hidden={tab !== 'tracker'}>
      {visited.has('tracker') && <TrackerTab snapshotTimestamp={dashboard?.ai_context.timestamp} />}
    </div>
    <div id="intel-tab-backtest" hidden={tab !== 'backtest'}>
      {visited.has('backtest') && <BacktestTab cooldown={remaining('backtest')} running={backtestRunning}
        lockFor={seconds => lockFor('backtest', seconds)} setRemoteRunning={setBacktestRunning} />}
    </div>
    <div id="intel-tab-settings" hidden={tab !== 'settings'}>
      {visited.has('settings') && <SettingsTab cooldown={remaining('notify')} lockFor={seconds => lockFor('notify', seconds)}
        configChanged={() => setDashboardRevision(revision => revision + 1)} active={tab === 'settings'} snapshot={dashboard?.ai_context} />}
    </div>
  </main>
}
