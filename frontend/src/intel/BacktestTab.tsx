import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { actionCooldownSeconds, errorMessage, IntelApiError, intelApi, remainingCooldown } from './api'
import { LineChart } from './Charts'
import { dateTime, num, pct } from './format'
import type { BacktestParams, BacktestResult } from './types'

const defaults: BacktestParams = {
  lookback_days: 90, train_days: 14, test_days: 7, holding_hours: 24, fee_bps: 5, slippage_bps: 3,
}

const parameterFields: { key: keyof BacktestParams; label: string; min: number; max: number; step: number | 'any' }[] = [
  { key: 'lookback_days', label: '历史回看天数', min: 3, max: 180, step: 1 },
  { key: 'train_days', label: '每窗训练天数', min: 1, max: 179, step: 1 },
  { key: 'test_days', label: '每窗检验天数', min: 1, max: 60, step: 1 },
  { key: 'holding_hours', label: '持有时间（小时）', min: 4, max: 72, step: 1 },
  { key: 'fee_bps', label: '单边手续费（基点）', min: 0, max: 100, step: 'any' },
  { key: 'slippage_bps', label: '单边滑点（基点）', min: 0, max: 100, step: 'any' },
]

function BacktestReport({ result }: { result: BacktestResult }) {
  const { params, summary, overfit_check: overfit, equity_curve: curve, window_reports: windows } = result
  const tone = { LOW: 'green', MEDIUM: 'yellow', HIGH: 'red' }[overfit.level]
  const stats = [
    ['总收益', pct(summary.total_return_pct)], ['年化收益', pct(summary.annualized_return_pct)],
    ['最大回撤', pct(summary.max_drawdown_pct)], ['风险调整后收益（夏普）', num(summary.sharpe_ratio)],
    ['胜率', pct(summary.win_rate_pct)], ['成交笔数', num(summary.total_trades)],
    ['手续费、滑点与资金费', pct(summary.total_fees_and_funding_pct)],
    ['训练期 / 检验期夏普', `${num(summary.in_sample_sharpe)} / ${num(summary.out_of_sample_sharpe)}`],
  ]
  const dates = curve.map(point => dateTime(point.timestamp))
  return <div className="intel-stack">
    <section className={`panel intel-stack intel-tone-${tone}`}>
      <div className="intel-panel-head">
        <h2>过拟合体检 <span className="intel-pill">{overfit.label_zh}</span></h2>
        <small>运行于 {dateTime(result.ran_at)}</small>
      </div>
      <p>{overfit.reason_zh}</p><p>{result.plain_diagnosis_zh}</p>
      <p className="muted">回看 {params.lookback_days} 天 · 每窗训练 {params.train_days} 天 / 检验 {params.test_days} 天
        · 持有 {params.holding_hours} 小时 · 手续费 {params.fee_bps} / 滑点 {params.slippage_bps} 基点</p>
    </section>
    <dl className="intel-stat-grid">{stats.map(([label, value]) => (
      <div className="stat" key={label}><dt>{label}</dt><dd>{value}</dd></div>
    ))}</dl>
    <div className="intel-columns intel-columns-even">
      <section className="panel intel-stack">
        <h2>策略净值与 BTC 基准</h2>
        <LineChart label="策略净值与 BTC 基准折线图" unit="" dates={dates} series={[
          { label: '策略净值', values: curve.map(point => point.equity) },
          { label: 'BTC 基准', values: curve.map(point => point.btc_benchmark) },
        ]} />
      </section>
      <section className="panel intel-stack">
        <h2>净值从高点回落多少</h2>
        <LineChart label="策略净值回撤折线图" dates={dates} series={[{ label: '回撤', values: curve.map(point => point.drawdown_pct) }]} />
      </section>
    </div>
    <section className="panel intel-stack">
      <h2>分窗口检验明细</h2>
      {windows.length === 0 ? <p className="empty">当前结果没有可用的分窗口数据。</p> :
        <div className="table-wrap"><table className="intel-table">
          <thead><tr><th scope="col">窗口</th><th scope="col">训练开始</th><th scope="col">检验开始</th><th scope="col">检验结束</th>
            <th scope="col">训练收益</th><th scope="col">检验收益</th><th scope="col">训练期夏普</th><th scope="col">检验期夏普</th>
            <th scope="col">成交笔数</th></tr></thead>
          <tbody>{windows.map((window, index) => <tr key={index}>
            <th scope="row">{index + 1}</th><td>{dateTime(window.train_start)}</td>
            <td>{dateTime(window.test_start)}</td><td>{dateTime(window.test_end)}</td>
            <td>{pct(window.in_sample_return_pct)}</td><td>{pct(window.out_of_sample_return_pct)}</td><td>{num(window.in_sample_sharpe)}</td>
            <td>{num(window.out_of_sample_sharpe)}</td><td>{num(window.total_trades)}</td>
          </tr>)}</tbody>
        </table></div>}
    </section>
  </div>
}

