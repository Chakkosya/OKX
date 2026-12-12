import { Attribution } from './CustodyMonitor'
import { useEffect, useState } from 'react'
import { payload, type Api } from './api'
import { coin, direction, number, percent, tone, type Account, type Decision, type Journal, type Monitor, type Plan } from './types'

const phases: Record<string,string> = {
  PENDING_APPROVAL: '待审批', ARMED: '监控中', ACTIVE: '已触发', PARTIAL_TP: '已分批止盈',
}
const reasons: Record<string,string> = {review_exit:'复评退出', manual_exit:'单币退出', hard_stop_loss:'硬止损', breakeven:'保本离场', stop_and_close:'全平停机',
  intel_risk_exit:'情报风控退出', external_close:'外部平仓', trailing_stop:'移动止盈', time_stop:'超时退出',
  take_profit_final:'目标止盈', liquidation:'强平'}
const toolNames: Record<string,string> = { compare_candidates:'全市场对比', simulate_trade_plan:'压力测试',
  replay_similar_regime:'同类行情回放', optimize_risk_grid:'风险参数优化' }
const engine = (value: string) => value === 'modal' ? 'Modal' : '本地降级'

function Budget({ data: b }: {data: Plan['budget_preview']}) {
  return <div className="inset"><h3>买前预算 · {coin(b.instrument)} {direction(b.direction)} {b.leverage}×</h3>
    <div className="metrics">
      <div><small>张数</small><strong>{b.contracts}</strong></div>
      <div><small>保证金</small><strong>{number(b.margin_usdt)}</strong></div>
      <div><small>最大亏损</small><strong>{number(b.max_loss_usdt)}</strong></div>
      <div><small>净盈亏比</small><strong>{number(b.net_rr)}</strong></div>
      <div><small>预估强平</small><strong>{number(b.liquidation_price, 10)}</strong></div>
    </div></div>
}

