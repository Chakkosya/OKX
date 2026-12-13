import '@testing-library/jest-dom/vitest'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { Dashboard } from './Dashboard'
import { logTime } from './time'
import type { Api } from './api'

const instrument = 'SOL-USDT-SWAP'
const slot = { source:'none',configured:false }
const account = { mode:'paper', net_equity_usdt:'20000',net_open_usdt:'5',positions:[],control:'RUNNING',
  ai_configured:true,auto:true,feed:'paper',wake:{} }
const budget = { instrument, leverage:2,direction:'long',contracts:'10',margin_usdt:'500',max_loss_usdt:'51',
  net_rr:'1.8',liquidation_price:'50' }

function setup(data: Record<string,unknown>={}) {
  let emit: (kind?:'quote'|'update')=>void = ()=>{}
  vi.stubGlobal('WebSocket',class {
    readyState=1
    onmessage?: (e:{data:string})=>void
    constructor() { emit = (type='quote')=>this.onmessage?.({data:JSON.stringify({type})}) }
    close(){}
  })
  const db: Record<string,unknown> = {
    '/ai/monitor':null, '/control/status':{control:'RUNNING'}, '/account':{...account}, '/journal':{curve:[{timestamp:1,equity:'20000'}],trades:[]}, '/ai/plans':[], '/ai/history':[],
    '/integrations':{active_mode:'paper',okx:{demo:slot,live:slot},ai:{provider:'openai_compatible',model:'',base_url:'',
      timeout_seconds:45,execution_mode:'advisory',allow_live_auto:false},voters:[],auto_wake:true,modal_enabled:false,
      modal_app:'okx-market-intel',voting:false,ai_risk_gate_enabled:false}, '/risk':{},'/v1/intel/config':{notifications:{}},
    '/integrations/ai/agy-status':{session:{state:'idle'}},
    '/control/breakeven':{results:[{instrument,detail:'已保本保护'}]}, ...data,
  }
  const methods:string[] = []
  const reads:string[] = []
  const calls: [string,Record<string,unknown>][] = []
  const api = (async (path: string, options?: RequestInit) => {
    if (!options) reads.push(path)
    if (options) methods.push(options.method || 'GET')
    if (options) calls.push([path,JSON.parse(String(options.body || '{}'))])
    if (path === '/control/stop-and-close') db['/account'] = {...account,control:'STOP_CLOSING'}
    if (path === '/integrations/ai/test') return {ok:false,detail:'OpenAI HTTP 429 · 额度不足'}
    if (path === '/integrations/ai' || path === '/integrations/okx') return db['/integrations']
    if (db[path] instanceof Error) throw db[path]
    return db[path] ?? {}
  }) as Api
  render(<Dashboard api={api} logout={async()=>{}}/>)
  return {calls,methods,reads,db,emit,user:userEvent.setup()}
}

afterEach(() => {cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks()})

it('renders automatic custody, scans without chat and omits manual and grid controls',async () => {
  const {user,calls} = setup()
  expect(await screen.findByText('当前空仓观望')).toBeVisible()
  expect(screen.getByText('全自动托管中')).toBeVisible()
  expect(screen.getByRole('img',{name:'账户净值曲线'})).toBeVisible()
  expect(screen.queryByText(/手动下单|提交订单|网格|活动挂单|回测|启动策略/)).not.toBeInTheDocument()
  await user.click(screen.getByText(/扫描全市场/))
  expect(calls).toContainEqual(['/ai/analyze',{instruction:'',auto_execute:true,background:true}])
  await user.click(screen.getByText('模拟币种标记价'))
  await user.type(screen.getByLabelText('合约'),instrument)
  await user.type(screen.getByLabelText('标记价'),'105')
  await user.click(screen.getByText('应用'))
  expect(calls).toContainEqual(['/account/paper-mark',{instrument,price:'105'}])
})

it('protects one or all positions and requires confirmation to close',async () => {
  const {user,calls} = setup({'/account':{...account,mode:'shadow',positions:[{...budget,side:'long',mark_price:'110'}]}})
  await user.click(await screen.findByRole('button',{name:'移至保本'}))
  expect(calls).toContainEqual(['/control/breakeven',{instrument}])
  expect(await screen.findByText(/已保本保护/)).toBeVisible()
  expect(screen.queryByText('模拟币种标记价')).toBeNull()
  await user.click(screen.getByText(/一键全仓保本/))
  expect(calls).toContainEqual(['/control/breakeven',{}])
  vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  const stop = screen.getByText('停止交易并一键全平')
  await user.click(stop)
  expect(calls).toHaveLength(2)
  await user.click(stop)
  expect(await screen.findByText('正在确认全平…')).toBeVisible()
  expect(stop).toBeDisabled()
  expect(screen.queryByText('恢复 AI 托管')).toBeNull()
})

