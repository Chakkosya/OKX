type Timestamp = string | number

export function timestampMs(value: Timestamp): number {
  if (typeof value === 'number') return value < 1e12 ? value * 1000 : value
  return Date.parse(value)
}

function formatter(options: Intl.DateTimeFormatOptions) {
  const format = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', hourCycle: 'h23', ...options,
  })
  return (value: Timestamp | null | undefined) => {
    const ms = value == null ? NaN : timestampMs(value)
    return Number.isNaN(ms) ? '—' : format.format(ms)
  }
}

const date = { year: 'numeric', month: '2-digit', day: '2-digit' } as const
const minutes = { hour: '2-digit', minute: '2-digit' } as const
const clock = { ...minutes, second: '2-digit' } as const

export const dateTime = formatter({ ...date, ...minutes })
export const logTime = formatter({ ...date, ...clock })
export const shortTime = formatter({ month: 'numeric', day: 'numeric', ...clock })
export const calendarDate = formatter(date)
export const clockTime = formatter(clock)
