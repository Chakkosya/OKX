type Timestamp = string | number

export function timestampMs(value: Timestamp): number {
  if (typeof value === 'number') return value < 1e12 ? value * 1000 : value
  const stamp = value.trim()
  if (/^\d{10}(\.\d+)?$|^\d{13}$/.test(stamp)) return timestampMs(Number(stamp))
  // Exported display values are already in Beijing time. API timestamps default to UTC.
  if (/^\d{4}\/\d\d\/\d\d \d\d:\d\d:\d\d$/.test(stamp)) return Date.parse(stamp.replaceAll('/', '-').replace(' ', 'T') + '+08:00')
  if (/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?$/.test(stamp)) return Date.parse(stamp.replace(' ', 'T') + 'Z')
  return Date.parse(stamp)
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