it('shows the comparison, votes, budget, stress test, replay and approval',async () => {
  const {user,calls} = setup({'/ai/history':[{summary:'趋势持续',analysis:{candidate_comparison:{[instrument]:'相对强势',ETH:'收益偏低'}},
    created_at:new Date().toISOString(),votes:[{model:'A',approve:true}],budget_preview:budget,tools:[],
    stress:{engine:'modal',expected_value_usdt:'12'},replay:{engine:'local_fallback',sample_size:2,win_rate:.5}}],
    '/ai/plans':[{...budget,plan_id:'p1',status:'PENDING_APPROVAL',legs:[],entry_cancel_rules:{},post_entry_triggers:{},budget_preview:budget}]})
  expect(await screen.findByText('收益偏低')).toBeVisible()
  expect(screen.getByText('投票表决')).toBeVisible()
  await user.click(screen.getByText('专业压测与工具轨迹'))
  expect(screen.getByText('压力测试 · Modal')).toBeVisible()
  expect(screen.getByText('同类行情回放 · 本地降级')).toBeVisible()
  await user.click(screen.getByText('批准剧本'))
  expect(calls).toContainEqual(['/ai/proposals/p1/execute',{}])
})

it('shows the estimated margin, equity share and coin amount before opening the plan budget', async () => {
  const algo = {...budget,instrument:'ALGO-USDT-SWAP',leverage:1,direction:'short',contracts:'2',base_size:'20',
    margin_usdt:'1.951',notional_usdt:'1.951',max_loss_usdt:'0.07'}
  const {user} = setup({
    '/account':{...account,net_equity_usdt:'40'},
    '/ai/plans':[{...algo,plan_id:'p1',status:'ARMED',strategy_type:'trend_pullback',budget_preview:algo,
      legs:[{price:'0.09755',contracts:'2',base_size:'20',state:'waiting'}],entry_cancel_rules:{},post_entry_triggers:{}}],
  })
  const estimate = await screen.findByText('预计投入')
  expect(estimate).toBeVisible()
  expect(estimate).toHaveTextContent('预计投入 1.951 USDT')
  expect(screen.getByText('占账户净值 4.88%')).toBeVisible()
  expect(screen.getByText(/限价 0.09755 → 2 张 = 20 ALGO/)).toBeVisible()
  await user.click(screen.getByText('查看预算'))
  expect(screen.getByText('预计止损亏损').parentElement).toHaveTextContent('0.07 USDT')
})

it('excludes a cancelled entry from the estimate and skips the share when equity is zero', async () => {
  setup({
    '/account':{...account,net_equity_usdt:'0'},
    '/ai/plans':[{...budget,plan_id:'p1',status:'ARMED',budget_preview:budget,entry_cancel_rules:{},post_entry_triggers:{},
      legs:[{price:'100',contracts:'4',base_size:'4',state:'cancelled'},{price:'100',contracts:'6',base_size:'6',state:'waiting'}]}],
  })
  expect(await screen.findByText('预计投入')).toHaveTextContent('预计投入 300 USDT')
  expect(screen.queryByText(/占账户净值/)).toBeNull()
})

it('separates used margin, pending entry margin and full position value at 2×', async () => {
  const full = {...budget,base_size:'10',notional_usdt:'1000'}
  setup({
    '/account':{...account,positions:[{...budget,side:'long',contracts:'4',base_size:'4',margin_usdt:'200'}]},
    '/ai/plans':[{...full,plan_id:'p1',status:'ACTIVE',budget_preview:full,entry_cancel_rules:{},post_entry_triggers:{},
      legs:[{price:'100',contracts:'4',base_size:'4',state:'filled'},{price:'100',contracts:'6',base_size:'6',state:'waiting'}]}],
  })
  const position = await screen.findByText('当前持仓 4 张 = 4 SOL')
  expect(position.parentElement).toHaveTextContent('已占用保证金 200 USDT')
  expect(screen.getByText(/本档预计投入 300 USDT/)).toBeVisible()
  expect(screen.queryByText('预计投入')).toBeNull()
  expect(screen.getByText('预算保证金').parentElement).toHaveTextContent('500 USDT')
  expect(screen.getByText('仓位价值').parentElement).toHaveTextContent('1,000 USDT')
})

it('tests unsaved credentials, saves voters and requires explicit live consent',async () => {
  const {user,calls} = setup()
  await user.click(screen.getByText('接入与风控设置'))
  await user.type(await screen.findByLabelText('模拟盘 API Key'),'demo')
  await user.click(screen.getByText('保存模拟盘密钥'))
  expect(calls[0][0]).toBe('/integrations/okx')
  await user.click(screen.getByText('OKX 实盘'))
  const enable = screen.getByText('确认切换至 OKX 实盘')
  expect(enable).toBeDisabled()
  await user.click(screen.getByLabelText(/确认承担实盘交易风险/))
  await user.type(screen.getByPlaceholderText('ENABLE LIVE'),'ENABLE LIVE')
  expect(enable).toBeEnabled()
  await user.click(screen.getByText('取消'))
  await user.type(screen.getByLabelText('AI API Key'),'draft')
  await user.type(screen.getByLabelText('模型名称'),'A')
  await user.click(screen.getByText('测试 AI 连通性'))
  expect(await screen.findByText(/HTTP 429/)).toBeVisible()
  expect(calls[1][1]).toMatchObject({model:'A',api_key:'draft'})
  await user.click(screen.getByText('全自动托管'))
  await user.click(screen.getByLabelText(/启用投票/))
  await user.click(screen.getByText('添加评审模型'))
  await user.type(screen.getByLabelText('评审模型 1'),'B')
  await user.click(screen.getByText('保存 AI 配置'))
  await waitFor(() => expect(calls[2][1]).toMatchObject({voting:true,auto_wake:true,execution_mode:'auto',voters:[{model:'B'}]}))
})