export function BacktestTab({ cooldown, running, lockFor, setRemoteRunning }: {
  cooldown: number
  running: boolean
  lockFor: (seconds: number) => void
  setRemoteRunning: (running: boolean) => void
}) {
  const [params, setParams] = useState(defaults)
  const [result, setResult] = useState<BacktestResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (running) return
    const controller = new AbortController()
    void intelApi.latestBacktest(controller.signal).then(latest => {
      if (!controller.signal.aborted) { setResult(latest); setLoading(false) }
    }).catch(error => {
      if (!controller.signal.aborted) { setLoadError(errorMessage(error)); setLoading(false) }
    })
    return () => controller.abort()
  }, [running, attempt])

  async function run(event: FormEvent) {
    event.preventDefault()
    if (loading || submitting || running || cooldown > 0) return
    setError('')
    if (params.train_days + params.test_days > params.lookback_days) {
      setError('历史回看天数至少要覆盖一个完整的训练窗口和检验窗口。')
      return
    }
    if (params.holding_hours > params.test_days * 24) {
      setError('持有时间不能超过每窗检验天数对应的总小时数。')
      return
    }
    const startedAt = Date.now()
    setSubmitting(true)
    try {
      const report = await intelApi.runBacktest(params)
      setResult(report)
      setLoadError('')
      lockFor(remainingCooldown(startedAt))
    } catch (error) {
      if (error instanceof IntelApiError) {
        if (error.status === 429) lockFor(error.retryAfter ?? actionCooldownSeconds)
        if (error.status === 422) lockFor(remainingCooldown(startedAt))
        if (error.status === 409) {
          setLoadError('')
          setRemoteRunning(true)
          return
        }
      }
      setError(errorMessage(error))
    } finally {
      setSubmitting(false)
    }
  }

  return <div className="intel-stack">
    <section className="panel intel-stack">
      <h2>滚动回测</h2>
      <p className="muted">逐段用过去的数据训练，再用后面的新数据检验。收益计入开平仓费用和资金费。</p>
      <form onSubmit={event => void run(event)}>
        <fieldset className="intel-form-grid" disabled={submitting || running}>
          {parameterFields.map(({ key, label, min, max, step }) => <label key={key}>{label}
            <input type="number" min={min} max={max} step={step} required value={Number.isNaN(params[key]) ? '' : params[key]}
              onChange={event => setParams({ ...params, [key]: event.target.valueAsNumber })} />
          </label>)}
        </fieldset>
        <p className="muted">1 基点等于 0.01%，开仓和平仓各计一次。</p>
        <button className="primary" disabled={loading || submitting || running || cooldown > 0}>
          {submitting || running ? '回测运行中…' : cooldown > 0 ? `回测冷却 · ${cooldown} 秒` : '运行滚动回测'}
        </button>
      </form>
      {error && !running && <p role="alert" className="error">{error}</p>}
    </section>
    {loadError && <div className="panel intel-stack"><p className="error" role="alert">{loadError}</p>
      <button onClick={() => { setLoadError(''); setLoading(true); setAttempt(attempt + 1) }}>重新加载回测报告</button>
    </div>}
    {result?.run_id ? <BacktestReport result={result} /> :
      !loadError && <p className="empty">{running || submitting ? '报告会在回测完成后显示。'
        : loading ? '正在读取回测报告…' : result?.plain_diagnosis_zh ?? '还没有历史回测报告。'}</p>}
  </div>
}