function Report({ decision: d, expanded=false }: {decision: Decision;expanded?:boolean}) {
  const a = d.analysis, stress = d.stress, replay = d.replay, facts = d.evidence
  return <article className="report">
    {!expanded && <div className="section-head"><h3 className={d.downgraded ? 'red' : ''}>{d.action === 'hold' ? '观望 · ' : ''}{d.summary}</h3>
      <small>{new Date(d.created_at).toLocaleString()}</small></div>}
    <p className="muted">{d.source==='review' ? '持仓复评' : d.source==='automatic' ? '自动唤醒' : d.source==='manual' ? '主动扫描' : '历史记录'}
      {d.instruction && ' · '+d.instruction}　{d.model_called===false?'规则判断 · 未调用模型':(d.model || d.provider || '')}
      {d.model_called && ' · 思维强度 '+(d.reasoning_effort==='auto'?'默认':d.reasoning_effort)}
      {d.failover && ' · 已使用备用模型'}　{d.latency_ms!=null && number(d.latency_ms/1000)+' 秒'}</p>
    {d.failure_at && <p className="yellow">异常位置　{d.failure_at}</p>}
    {d.failover_reason && <p className="yellow">切换备用原因　{d.failover_reason}</p>}
    {d.timeout_budget && <small>整轮上限 {d.timeout_budget.total} 秒 · 主模型单次 {d.timeout_budget.primary} 秒
      {d.timeout_budget.backup > 0 && ' · 备用单次 '+d.timeout_budget.backup+' 秒'}
      {d.source !== 'review' && ' · 压测或回放每次 '+d.timeout_budget.tool+' 秒'}
      {d.timeout_budget.rounds > 0 && ' · 评审 '+d.timeout_budget.rounds+' 轮，每人单次 '+d.timeout_budget.voters.join(' / ')+' 秒'}</small>}
    {facts && <div className="evidence">
      <div className="section-head"><strong>当时的市场与筛选依据</strong><small>{facts.timestamp ? new Date(facts.timestamp).toLocaleString():'暂无快照'}</small></div>
      <p>扫描 {facts.scanned ?? '—'}　观察 {facts.universe}　精选 {facts.qualified}　门槛 {percent(facts.threshold)}</p>
      <p>{facts.market_diagnosis}</p>
      {facts.news.map((n,i)=><div className="news-evidence" key={i}>
        <strong>{n.title}</strong><br/><small>{n.source} · {new Date(n.published_at).toLocaleString()}　{n.matched_keywords?.join(' / ')}</small>
      </div>)}
      {Object.entries(facts.candidate_comparison).map(([symbol,detail])=>
        <div key={symbol} className="score-line"><strong>{coin(symbol)}</strong><span>{detail}</span></div>)}
      {facts.remaining_blocks.length>0 && <small>未通过的条件　{facts.remaining_blocks.join(' · ')}</small>}
      {facts.degraded.length>0 && <p className="yellow">数据源降级　{facts.degraded.join(' · ')}</p>}
    </div>}
    {a.market_diagnosis && <h3>模型判断</h3>}
    {a.market_diagnosis && <p>{a.market_diagnosis}</p>}
    {a.candidate_comparison && <div className="holdings">{Object.entries(a.candidate_comparison).map(([s,reason]) =>
      <div className="inset" key={s}><strong className={s === d.budget_preview?.instrument ? 'green' : ''}>{coin(s)}</strong><p>{reason}</p></div>)}</div>}
    {a.bull_case && <details><summary>多空依据与关键价位</summary>
      <p>多头　{a.bull_case}</p><p>空头　{a.bear_case}</p><p>关键位　{a.key_levels}</p></details>}
    {d.tools.length > 0 && <div className="tool-trace">{d.tools.map(({tool,args,result}, i) =>
      <span className="tag" key={i}>{i+1}　{toolNames[tool]} {args.instrument && coin(args.instrument)}
        {Array.isArray(result) ? ' · '+result.map(r => coin(r.symbol)+' '+number(r.score)).join(' / ') :
          result.expected_value_usdt != null ? ' · '+engine(result.engine)+' 参考 EV '+number(result.expected_value_usdt) + (result.rejected ? ' · '+result.rejected : result.unit_ev ? ' · 单位风险收益 '+number(result.unit_ev) : '') : ''}</span>)}</div>}
    {a.tool_verification_summary && <p>{a.tool_verification_summary}</p>}
    {d.budget_preview && <Budget data={d.budget_preview}/>}
    <div className="holdings">{stress && <div className="inset"><h3>压力测试 · {engine(stress.engine)}</h3>
      {stress.fallback_reason && <p className="yellow">{stress.fallback_reason}</p>}
      {stress.notional_usdt && <small>测算名义金额 {number(stress.notional_usdt)} USDT · {stress.paths} 条路径</small>}
      <p>净期望 {number(stress.expected_value_usdt)} USDT　99% CVaR {number(stress.cvar_99_usdt)} USDT</p>
      {stress.fill_prob != null && <p>入场 {percent(stress.fill_prob)}　部分成交 {percent(stress.partial_fill_prob)}</p>}
      <small>扫损 {percent(stress.hit_sl_prob)}　反转 {percent(stress.stop_reversal_prob)}　TP1 {percent(stress.tp1_prob)}　强平 {percent(stress.tail_liquidation_prob)}</small>
    </div>}
    {replay && <div className="inset"><h3>同类行情回放 · {engine(replay.engine)}</h3>
      {replay.fallback_reason && <p className="yellow">{replay.fallback_reason}</p>}
      {replay.sample_size ? <><p>{replay.sample_size} 笔 · 胜率 {percent(replay.win_rate)} · 盈亏比 {number(replay.payoff_ratio)}</p>
        <small>最大回撤 {number(replay.max_drawdown_pct)}%　同币 {replay.own_samples ?? '—'} 笔　含 15 分钟数据 {replay.samples_15m ?? 0} 笔</small>
        {!!replay.windows?.length && <details><summary>滚动样本外验证 · {replay.windows.length} 窗</summary>
          {replay.windows.map(w => <p key={w.start}>{new Date(w.start*1000).toLocaleDateString()}　训练 {w.train} 笔 {percent(Number(w.train_mean))}　样本外 {w.test} 笔 {percent(Number(w.test_mean))}</p>)}</details>}</> : <p>暂无同类行情样本</p>}</div>}</div>
    {d.independent && <details><summary>独立初审</summary>{d.independent.map((v,i) => <p key={i}>{v.role} · {v.model}　{v.reason}</p>)}</details>}
    {d.votes.length > 0 && <div className="tool-trace"><strong>投票表决</strong>{d.votes.map((v,i) =>
      <span className={v.approve ? 'green' : 'red'} key={i}>{v.role} {v.model}{v.effort && v.effort!=='auto'?' · '+v.effort:''} · {v.approve ? '同意' : '反对'}　{v.reason}</span>)}</div>}
    {!!d.events?.length && <div className="audit-events"><h3>执行过程</h3>{d.events.map((event,i) =>
      <p key={i}><small>{new Date(event.at*1000).toLocaleString()}</small>　{event.detail}</p>)}</div>}
    {d.cancel_reason && <p>撤单原因　{d.cancel_reason}</p>}
    {d.trade && <div className="inset"><h3>交易复盘 · {coin(d.trade.instrument)} {direction(d.trade.direction)}</h3>
      <p>{d.trade.strategy_type} · {reasons[d.trade.exit_reason] || d.trade.exit_reason}　{new Date(d.trade.closed_at*1000).toLocaleString()}</p>
      <p>入场 {d.trade.entry_price}　离场 {d.trade.exit_price || '待确认'}　预期净收益 {number(d.trade.stress.expected_value_usdt)} USDT</p>
      <p>手续费 {number(d.trade.fees_usdt,4)}　资金费 {number(d.trade.funding_usdt,4)}　实际净损益 <strong className={tone(d.trade.net_pnl_usdt)}>{d.trade.net_pnl_usdt==null?'待结算':number(d.trade.net_pnl_usdt)+' USDT'}</strong>
        {d.trade.stop_reversal && ' · 扫损后反转'}</p>
    </div>}
    {d.audit_id && <small className="record-id">记录编号 {d.audit_id} {d.proposal_id && ' · 剧本 '+d.proposal_id}</small>}
  </article>
}

