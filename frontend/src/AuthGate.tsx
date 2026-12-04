import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ApiError, payload, request, type Api } from './api'

interface AuthGateProps {
  children: (api: Api, logout: () => Promise<void>) => ReactNode
}

export function AuthGate({ children }: AuthGateProps) {
  const [session, setSession] = useState<object | null>(null)
  const [loading, setLoading] = useState(true)
  const [checking, setChecking] = useState(0)
  const [submitting, setSubmitting] = useState(false)
  const [token, setToken] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    request('/auth/me', { signal: controller.signal })
      .then(() => { if (!controller.signal.aborted) setSession({}) })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted && !(failure instanceof ApiError && failure.status === 401)) {
          setError('暂时无法检查登录状态')
        }
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [checking])

  const api: Api = useCallback(async <T,>(path: string, options?: RequestInit) => {
    try {
      return await request<T>(path, options)
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) {
        setSession(current => current === session ? null : current)
      }
      throw failure
    }
  }, [session])

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSubmitting(true)
    setError('')
    try {
      await request('/auth/login', payload('POST', { token }))
      setToken('')
      setSession({})
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) setError('访问 Token 不正确')
      else if (failure instanceof ApiError && failure.status === 429) {
        setError(failure.retryAfter ? `登录尝试过于频繁，请在 ${failure.retryAfter} 秒后重试` : '登录尝试过于频繁，请稍后重试')
      } else setError('暂时无法登录，请检查后端服务')
    } finally {
      setSubmitting(false)
    }
  }

  async function logout() {
    await api('/auth/logout', { method: 'POST' })
    setError('')
    setSession(null)
  }

  if (loading) return <main className="gate"><p role="status">正在检查会话…</p></main>
  if (session) return children(api, logout)
  return (
    <main className="gate">
      <div className="login-card">
        <span className="brand-symbol" aria-hidden="true">Q</span>
        <h1>OKX 量化控制台</h1>
        <form onSubmit={login}>
          <label htmlFor="access-token">访问 Token</label>
          <input id="access-token" type="password" value={token} onChange={event => setToken(event.target.value)}
            autoComplete="current-password" required />
          {error && <p className="error" role="alert">{error}</p>}
          <button className="primary" type="submit" disabled={submitting}>{submitting ? '登录中…' : '解锁控制台'}</button>
        </form>
        {error === '暂时无法检查登录状态' && (
          <button type="button" onClick={() => { setError(''); setLoading(true); setChecking(value => value + 1) }}>
            重试会话检查
          </button>
        )}
      </div>
    </main>
  )
}
