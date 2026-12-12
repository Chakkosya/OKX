import { Attribution } from './CustodyMonitor'
import { useState } from 'react'
import { payload, type Api } from './api'
import { coin, direction, number, percent, tone, type Account, type Decision, type Journal, type Plan } from './types'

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

function Report({ decision: d }: {decision: Decision}) {
  const a = d.analysis, stress = d.stress, replay = d.replay
  return <article className="report">
    <div className="section-head"><h3 className={d.downgraded ? 'red' : ''}>{d.action === 'hold' ? '观望 · ' : ''}{d.summary}</h3>
      <small>{new Date(d.created_at).toLocaleString()}</small></div>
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
      {stress.notional_usdt && <small>测算名义金额 {number(stress.notional_usdt)} USDT · {stress.paths} 条路径</small>}
      <p>净期望 {number(stress.expected_value_usdt)} USDT　99% CVaR {number(stress.cvar_99_usdt)} USDT</p>
      {stress.fill_prob != null && <p>入场 {percent(stress.fill_prob)}　部分成交 {percent(stress.partial_fill_prob)}</p>}
      <small>扫损 {percent(stress.hit_sl_prob)}　反转 {percent(stress.stop_reversal_prob)}　TP1 {percent(stress.tp1_prob)}　强平 {percent(stress.tail_liquidation_prob)}</small>
    </div>}
    {replay && <div className="inset"><h3>同类行情回放 · {engine(replay.engine)}</h3>
      {replay.sample_size ? <><p>{replay.sample_size} 笔 · 胜率 {percent(replay.win_rate)} · 盈亏比 {number(replay.payoff_ratio)}</p>
        <small>最大回撤 {number(replay.max_drawdown_pct)}%　同币 {replay.own_samples ?? '—'} 笔　含 15 分钟数据 {replay.samples_15m ?? 0} 笔</small>
        {!!replay.windows?.length && <details><summary>滚动样本外验证 · {replay.windows.length} 窗</summary>
          {replay.windows.map(w => <p key={w.start}>{new Date(w.start*1000).toLocaleDateString()}　训练 {w.train} 笔 {percent(Number(w.train_mean))}　样本外 {w.test} 笔 {percent(Number(w.test_mean))}</p>)}</details>}</> : <p>暂无同类行情样本</p>}</div>}</div>
    {d.independent && <details><summary>独立初审</summary>{d.independent.map((v,i) => <p key={i}>{v.role} · {v.model}　{v.reason}</p>)}</details>}
    {d.votes.length > 0 && <div className="tool-trace"><strong>投票表决</strong>{d.votes.map((v,i) =>
      <span className={v.approve ? 'green' : 'red'} key={i}>{v.role} {v.model} · {v.approve ? '同意' : '反对'}　{v.reason}</span>)}</div>}
  </article>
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
  api: Api; account?: Account; latest?: Decision; plans: Plan[]; journal?: Journal
  refresh: () => Promise<void>; openSettings: () => void; disabled: boolean
}

export function AiAssistantPanel({api,account,latest,plans,journal,refresh,openSettings,disabled}: Props) {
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
      {account?.regime && <span className={'tag '+account.regime.light.toLowerCase()}>BTC　{account.regime.state_label_zh} · 风险 {account.regime.risk_score_0_100}</span>}
    </div>
    <div className="scan">
      <button className="primary" disabled={disabled || busy || !account?.ai_configured}
        onClick={() => run('/ai/analyze', {instruction, auto_execute: !!account?.auto})}>
        {busy ? '正在处理…' : '扫描全市场高把握机会并生成剧本'}</button>
      <input value={instruction} onChange={e => setInstruction(e.target.value)} maxLength={2000} aria-label="补充指令" placeholder="补充指令（可选）"/>
      {!account?.auto && <button onClick={openSettings}>{account?.ai_configured ? '设置自动托管' : '接入 AI'}</button>}
    </div>
    {error && <p role="alert" className="error">{error}</p>}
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
