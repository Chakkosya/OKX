import { logTime, shortTime, timestampMs } from './time'
import {translateStrategy,coin,number,percent,tone,type Account,type Journal,type Decision,type Monitor,type Plan} from './types'

function time(ts?:string|number) {
  return ts == null ? '暂无' : shortTime(ts)
}

function elapsed(ts?:string|number, now?:number) {
  if (!ts || !now) return null
  const minutes = Math.floor((now * 1000 - timestampMs(ts)) / 60000)
  if (!Number.isFinite(minutes)) return null
  return <small>{minutes < -1 ? '时间晚于服务器' : minutes < 1 ? '刚刚' :
    minutes < 60 ? minutes+' 分钟前' : Math.floor(minutes / 60)+' 小时前'}</small>
}

export function CustodyMonitor({data:m, account, decisions, plans}:{data?: Monitor;account?:Account;decisions:Decision[];plans:Plan[]}) {
  if (!m?.models || !account) return null
  const last = decisions[0]?.completed_at ?? decisions[0]?.created_at
  const progress = m.onboarding_progress
  const usage = m.modal
  const portfolio = m.portfolio
  const cap = Number(account.risk.max_portfolio_risk_pct)
  const equity = Number(account.net_equity_usdt)
  const used = equity > 0 ? Number(m.reserved_usdt) * 100 / equity : 0
  const failed = m.models.filter(model => model.error)
  const active = plans.filter(p => ['PENDING_APPROVAL','ARMED','ACTIVE','PARTIAL_TP'].includes(p.status))
  const next = m.busy ? '正在评估' : !account.auto ? '' :
    m.wake.retry_at ? '故障重试 · '+time(m.wake.retry_at) :
    active.length >= account.risk.max_concurrent_plans ? '等待剧本空位' :
    m.wake.pending?.length ? '待评估 · '+m.wake.pending.join('、') :
    m.gate?.halt_reasons?.length ? '等待风险闸门放行' : '等待新候选、灯色切换、关键价位、放量或冷却结束'
  return <div className="custody">
    {progress && (account.mode==='paper' || account.mode==='shadow') && <details className="passport">
      <summary>新手三步实盘通行证 · {Number(progress.paper_settled>0)+Number(progress.shadow_ready)+Number(progress.live)} / 3</summary>
      <div className="pulse">
        <div><strong>01　Paper 演练</strong><small>完成 {progress.paper_settled} 笔结算</small>
          <progress value={Math.min(1,progress.paper_settled)} max={1}/></div>
        <div><strong>02　Shadow 连续验证</strong><small>{number(progress.shadow_continuous_seconds/86400,2)} / 7 天 · {progress.shadow_settled} / 2 笔结算</small>
          <progress value={Math.min(1,progress.shadow_continuous_seconds/604800,progress.shadow_settled/2)} max={1}/></div>
        <div><strong>03　小资金实盘</strong><small>需手动双确认，达标不会自动切换通道</small>
          <progress value={Number(progress.live)} max={1}/></div>
      </div></details>}
    <div className="pulse">
      <div><small>全市场扫描</small><strong>{m.scanned || '—'} <small>个合约</small></strong></div>
      <div><small>观察 / 精选</small><strong>{m.universe} / {m.candidates.length}</strong></div>
      <div><small>剧本占用</small><strong>{active.length} / {account.risk.max_concurrent_plans}</strong></div>
      <div><small>组合止损预算</small><strong>{number(used)}% / {number(cap)}%</strong>
        <progress value={used} max={cap}>组合风险占用</progress></div>
      <div><small>行情快照</small><strong>{time(m.scan)}</strong>{elapsed(m.scan, m.server_time)}</div>
      <div><small>最近决策</small><strong>{time(last)}</strong>{elapsed(last, m.server_time)}</div>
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
    {next && <p className="muted">{next}</p>}
    <details><summary>运行日志与模型健康</summary>
      <div className="monitor-grid">
        <div className="inset"><h3>模型调用</h3>
          {m.models.map(c => <p key={c.role}><strong>{c.role} · {c.model || c.provider}</strong>
            <br/><small>最近成功 {time(c.last_success)} · {number(c.latency_ms)} ms · 连续失败 {c.failures ?? 0}</small></p>)}
          {usage && <p>Modal · {usage.enabled ? usage.month+'（UTC 计费月）' : '未启用'}<br/>
            <small>成功报告 {usage.reports} · 失败回退 {usage.failures} · 缺行情本地回放 {usage.history_misses ?? 0}</small><br/>
            {usage.last_success && <small>最近成功 {logTime(usage.last_success.at)} · {usage.last_success.app} · {usage.last_success.stage}<br/></small>}
            {usage.last_failure ? <small className="yellow">最近失败 {logTime(usage.last_failure.at)} · {usage.last_failure.app} · {usage.last_failure.reason}<br/></small> :
              usage.failures > 0 && <small>旧版未记录失败原因，请在接入设置中点击「检查云端应用」试算。<br/></small>}
            <small>已返回的计算用时 {number(usage.seconds)} 秒（含试算）</small><br/>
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
        <small>{r.completed_at ? '完成 ' : '记录 '}{time(r.completed_at ?? r.created_at)}　{r.model} {r.failover && '· 已切备用'}　{r.instruction}</small><br/>{translateStrategy(r.summary)}
        {r.votes.filter(v => !v.approve).map((v,j) => <span className="yellow" key={j}>　{v.model} {v.abstain?'弃权':'反对'} · {v.reason}</span>)}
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
        <td>{translateStrategy(g.name)}</td><td>{g.count}</td><td>{percent(g.wins/g.count)}</td>
        <td>{number(g.forecast)}</td><td className={tone(g.net)}>{number(g.net)}</td>
        <td>{number(g.fees)}</td><td>{number(g.funding)}</td><td>{g.reversals}</td><td>{g.factor || '—'}</td>
      </tr>)}</tbody>
    </table></div>
    <p>已执行剧本中，投票与最终盈亏方向一致的次数</p>
    {report.models.map(m=><p key={m.name}>{m.name}　{m.correct} / {m.count}</p>)}
  </details>
}
