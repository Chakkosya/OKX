import '@testing-library/jest-dom/vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { Dashboard } from './Dashboard'
import type { Api } from './api'

const instrument = 'SOL-USDT-SWAP'
const slot = { source:'none',configured:false }
const account = { mode:'paper', net_equity_usdt:'20000',net_open_usdt:'5',positions:[],control:'RUNNING',
  ai_configured:true,auto:true,feed:'paper',wake:{} }
const budget = { instrument, leverage:2,direction:'long',contracts:'10',margin_usdt:'500',max_loss_usdt:'51',
  net_rr:'1.8',liquidation_price:'50' }

function setup(data: Record<string,unknown>={}) {
  vi.stubGlobal('WebSocket',class {close(){} })
  const db: Record<string,unknown> = {
    '/ai/monitor':null, '/control/status':{control:'RUNNING'}, '/account':{...account}, '/journal':{curve:[{timestamp:1,equity:'20000'}],trades:[]}, '/ai/plans':[], '/ai/history':[],
    '/integrations':{active_mode:'paper',okx:{demo:slot,live:slot},ai:{provider:'openai_compatible',model:'',base_url:'',
      timeout_seconds:45,execution_mode:'advisory',allow_live_auto:false},voters:[],auto_wake:true,modal_enabled:false,
      modal_app:'okx-market-intel',voting:false,ai_risk_gate_enabled:false}, '/risk':{},'/v1/intel/config':{notifications:{}},
    '/integrations/ai/agy-status':{session:{state:'idle'}},
    '/control/breakeven':{results:[{instrument,detail:'已保本保护'}]}, ...data,
  }
  const calls: [string,Record<string,unknown>][] = []
  const api = (async (path: string, options?: RequestInit) => {
    if (options) calls.push([path,JSON.parse(String(options.body || '{}'))])
    if (path === '/control/stop-and-close') db['/account'] = {...account,control:'STOP_CLOSING'}
    if (path === '/integrations/ai/test') return {ok:false,detail:'OpenAI HTTP 429 · 额度不足'}
    if (path === '/integrations/ai' || path === '/integrations/okx') return db['/integrations']
    if (db[path] instanceof Error) throw db[path]
    return db[path] ?? {}
  }) as Api
  render(<Dashboard api={api} logout={async()=>{}}/>)
  return {calls,user:userEvent.setup()}
}

afterEach(() => {cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks()})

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
  expect(screen.getByText('压力测试 · Modal')).toBeVisible()
  expect(screen.getByText('同类行情回放 · 本地降级')).toBeVisible()
  await user.click(screen.getByText('批准剧本'))
  expect(calls).toContainEqual(['/ai/proposals/p1/execute',{}])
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
  expect(calls.map(c=>c[0])).toEqual(['/integrations/ai/agy-login/start','/integrations/modal/login'])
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

it('opens automatic logs and shows score gaps, news, execution and actual result',async () => {
  const record = {audit_id:'abc',created_at:new Date().toISOString(),summary:'条件未满足',action:'hold',source:'automatic',
    model_called:false,analysis:{},votes:[],tools:[],evidence:{market_diagnosis:'BTC 4H 缺最新收盘 K 线',candidate_comparison:{SOL:'距门槛差 4 个百分点'},
    news:[{title:'订单簿异常',source:'市场',published_at:new Date().toISOString()}],remaining_blocks:[],degraded:[]}}
  const closed = {...record,audit_id:'def',summary:'趋势延续',action:'create_trade_plan',
    events:[{at:1,detail:'第一档止盈成交 5 张'}],trade:{instrument,direction:'long',strategy_type:'trend_pullback',closed_at:27,entry_price:'100',exit_price:'120',
    exit_reason:'take_profit_final',net_pnl_usdt:'50',stress:{expected_value_usdt:'18'}}}
  const {user} = setup({'/ai/logs?kind=all&q=&offset=0':{items:[record],total:1},
    '/ai/logs?kind=closed&q=&offset=0':{items:[closed],total:1}})
  await user.click(screen.getByText('托管日志'))
  await user.click(await screen.findByText('条件未满足'))
  expect(screen.getByText(/4H 缺最新/)).toBeVisible()
  expect(screen.getByText(/距门槛差/)).toBeVisible()
  expect(screen.getByText('订单簿异常')).toBeVisible()
  await user.click(screen.getByText('已平仓复盘'))
  await user.click(await screen.findByText('趋势延续'))
  expect(screen.getByText(/第一档止盈成交/)).toBeVisible()
  expect(screen.getByText(/实际净损益/)).toBeVisible()
})