it('continues showing unconfirmed close while the account request is unavailable',async () => {
  setup({'/control/status':{control:'STOP_CLOSING'},'/account':new Error('账户不可用')})
  expect(await screen.findByText('正在确认全平…')).toBeVisible()
  expect(screen.getByText('停止交易并一键全平')).toBeDisabled()
  expect(screen.queryByText('已安全全平并停机')).toBeNull()
})

it('only offers resume after the account is flat',async () => {
  const {user,calls} = setup({'/account':{...account,control:'STOPPED'}})
  expect(await screen.findByText('已安全全平并停机')).toBeVisible()
  await user.click(screen.getByText('恢复 AI 托管'))
  expect(calls).toContainEqual(['/control/resume',{}])
})

it('keeps unsaved credentials tied to the selected AI provider and endpoint',async () => {
  const {user} = setup()
  await user.click(screen.getByText('接入与风控设置'))
  await user.type(await screen.findByLabelText('AI API Key'),'local-draft')
  await user.type(screen.getByLabelText('Base URL'),'https://other.example/v1')
  expect(screen.getByLabelText('AI API Key')).toHaveValue('')
  await user.type(screen.getByLabelText('AI API Key'),'other-draft')
  await user.click(screen.getByText('Google Gemini API'))
  expect(screen.getByLabelText('AI API Key')).toHaveValue('')
})

it('shows automation status, model failure and separate per-symbol exit', async () => {
  const {user,calls} = setup({
    '/account': {...account, positions:[{...budget,side:'long'}],risk:{max_concurrent_plans:2,max_portfolio_risk_pct:'4'}},
    '/ai/monitor': {models:[{model:'A',role:'主模型',error:'HTTP 429',failures:1}],wake:{},scanned:216,
                    universe:40,candidates:[],filtered:{置信度未达到门槛:40},reserved_usdt:'20',exits:[]},
  })
  expect(await screen.findByText(/216/)).toBeVisible()
  expect(screen.getByText(/本轮无精选 · 40 个置信度未达到门槛/)).toBeVisible()
  expect(screen.getByText(/HTTP 429/)).toBeVisible()
  await user.click(screen.getByText('运行日志与模型健康'))
  expect(screen.getByText(/连续失败 1/)).toBeVisible()
  vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  await user.click(screen.getByText('单币退出'))
  expect(calls).toHaveLength(0)
  await user.click(screen.getByText('单币退出'))
  expect(calls[0][0]).toBe('/control/exit/'+instrument)
  await user.click(screen.getByText('暂停新开仓'))
  expect(calls[1][0]).toBe('/control/pause')
})

it('requires two independent reviewers in strict mode and tests backup separately', async () => {
  const {user,calls} = setup()
  await user.click(screen.getByText('接入与风控设置'))
  await user.click(await screen.findByText('添加备用模型'))
  await user.type(screen.getByLabelText('备用模型名'),'reserve')
  await user.click(screen.getByText('测试备用'))
  expect(calls[0][1]).toMatchObject({model:'reserve',primary:false,backup:true})
  await user.click(screen.getByText(/严格 ·/))
  await user.click(screen.getByText('添加评审模型'))
  expect(screen.getByText('保存 AI 配置')).toBeDisabled()
  await user.type(screen.getByLabelText('评审模型 1'),'risk')
  await user.click(screen.getByText('添加评审模型'))
  await user.type(screen.getByLabelText('评审模型 2'),'counter')
  await user.click(screen.getByText('保存 AI 配置'))
  expect(calls[1][1]).toMatchObject({review_mode:'strict',voting:true,backup:{model:'reserve'}})
})


it('keeps both account logins visible with an OpenAI primary and exposes their authorization links',async () => {
  const {user,calls} = setup({
    '/integrations/ai/agy-status':{installed:true,version:'1.5',session:{state:'idle'}},
    '/integrations/ai/agy-login/start':{state:'awaiting_code',running:true,auth_url:'https://accounts.google.com/auth'},
    '/integrations/modal/status':{installed:true,state:'idle'},
    '/integrations/modal/login':{running:true,auth_url:'https://modal.com/login',code:'ABCD'},
  })
  await user.click(screen.getByText('接入与风控设置'))
  await user.click(await screen.findByRole('button',{name:'登录 AGY'}))
  expect(await screen.findByText(/打开 Google 授权页/)).toHaveAttribute('href','https://accounts.google.com/auth')
  await user.click(screen.getByText('登录 Modal'))
  expect(await screen.findByText(/打开 Modal 授权页/)).toHaveAttribute('href','https://modal.com/login')
  expect(screen.getByText('ABCD')).toBeVisible()
  expect(calls[1][1]).toEqual({app:'okx-market-intel'})
  expect(calls.map(c=>c[0])).toEqual(['/integrations/ai/agy-login/start','/integrations/modal/login'])
})

