import { useEffect, useState } from 'react'
import { payload, type Api } from './api'
import { logTime } from './time'
import { number, percent, translateStrategy } from './types'

type Scope = {regime:string;strategy:string;category:string}
type Rule = {
  id:string;scope:Scope;status:'active'|'tentative'|'retired';enabled:boolean
  if:string;then:string;support_count:number;contradict_count:number
  oos_wins:number;oos_losses:number;oos_net_r:number
}
type Scene = {
  regime:string;strategy_type:string;category:string;risk_samples:number;count:number
  net_ev_per_risk?:number;payoff_ratio?:number;fee_funding_drag_pct:number|null
  worst_loss_r?:number;max_drawdown_r?:number;cvar_99_r?:number;stop_reversal_rate:number|null;downweighted:boolean
}
type Result = {
  samples:number;hit_rate:number|null;reversal_rate:number|null;avg_excess_pct:number
  avg_return_pct:number;avg_btc_pct:number;reliability:string
}
type Memory = {
  calibration:{realization_ratio:number|null;scenarios:Scene[]
    voters:Record<string,{samples:number;accuracy:number;weight:number;net_ev_per_risk:number}>}
  playbook:Rule[];samples:Record<string,number>;pending:number;new_cases:number
  decision_bias_alert:string;intel_patterns:{driver:string;horizons:Record<string,Result>}[]
  consolidation_log:{at:number;op:string;scope:Scope;condition:string;action:string}[]
  consolidating:boolean
}
const labels:Record<string,string> = {
  active:'生效中',tentative:'观察期',retired:'已淘汰',major:'主流币',alt:'其他币',ANY:'不限',
  TREND_BULL:'上涨趋势',TREND_BEAR:'下跌趋势',RANGE_CHOP:'区间震荡',EXTREME_RISK:'极端风险',
  macro:'宏观',regulatory:'监管',etf_flow:'ETF 资金流',exchange_risk:'交易所风险',project:'项目动态',sentiment:'市场情绪',
  high:'可信度高',low:'可信度低',contrarian:'倾向反向',ADD:'新增',REINFORCE:'更新验证',REVISE:'收窄',RETIRE:'淘汰',
}
function scope(s:Scope) {
  return [s.regime,s.strategy,s.category].map(k=>labels[k] || translateStrategy(k)).join(' · ')
}