const recordLabels:Record<string,string> = {hold:'观望',create_trade_plan:'创建剧本',reduce:'减仓',exit:'退出',tighten:'收紧止损',breakeven:'移至保本',trail:'移动止盈'}
const logFilters = [['all','全部'],['automatic','自动唤醒'],['manual','主动扫描'],['review','持仓复评'],['closed','已平仓复盘'],['errors','异常与拦截']]

export function DecisionLog({api,revision}:{api:Api;revision:string}) {
  const [filter,setFilter]=useState('all')
  const [query,setQuery]=useState('')
  const [offset,setOffset]=useState(0)
  const [seq,setSeq]=useState(0)
  const [page,setPage]=useState<{items:Decision[];total:number}>()
  const [error,setError]=useState('')
  useEffect(()=>{
    let active=true
    const params = new URLSearchParams({kind:filter,q:query,offset:String(offset)})
    const timer=window.setTimeout(()=>{
      api<{items:Decision[];total:number}>('/ai/logs?'+params).then(data=>{
        if(active){setPage(data);setError('')}
      }).catch((e:Error)=>{if(active)setError(e.message)})
    },query?220:0)
    return ()=>{active=false;window.clearTimeout(timer)}
  },[api,query,offset,filter,seq,revision])
  return <section className="panel decision-log">
    <div className="section-head"><h2>决策依据与交易复盘</h2><button onClick={()=>setSeq(seq+1)}>刷新日志</button></div>
    <div className="mode-group">{logFilters.map(([key,label])=><button key={key} aria-pressed={filter===key}
      onClick={()=>{setFilter(key);setOffset(0)}}>{label}</button>)}</div>
    <input type="search" aria-label="搜索托管日志" placeholder="搜索合约、模型、触发原因或记录编号" value={query}
      onChange={e=>{setQuery(e.target.value);setOffset(0)}}/>
    {error && <p className="red" role="alert">{error}</p>}
    {page && <><small>当前通道共 {page.total} 条匹配记录 · 展开查看依据、表决、执行与结算</small>
      {page.items.map(d=><details className="log-entry" key={d.audit_id}>
        <summary>
          <span className="log-meta">{new Date(d.created_at).toLocaleString()}　{d.source==='review'?'持仓复评':d.source==='manual'?'主动扫描':d.source==='automatic'?'自动唤醒':'历史记录'}</span>
          <strong className={d.downgraded?'red':d.action==='hold'?'':'green'}>{d.instrument && coin(d.instrument)+' · '}{recordLabels[d.action] || d.action}</strong>
          <span>{d.summary}</span>{d.trade && <b className={tone(d.trade.net_pnl_usdt)}>　{d.trade.net_pnl_usdt==null?'待结算':number(d.trade.net_pnl_usdt)+' USDT'}</b>}
        </summary>
        <Report decision={d} expanded/>
      </details>)}
      {!page.total && <p className="muted">暂无匹配记录。下次扫描完成后，观望理由也会保存在这里。</p>}
      {page.total>10 && <div className="section-head"><button disabled={!offset} onClick={()=>setOffset(offset-10)}>上一页</button>
        <small>{1+offset/10} / {Math.ceil(page.total/10)}</small>
        <button disabled={offset+10>=page.total} onClick={()=>setOffset(offset+10)}>下一页</button></div>}
    </>}
  </section>
}

