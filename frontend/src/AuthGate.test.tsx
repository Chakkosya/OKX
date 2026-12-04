import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthGate } from './AuthGate'

function response(status: number, headers?: HeadersInit) {
  const body = status >= 400 ? { detail: 'error' } : { authenticated: true }
  return new Response(JSON.stringify(body), { status, headers })
}

function mockFetch(...responses: Response[]) {
  const fetch = vi.fn<typeof globalThis.fetch>()
  responses.forEach(value => fetch.mockResolvedValueOnce(value))
  vi.stubGlobal('fetch', fetch)
  return fetch
}

function renderGate() {
  render(
    <AuthGate>
      {(api, logout) => (
        <main>
          <h1>账户总览</h1>
          <button onClick={() => void logout().catch(() => {})}>退出 / 锁定</button>
          <button onClick={() => void api('/orders').catch(() => {})}>刷新订单</button>
        </main>
      )}
    </AuthGate>,
  )
  return userEvent.setup()
}

async function login(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText('访问 Token'), 'opaque-test-token')
  await user.click(screen.getByRole('button', { name: '解锁控制台' }))
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('AuthGate', () => {
  it('locks the console when the initial session check returns 401', async () => {
    const fetch = mockFetch(response(401))
    renderGate()
    expect(await screen.findByLabelText('访问 Token')).toHaveAttribute('type', 'password')
    expect(screen.queryByRole('heading', { name: '账户总览' })).not.toBeInTheDocument()
    expect(fetch).toHaveBeenCalledWith('/api/auth/me', expect.objectContaining({ credentials: 'include' }))
  })

  it('opens an existing authenticated session', async () => {
    mockFetch(response(200))
    renderGate()
    expect(await screen.findByRole('heading', { name: '账户总览' })).toBeInTheDocument()
    expect(screen.queryByLabelText('访问 Token')).not.toBeInTheDocument()
  })

  it('logs in by sending the token in the request body', async () => {
    const fetch = mockFetch(response(401), response(200))
    await login(renderGate())
    expect(await screen.findByRole('heading', { name: '账户总览' })).toBeInTheDocument()
    expect(fetch).toHaveBeenLastCalledWith('/api/auth/login', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ token: 'opaque-test-token' }), credentials: 'include',
    }))
    expect(localStorage.length).toBe(0)
    expect(sessionStorage.length).toBe(0)
  })

  it('shows the wrong-token message for a rejected login', async () => {
    mockFetch(response(401), response(401))
    await login(renderGate())
    expect(await screen.findByRole('alert')).toHaveTextContent('访问 Token 不正确')
    expect(screen.queryByRole('heading', { name: '账户总览' })).not.toBeInTheDocument()
  })

  it('shows Retry-After when login is throttled', async () => {
    mockFetch(response(401), response(429, { 'Retry-After': '27' }))
    await login(renderGate())
    expect(await screen.findByRole('alert')).toHaveTextContent('27 秒后重试')
    expect(screen.queryByRole('heading', { name: '账户总览' })).not.toBeInTheDocument()
  })

  it('posts logout and locks the console', async () => {
    const fetch = mockFetch(response(200), response(200))
    const user = renderGate()
    await user.click(await screen.findByRole('button', { name: '退出 / 锁定' }))
    expect(await screen.findByLabelText('访问 Token')).toBeInTheDocument()
    expect(fetch).toHaveBeenLastCalledWith('/api/auth/logout', expect.objectContaining({ method: 'POST', credentials: 'include' }))
  })

  it('locks when a business request returns 401', async () => {
    const fetch = mockFetch(response(200), response(401))
    const user = renderGate()
    await user.click(await screen.findByRole('button', { name: '刷新订单' }))
    await waitFor(() => expect(screen.queryByRole('heading', { name: '账户总览' })).not.toBeInTheDocument())
    expect(await screen.findByLabelText('访问 Token')).toBeInTheDocument()
    expect(fetch).toHaveBeenLastCalledWith('/api/orders', expect.objectContaining({ credentials: 'include' }))
  })
})
