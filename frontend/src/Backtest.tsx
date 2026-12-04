import { useEffect, useRef, useState, type FormEvent } from 'react'
import { payload, type Api } from './api'
import { number, type BacktestResult, type Comparison } from './types'

const samplePrices = [
  [100000, 100800, 99200, 100000], [100000, 101300, 98100, 99400],
  [99400, 100500, 97400, 98700], [98700, 99800, 98000, 99600],
  [99600, 101000, 98700, 100500], [100500, 101900, 99900, 101200],
  [101200, 102000, 98200, 99000], [99000, 100200, 97800, 99900],
]
const sample = samplePrices.map(([open, high, low, close], index) => ({
  time: new Date(Date.UTC(2025, 0, 1, index)).toISOString(), open, high, low, close,
}))

function EquityChart({ comparison }: { comparison: Comparison }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const element = canvas.current
    const context = element?.getContext('2d')
    if (!element || !context) return
    const surface = element
    const chart = context
    const initial = Number(comparison.initial_cash)
    const fixed = [initial, ...comparison.fixed.equity.map(point => Number(point.equity_usdt))]
    const adaptive = [initial, ...comparison.adaptive.equity.map(point => Number(point.equity_usdt))]
    let min = initial
    let max = initial
    for (const value of [...fixed, ...adaptive]) {
      min = Math.min(min, value)
      max = Math.max(max, value)
    }
    const pad = (max - min) * 0.08 || 1
    min -= pad
    max += pad

    function draw() {
      const width = surface.clientWidth
      const height = surface.clientHeight
      const ratio = window.devicePixelRatio || 1
      surface.width = width * ratio
      surface.height = height * ratio
      chart.scale(ratio, ratio)
      chart.font = '11px ui-monospace, monospace'
      chart.textBaseline = 'middle'
      const left = 80
      const right = width - 10
      const plotHeight = height - 28
      for (let i = 0; i < 5; i++) {
        const y = 14 + plotHeight * i / 4
        chart.strokeStyle = '#303a33'
        chart.lineWidth = 1
        chart.beginPath()
        chart.moveTo(left, y)
        chart.lineTo(right, y)
        chart.stroke()
        chart.fillStyle = '#a8b6ab'
        chart.fillText(number(String(max - (max - min) * i / 4)), 8, y)
      }
      for (const [values, color] of [[fixed, '#a9f073'], [adaptive, '#71c8ec']] as const) {
        chart.strokeStyle = color
        chart.lineWidth = 2
        chart.beginPath()
        values.forEach((value, index) => {
          const x = left + (right - left) * index / (values.length - 1)
          const y = 14 + plotHeight * (max - value) / (max - min)
          if (index === 0) chart.moveTo(x, y)
          else chart.lineTo(x, y)
        })
        chart.stroke()
      }
    }
    draw()
    const observer = new ResizeObserver(draw)
    observer.observe(surface)
    return () => observer.disconnect()
  }, [comparison])
  return <canvas ref={canvas} className="equity-chart" role="img" aria-label="固定网格与自适应网格账户净值曲线" />
}

const metrics: { title: string; read: (result: BacktestResult) => string }[] = [
  { title: '期末净值 (USDT)', read: result => number(result.final_equity_usdt, 4) },
  { title: '净损益 (USDT)', read: result => number(result.net_pnl_usdt, 4) },
  { title: '最大回撤', read: result => `${number(result.max_drawdown_pct, 4)}%` },
  { title: '成交笔数', read: result => String(result.fills.length) },
  { title: '手续费 (USDT)', read: result => number(result.fees_usdt, 6) },
  { title: '资金费净支出 (USDT)', read: result => number(result.funding_paid_usdt, 6) },
  { title: '滑点成本 (USDT)', read: result => number(result.slippage_cost_usdt, 6) },
  { title: '期末持仓 (BTC)', read: result => number(result.open_position, 8) },
]

export function Backtest({ api }: { api: Api }) {
  const [data, setData] = useState(JSON.stringify(sample, null, 2))
  const [comparison, setComparison] = useState<Comparison>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setComparison(undefined)
    setError('')
    setBusy(true)
    try {
      const candles: unknown = JSON.parse(data)
      if (!Array.isArray(candles)) throw new Error('K 线数据必须是 JSON 数组')
      setComparison(await api<Comparison>('/backtest/compare', payload('POST', {
        candles, evaluation_start: form.get('evaluation_start'), initial_cash: form.get('initial_cash'),
        max_exposure: form.get('max_exposure'), stop_loss_bps: form.get('stop_loss_bps'),
        slippage_bps: form.get('slippage_bps'),
        grid: { levels: form.get('levels'), spacing_bps: form.get('spacing_bps'), order_size: form.get('order_size') },
      })))
    } catch (failure) {
      setError(failure instanceof SyntaxError ? 'K 线 JSON 格式错误' : failure instanceof Error ? failure.message : '回测失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel backtest" id="backtest">
      <div className="section-head"><h2>保守回测</h2><span className="tag">Tick 0.1 · 最小 0.00001 BTC</span><span className="tag">Maker 0.02% · Taker 0.05%</span></div>
      <div className="backtest-layout">
        <form className="backtest-form" onSubmit={run}>
          <label>评估起点（ISO 8601）<input name="evaluation_start" defaultValue={sample[2].time} required /></label>
          <div className="form-grid">
            <label>初始资金 (USDT)<input name="initial_cash" type="number" min="0.01" step="any" defaultValue="20000" required /></label>
            <label>敞口上限 (USDT)<input name="max_exposure" type="number" min="0.01" step="any" defaultValue="10000" required /></label>
            <label>网格层数<input name="levels" type="number" min="1" max="10" defaultValue="3" required /></label>
            <label>网格间距 (bps)<input name="spacing_bps" type="number" min="10" max="500" defaultValue="100" required /></label>
            <label>每格数量 (BTC)<input name="order_size" type="number" min="0.00001" step="any" defaultValue="0.01" required /></label>
            <label>止损距离 (bps)<input name="stop_loss_bps" type="number" min="1" max="9900" defaultValue="200" required /></label>
            <label>止损滑点 (bps)<input name="slippage_bps" type="number" min="0" max="1000" defaultValue="5" required /></label>
          </div>
          <label>K 线数据（JSON）<textarea rows={7} value={data} onChange={event => setData(event.target.value)} required /></label>
          <button className="primary" disabled={busy}>{busy ? '回测中…' : '运行对照'}</button>
          {error && <p role="alert" className="error">{error}</p>}
        </form>
        <div className="backtest-results">
          {comparison ? (
            <>
              <p className="period">{new Date(comparison.evaluation_start).toISOString().slice(0, 16).replace('T', ' ')} 至 {new Date(comparison.evaluation_end).toISOString().slice(0, 16).replace('T', ' ')} UTC</p>
              <EquityChart comparison={comparison} />
              <table>
                <thead><tr><th scope="col">指标</th><th scope="col" className="green">固定网格</th><th scope="col" className="blue">自适应网格</th></tr></thead>
                <tbody>{metrics.map(metric => (
                  <tr key={metric.title}><th scope="row">{metric.title}</th><td>{metric.read(comparison.fixed)}</td><td>{metric.read(comparison.adaptive)}</td></tr>
                ))}</tbody>
              </table>
            </>
          ) : <p className="empty">运行回测后查看净值曲线与策略指标。</p>}
        </div>
      </div>
    </section>
  )
}
