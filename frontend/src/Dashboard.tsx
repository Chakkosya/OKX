import { useCallback, useEffect, useRef, useState } from 'react'
import { logTime, shortTime } from './time'
import { MarketOverview } from './MarketOverview'
import { Hint } from './TradingGuide'
import { CustodyMonitor } from './CustodyMonitor'
import { AiAssistantPanel, DecisionLog } from './AiAssistantPanel'
import { payload, type Api } from './api'
import { IntegrationsPanel } from './IntegrationsPanel'
import { coin, contractQuantity, direction, modes, number, percent, tone, type Account, type Decision, type Monitor, type Journal, type Plan } from './types'

function BeijingClock({ serverTime }: {serverTime?: number}) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const offset = serverTime ? serverTime * 1000 - Date.now() : 0
    const tick = () => setNow(Date.now() + offset)
    tick()
    const timer = window.setInterval(tick, 1000)
    return () => window.clearInterval(timer)
  }, [serverTime])
  return <small className="beijing-clock">北京时间 <time>{logTime(now)}</time></small>
}

function Curve({ journal }: {journal: Journal}) {
  const points = journal.curve
  const values = points.map(p => Number(p.equity))
  const lo = Math.min(...values), hi = Math.max(...values)
  const coords = values.map((v, i) => [i * 600 / Math.max(1, values.length - 1), hi === lo ? 58 : 108 - 100 * (v - lo) / (hi - lo)])
  const path = coords.map(([x,y],i) => (i ? 'L' : 'M') + x + ' ' + y).join(' ')
  return <div className="curve">
    <div className="section-head"><strong>净值曲线</strong><small>USDT · {number(lo)} – {number(hi)}</small></div>
    <svg viewBox="0 0 600 120" preserveAspectRatio="none" role="img" aria-label="账户净值曲线">
      <defs><linearGradient id="growth" x1="0" x2="0" y1="0" y2="1"><stop stopColor="currentColor" stopOpacity=".24"/><stop offset="1" stopColor="currentColor" stopOpacity="0"/></linearGradient></defs>
      {[10,58,108].map(y => <path key={y} stroke="var(--border)" strokeDasharray="4 5" d={'M0 '+y+' H600'}/>)}
      <path d={path+' L600 120 H0 Z'} fill="url(#growth)"/>
      <path d={path} fill="none" stroke="currentColor" strokeWidth="2.2" vectorEffect="non-scaling-stroke"/>
    </svg>
    <div className="section-head"><small>胜率 {percent(journal.win_rate)}</small><small>盈亏比<Hint term="盈亏比"/> {number(journal.payoff_ratio)}</small><small>最大回撤 {number(journal.max_drawdown_pct)}%</small></div>
  </div>
}