export function MemoryPanel({api,revision}:{api:Api;revision:string}) {
  const [open,setOpen]=useState(false)
  const [data,setData]=useState<Memory>()
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [message,setMessage]=useState('')
  const [version,setVersion]=useState(0)
  useEffect(()=>{
    if (!open || busy) return
    let active=true
    api<Memory>('/ai/memory').then(m=>{if(active)setData(m)})
      .catch((e:Error)=>{if(active)setError(e.message)})
    return ()=>{active=false}
  },[api,open,busy,revision,version])
  useEffect(()=>{
    if (!open || !data?.consolidating) return
    const timer=window.setInterval(()=>setVersion(v=>v+1),3000)
    return ()=>window.clearInterval(timer)
  },[open,data?.consolidating])
  async function change(path:string,options:RequestInit,done:string) {
    setBusy(true)
    setMessage('')
    setError('')
    try {
      await api('/ai/memory/'+path,options)
      setMessage(done)
    } catch(e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <details className="memory-panel" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>AI 进化记忆</summary>
    {error && <p role="alert" className="red">{error}</p>}
    {message && <p role="status">{message}</p>}
    {data && <>
      <div className="section-head">
        <strong>预期兑现比　{percent(data.calibration.realization_ratio)}</strong>
        <div className="mode-group">
          <button disabled={busy} onClick={()=>{setError('');setVersion(version+1)}}>刷新记忆</button>
          <button disabled={busy || data.consolidating}
            onClick={()=>change('consolidate',{method:'POST'},'已提交后台提纯')}>{data.consolidating?'提纯中…':'立即提纯'}</button>
        </div>
      </div>
      <p>成交 {data.samples.executed_trade || 0} · 观望 {data.samples.missed_hold || 0} · 否决 {data.samples.vetoed_plan || 0} · 待验真 {data.pending} · 本批新增 {data.new_cases} / 5</p>
      <small>兑现比用实际净损益除以压测预期收益。1R 是入场时计划最多承担的损失。观察期规则只做验证，生效后才参与决策。</small>
      {data.decision_bias_alert && <p className="yellow">{data.decision_bias_alert}</p>}
      <h3>交易经验</h3>
      {!data.playbook.length && <p className="muted">等待同类场景积累至少 3 个支持样本。</p>}
      <div className="memory-cards">{data.playbook.map(r=><article className="inset" key={r.id}>
        <strong className={r.enabled && r.status==='active'?'green':''}>{labels[r.status]}{!r.enabled && r.status!=='retired' && ' · 已停用'}</strong>
        <small>{scope(r.scope)}</small>
        <p>{r.if} → {r.then}</p>
        <p>支持 {r.support_count} · 反例 {r.contradict_count} · 样本外净 R {number(r.oos_net_r,3)}（{r.oos_wins} 胜 {r.oos_losses} 负）</p>
        <div className="mode-group">
          {r.status!=='retired' && <button disabled={busy} onClick={()=>change('rules/'+r.id,payload('PATCH',{enabled:!r.enabled}),r.enabled?'已停用规则':'已启用规则')}>{r.enabled?'停用':'启用'}</button>}
          <button disabled={busy} onClick={()=>{if(window.confirm('删除规则“'+r.if+'”？'))void change('rules/'+r.id,{method:'DELETE'},'已删除规则')}}>删除</button>
        </div>
      </article>)}</div>
      <h3>场景校准</h3>
      {!data.calibration.scenarios.length && <p className="muted">平仓结算后显示扣费收益和尾部风险。</p>}
      <div className="memory-cards">{data.calibration.scenarios.map(s=><article className="inset" key={scope({...s,strategy:s.strategy_type})}>
        <strong>{scope({...s,strategy:s.strategy_type})}{s.downweighted?' · 已降权':''}</strong>
        <small>有风险预算 {s.risk_samples} / 结算 {s.count}</small>
        <p>净期望 {number(s.net_ev_per_risk,3)} R · 盈亏比 {number(s.payoff_ratio)} · 成本吞噬 {s.fee_funding_drag_pct==null?'—':number(s.fee_funding_drag_pct)+'%'}</p>
        <p>最差亏损 {number(s.worst_loss_r)} R · 最大回撤 {number(s.max_drawdown_r)} R · 99% 尾损 {number(s.cvar_99_r)} R · 扫损反转 {percent(s.stop_reversal_rate)}</p>
      </article>)}</div>
      {Object.entries(data.calibration.voters).map(([name,v])=><p key={name}>评审 {name} · {v.samples} 次 · 判断正确 {percent(v.accuracy)} · 净贡献 {number(v.net_ev_per_risk,3)} R · 权重 × {number(v.weight)}</p>)}
      <h3>情报验真</h3>
      {!data.intel_patterns.length && <p className="muted">等待新闻发布后 4、24 和 72 小时的行情。</p>}
      {data.intel_patterns.map(p=><article key={p.driver}>
        <strong>{labels[p.driver]}</strong>
        {Object.entries(p.horizons).map(([h,r])=><p key={h}>{h} · {r.samples} 个样本 · {labels[r.reliability]} · 同向 {percent(r.hit_rate)} · 利好反转 {percent(r.reversal_rate)} · 标的 {number(r.avg_return_pct)}% · BTC {number(r.avg_btc_pct)}% · 超额 {number(r.avg_excess_pct)}%</p>)}
      </article>)}
      <details><summary>近期进化日志（{data.consolidation_log.length}）</summary>
        {data.consolidation_log.map((e,i)=><p key={i}>{logTime(e.at)} · {labels[e.op]} · {scope(e.scope)} · {e.condition} → {e.action}</p>)}
      </details>
    </>}
  </details>
}