it('shows a failed cloud trial separately from the saved login and shows runtime diagnostics in Beijing time', async () => {
  const at='2026-12-12T21:19:37Z'
  const {user,calls}=setup({'/account':{...account,risk:{}},
    '/ai/monitor':{models:[],candidates:[],wake:{},modal:{enabled:true,month:'2026-12',reports:0,failures:73,history_misses:3,
      seconds:0,budget_usd:'30',estimated_usd:'0',last_failure:{at,app:'lab-test',stage:'压测',reason:'Modal 压测超时'}}},
    '/integrations/modal/status':{installed:true,logged_in:true,workspace:'lab',state:'check_failed',
      deployment_app:'okx-market-intel',check:{ok:false,detail:'压测试算失败，回放通过'}},
  })
  await user.click(await screen.findByText('运行日志与模型健康'))
  expect(screen.getByText(/失败回退 73 · 缺行情本地回放 3/)).toBeVisible()
  expect(screen.getByText(/lab-test · Modal 压测超时/)).toHaveTextContent(logTime(at))
  await user.click(screen.getByText('接入与风控设置'))
  expect(await screen.findByText('已登录 lab')).toBeVisible()
  expect(screen.getByText('压测试算失败，回放通过')).toHaveClass('red')
  expect(calls).toEqual([])
})

it('offers a confirmed Modal deployment for a missing app and keeps existing apps intact', async () => {
  const status = {installed:true,logged_in:true,workspace:'lab',state:'idle'}
  const {user,calls,db} = setup({
    '/integrations/modal/status':status,
    '/integrations/modal/test':{ok:false,reason:'app_not_found',environment:'main',detail:'找不到应用'},
    '/integrations/modal/deploy':{...status,state:'deploying',running:true,message:'正在部署'},
  })
  await user.click(screen.getByText('接入与风控设置'))
  await screen.findByText('已登录 lab')
  expect(screen.queryByText('部署云端计算')).toBeNull()
  const check = screen.getByText('检查云端应用')
  await user.click(check)
  const confirm = vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  await user.click(await screen.findByText('部署云端计算'))
  expect(calls).toEqual([['/integrations/modal/test',{app:'okx-market-intel'}]])
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('lab 的「main」'))
  db['/integrations/modal/status'] = {...status,state:'deployed',deployment_app:'okx-market-intel',message:'压测与回放函数可用'}
  await user.click(screen.getByText('部署云端计算'))
  expect(calls[1]).toEqual(['/integrations/modal/deploy',{app:'okx-market-intel'}])
  expect(await screen.findByText('部署中…')).toBeDisabled()
  expect(screen.getByText('断开 Modal')).toBeDisabled()
  expect(await screen.findByText('压测与回放函数可用',{}, {timeout:3500})).toBeVisible()
  await user.type(screen.getByLabelText('Modal 应用名称'),'-other')
  expect(screen.queryByText('压测与回放函数可用')).toBeNull()
  db['/integrations/modal/test'] = {ok:false,reason:'missing_functions',detail:'缺少回放函数'}
  await user.click(check)
  expect(await screen.findByText('缺少回放函数')).toBeVisible()
  expect(screen.queryByText('部署云端计算')).toBeNull()
})

it('saves confidence as a fraction, model-specific effort levels and custom strategy text',async () => {
  const {user,calls} = setup()
  await user.click(screen.getByText('接入与风控设置'))
  const threshold=await screen.findByLabelText('最低置信度（%）')
  await user.clear(threshold)
  await user.type(threshold,'55')
  await user.type(screen.getByLabelText('策略提示词'),'按量价判断')
  await user.selectOptions(screen.getByLabelText('主模型思维强度'),'high')
  await user.click(screen.getByText('添加备用模型'))
  await user.type(screen.getByLabelText('备用模型名'),'backup')
  await user.selectOptions(screen.getByLabelText('备用模型思维强度'),'low')
  await user.click(screen.getByText('添加评审模型'))
  await user.selectOptions(screen.getByLabelText('评审 1 思维强度'),'medium')
  await user.click(screen.getByText('保存 AI 配置'))
  expect(calls[0][1]).toMatchObject({confidence_threshold:.55,strategy_prompt:'按量价判断',reasoning_effort:'high',
    backup:{reasoning_effort:'low'},voters:[{reasoning_effort:'medium'}]})
})

