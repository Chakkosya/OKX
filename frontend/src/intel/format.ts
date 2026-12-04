import type { Direction, Timestamp } from './types'

const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})

export function timestampMs(value: Timestamp): number {
  if (typeof value === 'number') return value < 1e12 ? value * 1000 : value
  return Date.parse(value)
}

export function dateTime(value: Timestamp | null | undefined): string {
  const time = value == null ? NaN : timestampMs(value)
  return Number.isNaN(time) ? '—' : dateFormat.format(time)
}

export function num(value: number | null | undefined, digits = 2): string {
  return value == null ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: digits })
}

export function pct(value: number | null | undefined, digits = 2): string {
  return value == null ? '—' : `${num(value, digits)}%`
}

export function probability(value: number | null | undefined): string {
  return value == null ? '—' : pct(value * 100, 1)
}

export function directionName(value: Direction | null | undefined): string {
  return value === 'LONG' ? '做多' : value === 'SHORT' ? '做空' : '—'
}
