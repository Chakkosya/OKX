import { num, pct } from './format'
import type { EtfSummary } from './types'

const width = 560
const height = 184
const left = 57
const right = 542
const top = 16
const bottom = 149
const colors = ['#a9f073', '#71c8ec']

interface LineSeries {
  label: string
  values: (number | null)[]
}

function ChartKey({ labels }: { labels: string[] }) {
  return <div className="intel-chart-key">{labels.map((label, index) => (
    <span key={label}><i style={{ background: colors[index] }} />{label}</span>
  ))}</div>
}

export function LineChart({ label, series, dates, unit = '%' }: {
  label: string
  series: LineSeries[]
  dates: string[]
  unit?: '%' | ''
}) {
  const values = series.flatMap(line => line.values.filter(value => value !== null))
  if (!values.length) return <p className="empty">暂无曲线数据</p>
  const min = Math.min(...values)
  const max = Math.max(...values)
  const margin = min === max ? Math.max(Math.abs(min) * .02, .01) : (max - min) * .08
  const low = min - margin
  const high = max + margin
  const x = (index: number) => dates.length === 1 ? (left + right) / 2 : left + index * (right - left) / (dates.length - 1)
  const y = (value: number) => bottom - (value - low) * (bottom - top) / (high - low)
  const ticks = [high, (high + low) / 2, low]
  return <div>
    <svg className="intel-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label}>
      {ticks.map(tick => <g key={tick}>
        <line x1={left} x2={right} y1={y(tick)} y2={y(tick)} className="intel-chart-grid" />
        <text x={left - 7} y={y(tick) + 4} textAnchor="end">{unit === '%' ? pct(tick, 1) : num(tick)}</text>
      </g>)}
      {series.map((line, index) => {
        const points = line.values.flatMap((value, position) => value === null ? [] : [{ x: x(position), y: y(value) }])
        return points.length === 1
          ? <circle key={line.label} cx={points[0].x} cy={points[0].y} r="4" fill={colors[index]} />
          : <polyline key={line.label} points={points.map(point => `${point.x},${point.y}`).join(' ')}
              stroke={colors[index]} strokeWidth="2.5" strokeLinejoin="round" fill="none" />
      })}
      <text x={left} y={bottom + 22}>{dates[0]}</text>
      {dates.length > 1 && <text x={right} y={bottom + 22} textAnchor="end">{dates.at(-1)}</text>}
    </svg>
    <ChartKey labels={series.map(line => line.label)} />
  </div>
}

export function EtfChart({ daily }: { daily: EtfSummary['daily'] }) {
  const values = daily.flatMap(day => [day.btc_musd, day.eth_musd]).filter(value => value !== null)
  if (!values.length) return <p className="empty">暂无 ETF 日流向数据</p>
  const min = Math.min(0, ...values)
  const max = Math.max(0, ...values)
  const pad = Math.max((max - min) * .1, 1)
  const y = (value: number) => bottom - (value - min + pad) * (bottom - top) / (max - min + 2 * pad)
  const step = (right - left) / daily.length
  const barWidth = Math.min(24, step * .3)
  return <div>
    <svg className="intel-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="BTC 和 ETH ETF 每日净流向，单位百万美元">
      {[...(max > 0 ? [max] : []), 0, ...(min < 0 ? [min] : [])].map(tick => <g key={tick}>
        <line x1={left} x2={right} y1={y(tick)} y2={y(tick)} className="intel-chart-grid" />
        <text x={left - 7} y={y(tick) + 4} textAnchor="end">{num(tick, 1)}</text>
      </g>)}
      {daily.map(({ date, btc_musd, eth_musd }, index) => {
        const center = left + step * (index + .5)
        return <g key={date}>
          {[btc_musd, eth_musd].map((value, series) => value === null ? null
            : <rect key={series} x={center + (series === 0 ? -barWidth - 2 : 2)} y={Math.min(y(0), y(value))}
                width={barWidth} height={Math.max(1, Math.abs(y(0) - y(value)))} fill={colors[series]} rx="2">
                <title>{date} · {series === 0 ? 'BTC' : 'ETH'} · {num(value)} 百万美元</title>
              </rect>)}
          <text x={center} y={bottom + 20} textAnchor="middle">{date.slice(5) || date}</text>
        </g>
      })}
    </svg>
    <ChartKey labels={['BTC', 'ETH']} />
  </div>
}
