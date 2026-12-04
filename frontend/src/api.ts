export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public retryAfter: string | null,
  ) {
    super(message)
  }
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.body) headers.set('Content-Type', 'application/json')
  const response = await fetch('/api' + path, { ...options, headers, credentials: 'include' })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    const details = data.fields?.map(({ field, message }: { field: string; message: string }) => `${field} ${message}`)
    throw new ApiError(
      response.status,
      details?.length ? details.join(' · ') : data.detail ?? `请求失败（${response.status}）`,
      response.headers.get('Retry-After'),
    )
  }
  return response.status === 204 ? undefined as T : await response.json() as T
}

export type Api = typeof request

export function payload(method: 'POST' | 'PATCH', body: unknown): RequestInit {
  return { method, body: JSON.stringify(body) }
}