it('renders instants once in Shanghai and keeps the current clock separate from old decisions', async () => {
  const utc = '2026-12-12T23:43:51Z'
  const epoch = Date.parse(utc)
  for (const stamp of [utc,utc.slice(0,-1),'2026-12-13T07:43:51+08:00',epoch,epoch/1000,String(epoch)]) {
    expect(logTime(stamp)).toBe('2026/12/13 07:43:51')
  }
  expect(logTime('2026-12-12T15:43:51Z')).toBe('2026/12/12 23:43:51')
  expect(logTime('2026/12/12 23:43:51')).toBe('2026/12/12 23:43:51')
  vi.useFakeTimers()
  setup({'/ai/monitor':{server_time:epoch/1000},
    '/ai/history':[{created_at:'2026-12-12T15:43:51Z',completed_at:'2026-12-12T15:44:21Z',
      action:'hold',analysis:{},summary:'等待行情',votes:[],tools:[]}]})
  await act(async()=>{})
  expect(screen.getByText('2026/12/13 07:43:51')).toBeVisible()
  expect(screen.getByText('评估完成 2026/12/12 23:44:21')).toBeVisible()
  expect(screen.getByText('评估开始 2026/12/12 23:43:51')).toBeVisible()
  await act(()=>vi.advanceTimersByTimeAsync(1000))
  expect(screen.getByText('2026/12/13 07:43:52')).toBeVisible()
})

it('opens automatic logs and shows score gaps, news, execution and actual result',async () => {
  const record = {audit_id:'abc',created_at:'2026-12-12T16:19:37Z',summary:'条件未满足',action:'hold',source:'automatic',
    format_retry:{turn:5,model:'primary',issues:'analysis.key_levels 应为文本'},
    model_called:true,analysis:{},votes:[],tools:[],evidence:{market_diagnosis:'BTC 4H 缺最新收盘 K 线',candidate_comparison:{SOL:'距门槛差 4 个百分点'},
    news:[{title:'订单簿异常',source:'市场',published_at:new Date().toISOString()}],remaining_blocks:[],degraded:[]}}
  const closed = {...record,audit_id:'def',summary:'趋势延续',action:'create_trade_plan',
    events:[{at:Date.parse('2026-12-12T16:28:00Z') / 1000,detail:'第一档止盈成交 5 张'}],trade:{instrument,direction:'long',strategy_type:'trend_pullback',closed_at:Date.parse('2026-12-12T23:43:51Z')/1000,entry_price:'100',exit_price:'120',
    exit_reason:'take_profit_final',net_pnl_usdt:'50',stress:{expected_value_usdt:'18'}}}
  const {user} = setup({'/ai/logs?kind=all&q=&offset=0':{items:[record],total:1},
    '/ai/logs?kind=closed&q=&offset=0':{items:[closed],total:1}})
  await user.click(screen.getByText('托管日志'))
  await user.click(await screen.findByText('条件未满足'))
  expect(screen.getByText(/2026\/12\/13 00:19:37.*自动唤醒/)).toBeVisible()
  expect(screen.getByText(/4H 缺最新/)).toBeVisible()
  expect(screen.getByText(/第 5 轮.*格式修正.*analysis.key_levels 应为文本/)).toBeVisible()
  expect(screen.getByText(/距门槛差/)).toBeVisible()
  expect(screen.getByText('订单簿异常')).toBeVisible()
  await user.click(screen.getByText('已平仓复盘'))
  await user.click(await screen.findByText('趋势延续'))
  expect(screen.getByText(/平仓 2026\/12\/13 07:43:51/)).toBeVisible()
  expect(screen.getByText('2026/12/13 00:28:00')).toBeVisible()
  expect(screen.getByText(/第一档止盈成交/)).toBeVisible()
  expect(screen.getByText(/实际净损益/)).toBeVisible()
})

it('coalesces quote bursts without reading logs and retains changes during a slow request',async()=>{
  vi.useFakeTimers()
  const {reads,db,emit} = setup()
  await act(async()=>{})
  reads.length=0
  let resolve!: (a:typeof account)=>void
  db['/account'] = new Promise<typeof account>(done=>{resolve=done})
  for (let i=0;i<1000;i++) emit()
  await act(()=>vi.advanceTimersByTimeAsync(1000))
  expect(reads).toEqual(['/account'])
  emit('update')
  for (let i=0;i<1000;i++) emit()
  await act(()=>vi.advanceTimersByTimeAsync(3000))
  expect(reads).toEqual(['/account'])
  db['/account'] = {...account,net_equity_usdt:'22000'}
  await act(async()=>{resolve(account)})
  await act(()=>vi.advanceTimersByTimeAsync(1000))
  expect(reads.filter(p=>p==='/account')).toHaveLength(2)
  expect(reads.filter(p=>p==='/journal')).toHaveLength(1)
  expect(reads.filter(p=>p==='/ai/history')).toHaveLength(1)
  expect(screen.getByText('22,000')).toBeVisible()
  reads.length=0
  for (let j=0;j<5;j++) {
    for (let i=0;i<250;i++) emit()
    await act(()=>vi.advanceTimersByTimeAsync(1000))
  }
  expect(reads).toEqual(Array(5).fill('/account'))
  await act(()=>vi.advanceTimersByTimeAsync(10000))
  expect(reads.filter(p=>p==='/journal')).toHaveLength(1)
})