export function Dashboard({ api, logout }: { api: Api; logout: () => Promise<void> }) {
  const [tab,setTab] = useState<'home'|'logs'|'settings'>('home')
  const [account, setAccount] = useState<Account>()
  const [journal, setJournal] = useState<Journal>()
  const [plans, setPlans] = useState<Plan[]>([])
  const [history, setHistory] = useState<Decision[]>([])
  const [monitor, setMonitor] = useState<Monitor>()
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [online, setOnline] = useState(false)
  const [busy, setBusy] = useState(false)
  const [control, setControl] = useState<Account['control']>()
  const [closing, setClosing] = useState(false)
  const [dirty,setDirty] = useState(false)
  const refreshNow = useRef<() => Promise<void>>(async () => {})
  const refresh = useCallback(() => refreshNow.current(), [])

  function leaveSettings() {
    if (dirty && !window.confirm('设置中还有未保存的修改，确定放弃并离开？')) return false
    setDirty(false)
    return true
  }

  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload',warn)
    return () => window.removeEventListener('beforeunload',warn)
  }, [dirty])

  useEffect(() => {
    let socket: WebSocket, retry: number
    let closed = false, quotes = false, details = false
    let lastFull = 0, lastRequest = 0
    let inFlight: Promise<void> | undefined

    async function load(full: boolean) {
      lastRequest = Date.now()
      quotes = false
      const calls: Promise<void>[] = [
        api<Account>('/account').then(a => {
          if (!closed) { setAccount(a); setControl(a.control) }
        }).catch(async failure => {
          const status = await api<{control:Account['control']}>('/control/status')
          if (!closed) setControl(status.control)
          throw failure
        })
      ]
      if (full) {
        details = false
        lastFull = lastRequest
        calls.push(
          api<Journal>('/journal').then(j => { if (!closed) setJournal(j) }),
          api<Plan[]>('/ai/plans').then(p => { if (!closed) setPlans(p) }),
          api<Decision[]>('/ai/history').then(h => { if (!closed) setHistory(h) }),
          api<Monitor>('/ai/monitor').then(m => { if (!closed) setMonitor(m) }),
        )
      }
      const failure = (await Promise.allSettled(calls)).find(r => r.status === 'rejected')
      if (!closed && (failure || full)) setError(failure ? failure.reason.message : '')
    }

    function start(full: boolean) {
      inFlight = load(full).finally(() => { inFlight = undefined })
      return inFlight
    }
    refreshNow.current = async () => {
      if (inFlight) await inFlight
      if (!closed) await (inFlight ?? start(true))
    }
    void start(true)
    function connect() {
      socket = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/stream')
      socket.onopen = () => { if (!closed) setOnline(true) }
      socket.onmessage = event => {
        if (event.data && JSON.parse(event.data).type === 'update') details = true
        else quotes = true
      }
      socket.onclose = () => {
        if (!closed) { setOnline(false); retry = window.setTimeout(connect, 3000) }
      }
    }
    connect()
    // Preserve changes arriving during a slow read. Only user actions bypass the cadence.
    const poll = window.setInterval(() => {
      if (inFlight || Date.now() - lastRequest < 900) return
      const full = details || Date.now() - lastFull >= (socket.readyState === 1 ? 15000 : 5000)
      if (full || quotes) void start(full)
    }, 1000)
    return () => { closed = true; clearTimeout(retry); clearInterval(poll); socket.close() }
  }, [api])

  const stopping = closing || control === 'STOP_CLOSING'
  const stopped = control === 'STOPPED'
  const paused = control === 'PAUSED'
  async function act(path: string, body: object = {}) {
    const stop = path === '/control/stop-and-close'
    if (path.startsWith('/control/exit/') && !window.confirm('确认仅退出 '+path.split('/').pop()+' 的全部仓位？')) return
    if (stop && !window.confirm('确认停止交易并一键全平？将撤销当前通道所有合约挂单，平掉全部逐仓合约，包括外部持仓。')) return
    if (stop) setClosing(true)
    setBusy(true); setMessage('')
    try {
      const result = await api<{results?: {instrument:string;detail:string}[]}>(path, payload('POST', body))
      if (result.results) setMessage(result.results.map(r => coin(r.instrument)+' · '+r.detail).join('　') || '当前没有可保护的仓位')
      await refresh()
    } catch (e) {
      setMessage((e as Error).message)
      void refresh()
    }
    finally { setBusy(false); setClosing(false) }
  }
  const risk = account?.risk
  const cooling = risk && risk.cooldown_until * 1000 > Date.now()
  const state = stopping ? '正在确认全平…' : stopped ? '已安全全平并停机' : paused ?
    risk?.profit_halt ? '日内利润回撤保护' : risk?.daily_halt ? '日亏损熔断' : risk?.weekly_halt ? '7 日回撤熔断' : (risk?.loss_streak ?? 0) >= 3 ? '连续止损暂停托管' : '已暂停新开仓' :
    cooling ? '连亏冷静期 · 至 ' + shortTime(risk.cooldown_until) :
    !account ? '等待账户数据' :
    account?.auto ? '全自动托管中' : account?.ai_execution_mode === 'auto' ? '自动唤醒未运行' : '审批模式'
  return <>
    <header className="topbar"><div className="top-inner">
      <div className="brand"><span className="brand-symbol">Q</span> OKX 量化托管</div>
      <nav className="console-tabs" aria-label="控制台导航">
        <button aria-pressed={tab==='home'} onClick={() => leaveSettings() && setTab('home')}>收益与 AI 托管</button>
        <button aria-pressed={tab==='logs'} onClick={() => leaveSettings() && setTab('logs')}>托管日志</button>
        <button aria-pressed={tab==='settings'} onClick={() => setTab('settings')}>接入与风控设置</button>
        <a href="/intel.html" target="_blank" rel="noopener">市场情报 ↗</a>
      </nav>
      <div className="top-actions"><BeijingClock serverTime={monitor?.server_time}/><span className={'connection '+(online ? 'online' : 'offline')}><i/>{online ? '实时连接' : '重新连接中'}</span>
        <button onClick={() => { if (leaveSettings()) void logout().catch(e => setError(e.message)) }}>退出 / 锁定</button></div>
    </div></header>
    <main className="workspace console">
      {error && <div className="notice error" role="alert">{error} <button onClick={refresh}>刷新</button></div>}
      {tab==='logs' ? <DecisionLog api={api} revision={[control,account?.mode,history[0]?.audit_id,journal?.trades[0]?.closed_at,journal?.trades[0]?.net_pnl_usdt,journal?.trades.map(t=>[t.lesson?.verdict,t.lesson?.source].join()).join(),...plans.map(p=>p.status+p.stop+p.tp1_filled)].join('/')}/> :
       tab==='settings' ? <IntegrationsPanel api={api} onRefresh={refresh} onDirtyChange={setDirty}/> : <>
        <section className="panel portfolio">
          <div className="section-head">
            <div className="mode-group"><span className={'mode '+(account?.mode === 'okx_live' ? 'live':'')}>{account ? modes[account.mode] : '读取中'}</span>
              <small>USDT 永续 · 逐仓 · 北京时间（UTC+8）</small></div>
            <small>{account?.feed === 'rest' ? 'REST 备用行情' : account?.feed === 'ws' ? 'WebSocket 行情' : account?.feed === 'paper' ? '本地行情' : '等待行情'}</small>
          </div>
          <div className="balance-grid">
            <div><small>账户总净值 · USDT</small><h1>{number(account?.net_equity_usdt)}</h1>
              <div className="metrics">{[
                ['累计净收益', journal?.total_pnl_usdt, journal?.total_pct],
                ['交易日收益（08:00 起）', journal?.daily_pnl_usdt, journal?.daily_pct],
                ['净浮盈亏', account?.net_open_usdt],
              ].map(([label,value,pct]) => <div key={label}><small>{label}</small>
                <strong className={tone(value)}>{number(value)}</strong>{pct != null && <small>{number(pct)}%</small>}</div>)}</div>
            </div>
            {journal && <Curve journal={journal}/>}
          </div>
          <div className="holding-head"><h2>当前持仓 <small>{account?.positions.length ?? '—'}</small></h2>
            {account?.mode === 'paper' && <details><summary>模拟币种标记价</summary>
              <form className="inline-form" onSubmit={e => {
                e.preventDefault()
                const data = new FormData(e.currentTarget)
                void act('/account/paper-mark', { instrument: String(data.get('instrument')).trim().toUpperCase(), price: data.get('price') })
              }}><input name="instrument" aria-label="合约" required placeholder="SOL-USDT-SWAP"/>
                <input name="price" aria-label="标记价" type="number" step="any" min="0" required placeholder="标记价"/>
                <button disabled={busy}>应用</button></form></details>}
          </div>
          <div className="holdings">{account?.positions.map(p => <article className="inset" key={p.instrument}>
            <div className="section-head"><h3>{coin(p.instrument)}　<span className={p.side === 'long' ? 'green' : 'red'}>{direction(p.side)} {p.leverage}×</span> <small>{contractQuantity(p.instrument, p.contracts, p.base_size)}</small></h3>
              {p.breakeven_protected && <span className="mode">已保本保护</span>}
              <button disabled={busy || stopping} onClick={() => act('/control/breakeven', { instrument:p.instrument })}>移至保本</button><Hint term="保本止损"/>
              <button className="exit-one" disabled={busy || stopping || monitor?.exits?.includes(p.instrument)} onClick={() => act('/control/exit/'+p.instrument)}>
                {monitor?.exits?.includes(p.instrument) ? '退出确认中' : '单币退出'}</button></div>
            <div className="metrics">
              <div><small>已占用保证金</small><strong>{number(p.margin_usdt, 4)} USDT</strong></div>
              {[['开仓均价', p.entry_price], ['标记价',p.mark_price], ['浮盈亏',p.unrealized_pnl_usdt],
              ['生效止损',p.effective_stop_loss], ['预估强平',p.liquidation_price]].map(([k,v]) =>
              <div key={k}><small>{k}</small><strong className={k === '浮盈亏' ? tone(v) : ''}>{number(v, 10)}</strong></div>)}</div>
          </article>)}</div>
          {account && !account.positions.length && <p className="empty">当前空仓观望</p>}
        </section>
        <section className="panel safety" aria-label="全局保护">
          <div className="section-head"><h2 role="status">{state}</h2><div className="mode-group">
            {control === 'RUNNING' && <button disabled={busy || stopping} onClick={() => act('/control/pause')}>暂停新开仓</button>}
            {stopped || paused ? <button className="primary" disabled={busy || risk?.daily_halt || risk?.profit_halt} onClick={() => act('/control/resume')}>恢复 AI 托管</button> : null}
            <button className="protect" disabled={busy || stopping || !account?.positions.length} onClick={() => act('/control/breakeven')}>一键全仓保本（浮盈锁成本价）</button>
            <button className="danger" disabled={stopping} onClick={() => act('/control/stop-and-close')}>停止交易并一键全平</button>
          </div></div>
          <CustodyMonitor data={monitor} account={account} decisions={history} plans={plans}/>
          {account?.warning && <p className="error" role="alert">{account.warning}</p>}
          {message && <p role="status">{message}</p>}
        </section>
        <MarketOverview api={api} account={account} monitor={monitor} refresh={refresh} openSettings={() => setTab('settings')}/>
        <AiAssistantPanel api={api} account={account} latest={history[0]} plans={plans} journal={journal} refresh={refresh}
          monitor={monitor} openSettings={() => setTab('settings')} disabled={!!(stopping || stopped || paused || cooling)}/>
      </>}
    </main>
  </>
}
