import { useEffect, useState } from 'react'
import { payload, type Api } from './api'

const fields = [
  ['max_leverage_major','主流最高杠杆',3], ['max_leverage_alt','其他币最高杠杆',2], ['max_concurrent_plans','最大同时持仓数',3],
  ['max_risk_pct_equity','单笔最大亏损 %',4], ['max_portfolio_risk_pct','组合总风险 %',10], ['cooldown_minutes','连亏冷静期（分钟）',10080],
  ['max_daily_loss_usdt','日亏损上限 USDT'], ['max_daily_loss_pct','日亏损上限 %',100], ['max_drawdown_7d_pct','7 日最大回撤 %',100],
  ['max_alt_risk_pct','其他币合计风险 %',10], ['max_correlation','最大同向相关性（0～1）',1],
  ['max_entry_slippage_bps','入场滑点上限（基点）',200],
  ['profit_lock_trigger_pct','日内盈利保护触发 %（0 为关闭）',100], ['profit_giveback_pct','利润回撤暂停比例 %',100],
  ['max_order_notional_usdt','单档名义金额 USDT'], ['max_total_exposure_usdt','总敞口 USDT'],
] as const

export function LimitsPanel({api,onRefresh}:{api:Api;onRefresh:()=>void}) {
  const [risk,setRisk] = useState<Record<string,string>>()
  const [notice,setNotice] = useState<Record<string,string | boolean>>()
  const [message,setMessage] = useState('')
  useEffect(() => {
    api<Record<string,string>>('/risk').then(setRisk).catch(e => setMessage(e.message))
    api<{notifications: Record<string,string | boolean>}>('/v1/intel/config').then(v => setNotice(v.notifications)).catch(e => setMessage(e.message))
  },[api])
  async function save(form: HTMLFormElement, push=false) {
    const values = Object.fromEntries(new FormData(form))
    try {
      if (push) {
        await api('/v1/intel/config',payload('PATCH',{notifications:{...values,enabled:!!values.enabled}}))
      } else {
        await api('/risk',payload('PATCH',values))
      }
      setMessage(push ? '通知设置已保存' : '风险限额已保存')
      onRefresh()
    } catch(e) { setMessage((e as Error).message) }
  }
  return <section className="panel">
    <h2>组合风控</h2>
    {risk && <form onSubmit={e => {e.preventDefault(); void save(e.currentTarget)}}>
      <div className="limit-grid">{fields.map(([key,label,max]) => <label key={key}>{label}
        <input name={key} required type="number" min={key === 'profit_lock_trigger_pct' ? 0 : 0.00000001} step="any" max={max} defaultValue={risk[key]}/>
      </label>)}</div>
      <small>连续两笔止损进入冷静期，结束后仓位减半。连续三笔止损暂停托管。</small>
      <small>盈利保护触发后，新仓减半，浮盈仓以两倍 4H ATR 跟踪。利润回撤达到设定比例后当日禁止新开仓。</small>
      <button className="primary">保存风控限额</button>
    </form>}
    <h2 className="divider">交易与风控通知</h2>
    {notice && <form onSubmit={e => { e.preventDefault(); void save(e.currentTarget,true) }}>
      <label className="intel-check"><input name="enabled" type="checkbox" defaultChecked={Boolean(notice.enabled)}/>启用关键事件推送</label>
      <div className="limit-grid">{[['telegram_bot_token','Telegram Bot Token'],['telegram_chat_id','Telegram Chat ID'],
        ['feishu_webhook_url','飞书 Webhook'],['dingtalk_webhook_url','钉钉 Webhook'],['generic_webhook_url','通用 Webhook']].map(([id,label]) =>
        <label key={id}>{label}<input type="password" name={id} defaultValue={String(notice[id] || '')}/></label>)}</div>
      <button>保存通知设置</button>
    </form>}
    {message && <p role="status" className="notice">{message}</p>}
  </section>
}
