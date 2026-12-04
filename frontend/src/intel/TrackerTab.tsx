import { useEffect, useState } from 'react'
import { errorMessage, intelApi } from './api'
import { LineChart } from './Charts'
import { dateTime, directionName, num, pct } from './format'
import type { Timestamp, TrackerPayload } from './types'

export function TrackerTab({ snapshotTimestamp }: { snapshotTimestamp?: Timestamp | null }) {
  const [data, setData] = useState<TrackerPayload | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    void intelApi.tracker(controller.signal).then(payload => {
      if (!controller.signal.aborted) { setData(payload); setError('') }
    }).catch(error => {
      if (!controller.signal.aborted) setError(errorMessage(error))
    })
    return () => controller.abort()
  }, [attempt, snapshotTimestamp])

  if (error) return <div className="panel intel-stack"><p role="alert" className="error">{error}</p>
    <button onClick={() => { setError(''); setAttempt(attempt + 1) }}>重新加载战绩</button></div>
  if (!data) return <p className="notice" role="status">正在读取战绩…</p>

  const { summary, records, equity_curve: curve } = data
  const stats = [
    ['纸面信号', num(summary.total_signals), `24 小时结算 ${summary.settled_24h} 笔 · 72 小时结算 ${summary.settled_72h} 笔`],
    ['24 小时胜率', pct(summary.win_rate_24h), `平均收益 ${pct(summary.avg_return_24h_pct)}`],
    ['72 小时胜率', pct(summary.win_rate_72h), `平均收益 ${pct(summary.avg_return_72h_pct)}`],
    ['避险正确率', pct(summary.avoidance_accuracy_pct), `共记录 ${summary.no_trade_count} 次空仓观望`],
  ]
  return <div className="intel-stack">
    <div className="intel-stat-grid">{stats.map(([label, value, subtitle]) => (
      <div className="stat" key={label}><span>{label}</span><strong>{value}</strong><small>{subtitle}</small></div>
    ))}</div>
    <section className="panel intel-stack">
      <h2>纸面信号累计收益</h2>
      <LineChart label="24 小时与 72 小时累计收益折线图" dates={curve.map(point => dateTime(point.timestamp))}
        series={[
          { label: '24 小时', values: curve.map(point => point.cumulative_24h_pct) },
          { label: '72 小时', values: curve.map(point => point.cumulative_72h_pct) },
        ]} />
    </section>
    <section className="panel intel-stack">
      <h2>信号与避险明细</h2>
      {records.length === 0 ? <p className="empty">完成一次巡检后，会在这里记录信号或空仓决定。</p> :
        <div className="table-wrap"><table className="intel-table">
          <thead><tr><th scope="col">时间</th><th scope="col">事件</th><th scope="col">合约</th>
            <th scope="col">方向</th><th scope="col">参考价</th><th scope="col">24 小时收益</th>
            <th scope="col">72 小时收益</th><th scope="col">避险结果</th></tr></thead>
          <tbody>{records.map(record => {
            const noTrade = record.event_type === 'NO_TRADE'
            return <tr key={record.id}>
              <td>{dateTime(record.timestamp)}</td><td>{noTrade ? '空仓观望' : '信号'}</td><td>{record.symbol || '—'}</td>
              <td>{directionName(record.direction)}</td><td>{num(record.entry_price, 8)}</td>
              <td>{noTrade ? '—' : record.return_24h_pct == null ? '待结算' : pct(record.return_24h_pct)}</td>
              <td>{noTrade ? '—' : record.return_72h_pct == null ? '待结算' : pct(record.return_72h_pct)}</td>
              <td>{noTrade ? record.avoidance_correct == null ? '待结算' : record.avoidance_correct ? '避开了风险' : '未触发风险' : '—'}</td>
            </tr>
          })}</tbody>
        </table></div>}
    </section>
  </div>
}
