import { useEffect, useState } from 'react'
import { payload, type Api } from './api'
import { Hint } from './TradingGuide'
import { channelNames, type IntegrationsView, type Profile } from './types'

const fields = [
  ['max_leverage_major','主流最高杠杆',3], ['max_leverage_alt','其他币最高杠杆',2], ['max_concurrent_plans','最大同时持仓数',3],
  ['max_risk_pct_equity','单笔最大亏损 %',4], ['max_portfolio_risk_pct','组合总风险 %',10], ['cooldown_minutes','连亏冷静期（分钟）',10080],
  ['max_daily_loss_usdt','日亏损上限 USDT'], ['max_daily_loss_pct','日亏损上限 %',100], ['max_drawdown_7d_pct','7 日最大回撤 %',100],
  ['max_alt_risk_pct','其他币合计风险 %',10], ['max_correlation','最大同向相关性（0～1）',1],
  ['min_net_rr','最低净盈亏比',5], ['max_hit_sl_prob','最高扫损概率（0.30～0.80）',.8],
  ['max_entry_slippage_bps','入场滑点上限（基点）',200],
  ['profit_lock_trigger_pct','日内盈利保护触发 %（0 为关闭）',100], ['profit_giveback_pct','利润回撤暂停比例 %',100],
  ['max_order_notional_usdt','单档名义金额 USDT'], ['max_total_exposure_usdt','总敞口 USDT'],
] as const

const events = [
  ['open','开仓'], ['close','平仓与止盈'], ['position','剧本与持仓调整'], ['approval','待审批'],
  ['circuit_breaker','熔断'], ['error','异常'], ['red_light','大盘红灯'], ['depeg','稳定币脱锚'],
  ['black_swan','高危新闻'], ['signal','精选信号'],
] as const

const channels = [
  ['telegram','telegram_bot_token','Telegram Bot Token'], ['feishu','feishu_webhook_url','飞书 Webhook'],
  ['dingtalk','dingtalk_webhook_url','钉钉 Webhook'], ['generic','generic_webhook_url','通用 Webhook'],
] as const

type Notice = Record<string,string | boolean>
type Selection = {majors_only:boolean;ai_fallback_top_k:number;news_blackout_hours:number;news_emergency_exit:boolean}
const titles = {steady:'稳健攒钱型',balanced:'均衡成长型',active:'积极机会型'}
type Props = {
  data?:IntegrationsView; onSaved:(view:IntegrationsView,profileChanged:boolean)=>void
  api:Api; onRefresh:()=>void; onDirtyChange:(dirty:boolean)=>void
  feedback:(result:{message:string;error:boolean})=>void
}

