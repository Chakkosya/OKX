import { calendarDate, logTime } from './time'
import { MemoryPanel } from './MemoryPanel'
import { Attribution } from './CustodyMonitor'
import { Hint, LessonCard, Strategy } from './TradingGuide'
import { Fragment, useEffect, useState } from 'react'
import { payload, type Api } from './api'
import { outcomes, translateStrategy, coin, contractQuantity, direction, number, percent, tone, type Account, type Decision, type Journal, type Monitor, type Plan } from './types'

const phases: Record<string,string> = {
  PENDING_APPROVAL: '待审批', ARMED: '监控中', ACTIVE: '已触发', PARTIAL_TP: '已分批止盈',
}
const reasons: Record<string,string> = {review_exit:'复评退出', manual_exit:'单币退出', hard_stop_loss:'硬止损', breakeven:'保本离场', stop_and_close:'全平停机',
  intel_risk_exit:'情报风控退出', external_close:'外部平仓', trailing_stop:'移动止盈', time_stop:'超时退出',
  take_profit_final:'目标止盈', liquidation:'强平'}
const toolNames: Record<string,string> = { compare_candidates:'全市场对比', simulate_trade_plan:'压力测试',
  replay_similar_regime:'同类行情回放', optimize_risk_grid:'风险参数优化' }
const engine = (value: string) => value === 'modal' ? 'Modal' : '本地降级'

function Budget({ data: b, estimate = true }: {data: Plan['budget_preview']; estimate?: boolean}) {
  return <div className="inset"><h3>{estimate ? '买前预算' : '剧本预算'} · {coin(b.instrument)} {direction(b.direction)} {b.leverage}×</h3>
    <div className="metrics">
      <div><small>{estimate ? '预计投入（保证金）' : '预算保证金'}</small><strong>{number(b.margin_usdt, 4)} USDT</strong></div>
      {b.notional_usdt && <div><small>仓位价值</small><strong>{number(b.notional_usdt, 4)} USDT</strong></div>}
      <div><small>合约数量</small><strong>{contractQuantity(b.instrument, b.contracts, b.base_size)}</strong></div>
      <div><small>预计止损亏损</small><strong>{number(b.max_loss_usdt, 4)} USDT</strong></div>
      <div><small>净盈亏比<Hint term="盈亏比"/></small><strong>{number(b.net_rr)}</strong></div>
      <div><small>预估强平</small><strong>{number(b.liquidation_price, 10)}</strong></div>
    </div>{b.single_exit_fallback && <p className="yellow">{b.single_exit_reason}</p>}</div>
}

const reviewMetrics: Record<string,string> = {
  entry_price:'开仓价',mark_price:'现价',pnl_pct:'浮盈亏 %',peak_pnl_pct:'峰值浮盈 %',drawdown_pct:'峰值回落（百分点）',
  btc_5m_pct:'BTC 五分钟 %',funding_delta_pct:'资金费率变化（百分点）',rs_7d_delta_pct:'7 日相对强弱变化（百分点）',
  ema20_4h:'4H EMA20',ema20_distance_pct:'距 4H EMA20 %',
}

