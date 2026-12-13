import type { Direction } from './types'
export { dateTime, timestampMs } from '../time'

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
