import type {
  AiContext, BacktestParams, BacktestResult, ConfigPatch, DashboardPayload,
  IntelConfig, MacroEventInput, NotifyResult, Preset, TrackerPayload,
} from './types'

export const aiContextPath = '/api/v1/ai-context'
const intelPath = '/api/v1/intel'
export const actionCooldownSeconds = 30

export function remainingCooldown(startedAt: number) {
  return Math.max(0, actionCooldownSeconds - Math.floor((Date.now() - startedAt) / 1000))
}

export class IntelApiError extends Error {
  constructor(message: string, readonly status: number, readonly retryAfter: number | null) {
    super(message)
  }
}

function retrySeconds(header: string | null) {
  if (header === null) return null
  const seconds = Number(header)
  if (Number.isFinite(seconds)) return Math.max(0, Math.ceil(seconds))
  const time = Date.parse(header)
  return Number.isNaN(time) ? null : Math.max(0, Math.ceil((time - Date.now()) / 1000))
}

function detailMessage(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map(issue => issue?.msg).filter(message => typeof message === 'string').join('；')
  }
  if (detail && typeof detail === 'object' && 'message' in detail) return detailMessage(detail.message)
  return ''
}

async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    method,
    signal,
    credentials: 'omit',
    cache: 'no-store',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const payload = response.status === 204 ? null : await response.json().catch(() => undefined)
  if (!response.ok) {
    const detail = detailMessage(payload?.detail)
    const fallback = response.status === 429 ? '操作冷却中'
      : response.status === 409 ? '已有回测正在运行'
        : `情报服务请求失败（HTTP ${response.status}）`
    throw new IntelApiError(detail || fallback, response.status, retrySeconds(response.headers.get('Retry-After')))
  }
  if (payload === undefined) throw new Error('情报服务未返回 JSON 数据，请检查后端是否已启动。')
  return payload as T
}

export function errorMessage(error: unknown): string {
  if (error instanceof IntelApiError && error.status === 429) {
    return `${error.message}，请在 ${error.retryAfter ?? actionCooldownSeconds} 秒后重试。`
  }
  if (error instanceof TypeError) return '无法连接情报服务，请确认后端已启动后重试。'
  return error instanceof Error ? error.message : '操作失败，请重试。'
}

export const intelApi = {
  dashboard: (signal?: AbortSignal) => request<DashboardPayload>(`${intelPath}/dashboard`, 'GET', undefined, signal),
  refresh: () => request<DashboardPayload>(`${intelPath}/refresh`, 'POST'),
  context: (signal?: AbortSignal) => request<AiContext>(aiContextPath, 'GET', undefined, signal),
  tracker: (signal?: AbortSignal) => request<TrackerPayload>(`${intelPath}/tracker`, 'GET', undefined, signal),
  latestBacktest: (signal?: AbortSignal) => request<BacktestResult>(`${intelPath}/backtest/latest`, 'GET', undefined, signal),
  runBacktest: (params: BacktestParams) => request<BacktestResult>(`${intelPath}/backtest`, 'POST', params),
  config: (signal?: AbortSignal) => request<IntelConfig>(`${intelPath}/config`, 'GET', undefined, signal),
  patchConfig: (patch: ConfigPatch) => request<IntelConfig>(`${intelPath}/config`, 'PATCH', patch),
  preset: (preset: Preset) => request<IntelConfig>(`${intelPath}/config/preset/${preset}`, 'POST'),
  addEvent: (event: MacroEventInput) => request<unknown>(`${intelPath}/macro-events`, 'POST', event),
  deleteEvent: (id: string) => request<unknown>(`${intelPath}/macro-events/${encodeURIComponent(id)}`, 'DELETE'),
  testNotification: () => request<NotifyResult>(`${intelPath}/notify/test`, 'POST'),
}
