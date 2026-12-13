import { useState } from 'react'
import { payload, type Api } from './api'
import { logTime, timestampMs } from './time'
import { Hint } from './TradingGuide'
import { alignment, channelNames, coin, modes, number, percent, type Account, type Monitor } from './types'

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
  const [period,setPeriod] = useState<'24h'|'7d'>('24h')
  const market = m?.market
  if (!m?.setup || !market) return null
  const {macro,stablecoins:stable,ranking,selection} = market
  const macroView = m.market_macro_view
  const stats = m.decision_stats?.[period]
  const reasons = Object.entries(stats?.block_reasons ?? {}).sort((a,b)=>b[1]-a[1])
  const held = reasons.reduce((sum,[,n])=>sum+n,0)
  const highNewsAction = market.news_blackout_enabled === false ? '仅提醒' :
    market.news_emergency_exit ? '暂停开仓并退出持仓' : '暂停开仓'
  const next = macro.next_event
  const minutes = next && Math.max(0,Math.ceil((timestampMs(next.timestamp) - Date.now()) / 60000))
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
  async function toggleNews(id:string,dismissed:boolean) {
    setLoading(true)
    try {
      await api('/v1/intel/news/'+encodeURIComponent(id)+'/dismiss',{method:dismissed?'DELETE':'POST'})
      await refresh()
      setMessage(dismissed?'已恢复告警，风险闸门已更新':'已忽略这条新闻，风险闸门已更新')
    } catch (e) { setMessage((e as Error).message) }
    finally { setLoading(false) }
  }
  return <section className="panel setup" aria-label="托管就绪清单">
    {(macroView || stats) && <div className="monitor-grid big-picture">
      {macroView && <section className="inset"><div className="section-head"><h2>市场大局观</h2>
        <span className="tag">{market.fresh ? 'BTC · '+(account?.regime?.state_label_zh || '待确认') : '行情待更新'}</span></div>
        <p>市场广度<Hint term="市场广度"/> · 站上日线均线的比例</p>
        {([20,50] as const).map(n=><div className="bar-line" key={n}><small>EMA{n} · {macroView[`ema${n}_count`]} 个</small>
          <progress max={100} value={macroView[`above_ema${n}_pct`] ?? 0}/>
          <strong>{number(macroView[`above_ema${n}_pct`],1)}%</strong></div>)}
        <p><strong>资金轮动</strong>　{macroView.rotation_zh}</p>
        <small>近 7 日 BTC {number(macroView.btc_7d_pct)}% · 其他平均 {number(macroView.non_btc_7d_pct)}% · 相差 {number(macroView.btc_minus_others_pct)} 个百分点</small>
        <p className={macroView.crowding_level==='normal'?'':'yellow'}><strong>拥挤度</strong>　{macroView.crowding_warning_zh}</p>
        <small>平均资金费率<Hint term="资金费率"/> {number(macroView.avg_funding_rate_pct,4)}% · 24h 持仓量 {number(macroView.avg_oi_change_24h_pct)}% · 恐慌贪婪 {number(macroView.fear_greed_index)}</small>
      </section>}
      {stats && <section className="inset"><div className="section-head"><h2>未开单原因</h2><div className="mode-group">
        {(['24h','7d'] as const).map(p=><button key={p} aria-pressed={p===period} onClick={()=>setPeriod(p)}>{p}</button>)}</div></div>
        <small>共 {stats.total} 次决策 · 创建 {stats.by_outcome.plan_created || 0} 个剧本 · {held} 次未开单</small>
        {reasons.map(([reason,n])=><div key={reason} className="bar-line"><small>{reason}</small>
          <progress max={held} value={n}/><strong>{n} 次</strong></div>)}
        {!held && <p>这段时间暂无未开单记录。</p>}</section>}
    </div>}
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
    {!!m.news_alerts?.length && <section className="news-list">
      <div className="section-head"><h3>新闻告警</h3>
        {!market.external && <button onClick={openSettings}>新闻风控设置</button>}</div>
      {m.news_alerts.map(n=>
      <div className="news-row" key={n.id}>
        <div><strong className={n.dismissed?'muted':n.severity==='HIGH'?'red':'yellow'}>{n.dismissed?'已忽略':n.severity==='HIGH'?'高危 · '+highNewsAction:'常规提示'}</strong>　{n.title}
          <br/><small>{n.source} · 至 {logTime(n.expires_at)}{n.dismissed && ' · 本条不触发停开或平仓'}</small></div>
        {market.external ? <small>由外部情报源管理</small> : <button disabled={loading} onClick={()=>toggleNews(n.id,n.dismissed)}>{n.dismissed?'恢复':'标记误报并忽略'}</button>}
      </div>)}</section>}
    {!m.news_alerts?.length && market.headlines?.map((title,i)=><p key={i}>高危新闻 · {title}</p>)}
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
      {ranking.length ? <div className="table-wrap"><table><thead><tr><th>排名</th><th>合约</th><th>方向</th><th>置信度</th><th>多周期</th><th>筛选结果</th></tr></thead>
        <tbody>{ranking.map((row,i)=><tr key={row.symbol}><td>{i+1}</td><td>{coin(row.symbol)}</td>
          <td>{row.direction==='LONG'?'多':row.direction==='SHORT'?'空':'—'}</td><td>{percent(row.calibrated_confidence)}</td>
          <td>{alignment[row.mtf_alignment ?? ''] || '—'}</td><td>{row.selected && !row.fallback_candidate?'精选':row.filter_note_zh || '观察'}</td></tr>)}</tbody></table></div> :
        <p>本轮暂无可评分标的</p>}
    </details>
  </section>
}