it('tests an OKX draft, keeps the AI draft across OKX saves and warns before leaving',async()=>{
  const {user,calls} = setup({'/integrations/okx/test':{ok:true,latency_ms:9,cash_usdt:12}})
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(false)
  await user.click(screen.getByText('接入与风控设置'))
  await user.type(await screen.findByLabelText('策略提示词'),'保持趋势')
  await user.type(screen.getByLabelText('模拟盘 API Key'),'demo')
  await user.type(screen.getByLabelText('模拟盘 API Secret'),'pass')
  await user.type(screen.getByLabelText('模拟盘 Passphrase'),'phrase')
  await user.click(screen.getByText('测试模拟盘连接'))
  expect(calls).toEqual([['/integrations/okx/test',{target:'demo',api_key:'demo',api_secret:'pass',passphrase:'phrase'}]])
  expect(await screen.findByText('OKX 模拟盘连接正常')).toBeVisible()
  await user.click(screen.getByText('保存模拟盘密钥'))
  expect(screen.getByLabelText('策略提示词')).toHaveValue('保持趋势')
  await user.click(screen.getByText('收益与 AI 托管'))
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(screen.getByLabelText('策略提示词')).toHaveValue('保持趋势')
  await user.click(screen.getByText('保存 AI 配置'))
  await user.click(screen.getByText('收益与 AI 托管'))
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(await screen.findByText('当前空仓观望')).toBeVisible()
})

it('tests saved channels, reports partial failure and clears one webhook without resending masks',async()=>{
  const {user,calls} = setup({
    '/v1/intel/config':{notifications:{enabled:true,notify_on_open:true,notify_on_close:true,notify_on_error:false,
      feishu_webhook_url:'***1234',generic_webhook_url:'***5678'}},
    '/v1/intel/notify/test':{results:[{channel:'feishu',ok:false,detail:'渠道拒绝消息'},{channel:'generic',ok:true,detail:'发送成功'}]},
  })
  await user.click(screen.getByText('接入与风控设置'))
  const send = await screen.findByText('发送测试通知')
  await user.click(send)
  expect(await screen.findByRole('alert')).toHaveTextContent('飞书 · 渠道拒绝消息')
  expect(screen.getByRole('alert')).toHaveTextContent('通用 Webhook · 发送成功')
  await user.click(screen.getByRole('button',{name:'清空飞书 Webhook'}))
  await user.click(screen.getByLabelText('开仓'))
  await user.click(screen.getByLabelText('异常'))
  expect(send).toBeDisabled()
  await user.click(screen.getByText('保存通知设置'))
  expect(calls[1]).toEqual(['/v1/intel/config',{notifications:{clear_feishu:true,notify_on_open:false,notify_on_error:true}}])
  expect(send).toBeEnabled()
})

it('saves independent time limits for reasoning, pressure tests and strict voting',async()=>{
  const {user,calls} = setup()
  await user.click(screen.getByText('接入与风控设置'))
  await user.click(await screen.findByText('添加备用模型'))
  await user.type(screen.getByLabelText('备用模型名'),'backup')
  await user.click(screen.getByText(/严格 ·/))
  await user.click(screen.getByText('添加评审模型'))
  await user.click(screen.getByText('添加评审模型'))
  const fill = async(label:string,value:string)=>{
    const input = screen.getByLabelText(label)
    await user.clear(input)
    await user.type(input,value)
  }
  await fill('主模型单次超时（秒）','240')
  await fill('备用单次超时（秒）','100')
  await fill('评审 1 单次超时（秒）','60')
  await fill('评审 2 单次超时（秒）','120')
  await fill('压测或回放单次超时（秒）','25')
  expect(screen.getByText(/选币上限 2200 秒/)).toBeVisible()
  await fill('整轮超时（秒，0 为自动）','320')
  await user.click(screen.getByText('保存 AI 配置'))
  expect(calls[0][1]).toMatchObject({timeout_seconds:240,tool_timeout_seconds:25,decision_timeout_seconds:320,
    backup:{timeout_seconds:100},voters:[{timeout_seconds:60},{timeout_seconds:120}]})
})

