import { useState } from 'react'
import { EtfChart } from './Charts'
import { directionName, num, pct, probability } from './format'
import { calculatePosition } from './positionCalc'
import type { Candidate, DashboardPayload, Direction, UniverseRow } from './types'

function CandidateCard({ candidate, usePrices }: { candidate: Candidate; usePrices: (candidate: Candidate) => void }) {
  const { symbol, direction, calibrated_confidence, reference_price, invalidation, metrics } = candidate
  return <article className="intel-candidate">
    <div className="intel-panel-head">
      <h3>{symbol}</h3>
      <span className={direction === 'LONG' ? 'intel-pill green' : 'intel-pill red'}>{directionName(direction)}</span>
    </div>
    <label>校准置信度 {probability(calibrated_confidence)}
      <progress value={calibrated_confidence} max={1} />
    </label>
    <dl className="intel-values intel-price-pair">
      <div><dt>参考价</dt><dd>{num(reference_price, 8)} USDT</dd></div>
      <div><dt>失效止损位</dt><dd>{num(invalidation.price, 8)} USDT</dd></div>
    </dl>
    <p className="muted">{invalidation.rule_zh}</p>
    <ul className="intel-reasons">{candidate.reasons_zh.map(reason => <li key={reason}>{reason}</li>)}</ul>
    <p className="intel-yellow">{candidate.volatility_advice_zh}</p>
    <dl className="intel-values">
      <div><dt>7 日跑赢 BTC</dt><dd>{pct(metrics.rs_vs_btc_7d)}</dd></div>
      <div><dt>资金费率</dt><dd>{pct(metrics.funding_rate_pct, 4)}</dd></div>
      <div><dt>24 小时持仓变化</dt><dd>{pct(metrics.oi_change_24h_pct)}</dd></div>
      <div><dt>4 小时波动幅度</dt><dd>{pct(metrics.atr_pct_4h)}</dd></div>
      <div><dt>与 BTC 的相关性</dt><dd>{num(metrics.corr_with_btc_7d)}</dd></div>
    </dl>
    <button type="button" onClick={() => usePrices(candidate)}>带入仓位计算器</button>
  </article>
}

const emptyPrices = { entry: '', stop: '', direction: 'LONG' as Direction, target: '', contractSize: '' }
type Prices = typeof emptyPrices

function PositionCalculator({ prices, setPrices, multiplier, symbol }: {
  prices: Prices
  setPrices: (prices: Prices) => void
  multiplier: number
  symbol: string | null
}) {
  const [capital, setCapital] = useState('1000')
  const [risk, setRisk] = useState('1')
  const [leverage, setLeverage] = useState('2')
  const ready = [capital, risk, leverage, prices.entry, prices.stop].every(Boolean)
  const result = ready ? calculatePosition({
    capital: Number(capital), maxLossPct: Number(risk), leverage: Number(leverage),
    entry: Number(prices.entry), stop: Number(prices.stop), direction: prices.direction,
    target: prices.target ? Number(prices.target) : undefined,
    contractSize: prices.contractSize ? Number(prices.contractSize) : undefined,
    exposureMultiplier: multiplier,
  }) : null
  const fields = [
    { label: '总资金（USDT）', value: capital, change: setCapital },
    { label: '单笔最多亏损（%）', value: risk, change: setRisk, max: 100 },
    { label: '入场价', value: prices.entry, change: (entry: string) => setPrices({ ...prices, entry }) },
    { label: '止损价', value: prices.stop, change: (stop: string) => setPrices({ ...prices, stop }) },
    { label: '杠杆倍数', value: leverage, change: setLeverage, min: 1 },
    { label: '目标价（可选）', value: prices.target, change: (target: string) => setPrices({ ...prices, target }) },
    { label: '每张合约面值（可选）', value: prices.contractSize, change: (contractSize: string) => setPrices({ ...prices, contractSize }) },
  ]
  return <section className="panel intel-stack">
    <div className="intel-panel-head">
      <h2>仓位与爆仓计算器</h2>
      <span className="intel-pill">仓位系数 ×{num(multiplier)}</span>
    </div>
    <p className="muted">{symbol ? `已带入 ${symbol} 的参考价和止损位。` : '填入入场价和止损价，算出这笔最多开多大的仓位。'}</p>
    <div className="form-grid">
      {fields.map(field => <label key={field.label}>{field.label}
        <input type="number" inputMode="decimal" min={field.min ?? 0} max={field.max} step="any"
          value={field.value} onChange={event => field.change(event.target.value)} />
      </label>)}
      <label>开仓方向<select value={prices.direction} onChange={event => setPrices({ ...prices, direction: event.target.value as Direction })}>
        <option value="LONG">做多</option><option value="SHORT">做空</option>
      </select></label>
    </div>
    {!result && <p className="muted">每张合约面值可在交易所的合约规格中查到。</p>}
    {result && ('error' in result ? <p role="status" className="error">{result.error}</p> : <>
      <dl className="intel-values intel-position-result">
        <div><dt>建议名义仓位</dt><dd className="green">{num(result.notional)} USDT</dd></div>
        <div><dt>预计占用保证金</dt><dd>{num(result.margin)} USDT</dd></div>
        <div><dt>合约标的数量</dt><dd>{num(result.quantity, 8)}</dd></div>
        <div><dt>可开合约张数</dt><dd>{result.contracts === null ? '填写面值后计算' : num(result.contracts, 0)}</dd></div>
        <div><dt>预计止损金额</dt><dd>{num(result.riskAtStop)} USDT</dd></div>
        <div><dt>预估强平价</dt><dd className="intel-yellow">{result.notional && result.liquidation ? num(result.liquidation, 8) : '—'}</dd></div>
        <div><dt>预估盈亏比</dt><dd>{result.rewardToRisk === null ? '填写目标价后计算' : `${num(result.rewardToRisk)} : 1`}</dd></div>
        <div><dt>盈亏比 2 : 1 的目标价</dt><dd>{num(result.twiceRiskTarget, 8)}</dd></div>
      </dl>
      <p className="muted">强平价按逐仓、维持保证金率 0.5% 估算。实际强平价以交易所的保证金档位和费用为准。</p>
      {result.warnings.map(warning => <p key={warning} className="intel-yellow">{warning}</p>)}
    </>)}
  </section>
}