function Rules({ plan: p }: {plan: Plan}) {
  const r = p.post_entry_triggers
  return <ul className="rules">
    {p.legs.map((e,i) => <li key={i}>{e.trigger_price ? '确认 '+e.trigger_price+' 后' : ''}限价 {e.price} → {e.contracts} 张 {e.filled_contracts && "（成交 "+ e.filled_contracts+"）"} · {e.state === 'waiting' ? '监控中' : e.state === 'filled' ? '已触发' : '已撤销'}</li>)}
    <li>触及 {p.entry_cancel_rules.runaway_price} 或至 {new Date(p.expires * 1000).toLocaleString()} → 取消剩余入场</li>
    <li>止损 {number(p.stop,10)} → 全平 {p.breakeven_protected && <b className="green">已移保本</b>}</li>
    <li>TP1 {r.take_profit_partial} → 平 {percent(Number(r.partial_fraction))}{r.move_sl_to_breakeven && '，移至扣费保本'} {p.status === 'PARTIAL_TP' && '· 已触发'}</li>
    {p.tp1_target && <li>第一止盈成交 {p.tp1_filled ?? 0} / {p.tp1_target} 张</li>}
    <li>TP2 {r.take_profit_final} {r.trailing_pct && '或回撤 '+r.trailing_pct+'%'} {r.trailing_atr_mult && '或回撤 '+r.trailing_atr_mult+' ATR'} → 全平</li>
    <li>大盘红灯、宏观静默、脱锚、高危新闻或持有 {r.time_stop} 小时未盈利 → 退出</li>
  </ul>
}

interface Props {
  api: Api; account?: Account; latest?: Decision; monitor?:Monitor; plans: Plan[]; journal?: Journal
  refresh: () => Promise<void>; openSettings: () => void; disabled: boolean
}

