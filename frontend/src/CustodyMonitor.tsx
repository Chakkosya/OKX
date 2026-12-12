import {coin,number,percent,tone,type Account,type Journal,type Decision,type Monitor,type Plan} from './types'

function time(ts?:string|number) {
  return ts ? new Date(typeof ts === 'number' ? ts * 1000 : ts).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'}) : '暂无'
}

export function CustodyMonitor({data:m, account, decisions, plans}:{data?: Monitor;account?:Account;decisions:Decision[];plans:Plan[]}) {
  if (!m?.models || !account) return null
  const usage = m.modal
  const portfolio = m.portfolio
  const cap = Number(account.risk.max_portfolio_risk_pct)
  const equity = Number(account.net_equity_usdt)
  const used = equity > 0 ? Number(m.reserved_usdt) * 100 / equity : 0
  const failed = m.models.filter(model => model.error)
  const active = plans.filter(p => ['PENDING_APPROVAL','ARMED','ACTIVE','PARTIAL_TP'].includes(p.status))
  const next = m.busy ? '正在评估' : !account.auto ? '自动唤醒未运行' :
    m.wake.retry_at ? '故障重试 · '+time(m.wake.retry_at) :
    active.length >= account.risk.max_concurrent_plans ? '等待剧本空位' :
    m.wake.pending?.length ? '待评估 · '+m.wake.pending.join('、') :
    m.gate?.halt_reasons?.length ? m.gate.halt_reasons.join('、') : '等待新候选、灯色切换、关键价位、放量或冷却结束'
  return <div className="custody">
    <div className="pulse">
      <div><small>全市场扫描</small><strong>{m.scanned || '—'} <small>个合约</small></strong></div>
      <div><small>观察 / 精选</small><strong>{m.universe} / {m.candidates.length}</strong></div>
      <div><small>剧本占用</small><strong>{active.length} / {account.risk.max_concurrent_plans}</strong></div>
      <div><small>组合止损预算</small><strong>{number(used)}% / {number(cap)}%</strong>
        <progress value={used} max={cap}>组合风险占用</progress></div>
      <div><small>最近巡检</small><strong>{time(m.scan)}</strong></div>
      <div><small>最近决策</small><strong>{time(decisions[0]?.created_at)}</strong></div>
    </div>
    {failed.length > 0 && <p role="alert" className="yellow">{failed.map(c => c.role+' · '+c.error).join('　')}</p>}
    {usage?.enabled && usage.near_limit && <p className="yellow">{usage.exhausted ? '云端估算预算已用完，使用本地计算' : '云端估算预算已使用 80% 以上'}</p>}
    {account.risk.profit_locked && <p className="yellow">日内利润保护生效 · 缩减新仓并跟踪浮盈</p>}
    {account.mode === 'shadow' && m.shadow_run && <p>
      Shadow · 连续有效 {number(m.shadow_run.continuous/3600,2)} 小时 · 累计 {number(m.shadow_run.seconds/3600,2)} 小时 · 中断 {m.shadow_run.interruptions} 次
      <small>　{m.shadow_run.fresh ? '观察中' : '等待自动托管和有效行情'} · REST 备用 {m.shadow_run.rest_samples} 次</small>
    </p>}
    {!m.candidates.length && m.filtered && Object.keys(m.filtered).length > 0 &&
      <p>本轮无精选 · {Object.entries(m.filtered).map(([reason,count]) => count+' 个'+reason).join('，')}</p>}
    <p className="muted">{next}</p>
    <details><summary>运行日志与模型健康</summary>
      <div className="monitor-grid">
        <div className="inset"><h3>模型调用</h3>
          {m.models.map(c => <p key={c.role}><strong>{c.role} · {c.model || c.provider}</strong>
            <br/><small>最近成功 {time(c.last_success)} · {number(c.latency_ms)} ms · 连续失败 {c.failures ?? 0}</small></p>)}
          {usage && <p>Modal · {usage.enabled ? usage.month : '未启用'}<br/>
            <small>成功报告 {usage.reports} · 回退 {usage.failures} · 计算 {number(usage.seconds)} 秒</small><br/>
            <small>函数运行费用估算 {number(usage.estimated_usd,5)} / {usage.budget_usd} USD · 以账单为准</small></p>}
        </div>
        {portfolio && <div className="inset"><h3>组合压力情景 · USDT</h3>
          <p>BTC 等效敞口　{number(portfolio.beta_notional)}<br/>其他币止损风险　{number(portfolio.alt_risk_usdt)}</p>
          <p>BTC 下跌 10%　{number(portfolio.btc_down_10)}<br/>BTC 上涨 10%　{number(portfolio.btc_up_10)}</p>
          <p>不利变动 20% 含冲击成本　{number(portfolio.crash_20_pct)}</p>
          <small>同步 4H 样本 {portfolio.joint_samples} · 最差损益 {number(portfolio.worst_joint_4h)}</small>
          {portfolio.pairs.map(pair => <p key={pair.a+pair.b}>{coin(pair.a)} / {coin(pair.b)}　相关性 {number(pair.correlation)}</p>)}
        </div>}
      </div>
      {m.candidates.length > 0 && <p>{m.candidates.map(c => coin(c.symbol)+' '+(c.direction === 'LONG' ? '多':'空')+' '+percent(c.calibrated_confidence)).join('　')}</p>}
      {!!m.degraded?.length && <p className="yellow">数据源降级 · {m.degraded.join('、')}</p>}
      {plans.filter(p => p.cancel_reason).slice(0,5).map(p => <p key={p.plan_id}>{coin(p.instrument)} · {p.cancel_reason}</p>)}
      {decisions.slice(0,10).map((r,i) => <p className="event-line" key={i}>
        <small>{time(r.created_at)}　{r.model} {r.failover && '· 已切备用'}　{r.instruction}</small><br/>{r.summary}
        {r.votes.filter(v => !v.approve).map((v,j) => <span className="yellow" key={j}>　{v.model} 反对 · {v.reason}</span>)}
      </p>)}
    </details>
  </div>
}

export function Attribution({journal}:{journal?:Journal}) {
  const report = journal?.attribution
  if (!report?.groups.length) return null
  return <details className="attribution"><summary>策略、币种与模型表现</summary>
    <div className="table-wrap"><table>
      <thead><tr>{['分类','笔数','胜率','预计 EV','净损益','手续费','资金费','扫损反转','仓位系数'].map(v=><th key={v}>{v}</th>)}</tr></thead>
      <tbody>{report.groups.map(g => <tr key={g.kind+g.name}>
        <td>{g.name}</td><td>{g.count}</td><td>{percent(g.wins/g.count)}</td>
        <td>{number(g.forecast)}</td><td className={tone(g.net)}>{number(g.net)}</td>
        <td>{number(g.fees)}</td><td>{number(g.funding)}</td><td>{g.reversals}</td><td>{g.factor || '—'}</td>
      </tr>)}</tbody>
    </table></div>
    <p>已执行剧本中，投票与最终盈亏方向一致的次数</p>
    {report.models.map(m=><p key={m.name}>{m.name}　{m.correct} / {m.count}</p>)}
  </details>
}