const sortFields = {
  composite_score: '综合分',
  rs_vs_btc_7d: '7 日超额收益',
  funding_rate_pct: '资金费率',
} as const
type SortField = keyof typeof sortFields

function sortValue(row: UniverseRow, field: SortField) {
  return field === 'composite_score' ? row.composite_score : row.metrics?.[field]
}

function UniverseTable({ rows, selected }: { rows: UniverseRow[]; selected: Set<string> }) {
  const [sort, setSort] = useState<SortField>('composite_score')
  const sorted = [...rows].sort((left, right) => {
    const a = sortValue(left, sort)
    const b = sortValue(right, sort)
    return (b ?? -Infinity) - (a ?? -Infinity) || left.symbol.localeCompare(right.symbol)
  })
  return <section className="panel intel-stack">
    <div className="intel-panel-head">
      <h2>主流永续币池 <small>{rows.length} 个</small></h2>
      <label>按数值从高到低排序<select value={sort} onChange={event => setSort(event.target.value as SortField)}>
        {Object.entries(sortFields).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select></label>
    </div>
    {sorted.length === 0 ? <p className="empty">巡检完成后会显示主流币池。</p> : <div className="table-wrap">
      <table className="intel-table">
        <thead><tr><th scope="col">合约</th><th scope="col">综合分</th><th scope="col">置信度</th>
          <th scope="col">7 日超额收益</th><th scope="col">资金费率</th><th scope="col">筛选结果</th></tr></thead>
        <tbody>{sorted.map(row => <tr key={row.symbol}>
          <th scope="row">{row.symbol}</th><td>{num(row.composite_score)}</td>
          <td>{probability(row.calibrated_confidence)}</td>
          <td>{pct(sortValue(row, 'rs_vs_btc_7d'))}</td><td>{pct(sortValue(row, 'funding_rate_pct'), 4)}</td>
          <td>{selected.has(row.symbol) ? <span className="green">{row.filter_note_zh?.includes('保底') ? row.filter_note_zh : '入选'}</span> : row.filter_note_zh || '—'}</td>
        </tr>)}</tbody>
      </table>
    </div>}
  </section>
}

export function OverviewTab({ dashboard }: { dashboard: DashboardPayload }) {
  const [prices, setPrices] = useState<Prices>(emptyPrices)
  const [symbol, setSymbol] = useState<string | null>(null)
  const { ai_context: context, universe, model_meta: model } = dashboard
  const { global_regime: regime, risk_gate: gate } = context
  const candidates = context.action_bias === 'SIGNAL' ? context.top_candidates : []
  const etf = regime.etf_7d_summary
  function usePrices(candidate: Candidate) {
    setSymbol(candidate.symbol)
    setPrices({ ...emptyPrices, entry: String(candidate.reference_price), stop: String(candidate.invalidation.price), direction: candidate.direction })
  }

  return <div className="intel-stack">
    <div className="intel-columns">
      <div className="intel-stack">
        <section className="panel intel-stack">
          <div className="intel-panel-head"><h2>精选信号</h2><span className="intel-pill">{candidates.length} 个入选</span></div>
          {candidates.length ? <div className="intel-candidates">
            {candidates.map(candidate => <CandidateCard key={candidate.symbol} candidate={candidate} usePrices={usePrices} />)}
          </div> : <div className="intel-watch">
            <h3>当前建议空仓观望</h3>
            {gate.plain_summary_zh !== '当前建议空仓观望' && <p>{gate.plain_summary_zh}</p>}
            {[...gate.halt_reasons, ...gate.caution_reasons].length > 0 && <ul className="intel-reasons">
              {[...gate.halt_reasons, ...gate.caution_reasons].map((reason, index) => <li key={index}>{reason}</li>)}
            </ul>}
          </div>}
          {model.note_zh && <p className="muted">{model.note_zh}{model.sample_size > 0 ? ` · ${model.sample_size} 个样本` : ''}</p>}
        </section>
        <section className="panel intel-stack">
          <div className="intel-panel-head"><h2>近 7 日现货 ETF 净流向</h2><small>百万美元</small></div>
          <p className="muted">{etf.trend_label_zh} · BTC {num(etf.btc_net_flow_musd_7d)} · ETH {num(etf.eth_net_flow_musd_7d)}</p>
          {etf.status === 'degraded' && <p className="intel-yellow">ETF 数据源暂不可用，其他已取得的行情仍可查看。</p>}
          <EtfChart daily={etf.daily} />
        </section>
      </div>
      <PositionCalculator prices={prices} setPrices={setPrices} multiplier={gate.suggested_exposure_multiplier} symbol={symbol} />
    </div>
    <UniverseTable rows={universe} selected={new Set(candidates.map(candidate => candidate.symbol))} />
  </div>
}