function Guide({decision:d}:{decision:Decision}) {
  const brief = d.analysis.plain_brief
  return <>
    {d.outcome && <div><span className={'tag '+(d.outcome==='plan_created' || d.outcome==='review_adjusted'?'green':
      d.outcome.endsWith('rejected') || d.outcome==='rule_blocked'?'red':'yellow')}>{outcomes[d.outcome]}</span></div>}
    {d.funnel && <ol className="decision-funnel" aria-label="决策漏斗">{d.funnel.map((step,i)=>
      <li key={step.name} className={step.status}><strong>{i+1} · {step.name}</strong>
        <small>{{pass:'通过',warn:'提示',block:'拦截',skip:'跳过'}[step.status]} · {step.note}</small></li>)}</ol>}
    {brief && <div className="brief inset"><h3>大白话战略简报</h3>
      <div>{[['看大局',brief.big_picture],['选标的',brief.why_this_coin],['讲战术',brief.battle_plan],['算明白账',brief.risk_reward_plain]]
        .map(([label,detail])=><section key={label}><strong>{label}</strong><p>{translateStrategy(detail)}</p></section>)}</div>
      <p className="green">交易心法 · {translateStrategy(brief.lesson_takeaway)}</p></div>}
    {d.action==='hold' && d.analysis.re_evaluate_trigger && <div className="trigger">
      <strong>下次触发观察条件</strong><p>{translateStrategy(d.analysis.re_evaluate_trigger)}</p></div>}
    {d.review_context && <div className="inset"><h3>复评触发时的持仓</h3><div className="metrics">
      {Object.entries(reviewMetrics).map(([key,label])=><div key={key}><small>{label}</small>
        <strong>{number(d.review_context?.[key],key.includes('price')?10:5)}</strong></div>)}</div></div>}
    {d.format_retry && <p className="yellow">第 {d.format_retry.turn} 轮 · {d.format_retry.model} 已请求格式修正　{d.format_retry.issues}</p>}
    {d.diagnostics && <details><summary>异常诊断详情</summary><strong>{d.diagnostics.stage}</strong>
      <p>{d.diagnostics.error_detail}</p><pre>{d.diagnostics.raw_preview}</pre></details>}
  </>
}

function Trace({tools}:{tools:Decision['tools']}) {
  return <div className="rounds">{tools.map(({tool,args,result,turn},i)=>
    <section className="inset" key={i}>
      <h3>{turn ? '第 '+turn+' 轮' : '步骤 '+(i+1)} · {toolNames[tool]} {args.instrument && coin(args.instrument)}</h3>
      {args.strategy_type && <p><Strategy id={args.strategy_type}/> {args.direction && direction(args.direction)}</p>}
      {args.entries && <p>入场 {args.entries.map(e=>e.price).join(' / ')}　止损 {args.hard_stop_loss}　止盈 {args.tp1} / {args.tp2}　杠杆 {args.leverage}×</p>}
      {Array.isArray(result) ? <p>{result.map(r=>coin(r.symbol)+' '+number(r.score)).join(' / ')}</p> : <>
        {result.correction && <p className="yellow">{result.correction}</p>}
        {result.expected_value_usdt!=null && <p>{engine(result.engine)} · {result.raw_ev_usdt!=null && '历史漂移期望 '+number(result.raw_ev_usdt,4)+' / '}
          策略期望 {number(result.expected_value_usdt,4)} USDT
          {result.budget_ev_usdt!=null && ' · 实际预算期望 '+number(result.budget_ev_usdt,4)+' USDT'}
          {result.unit_ev && ' · 单位风险收益 '+number(result.unit_ev,4)}</p>}
        {result.fallback_reason && <p className="yellow">{result.fallback_reason}</p>}
        {result.replay?.fallback_reason && <p className="yellow">{result.replay.fallback_reason}</p>}
        {result.single_exit_reason && <p>{result.single_exit_reason}</p>}
        {!!result.checks?.length && <div className="table-wrap"><table><thead><tr>
          <th>压测与风控</th><th>实际值</th><th>限制与差距</th><th>结论</th></tr></thead>
          <tbody>{result.checks.map((c,j)=><tr key={j}><td>{c.name}</td>
            <td>{Number.isFinite(Number(c.actual))?number(c.actual,7):c.actual}</td><td>{c.note || c.limit}</td>
            <td className={c.passed?'green':'red'}>{c.passed?'通过':'未通过'}</td></tr>)}</tbody></table></div>}
        {result.rejected && <p className="red">未通过 · {result.rejected}</p>}
      </>}
    </section>)}</div>
}

