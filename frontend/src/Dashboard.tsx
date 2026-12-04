import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { payload, type Api } from './api'
import { Backtest } from './Backtest'
import { number, type Account, type Order, type Risk, type Strategy } from './types'

const modeLabel = { paper: '本地 Paper', okx_demo: 'OKX 模拟盘', okx_live: 'OKX 实盘' }
const feedLabel = { connecting: '正在连接', online: '实时连接', offline: '连接已断开' }
const riskFields = [
  ['max_order_notional_usdt', '单笔限额 (USDT)'],
  ['max_total_exposure_usdt', '总敞口上限 (USDT)'],
  ['max_daily_loss_usdt', '日亏损上限 (USDT)'],
] as const

function values(event: FormEvent<HTMLFormElement>) {
  event.preventDefault()
  return Object.fromEntries(new FormData(event.currentTarget))
}

export function Dashboard({ api, logout }: { api: Api; logout: () => Promise<void> }) {
  const [account, setAccount] = useState<Account>()
  const [orders, setOrders] = useState<Order[]>()
  const [strategies, setStrategies] = useState<Strategy[]>()
  const [risk, setRisk] = useState<Risk>()
  const [feed, setFeed] = useState<keyof typeof feedLabel>('connecting')
  const [loadError, setLoadError] = useState('')
  const [feedback, setFeedback] = useState<{ message: string; error: boolean }>()
  const [busy, setBusy] = useState(false)
  const [stopping, setStopping] = useState(false)
  const refreshingRef = useRef(false)
  const pendingRefreshRef = useRef(false)
  const mountedRef = useRef(false)
  const apiRef = useRef(api)
  const tradeDisabled = !account || !risk || risk.kill_switch || risk.daily_halt || risk.cancel_pending

  const refresh = useCallback(async () => {
    if (!mountedRef.current) return
    if (refreshingRef.current) {
      pendingRefreshRef.current = true
      return
    }
    refreshingRef.current = true
    try {
      do {
        pendingRefreshRef.current = false
        const read = apiRef.current
        const [nextAccount, nextOrders, nextStrategies, nextRisk] = await Promise.allSettled([
          read<Account>('/account'), read<Order[]>('/orders'), read<Strategy[]>('/strategies'), read<Risk>('/risk'),
        ])
        if (!mountedRef.current || read !== apiRef.current) continue
        if (nextAccount.status === 'fulfilled') setAccount(nextAccount.value)
        if (nextOrders.status === 'fulfilled') setOrders(nextOrders.value)
        if (nextStrategies.status === 'fulfilled') setStrategies(nextStrategies.value)
        if (nextRisk.status === 'fulfilled') setRisk(nextRisk.value)
        const failure = [nextAccount, nextOrders, nextStrategies, nextRisk].find(result => result.status === 'rejected')
        setLoadError(failure ? (failure.reason instanceof Error ? failure.reason.message : '控制台数据暂不可用') : '')
      } while (mountedRef.current && pendingRefreshRef.current)
    } finally {
      refreshingRef.current = false
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    apiRef.current = api
    let socket: WebSocket
    let timer: number
    let closed = false
    function connect() {
      const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:'
      socket = new WebSocket(`${scheme}//${location.host}/ws/stream`)
      socket.onopen = () => setFeed('online')
      socket.onmessage = () => { void refresh() }
      socket.onclose = () => {
        if (closed) return
        setFeed('offline')
        void refresh()
        timer = window.setTimeout(() => { setFeed('connecting'); connect() }, 2500)
      }
    }
    void refresh()
    connect()
    return () => {
      closed = true
      mountedRef.current = false
      clearTimeout(timer)
      socket.onopen = socket.onmessage = socket.onclose = null
      socket.close()
    }
  }, [api, refresh])

  async function act(operation: () => Promise<unknown>, success: string, refreshAfter = true) {
    setBusy(true)
    setFeedback(undefined)
    try {
      await operation()
      if (success) setFeedback({ message: success, error: false })
    } catch (failure) {
      setFeedback({ message: failure instanceof Error ? failure.message : '操作失败', error: true })
    } finally {
      setBusy(false)
      if (refreshAfter) void refresh()
    }
  }

  function place(event: FormEvent<HTMLFormElement>) {
    const data = values(event)
    void act(() => api('/orders', payload('POST', { ...data, price: data.price || null })), '已提交订单')
  }

  function saveRisk(event: FormEvent<HTMLFormElement>) {
    const data = values(event)
    void act(() => api('/risk', payload('PATCH', data)), '已保存风控限额')
  }

  async function emergencyStop() {
    setStopping(true)
    setFeedback(undefined)
    try {
      const result = await api<{ cancelled: number }>('/risk/emergency-stop', { method: 'POST' })
      setFeedback({ message: `已停机，处理撤单 ${result.cancelled} 笔`, error: false })
    } catch (failure) {
      setFeedback({ message: failure instanceof Error ? failure.message : '紧急全撤请求失败', error: true })
    } finally {
      setStopping(false)
      void refresh()
    }
  }

  return (
    <>
      <header className="topbar">
        <div className="top-inner">
          <div className="brand"><span aria-hidden="true" className="brand-symbol">Q</span><span>OKX 量化控制台</span></div>
          <nav aria-label="控制台导航"><a href="#account">账户</a><a href="#strategies">策略</a><a href="#backtest">回测</a></nav>
          <div className="top-actions">
            <span className={`connection ${feed}`} role="status"><i />{feedLabel[feed]}</span>
            <button disabled={busy} type="button" onClick={() => void act(logout, '', false)}>退出 / 锁定</button>
          </div>
        </div>
      </header>
      <main className="workspace">
        <section id="account" aria-labelledby="account-title">
          <div className="overview-heading">
            <div><h1 id="account-title">账户总览</h1><p>BTC-USDT 现货 · USDT 计价</p></div>
            <div className="mode-group">
              <span className={`mode ${account?.mode === 'okx_live' ? 'live' : ''}`}>{account ? modeLabel[account.mode] : '读取交易模式…'}</span>
              <span className="tag">{account ? `OKX 密钥${account.okx_credentials_configured ? '已配置' : '未配置'}` : '读取密钥状态…'}</span>
            </div>
          </div>
          <div className="stats">
            <div className="stat highlighted"><span>账户净值 · USDT</span><strong>{number(account?.net_equity_usdt)}</strong></div>
            <div className="stat"><span>现金余额 · USDT</span><strong>{number(account?.cash_usdt)}</strong></div>
            <div className="stat"><span>BTC 持仓</span><strong>{number(account ? account.positions[0]?.size ?? '0' : undefined, 8)}</strong>
              {account?.positions[0] && <small>≈ {number(account.positions[0].notional_usdt)} USDT</small>}</div>
            <div className="stat"><span>标记价 · USDT</span><strong>{number(account?.mark_price)}</strong></div>
          </div>
        </section>
        {loadError && <p className="notice error" role="alert">{loadError} <button onClick={() => void refresh()}>刷新</button></p>}
        {feedback && <p className={`notice ${feedback.error ? 'error' : 'green'}`} role={feedback.error ? 'alert' : 'status'}>{feedback.message}</p>}
        <div className="trade-layout">
          <section className="panel">
            <div className="section-head"><h2>手动下单</h2><span className="tag">BTC-USDT</span></div>
            <form onSubmit={place}>
              <div className="form-grid">
                <label>方向<select name="side"><option value="buy">买入</option><option value="sell">卖出</option></select></label>
                <label>数量 (BTC)<input name="size" type="number" min="0.00000001" step="any" defaultValue="0.01" required /></label>
              </div>
              <label>限价 (USDT)<input name="price" type="number" min="0.00000001" step="any" placeholder="留空提交市价单" /></label>
              <button className="primary" disabled={busy || stopping || tradeDisabled}>提交订单</button>
            </form>
            {account?.mode === 'paper' && (
              <form className="paper-controls" onSubmit={event => {
                const data = values(event)
                void act(() => api('/account/paper-mark', payload('POST', data)), '已更新 Paper 行情')
              }}>
                <label>Paper 标记价<input name="price" type="number" min="0.00000001" step="any" placeholder={account.mark_price} required /></label>
                <button disabled={busy}>应用</button>
              </form>
            )}
          </section>
          <section className="panel">
            <div className="section-head"><h2>活动挂单</h2><span className="tag">{orders?.length ?? '—'} 笔</span></div>
            {orders?.length ? (
              <div className="table-wrap"><table>
                <thead><tr><th scope="col">编号</th><th scope="col">方向</th><th scope="col">限价</th><th scope="col">成交 / 数量 (BTC)</th><th scope="col">操作</th></tr></thead>
                <tbody>{orders.map(order => (
                  <tr key={order.id}><td className="mono">{order.id}</td><td className={order.side === 'buy' ? 'green' : 'red'}>{order.side === 'buy' ? '买入' : '卖出'}</td>
                    <td>{number(order.price)}</td><td>{number(order.filled_size, 8)} / {number(order.size, 8)}</td>
                    <td><button disabled={busy} aria-label={`撤单 ${order.id}`}
                      onClick={() => void act(() => api(`/orders/${encodeURIComponent(order.id)}`, { method: 'DELETE' }), '已撤单')}>撤单</button></td></tr>
                ))}</tbody>
              </table></div>
            ) : <p className="empty">{orders ? '暂无活动挂单' : '正在读取挂单…'}</p>}
          </section>
        </div>
        <div className="strategy-layout">
          <section className="panel" id="strategies">
            <div className="section-head"><h2>网格策略</h2></div>
            <div className="strategy-list">
              {strategies?.map(strategy => {
                const isStopAction = strategy.running || strategy.active_orders > 0
                return (
                <article className="strategy" key={strategy.id}>
                  <div className="section-head"><h3>{strategy.name}</h3><span className={`tag ${strategy.running ? 'green' : ''}`}>{strategy.running ? '运行中' : isStopAction ? '待撤单' : '已停止'}</span></div>
                  {strategy.running && <p className="muted">当前间距 {number(strategy.active_spacing_bps)} bps · {strategy.active_orders} 个跟踪订单</p>}
                  <form key={JSON.stringify(strategy.params)} onSubmit={event => {
                    const data = values(event)
                    void act(() => api(`/strategies/${strategy.id}`, payload('PATCH', data)), '已保存策略参数')
                  }}>
                    <fieldset disabled={busy || isStopAction}>
                      <label>网格层数<input name="levels" type="number" min="1" max="10" defaultValue={strategy.params.levels} required /></label>
                      <label>间距 (bps)<input name="spacing_bps" type="number" min="10" max="500" defaultValue={strategy.params.spacing_bps} required /></label>
                      <label>每格 (BTC)<input name="order_size" type="number" min="0.00000001" step="any" defaultValue={strategy.params.order_size} required /></label>
                      <button>保存参数</button>
                    </fieldset>
                    <button type="button" className={isStopAction ? '' : 'primary'} disabled={busy || stopping || (!isStopAction && tradeDisabled)}
                      onClick={() => void act(() => api(`/strategies/${strategy.id}/${isStopAction ? 'stop' : 'start'}`, { method: 'POST' }), '')}>
                      {strategy.running ? '停止策略' : isStopAction ? '重试停止' : '启动策略'}
                    </button>
                  </form>
                  {strategy.message && <p className="error">{strategy.message}</p>}
                </article>
                )
              })}
            </div>
          </section>
          <section className="panel" aria-labelledby="risk-title">
            <div className="section-head"><h2 id="risk-title">风控</h2><span className={`tag ${risk?.kill_switch || risk?.daily_halt ? 'red' : 'green'}`}>{!risk ? '读取中' : risk.daily_halt ? '日亏损熔断' : risk.kill_switch ? '已停机' : '交易开放'}</span></div>
            <p className="risk-pnl">当日损益 <strong className={Number(risk?.daily_pnl_usdt) < 0 ? 'red' : 'green'}>{number(risk?.daily_pnl_usdt)} USDT</strong></p>
            {risk && (
              <form key={riskFields.map(([field]) => risk[field]).join('|')} onSubmit={saveRisk}>
                {riskFields.map(([name, label]) => (
                  <label key={name}>{label}<input name={name} type="number" min="0.00000001" step="any" defaultValue={risk[name]} required /></label>
                ))}
                <button disabled={busy}>保存限额</button>
              </form>
            )}
            <div className="risk-actions">
              <button disabled={busy || stopping || !risk || risk.cancel_pending} aria-pressed={risk?.kill_switch ?? false}
                onClick={() => void act(() => api('/risk', payload('PATCH', { kill_switch: !risk?.kill_switch })), '')}>
                {risk?.kill_switch ? '关闭 Kill Switch' : '开启 Kill Switch'}
              </button>
              <button className="danger" disabled={stopping} onClick={() => void emergencyStop()}>
                {stopping ? '正在全撤…' : '紧急全撤 / 停机'}
              </button>
            </div>
            {risk?.cancel_pending && <p className="error">等待确认撤单</p>}
            {risk?.ai_risk_gate?.enabled && (
              <p className={risk.ai_risk_gate.allow_new_entries ? 'muted' : 'error'}>
                {risk.ai_risk_gate.allow_new_entries
                  ? '情报风控闸门：允许新开仓'
                  : `情报风控闸门暂停新开仓：${risk.ai_risk_gate.halt_reasons?.join('、') || '市场风控暂停新开仓'}`}
              </p>
            )}
          </section>
        </div>
        <Backtest api={api} />
      </main>
    </>
  )
}