export function LimitsPanel({api,onRefresh,onDirtyChange,feedback,data,onSaved}:Props) {
  const [risk,setRisk] = useState<Record<string,string>>()
  const [riskChanges,setRiskChanges] = useState<Record<string,string|boolean|number>>({})
  const [selection,setSelection] = useState<Partial<Selection>>({})
  const [intel,setIntel] = useState<Partial<Selection>>({})
  const [profile,setProfile] = useState<Profile>()
  const config = {...intel,...selection}
  function select(key:Profile) {
    const preset = data?.profiles?.[key]
    if (!preset) return
    setProfile(key)
    setRiskChanges(prev=>({...prev,...preset.limits}))
    setSelection(prev=>({...prev,majors_only:preset.intel.majors_only,ai_fallback_top_k:preset.intel.ai_fallback_top_k}))
  }
  const [notice,setNotice] = useState<Notice>()
  const [changes,setChanges] = useState<Notice>({})
  const [busy,setBusy] = useState(false)
  const noticeDirty = Object.keys(changes).length > 0
  const dirty = noticeDirty || !!profile || Object.keys(selection).length>0 || Object.keys(riskChanges).length > 0
  useEffect(() => { onDirtyChange(dirty) },[dirty,onDirtyChange])
  useEffect(() => {
    const fail = (e: Error) => feedback({error:true,message:e.message})
    api<Record<string,string>>('/risk').then(setRisk).catch(fail)
    api<Selection & {notifications:Notice}>('/v1/intel/config').then(v => {setNotice(v.notifications);setIntel(v)}).catch(fail)
  },[api,feedback])

  function edit(key:string, value:string|boolean) {
    const next = {...changes}
    if (value === (notice?.[key] ?? false)) delete next[key]
    else next[key] = value
    setChanges(next)
  }
  function clearChannel(channel:string,field:string) {
    const next = {...changes}
    if (next['clear_'+channel]) delete next['clear_'+channel]
    else {
      delete next[field]
      if (notice?.[field]) next['clear_'+channel] = true
    }
    setChanges(next)
  }
  async function run(action:'saveRisk'|'saveNotice'|'test') {
    setBusy(true)
    try {
      if (action === 'test') {
        const {results} = await api<{results:{ok:boolean;channel:string;detail:string}[]}>('/v1/intel/notify/test',payload('POST',{}))
        feedback({error:!results.length || results.some(row=>!row.ok),
          message:results.map(row=>channelNames[row.channel]+' · '+row.detail).join('　') || '未配置完整的通知渠道'})
        return
      }
      if (action === 'saveNotice') {
        const result = await api<{notifications:Notice}>('/v1/intel/config',payload('PATCH',{notifications:changes}))
        setNotice(result.notifications)
        setChanges({})
      } else {
        const result = await api<{risk:Record<string,string>;intel:Selection;integrations:IntegrationsView}>(
          '/trading-profile',payload('PATCH',{profile,limits:riskChanges,...selection}))
        setRisk(result.risk)
        setIntel(result.intel)
        setSelection({})
        onSaved(result.integrations,!!profile)
        setProfile(undefined)
        setRiskChanges({})
      }
      feedback({message:action==='saveNotice'?'通知设置已保存':'风险限额已保存',error:false})
      onRefresh()
    } catch(e) { feedback({message:(e as Error).message,error:true}) }
    finally { setBusy(false) }
  }

  return <section className="panel">
    <h2>一键交易画像</h2>
    <p className="muted">选择画像会填入风控参数。保存时同步更新选币门槛与策略提示词，交易通道和托管权限保持不变。</p>
    {data?.external_intel && <small className="yellow">选币和新闻由外部情报源管理，画像只更新本机风控和策略。</small>}
    {risk && <form onSubmit={e => {e.preventDefault(); void run('saveRisk')}}>
      <div className="profiles">{(Object.keys(titles) as Profile[]).map(key=>{
        const preset = data?.profiles?.[key]
        if (!preset) return null
        const {intel,limits} = preset
        return <button type="button" key={key} disabled={busy} aria-pressed={(profile || data?.trading_profile)===key} onClick={()=>select(key)}>
          <strong>{titles[key]}{key==='steady'?' · 推荐新手':key==='balanced'?' · 默认':''}</strong>
          <span>{intel.majors_only?'仅主流龙头':'高流动性合约'} · BTC/ETH ≤ {limits.max_leverage_major}× · 其他 ≤ {limits.max_leverage_alt ?? 2}× · 单笔风险 {limits.max_risk_pct_equity}%</span>
          <small>组合 {limits.max_portfolio_risk_pct}% · 门槛 {Math.round(intel.min_confidence_threshold*100)}% · 净盈亏比 ≥ {limits.min_net_rr}</small>
          <small>{preset.strategy_prompt}</small>
        </button>
      })}</div>
      {profile && <p role="status" className="green">{titles[profile]}已填入，保存后生效。</p>}
      <details className="advanced"><summary>高级参数自定义</summary>
      <div className="limit-grid">{fields.map(([key,label,max]) => <label key={key}>{label}
        <input name={key} required={risk[key]!=null} type="number" min={key === 'profit_lock_trigger_pct' ? 0 : key==='min_net_rr'?1.2:key==='max_hit_sl_prob' ? 0.3 : 0.00000001}
          step="any" max={max} value={String(riskChanges[key] ?? risk[key] ?? '')} disabled={busy} onChange={e=>{
            const next = {...riskChanges}
            if (!profile && e.target.value === String(risk[key])) delete next[key]
            else next[key] = e.target.value
            setRiskChanges(next)
          }}/>
      </label>)}</div>
      <div className="limit-grid">
        <label className="intel-check"><input type="checkbox" checked={Boolean(riskChanges.require_positive_ev ?? risk.require_positive_ev ?? true)}
          onChange={e=>setRiskChanges({...riskChanges,require_positive_ev:e.target.checked})}/>压测净期望必须为正</label>
        {!data?.external_intel && <>
          <label className="intel-check"><input type="checkbox" checked={!!config.majors_only}
            onChange={e=>setSelection({...selection,majors_only:e.target.checked})}/>仅限主流龙头</label>
          <label>保底候选数（0 为关闭）<input type="number" min={0} max={5} value={config.ai_fallback_top_k ?? 2}
            onChange={e=>setSelection({...selection,ai_fallback_top_k:Number(e.target.value)})}/></label>
          <label>高危新闻静默时长（小时）<input type="number" min={1} max={24} step="any" value={config.news_blackout_hours ?? 6}
            onChange={e=>setSelection({...selection,news_blackout_hours:Number(e.target.value)})}/></label>
          <label className="intel-check"><input type="checkbox" checked={!!config.news_emergency_exit}
            onChange={e=>setSelection({...selection,news_emergency_exit:e.target.checked})}/>高危新闻同时触发持仓退出</label>
        </>}
      </div>
      <p>强平尾险上限固定为 1%。入场仍须满足滑点<Hint term="滑点"/>和仓位预算。</p>
      <small>连续两笔止损进入冷静期，结束后仓位减半。连续三笔止损暂停托管。</small>
      <small>盈利保护触发后，新仓减半，浮盈仓以两倍 4H ATR 跟踪。利润回撤达到设定比例后当日禁止新开仓。</small>
      </details>
      <button className="primary" disabled={busy}>保存画像与风控限额</button>
    </form>}
    <h2 className="divider">交易与风控通知</h2>
    {notice && <form onSubmit={e => { e.preventDefault(); void run('saveNotice') }}>
      <label className="intel-check"><input name="enabled" type="checkbox" disabled={busy}
        checked={Boolean(changes.enabled ?? notice.enabled)} onChange={e=>edit('enabled',e.target.checked)}/>启用关键事件推送</label>
      <div className="event-types">{events.map(([key,label]) => {
        const name = 'notify_on_'+key
        return <label className="intel-check" key={key}><input name={name} type="checkbox" disabled={busy}
          checked={Boolean(changes[name] ?? notice[name])} onChange={e=>edit(name,e.target.checked)}/>{label}</label>
      })}</div>
      <div className="limit-grid">
        {channels.map(([channel,id,label]) => {
          const clear = !!changes['clear_'+channel]
          return <div className="notify-field" key={id}>
            <label>{label}<input type="password" name={id} disabled={busy || clear} autoComplete="new-password"
              placeholder={clear?'保存后清空':String(notice[id] || '未设置')} value={String(changes[id] ?? '')}
              onChange={e=>{
                if (e.target.value) edit(id,e.target.value)
                else { const next = {...changes}; delete next[id]; setChanges(next) }
              }}/></label>
            <button type="button" disabled={busy || (!notice[id] && !changes[id])} aria-label={(clear?'撤销清空':'清空')+label}
              onClick={()=>clearChannel(channel,id)}>{clear?'撤销清空':'清空'}</button>
          </div>
        })}
        <label>Telegram Chat ID<input name="telegram_chat_id" disabled={busy}
          value={String(changes.telegram_chat_id ?? notice.telegram_chat_id ?? '')}
          onChange={e=>edit('telegram_chat_id',e.target.value)}/></label>
      </div>
      <div className="risk-actions">
        <button className="primary" disabled={busy}>保存通知设置</button>
        <button type="button" disabled={busy || noticeDirty} onClick={()=>void run('test')}>发送测试通知</button>
        <small>{noticeDirty?'请先保存通知设置，再发送测试。':'向已保存的所有渠道发送测试消息，可在启用推送前测试。'}</small>
      </div>
    </form>}
  </section>
}