function Report({ decision: d, expanded=false }: {decision: Decision;expanded?:boolean}) {
  const a = d.analysis, stress = d.stress, replay = d.replay, facts = d.evidence
  return <article className="report">
    <Guide decision={d}/>
    {!expanded && <div className="section-head"><h3 className={d.downgraded ? 'red' : ''}>{d.action === 'hold' ? '观望 · ' : ''}{translateStrategy(d.summary)}</h3>
      <small>{d.completed_at ? '评估完成 ' : '记录时间 '}{logTime(d.completed_at ?? d.created_at)}</small></div>}
    {d.completed_at && <small>评估开始 {logTime(d.created_at)}{expanded && ' · 完成 '+logTime(d.completed_at)}</small>}
    <p className="muted">{d.source==='review' ? '持仓复评' : d.source==='automatic' ? '自动唤醒' : d.source==='manual' ? '主动扫描' : '历史记录'}
      {d.instruction && ' · '+translateStrategy(d.instruction)}　{d.model_called===false?'规则判断 · 未调用模型':(d.model || d.provider || '')}
      {d.model_called && ' · 思维强度 '+(d.reasoning_effort==='auto'?'默认':d.reasoning_effort)}
      {d.failover && ' · 已使用备用模型'}　{d.latency_ms!=null && number(d.latency_ms/1000)+' 秒'}</p>
    {d.failure_at && <p className="yellow">异常位置　{d.failure_at}</p>}
    {d.failover_reason && <p className="yellow">切换备用原因　{d.failover_reason}</p>}
    {d.timeout_budget && <small>整轮上限 {d.timeout_budget.total} 秒 · 主模型单次 {d.timeout_budget.primary} 秒
      {d.timeout_budget.backup > 0 && ' · 备用单次 '+d.timeout_budget.backup+' 秒'}
      {d.source !== 'review' && ' · 压测或回放每次 '+d.timeout_budget.tool+' 秒'}
      {d.timeout_budget.rounds > 0 && ' · 评审 '+d.timeout_budget.rounds+' 轮，每人单次 '+d.timeout_budget.voters.join(' / ')+' 秒'}</small>}
    {facts && <div className="evidence">
      <div className="section-head"><strong>当时的市场与筛选依据</strong><small>{facts.timestamp ? '行情快照 '+logTime(facts.timestamp):'暂无快照'}</small></div>
      <p>扫描 {facts.scanned ?? '—'}　观察 {facts.universe}　精选 {facts.qualified}　门槛 {percent(facts.threshold)}</p>
      <p>{facts.market_diagnosis}</p>
      {facts.news.map((n,i)=><div className="news-evidence" key={i}>
        <strong>{n.title}</strong><br/><small>{n.source} · {logTime(n.published_at)}　{n.matched_keywords?.join(' / ')}</small>
      </div>)}
      {Object.entries(facts.candidate_comparison).map(([symbol,detail])=>
        <div key={symbol} className="score-line"><strong>{coin(symbol)}</strong><span>{detail}</span></div>)}
      {facts.remaining_blocks.length>0 && <small>未通过的条件　{facts.remaining_blocks.join(' · ')}</small>}
      {facts.degraded.length>0 && <p className="yellow">数据源降级　{facts.degraded.join(' · ')}</p>}
    </div>}
    {a.market_diagnosis && <h3>模型判断</h3>}
    {a.market_diagnosis && <p>{translateStrategy(a.market_diagnosis)}</p>}
    {a.candidate_comparison && <div className="holdings">{Object.entries(a.candidate_comparison).map(([s,reason]) =>
      <div className="inset" key={s}><strong className={s === d.budget_preview?.instrument ? 'green' : ''}>{coin(s)}</strong><p>{translateStrategy(reason)}</p></div>)}</div>}
    {a.bull_case && <details><summary>多空依据与关键价位</summary>
      <p>多头　{translateStrategy(a.bull_case)}</p><p>空头　{translateStrategy(a.bear_case ?? '')}</p><p>关键位　{translateStrategy(a.key_levels ?? '')}</p></details>}
    {d.budget_preview && <Budget data={d.budget_preview}/>}
    {(!!d.tools.length || stress || replay) && <details className="professional"><summary>专业压测与工具轨迹</summary>
    <Trace tools={d.tools}/>
    {a.tool_verification_summary && <p>{translateStrategy(a.tool_verification_summary)}</p>}
    <div className="holdings">{stress && <div className="inset"><h3>压力测试 · {engine(stress.engine)}</h3>
      {stress.fallback_reason && <p className="yellow">{stress.fallback_reason}</p>}
      {stress.notional_usdt && <small>测算名义金额 {number(stress.notional_usdt)} USDT · {stress.paths} 条路径</small>}
      <p>净期望 {number(stress.expected_value_usdt)} USDT　99% CVaR<Hint term="99% CVaR"/> {number(stress.cvar_99_usdt)} USDT</p>
      {stress.fill_prob != null && <p>入场 {percent(stress.fill_prob)}　部分成交 {percent(stress.partial_fill_prob)}</p>}
      <small>扫损 {percent(stress.hit_sl_prob)}　反转 {percent(stress.stop_reversal_prob)}　TP1 {percent(stress.tp1_prob)}　强平 {percent(stress.tail_liquidation_prob)}</small>
    </div>}
    {replay && <div className="inset"><h3>同类行情回放 · {engine(replay.engine)}</h3>
      {replay.fallback_reason && <p className="yellow">{replay.fallback_reason}</p>}
      {replay.sample_size ? <><p>{replay.sample_size} 笔 · 胜率 {percent(replay.win_rate)} · 盈亏比 {number(replay.payoff_ratio)}</p>
        <small>最大回撤 {number(replay.max_drawdown_pct)}%　同币 {replay.own_samples ?? '—'} 笔　含 15 分钟数据 {replay.samples_15m ?? 0} 笔</small>
        {!!replay.windows?.length && <details><summary>滚动样本外验证 · {replay.windows.length} 窗</summary>
          {replay.windows.map(w => <p key={w.start}>{calendarDate(w.start)}　训练 {w.train} 笔 {percent(Number(w.train_mean))}　样本外 {w.test} 笔 {percent(Number(w.test_mean))}</p>)}</details>}</> : <p>暂无同类行情样本</p>}</div>}</div>
    </details>}
    {d.independent && <details><summary>独立初审</summary>{d.independent.map((v,i) => <p key={i}>{v.role} · {v.model}　{translateStrategy(v.reason ?? '')}</p>)}</details>}
    {d.votes.length > 0 && <div className="tool-trace"><strong>投票表决</strong>{d.votes.map((v,i) =>
      <span className={v.abstain?'yellow':v.approve ? 'green' : 'red'} key={i}>{v.role} {v.model}{v.effort && v.effort!=='auto'?' · '+v.effort:''} · {v.abstain?'弃权':v.approve ? '同意' : '反对'}{v.weight!=null && ' × '+number(v.weight)}　{translateStrategy(v.reason ?? '')}</span>)}</div>}
    {!!d.events?.length && <div className="audit-events"><h3>执行过程</h3>{d.events.map((event,i) =>
      <p key={i}><small>{logTime(event.at)}</small>　{event.detail}</p>)}</div>}
    {d.cancel_reason && <p>撤单原因　{d.cancel_reason}</p>}
    {d.trade && <div className="inset"><h3>交易复盘 · {coin(d.trade.instrument)} {direction(d.trade.direction)}</h3>
      <p><Strategy id={d.trade.strategy_type}/> · {reasons[d.trade.exit_reason] || d.trade.exit_reason}　{logTime(d.trade.closed_at)}</p>
      <p>入场 {d.trade.entry_price}　离场 {d.trade.exit_price || '待确认'}　预期净收益 {number(d.trade.stress.expected_value_usdt)} USDT</p>
      <p>手续费 {number(d.trade.fees_usdt,4)}　资金费 {number(d.trade.funding_usdt,4)}　实际净损益 <strong className={tone(d.trade.net_pnl_usdt)}>{d.trade.net_pnl_usdt==null?'待结算':number(d.trade.net_pnl_usdt)+' USDT'}</strong>
        {d.trade.stop_reversal && ' · 扫损后反转'}</p>
      <LessonCard lesson={d.trade.lesson}/>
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
    <div className="section-head"><h2>决策依据与交易复盘</h2><div className="mode-group">
      <a download href="/api/ai/logs/export?format=json">导出 JSON</a><a download href="/api/ai/logs/export?format=csv">导出 CSV</a>
      <button onClick={()=>setSeq(seq+1)}>刷新日志</button></div></div>
    <MemoryPanel api={api} revision={revision+':'+seq}/>
    <div className="mode-group">{logFilters.map(([key,label])=><button key={key} aria-pressed={filter===key}
      onClick={()=>{setFilter(key);setOffset(0)}}>{label}</button>)}</div>
    <input type="search" aria-label="搜索托管日志" placeholder="搜索合约、模型、记录编号或北京时间（年/月/日 时:分:秒）" value={query}
      onChange={e=>{setQuery(e.target.value);setOffset(0)}}/>
    {error && <p className="red" role="alert">{error}</p>}
    {page && <><small>当前通道共 {page.total} 条匹配记录 · 北京时间（UTC+8） · 展开查看依据、表决、执行与结算</small>
      {page.items.map(d=><details className="log-entry" key={d.audit_id}>
        <summary>
          <span className="log-meta">{filter==='closed' && d.trade ? '平仓 '+logTime(d.trade.closed_at) :
            (d.completed_at ? '完成 ' : '记录 ')+logTime(d.completed_at ?? d.created_at)}　{d.source==='review'?'持仓复评':d.source==='manual'?'主动扫描':d.source==='automatic'?'自动唤醒':'历史记录'}</span>
          <strong className={d.downgraded?'red':d.action==='hold'?'':'green'}>{d.instrument && coin(d.instrument)+' · '}{d.outcome ? outcomes[d.outcome] : recordLabels[d.action] || d.action}</strong>
          <span>{translateStrategy(d.summary)}</span>{d.trade && <b className={tone(d.trade.net_pnl_usdt)}>　{d.trade.net_pnl_usdt==null?'待结算':number(d.trade.net_pnl_usdt)+' USDT'}</b>}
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

function entryMargin(leg: Plan['legs'][number], leverage: number) {
  return Number(leg.price) * Number(leg.base_size) / leverage
}

function PlanDetails({ plan: p, account }: {plan: Plan; account?: Account}) {
  const opened = p.status === 'ACTIVE' || p.status === 'PARTIAL_TP'
  const position = opened ? account?.positions.find(pos => pos.instrument === p.instrument && pos.side === p.direction) : undefined
  const waiting = p.legs.filter(leg => leg.state === 'waiting')
  const allPending = !opened && waiting.length === p.legs.length
  let margin: string | number | undefined = position?.margin_usdt
  if (allPending) margin = p.budget_preview.margin_usdt
  else if (!opened && waiting.length && waiting.every(leg => leg.base_size)) {
    margin = waiting.reduce((sum, leg) => sum + entryMargin(leg, p.leverage), 0)
  }
  const equity = Number(account?.net_equity_usdt)
  return <>
    {margin != null && <div className="plan-funds">
      <span>{opened ? '已占用保证金' : '预计投入'} <strong>{number(margin, 4)} USDT</strong></span>
      {equity > 0 && <small>占账户净值 {percent(Number(margin) / equity)}</small>}
      <small>{position ? '当前持仓 ' + contractQuantity(p.instrument, position.contracts, position.base_size)
        : '按限价估算所需保证金，手续费另计'}</small>
    </div>}
    <Rules plan={p}/>
    <details><summary>查看预算</summary><Budget data={p.budget_preview} estimate={allPending}/></details>
  </>
}

function Rules({ plan: p }: {plan: Plan}) {
  const r = p.post_entry_triggers
  return <ul className="rules">
    {p.legs.map((e,i) => <li key={i}>
      {e.trigger_price ? '确认 '+e.trigger_price+' 后' : ''}限价 {e.price} → {contractQuantity(p.instrument, e.contracts, e.base_size)}
      {e.filled_contracts && '（成交 '+e.filled_contracts+' 张）'} · {e.state === 'waiting' ? '监控中' : e.state === 'filled' ? '已触发' : '已撤销'}
      {p.legs.length > 1 && e.state === 'waiting' && e.base_size &&
        ' · 本档预计投入 '+number(entryMargin(e, p.leverage), 4)+' USDT'}
    </li>)}
    <li>触及 {p.entry_cancel_rules.runaway_price} 或至 {logTime(p.expires)} → 取消剩余入场</li>
    <li>止损 {number(p.stop,10)} → 全平 {p.breakeven_protected && <b className="green">已移保本</b>}</li>
    {p.budget_preview.single_exit_fallback ? <li>跳过第一档分批止盈，保持整笔仓位</li> : <li>TP1 {r.take_profit_partial} → 平 {percent(Number(r.partial_fraction))}{r.move_sl_to_breakeven && '，移至扣费保本'} {p.status === 'PARTIAL_TP' && '· 已触发'}</li>}
    {p.tp1_target && <li>第一止盈成交 {p.tp1_filled ?? 0} / {p.tp1_target} 张</li>}
    <li>TP2 {r.take_profit_final} {r.trailing_pct && '或回撤 '+r.trailing_pct+'%'} {r.trailing_atr_mult && '或回撤 '+r.trailing_atr_mult+' ATR'} → 全平</li>
    <li>大盘红灯、宏观静默、脱锚或持有 {r.time_stop} 小时未盈利 → 退出</li>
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
      {monitor.running.created_at && ' · 开始于 '+logTime(monitor.running.created_at)}
      {monitor.running.timeout_budget && ' · 整轮上限 '+monitor.running.timeout_budget.total+' 秒'}　记录编号 {monitor.running.audit_id}</p>}
    {latest && <Report decision={latest}/>}
    <h3 className="divider">运行中剧本 · {active.length}</h3>
    {!active.length && <p className="muted">暂无运行中的剧本</p>}
    <div className="holdings">{active.map(p => <article className="inset" key={p.plan_id}>
      <div className="section-head"><strong>{coin(p.instrument)} · {direction(p.direction)} {p.leverage}×</strong>
        <span className="mode">{phases[p.status]}</span></div>
      <small><Strategy id={p.strategy_type}/>{p.external_resize && ' · 外部调仓，已重算风险'}</small>
      <PlanDetails plan={p} account={account}/>
      <div className="mode-group">
        {p.status === 'PENDING_APPROVAL' && <button disabled={disabled || busy} className="primary" onClick={() => run('/ai/proposals/'+p.plan_id+'/execute')}>批准剧本</button>}
        {['PENDING_APPROVAL','ARMED'].includes(p.status) && <button disabled={busy} onClick={() => run('/ai/plans/'+p.plan_id+'/cancel')}>撤销剧本</button>}
      </div></article>)}</div>
    <h3 className="divider">近期复盘</h3>
    {!journal?.trades.length ? <p className="muted">暂无已结束交易</p> :
      <div className="table-wrap"><table><thead><tr>{['合约','离场','预期 EV','净损益','手续费','资金费','时间'].map(k => <th key={k}>{k}</th>)}</tr></thead>
        <tbody>{journal.trades.slice(0,8).map(t => <Fragment key={t.plan_id}><tr><td>{coin(t.instrument)} {t.strategy_type && <Strategy id={t.strategy_type}/>}</td>
          <td>{reasons[t.exit_reason] || t.exit_reason}{t.stop_reversal && ' · 扫损后反转'}</td>
          <td>{number(t.stress.expected_value_usdt)}</td><td className={tone(t.net_pnl_usdt)}>{number(t.net_pnl_usdt)}</td>
          <td>{number(t.fees_usdt,4)}</td><td>{number(t.funding_usdt,4)}</td><td>{logTime(t.closed_at)}</td></tr>
          {t.lesson && <tr><td colSpan={7}><LessonCard lesson={t.lesson}/></td></tr>}</Fragment>)}</tbody></table></div>}
    <Attribution journal={journal}/>
  </section>
}
