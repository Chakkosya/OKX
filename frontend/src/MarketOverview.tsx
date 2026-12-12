import { useState } from 'react'
import { payload, type Api } from './api'
import { channelNames, coin, modes, number, percent, type Account, type Monitor } from './types'

function Readiness({account:a,monitor:m}:{account?:Account;monitor:Monitor}) {
  const setup = m.setup!, market = m.market!
  const mode = setup.mode
  const local = mode === 'paper' || mode === 'shadow'
  const unavailable = m.models.filter(model => model.error)
  const untested = m.models.filter(model => !model.last_success)
  const ai = !setup.ai_configured ? '请接入主模型' : unavailable.length ? unavailable.map(c=>c.role).join('、')+' 连接异常' :
    untested.length ? untested.map(c=>c.role).join('、')+' 待测试' : '最近调用成功'
  const wake = !a ? '账户信息不可用' : a.auto ? '运行中' : a.ai_execution_mode !== 'auto' ? '当前为审批模式' :
    !setup.auto_wake ? '事件自动唤醒已关闭' : !setup.ai_configured ? '缺少可用模型' :
    mode === 'okx_live' && !setup.allow_live_auto ? '实盘自动执行未授权' :
    a.control !== 'RUNNING' ? '托管暂停或停机' : '风控限制中'
  const channels = setup.channels.map(c=>channelNames[c]).join('、')
  const rows: [string,boolean,string][] = [
    ['行情新鲜度',market.fresh, (market.fresh ? '有效' : !m.scan ? '待刷新' : '已过期或缺数据') +
      (m.age != null ? ' · '+number(m.age,0)+' 秒前' : '')],
    ['AI 连通',!!setup.ai_configured && !unavailable.length && !untested.length,ai],
    ['通道凭证',local || setup.channel_configured,local ? modes[mode]+' 免密钥' : modes[mode]+(setup.channel_configured?' 已配置':' 缺少凭证')],
    ['自动唤醒',!!a?.auto,wake],
    ['通知渠道',setup.notifications_enabled && !!channels && setup.trading_alerts,!setup.notifications_enabled ? '未启用' :
      !channels ? '未配置完整渠道' : !setup.trading_alerts ? '未勾选交易事件' : channels+' 已配置'],
  ]
  return <ul className="setup-list">{rows.map(([name,ok,detail]) =>
    <li key={name}><strong><span className={ok?'green':'yellow'}>{ok?'✓':'○'}</span> {name}</strong><small>{detail}</small></li>)}</ul>
}

export function MarketOverview({api,account,monitor:m,refresh,openSettings}:{
  api:Api;account?:Account;monitor?:Monitor;refresh:()=>Promise<void>;openSettings:()=>void
}) {
  const [loading,setLoading] = useState(false)
  const [message,setMessage] = useState('')
  const market = m?.market
  if (!m?.setup || !market) return null
  const {macro,stablecoins:stable,ranking,selection} = market
  const next = macro.next_event
  const minutes = next && Math.max(0,Math.ceil((Date.parse(next.timestamp) - Date.now()) / 60000))
  async function refreshMarket() {
    setLoading(true)
    setMessage('')
    try {
      const result = await api<{fresh:boolean}>('/ai/market/refresh',payload('POST',{}))
      await refresh()
      setMessage(result.fresh ? '行情情报已更新' : '行情仍不完整或已过期，请查看数据缺口')
    } catch (e) { setMessage((e as Error).message) }
    finally { setLoading(false) }
  }
  return <section className="panel setup" aria-label="托管就绪清单">
    <div className="section-head"><h2>托管就绪清单</h2><button onClick={openSettings}>检查接入设置</button></div>
    <Readiness account={account} monitor={m}/>
    <div className="section-head">
      <div className="mode-group"><h3>风险闸门</h3>
        <span className={m.gate?.allow_new_entries && market.fresh?'tag green':'tag yellow'}>
          {m.gate?.allow_new_entries && market.fresh?'情报允许入场':'暂停新开仓'}</span></div>
      <button onClick={refreshMarket} disabled={loading}>{loading?'正在更新情报…':market.external?'重读外部行情情报':'仅刷新行情情报'}</button>
    </div>
    <small>此操作不调用 AI，已启用的自动巡检仍按规则运行。</small>
    {message && <p role="status">{message}</p>}
    {!m.scan && !market.fresh && <p className="yellow">等待首次巡检，尚无可用行情快照。</p>}
    {!!selection.core_gaps?.length && <p className="yellow">数据缺口　{selection.core_gaps.join('、')}</p>}
    {!!(m.scan || market.fresh) && !!m.gate?.halt_reasons?.length && <p className="yellow">{m.gate.halt_reasons.join(' · ')}</p>}
    {market.headlines?.map((title,i)=><p key={i}>高危新闻 · {title}</p>)}
    {!!(m.scan || market.fresh) && !!m.gate?.caution_reasons?.length && <p>{m.gate.caution_reasons.join(' · ')}</p>}
    <div className="market-facts">
      <div><small>宏观事件{macro.macro_blackout_active ? ' · 静默中':''}</small>
        <strong>{next && minutes != null ? next.title+' · '+Math.floor(minutes/60)+' 小时 '+minutes%60+' 分钟后' :
          m.scan ? '近期无已知事件':'等待巡检'}</strong></div>
      <div><small>稳定币最大偏离 · 阈值 {number(stable.threshold_pct)}%</small>
        <strong className={stable.status === 'DEPEG' ? 'red' : stable.status === 'WARN' ? 'yellow' : ''}>
          {stable.max_deviation_pct == null ? '待更新' : number(stable.max_deviation_pct,4)+'%'}　USDT {number(stable.usdt_price,5)} · USDC {number(stable.usdc_price,5)}
        </strong></div>
    </div>
    <details><summary>观察池排名 · {ranking.length} 个已评分 · 门槛 {percent(selection.threshold)}</summary>
      {ranking.length ? <div className="table-wrap"><table><thead><tr><th>排名</th><th>合约</th><th>方向</th><th>置信度</th><th>筛选结果</th></tr></thead>
        <tbody>{ranking.map((row,i)=><tr key={row.symbol}><td>{i+1}</td><td>{coin(row.symbol)}</td>
          <td>{row.direction==='LONG'?'多':row.direction==='SHORT'?'空':'—'}</td><td>{percent(row.calibrated_confidence)}</td>
          <td>{row.selected?'精选':row.filter_note_zh || '观察'}</td></tr>)}</tbody></table></div> :
        <p>本轮暂无可评分标的</p>}
    </details>
  </section>
}