it('shows readiness and market risk on the console and requests a market-only scan',async()=>{
  const {user,calls} = setup({
    '/account':{...account,auto:false,ai_execution_mode:'auto',risk:{max_concurrent_plans:2,max_portfolio_risk_pct:'4'}},
    '/ai/monitor':{models:[{model:'A',role:'主模型'}],candidates:[],wake:{},universe:2,
      setup:{mode:'paper',channel_configured:true,ai_configured:true,auto_wake:false,channels:['telegram'],notifications_enabled:true,trading_alerts:true},
      market:{fresh:true,selection:{threshold:.62},macro:{next_event:{title:'CPI',timestamp:new Date(Date.now()+3600000).toISOString()}},
        stablecoins:{max_deviation_pct:.32,threshold_pct:.5},ranking:[{symbol:instrument,calibrated_confidence:.61,filter_note_zh:'低于入选门槛'}]}},
    '/ai/market/refresh':{fresh:true}
  })
  expect(await screen.findByText('主模型 待测试')).toBeVisible()
  expect(screen.getByText('事件自动唤醒已关闭')).toBeVisible()
  expect(screen.getByText(/Telegram 已配置/)).toBeVisible()
  expect(screen.getByText(/0.32%/)).toBeVisible()
  expect(screen.getByText(/CPI ·/)).toBeVisible()
  expect(screen.getByRole('link',{name:/市场情报/})).toHaveAttribute('href','/intel.html')
  await user.click(screen.getByText(/观察池排名/))
  expect(screen.getByText('低于入选门槛')).toBeVisible()
  await user.click(screen.getByText('仅刷新行情情报'))
  expect(await screen.findByText('行情情报已更新')).toBeVisible()
  expect(calls).toEqual([['/ai/market/refresh',{}]])
})

it('explains the funnel and opens individual stress checks in Chinese',async()=>{
  const names=['行情新鲜度','风险闸门','候选筛选','AI 对比','压测与风控','多模型表决','剧本状态']
  const {user}=setup({'/ai/history':[{
    created_at:new Date().toISOString(),action:'hold',summary:'等待确认',outcome:'stress_rejected',
    funnel:names.map(name=>({name,status:'pass',note:'完成'})),votes:[],
    analysis:{plain_brief:{big_picture:'大盘回暖',why_this_coin:'强于大盘',battle_plan:'等回踩',
      risk_reward_plain:'预算 10 USDT',lesson_takeaway:'顺势而为'},re_evaluate_trigger:'SOL 回到 100 复查'},
    tools:[{tool:'simulate_trade_plan',turn:2,args:{instrument,strategy_type:'trend_pullback',entries:[{price:'100'}],hard_stop_loss:'95',tp1:'110',tp2:'120',leverage:2},
      result:{rejected:'尾险超限',checks:[{name:'强平尾险',actual:0.02,limit:0.01,passed:false,note:'要求 ≤ 0.01'}]}}],
    diagnostics:{stage:'校验',error_detail:'价格不一致',raw_preview:'***'}
  }]})
  expect(await screen.findByText('压测未通过')).toBeVisible()
  expect(screen.getByRole('list',{name:'决策漏斗'}).children).toHaveLength(7)
  expect(screen.getByText('大盘回暖')).toBeVisible()
  expect(screen.getByText('SOL 回到 100 复查')).toBeVisible()
  expect(screen.getByText('强平尾险')).not.toBeVisible()
  await user.click(screen.getByText('专业压测与工具轨迹'))
  expect(screen.getByText('强平尾险')).toBeVisible()
  expect(screen.getByText(/顺势回踩/)).toBeVisible()
  expect(screen.getByText(/止损 95/)).toBeVisible()
  expect(screen.getByText(/尾险超限/)).toBeVisible()
  await user.click(screen.getByText('异常诊断详情'))
  expect(screen.getByText('价格不一致')).toBeVisible()
})

it('switches attribution windows and dismisses or restores a headline',async()=>{
  const news={id:'feed/1',severity:'HIGH',title:'提现暂停',source:'快讯',dismissed:false,expires_at:new Date().toISOString()}
  const monitor={models:[],candidates:[],wake:{},setup:{mode:'paper',channels:[]},market:{fresh:true,selection:{},macro:{},stablecoins:{},ranking:[]},
    decision_stats:{'24h':{total:1,by_outcome:{},block_reasons:{扫损概率:1}},'7d':{total:5,by_outcome:{},block_reasons:{行情过期:5}}},
    onboarding_progress:{paper_settled:1,shadow_settled:2,shadow_continuous_seconds:86400},news_alerts:[news]}
  const {user,calls,methods,db}=setup({'/account':{...account,risk:{}},'/ai/monitor':monitor})
  expect(await screen.findByText('扫损概率')).toBeVisible()
  await user.click(screen.getByText('7d'))
  expect(screen.getByText('行情过期')).toBeVisible()
  await user.click(screen.getByText(/新手三步实盘通行证/))
  expect(screen.getByText(/1 \/ 7 天/)).toBeVisible()
  db['/ai/monitor']={...monitor,news_alerts:[{...news,dismissed:true}]}
  await user.click(screen.getByText('标记误报并忽略'))
  expect(calls[0][0]).toBe('/v1/intel/news/feed%2F1/dismiss')
  await user.click(await screen.findByText('恢复'))
  expect(calls[1][0]).toBe(calls[0][0])
  expect(methods).toEqual(['POST','DELETE'])
})