export function AiAssistantPanel({api,account,latest,monitor,plans,journal,refresh,openSettings,disabled}: Props) {
  const [instruction, setInstruction] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const active = plans.filter(p => phases[p.status])
  async function run(path: string, body = {}) {
    setBusy(true); setError('')
    try { await api(path, payload('POST', body)); await refresh() }
    catch (e) { setError((e as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="panel brain">
    <div className="section-head"><div><h2>AI 全市场选币</h2>
      <small>{account?.voting ? '多模型表决' : '单模型决策'} · {account?.auto ? '事件自动唤醒，无需对话' : '等待主动扫描'}
        {account?.wake.reason && ' · 上次唤醒 '+account.wake.reason}</small></div>
      {account?.regime && (!monitor?.market || monitor.market.fresh) && <span className={'tag '+account.regime.light.toLowerCase()}>BTC　{account.regime.state_label_zh} · 风险 {account.regime.risk_score_0_100}</span>}
    </div>
    <div className="scan">
      <button className="primary" disabled={disabled || busy || monitor?.busy || !account}
        onClick={() => run('/ai/analyze', {instruction, auto_execute: !!account?.auto, background:true})}>
        {busy ? '正在处理…' : monitor?.running ? monitor.running.stage+'…' : '扫描全市场高把握机会并生成剧本'}</button>
      <input value={instruction} onChange={e => setInstruction(e.target.value)} maxLength={2000} aria-label="补充指令" placeholder="补充指令（可选）"/>
      {!account?.auto && <button onClick={openSettings}>{account?.ai_configured ? '设置自动托管' : '接入 AI'}</button>}
    </div>
    {error && <p role="alert" className="error">{error}</p>}
    {monitor?.running && <p role="status">正在处理 · {monitor.running.stage}
      {monitor.running.timeout_budget && ' · 整轮上限 '+monitor.running.timeout_budget.total+' 秒'}　记录编号 {monitor.running.audit_id}</p>}
    {latest && <Report decision={latest}/>}
    <h3 className="divider">运行中剧本 · {active.length}</h3>
    {!active.length && <p className="muted">暂无运行中的剧本</p>}
    <div className="holdings">{active.map(p => <article className="inset" key={p.plan_id}>
      <div className="section-head"><strong>{coin(p.instrument)} · {direction(p.direction)} {p.leverage}×</strong>
        <span className="mode">{phases[p.status]}</span></div>
      <small>{p.strategy_type}{p.external_resize && ' · 外部调仓，已重算风险'}</small><Rules plan={p}/>
      <details><summary>查看预算</summary><Budget data={p.budget_preview}/></details>
      <div className="mode-group">
        {p.status === 'PENDING_APPROVAL' && <button disabled={disabled || busy} className="primary" onClick={() => run('/ai/proposals/'+p.plan_id+'/execute')}>批准剧本</button>}
        {['PENDING_APPROVAL','ARMED'].includes(p.status) && <button disabled={busy} onClick={() => run('/ai/plans/'+p.plan_id+'/cancel')}>撤销剧本</button>}
      </div></article>)}</div>
    <h3 className="divider">近期复盘</h3>
    {!journal?.trades.length ? <p className="muted">暂无已结束交易</p> :
      <div className="table-wrap"><table><thead><tr>{['合约','离场','预期 EV','净损益','手续费','资金费','时间'].map(k => <th key={k}>{k}</th>)}</tr></thead>
        <tbody>{journal.trades.slice(0,8).map(t => <tr key={t.plan_id}><td>{coin(t.instrument)}</td>
          <td>{reasons[t.exit_reason] || t.exit_reason}{t.stop_reversal && ' · 扫损后反转'}</td>
          <td>{number(t.stress.expected_value_usdt)}</td><td className={tone(t.net_pnl_usdt)}>{number(t.net_pnl_usdt)}</td>
          <td>{number(t.fees_usdt,4)}</td><td>{number(t.funding_usdt,4)}</td><td>{new Date(t.closed_at*1000).toLocaleString()}</td></tr>)}</tbody></table></div>}
    <Attribution journal={journal}/>
  </section>
}