it('opens the news settings from the alert and saves notify only without changing push preferences',async()=>{
  const monitor={models:[],candidates:[],wake:{},setup:{mode:'paper',channels:[]},
    market:{fresh:true,selection:{},macro:{},stablecoins:{},ranking:[],news_blackout_enabled:false},
    news_alerts:[{id:'hylo',severity:'HIGH',title:'Solana exploit',source:'RSS',expires_at:new Date().toISOString()}]}
  const {user,calls,db}=setup({'/account':{...account,risk:{}},'/ai/monitor':monitor,
    '/v1/intel/config':{news_emergency_exit:true,news_blackout_hours:6,notifications:{notify_on_black_swan:true}}})
  expect(await screen.findByText('高危 · 仅提醒')).toBeVisible()
  await user.click(screen.getByText('新闻风控设置'))
  const policy = await screen.findByRole('combobox',{name:'高危新闻处理'})
  expect(policy).toHaveValue('exit')
  await user.selectOptions(policy,'notify')
  db['/trading-profile']={risk:{},intel:{news_blackout_enabled:false},integrations:db['/integrations']}
  await user.click(screen.getByText('保存画像与风控限额'))
  expect(calls[0]).toEqual(['/trading-profile',{limits:{},news_blackout_enabled:false,news_emergency_exit:false}])
  expect(policy).toHaveValue('notify')
  expect(screen.getByLabelText('高危新闻')).toBeChecked()
})

it('fills the trading profile and saves advanced overrides with the selected style',async()=>{
  const {user,db,calls}=setup()
  const limits={max_leverage_major:2,max_risk_pct_equity:.5,max_portfolio_risk_pct:2,min_net_rr:1.5,require_positive_ev:true}
  const intel={majors_only:true,ai_fallback_top_k:2,min_confidence_threshold:.58}
  const steady={limits,intel,strategy_prompt:'等回踩'}
  const active={limits:{...limits,max_leverage_major:3,require_positive_ev:false},intel:{...intel,majors_only:false,ai_fallback_top_k:3},strategy_prompt:'寻找突破'}
  const view={...db['/integrations'] as object,trading_profile:'balanced',profiles:{steady,balanced:steady,active}}
  db['/integrations']=view
  db['/trading-profile']={risk:limits,intel,integrations:{...view,trading_profile:'steady',confidence_threshold:.58,strategy_prompt:'等回踩'}}
  await user.click(screen.getByText('接入与风控设置'))
  await user.click(await screen.findByText('积极机会型'))
  await user.click(screen.getByText('高级参数自定义'))
  expect(screen.getByLabelText('压测净期望必须为正')).not.toBeChecked()
  await user.click(screen.getByText(/稳健攒钱型 · 推荐新手/))
  expect(screen.getByLabelText('仅限主流龙头')).toBeChecked()
  expect(screen.getByLabelText('单笔最大亏损 %')).toHaveValue(.5)
  const rr=screen.getByLabelText('最低净盈亏比')
  await user.clear(rr)
  await user.type(rr,'1.6')
  await user.click(screen.getByText('保存画像与风控限额'))
  expect(calls[0][0]).toBe('/trading-profile')
  expect(calls[0][1]).toMatchObject({profile:'steady',limits:{min_net_rr:'1.6'},majors_only:true})
  expect(await screen.findByLabelText('策略提示词')).toHaveValue('等回踩')
})

it('shows calibration and controls decision memory from the custody log', async()=>{
  const m={calibration:{realization_ratio:.85,scenarios:[],voters:{}},decision_bias_alert:'警惕小赚大亏',
    playbook:[{id:'sample',scope:{regime:'TREND_BULL',strategy:'trend_pullback',category:'alt'},if:'同类候选',
      then:'等待量价确认',status:'active',support_count:8,contradict_count:2,oos_net_r:2.5,oos_wins:3,oos_losses:1,enabled:true}],
    samples:{executed_trade:8},pending:1,new_cases:2,consolidation_log:[],
    intel_patterns:[{driver:'macro',horizons:{'4h':{samples:7,hit_rate:.8,reliability:'high'}}}]}
  const {user,calls,methods}=setup({'/ai/memory':m,'/ai/logs?kind=all&q=&offset=0':{items:[],total:0}})
  await user.click(await screen.findByText('托管日志'))
  await user.click(screen.getByText('AI 进化记忆'))
  expect(await screen.findByText(/预期兑现比.*85%/)).toBeVisible()
  expect(screen.getByText(/支持 8.*反例 2.*样本外净 R 2.5/)).toBeVisible()
  expect(screen.getByText(/4h.*同向 80%/)).toBeVisible()
  expect(screen.getByText('警惕小赚大亏')).toBeVisible()
  await user.click(screen.getByRole('button',{name:'立即提纯'}))
  await user.click(screen.getByRole('button',{name:'停用'}))
  vi.spyOn(window,'confirm').mockReturnValue(true)
  await user.click(screen.getByRole('button',{name:'删除'}))
  expect(calls.slice(-3)).toEqual([['/ai/memory/consolidate',{}],['/ai/memory/rules/sample',{enabled:false}],['/ai/memory/rules/sample',{}]])
  expect(methods.slice(-3)).toEqual(['POST','PATCH','DELETE'])
})
