import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { payload, type Api } from './api'
import {
  number, modes, type Voter,

  type Effort,
  type AiExecutionMode,
  type AiProvider,
  type AiTestResult,
  type IntegrationsView,
  type OkxTestResult,
  type TradingMode,
} from './types'

import { ProviderAccounts } from './ProviderAccounts'
import { LimitsPanel } from './LimitsPanel'

const sourceLabel = { ui: '控制台已保存', env: '来自 .env', none: '未配置' } as const

const effortLabels = { auto:'模型默认',none:'关闭',minimal:'极低',low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高' }

function EffortSelect({provider,model,value,onChange,label}:{provider:AiProvider;model:string;value?:Effort;onChange:(level:Effort)=>void;label:string}) {
  const choices:Effort[] = provider === 'agy_cli' ? ['auto','none','low','medium','high','xhigh','max'] :
    provider === 'gemini_api' ? (!model || model.startsWith('gemini-2.5')) && (!model || model.includes('flash')) ?
      ['auto','none','low','medium','high'] : model.includes('flash') ? ['auto','minimal','low','medium','high'] :
      ['auto','low','medium','high'] : ['auto','none','minimal','low','medium','high','xhigh','max']
  return <label>{label}<select value={value ?? 'auto'} onChange={e=>onChange(e.target.value as Effort)}>
    {choices.map(level=><option key={level} value={level}>{effortLabels[level]}{level==='auto'?'':' · '+level}</option>)}
  </select></label>
}

export function IntegrationsPanel({ api, onRefresh, onDirtyChange }: {
  api: Api; onRefresh: () => void; onDirtyChange: (dirty:boolean) => void
}) {
  const [data, setData] = useState<IntegrationsView>()

  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<{ message: string; error: boolean }>()
  const [okxTests, setOkxTests] = useState<Partial<Record<'demo' | 'live', OkxTestResult>>>({})
  const [limitsDirty, setLimitsDirty] = useState(false)
  const [decisionTimeout,setDecisionTimeout] = useState(0)
  const [toolTimeout,setToolTimeout] = useState(60)
  const [showLiveConfirm, setShowLiveConfirm] = useState(false)
  const [confirmPhrase, setConfirmPhrase] = useState('')
  const [ackLiveRisk, setAckLiveRisk] = useState(false)

  const [demoForm, setDemoForm] = useState({ api_key: '', api_secret: '', passphrase: '' })
  const [liveForm, setLiveForm] = useState({ api_key: '', api_secret: '', passphrase: '' })

  const [provider, setProvider] = useState<AiProvider>('agy_cli')
  const [model, setModel] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [aiApiKey, setAiApiKey] = useState('')
  const [agyBinaryPath, setAgyBinaryPath] = useState('agy')
  const [timeoutSeconds, setTimeoutSeconds] = useState(45)
  const [executionMode, setExecutionMode] = useState<AiExecutionMode>('advisory')
  const [allowLiveAuto, setAllowLiveAuto] = useState(false)
  const [aiRiskGateEnabled, setAiRiskGateEnabled] = useState(false)
  const [autoWake, setAutoWake] = useState(true)
  const [modalEnabled, setModalEnabled] = useState(false)
  const [modalApp, setModalApp] = useState('okx-market-intel')
  const [budget,setBudget] = useState('30')
  const [backup,setBackup] = useState<Voter>()
  const [reviewMode, setReviewMode] = useState<'balanced'|'strict'>('balanced')
  const [voting, setVoting] = useState(false)
  const [voters, setVoters] = useState<Voter[]>([])
  const [effort,setEffort] = useState<Effort>('auto')
  const [prompt,setPrompt] = useState('')
  const [threshold,setThreshold] = useState('62')

  const syncFromIntegrations = useCallback((view: IntegrationsView) => {
    setData(view)
    setVoters(view.voters.map((v,saved_index) => ({...v, saved_index})))
    setVoting(view.voting)
    setReviewMode(view.review_mode ?? 'balanced')
    setBudget(String(view.modal_budget_usd ?? 30))
    setBackup(view.backup ?? undefined)
    setAutoWake(view.auto_wake)
    setModalEnabled(view.modal_enabled)
    setModalApp(view.modal_app)
    setProvider(view.ai.provider)
    setModel(view.ai.model)
    setEffort(view.ai.reasoning_effort ?? 'auto')
    setPrompt(view.strategy_prompt || view.default_strategy_prompt || '')
    setThreshold(String(Number(((view.confidence_threshold ?? .62)*100).toFixed(4))))
    setBaseUrl(view.ai.base_url)
    setAgyBinaryPath(view.ai.agy_binary_path)
    setTimeoutSeconds(view.ai.timeout_seconds)
    setDecisionTimeout(view.decision_timeout_seconds ?? 0)
    setToolTimeout(view.tool_timeout_seconds ?? 60)
    setExecutionMode(view.ai.execution_mode)
    setAllowLiveAuto(view.ai.allow_live_auto)
    setAiRiskGateEnabled(view.ai_risk_gate_enabled)
    setAiApiKey('')
  }, [])

  const demoDraft = Object.values(demoForm).some(Boolean)
  const liveDraft = Object.values(liveForm).some(Boolean)
  const aiDirty = !!data && (
    provider !== data.ai.provider || model !== data.ai.model || !!aiApiKey || baseUrl !== data.ai.base_url ||
    effort !== (data.ai.reasoning_effort ?? 'auto') || agyBinaryPath !== data.ai.agy_binary_path ||
    executionMode !== data.ai.execution_mode || allowLiveAuto !== data.ai.allow_live_auto ||
    timeoutSeconds !== data.ai.timeout_seconds || decisionTimeout !== (data.decision_timeout_seconds ?? 0) ||
    toolTimeout !== (data.tool_timeout_seconds ?? 60) || autoWake !== data.auto_wake ||
    prompt !== (data.strategy_prompt || data.default_strategy_prompt || '') ||
    threshold !== String(Number(((data.confidence_threshold ?? .62)*100).toFixed(4))) ||
    aiRiskGateEnabled !== data.ai_risk_gate_enabled || modalEnabled !== data.modal_enabled ||
    budget !== String(data.modal_budget_usd ?? 30) || modalApp !== data.modal_app ||
    reviewMode !== (data.review_mode ?? 'balanced') || voting !== data.voting || JSON.stringify(backup) !== JSON.stringify(data.backup ?? undefined) ||
    JSON.stringify(voters) !== JSON.stringify(data.voters.map((v,saved_index)=>({...v,saved_index})))
  )
  const dirty = aiDirty || demoDraft || liveDraft || limitsDirty
  useEffect(() => { onDirtyChange(dirty) },[dirty,onDirtyChange])
  useEffect(() => {
    if (!feedback) return
    const timer = window.setTimeout(()=>setFeedback(undefined),feedback.error ? 10000 : 5500)
    return () => clearTimeout(timer)
  },[feedback])

  const loadAll = useCallback(async () => {
    try { syncFromIntegrations(await api<IntegrationsView>('/integrations')) }
    catch (error) { setFeedback({message:(error as Error).message,error:true}) }
  }, [api, syncFromIntegrations])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  async function runAction(fn: () => Promise<void>, successMessage = '') {
    setBusy(true)
    setFeedback(undefined)
    try {
      await fn()
      if (successMessage) setFeedback({ message: successMessage, error: false })
    } catch (error) {
      setFeedback({ message: error instanceof Error ? error.message : '操作失败', error: true })
    } finally {
      setBusy(false)
    }
  }

  async function switchMode(targetMode: TradingMode) {
    if (targetMode === 'okx_live' && !showLiveConfirm) {
      setShowLiveConfirm(true)
      return
    }
    await runAction(async () => {
      await api('/integrations/okx/mode', payload('POST', {
        mode: targetMode,
        confirm_phrase: targetMode === 'okx_live' ? confirmPhrase : '',
        acknowledge_live_risk: targetMode === 'okx_live' ? ackLiveRisk : false,
      }))
      setShowLiveConfirm(false)
      setConfirmPhrase('')
      setAckLiveRisk(false)
      setData(prev => prev && {...prev,active_mode:targetMode})
      onRefresh()
    }, `已切换交易通道至 ${modes[targetMode]}`)
  }

  function saveSlot(target: 'demo' | 'live', event: FormEvent) {
    event.preventDefault()
    const form = target === 'demo' ? demoForm : liveForm
    void runAction(async () => {
      const updated = await api<IntegrationsView>('/integrations/okx', payload('PATCH', { [target]: form }))
      setData(prev => prev && {...prev, okx:updated.okx})
      if (target === 'demo') setDemoForm({ api_key: '', api_secret: '', passphrase: '' })
      else setLiveForm({ api_key: '', api_secret: '', passphrase: '' })
      onRefresh()
    }, `已加密保存 OKX ${target === 'demo' ? '模拟盘' : '实盘'}凭证`)
  }

  function clearSlot(target: 'demo' | 'live') {
    void runAction(async () => {
      const updated = await api<IntegrationsView>(
        '/integrations/okx',
        payload('PATCH', target === 'demo' ? { clear_demo: true } : { clear_live: true }),
      )
      setData(prev => prev && {...prev, okx:updated.okx})
      if (target === 'demo') setDemoForm({ api_key: '', api_secret: '', passphrase: '' })
      else setLiveForm({ api_key: '', api_secret: '', passphrase: '' })
      setOkxTests(prev => ({ ...prev, [target]: undefined }))
      onRefresh()
    }, `已清空 OKX ${target === 'demo' ? '模拟盘' : '实盘'}凭证`)
  }

  function testSlot(target: 'demo' | 'live') {
    void runAction(async () => {
      const draft = target === 'demo' ? demoForm : liveForm
      const result = await api<OkxTestResult>('/integrations/okx/test', payload('POST', {target, ...draft}))
      setOkxTests(prev => ({ ...prev, [target]: result }))
      setFeedback({ message: result.ok ? `OKX ${target === 'demo' ? '模拟盘' : '实盘'}连接正常` : result.detail, error: !result.ok })
    })
  }

  function saveAiConfig(event?: FormEvent) {
    event?.preventDefault()
    void runAction(async () => {
      const updated = await api<IntegrationsView>('/integrations/ai', payload('PATCH', {
        provider,
        voting, voters, backup, clear_backup: !backup, review_mode:reviewMode, modal_budget_usd:Number(budget),
        auto_wake:autoWake, modal_app:modalApp, modal_enabled:modalEnabled,
        model, reasoning_effort:effort,
        strategy_prompt:prompt.trim() === data?.default_strategy_prompt ? '' : prompt.trim(),
        confidence_threshold:data?.external_intel ? undefined : Number(threshold)/100,
        base_url: provider === 'openai_compatible' ? baseUrl : '',
        api_key: aiApiKey || null,
        agy_binary_path: agyBinaryPath,
        timeout_seconds: timeoutSeconds,
        decision_timeout_seconds: decisionTimeout, tool_timeout_seconds: toolTimeout,
        execution_mode: executionMode,
        allow_live_auto: allowLiveAuto,
        ai_risk_gate_enabled: aiRiskGateEnabled,
      }))
      syncFromIntegrations(updated)
      onRefresh()
    }, '已保存 AI 引擎与风控联动配置')
  }

  function clearAiKey() {
    void runAction(async () => {
      const updated = await api<IntegrationsView>('/integrations/ai', payload('PATCH', { clear_api_key: true }))
      setData(prev => prev && {...prev, ai:updated.ai})
      setAiApiKey('')
      onRefresh()
    }, '已清空已保存的 AI API Key')
  }

  function chooseProvider(next: AiProvider) {
    if (next === provider) return
    setProvider(next)
    setModel(next === data?.ai.provider ? data.ai.model : '')
    setEffort(next === data?.ai.provider ? data.ai.reasoning_effort ?? 'auto' : 'auto')
    setBaseUrl(next === data?.ai.provider ? data.ai.base_url : '')
    setAiApiKey('')
  }

  function updateVoter(index: number, fields: Partial<Voter>) {
    setVoters(previous => previous.map((v,i) => i === index ? { ...v, ...fields } : v))
  }

  function testAi(voter?: Voter, isBackup=false) {
    void runAction(async () => {
      const draft = voter ? {...voter, primary:false, backup:isBackup} : {
        provider, model, reasoning_effort:effort, base_url: baseUrl, api_key: aiApiKey || null,
        agy_binary_path: agyBinaryPath, timeout_seconds: timeoutSeconds,
      }
      const result = await api<AiTestResult>('/integrations/ai/test', payload('POST', draft))
      const who = isBackup ? '备用模型' : voter ? '评审模型' : '主模型'
      setFeedback({message:who+(result.ok ? '测试通过 · '+result.model+' · '+result.latency_ms+' ms · '+result.reply_preview :
        '测试失败 · '+result.detail),error:!result.ok})
    })
  }

  const reserveTimeout = backup ? backup.timeout_seconds ?? 30 : 0
  const voteTimeout = voting ? Math.max(0,...voters.map(v=>v.timeout_seconds ?? 30)) * (reviewMode==='strict'?2:1) : 0
  const autoBudget = 30 + 7*Math.max(timeoutSeconds,reserveTimeout) + Math.min(timeoutSeconds,reserveTimeout) + 6*toolTimeout + voteTimeout
  const demoTest = okxTests.demo
  const liveTest = okxTests.live

  return (
    <div className="integration-stack">
      {feedback && <div className={'notice toast '+(feedback.error?'error':'green')} role={feedback.error?'alert':'status'}>
        <span>{feedback.message}</span><button type="button" aria-label="关闭提示" onClick={()=>setFeedback(undefined)}>×</button></div>}
      {dirty && <small className="yellow">有未保存的设置，请在对应区域保存。</small>}

      <LimitsPanel api={api} onRefresh={onRefresh} onDirtyChange={setLimitsDirty} feedback={setFeedback}
        data={data} onSaved={(view,profileChanged)=>{
          setData(view)
          if (profileChanged) {
            setPrompt(view.strategy_prompt || view.default_strategy_prompt)
            setThreshold(String(Number((view.confidence_threshold*100).toFixed(4))))
          }
        }}/>
      <ProviderAccounts api={api} app={modalApp} onRefresh={onRefresh} onDisconnect={()=>{setModalEnabled(false);setData(prev=>prev && {...prev,modal_enabled:false})}}/>
      <section className="panel" aria-labelledby="okx-integration-title">
        <div className="section-head">
          <div>
            <h2 id="okx-integration-title">交易通道</h2>
            <p className="muted">Shadow 使用公开行情在本地撮合。OKX 使用逐仓单向合约账户，请仅授予读取与交易权限。</p>
          </div>
          <span className={`mode ${data?.active_mode === 'okx_live' ? 'live' : ''}`}>
            {data ? modes[data.active_mode] : '读取中…'}
          </span>
        </div>

        <div className="mode-switcher" role="group" aria-label="交易模式切换">
          <button type="button" disabled={busy} aria-pressed={data?.active_mode === 'paper'} onClick={() => void switchMode('paper')}>
            本地 Paper
          </button>
          <button type="button" disabled={busy} aria-pressed={data?.active_mode === 'shadow'} onClick={() => void switchMode('shadow')}>影子 Shadow</button>
          <button type="button" disabled={busy} aria-pressed={data?.active_mode === 'okx_demo'} onClick={() => void switchMode('okx_demo')}>
            OKX 模拟盘
          </button>
          <button type="button" className={data?.active_mode === 'okx_live' ? 'danger' : ''} disabled={busy || data?.live_ui_locked} aria-pressed={data?.active_mode === 'okx_live'} onClick={() => void switchMode('okx_live')}>
            OKX 实盘
          </button>
          {data?.live_ui_locked && <span className="tag red">管理员已锁定 Web 切换实盘 (OKX_LIVE_UI_LOCKED)</span>}
        </div>

        {showLiveConfirm && !data?.live_ui_locked && (
          <div className="live-confirm-box" role="region" aria-label="实盘切换二次确认">
            <p className="red">切换到 OKX 实盘后，已授权的剧本将使用真实资金，全平会处理特定通道所有合约仓位。</p>
            <label className="intel-check">
              <input type="checkbox" checked={ackLiveRisk} onChange={e => setAckLiveRisk(e.target.checked)} />
              <span>我已核对风控限额，并确认承担实盘交易风险</span>
            </label>
            <label>
              输入确认词 <span className="mono">ENABLE LIVE</span>
              <input value={confirmPhrase} onChange={e => setConfirmPhrase(e.target.value)} placeholder="ENABLE LIVE" />
            </label>
            <div className="risk-actions">
              <button type="button" className="danger" disabled={busy || !ackLiveRisk || confirmPhrase.trim() !== 'ENABLE LIVE'} onClick={() => void switchMode('okx_live')}>
                确认切换至 OKX 实盘
              </button>
              <button type="button" disabled={busy} onClick={() => { setShowLiveConfirm(false); setConfirmPhrase(''); setAckLiveRisk(false) }}>
                取消
              </button>
            </div>
          </div>
        )}

        <small>测试优先使用当前输入，空白字段沿用对应通道的凭证。测试不会保存密钥或切换通道。</small>
        <div className="integration-grid">
          <article className="strategy">
            <div className="section-head">
              <h3>OKX 模拟盘 API Key</h3>
              <span className={`tag ${data?.okx.demo.configured ? 'green' : ''}`}>{data ? sourceLabel[data.okx.demo.source] : '—'}</span>
            </div>
            <form onChange={()=>setOkxTests(prev=>({...prev,demo:undefined}))} onSubmit={e => saveSlot('demo', e)}>
              <label>
                模拟盘 API Key
                <input type="password" name="demo_api_key" value={demoForm.api_key} onChange={e => setDemoForm(s => ({ ...s, api_key: e.target.value }))} placeholder={data?.okx.demo.api_key_masked || '填写 OKX 模拟盘 API Key'} />
              </label>
              <label>
                模拟盘 API Secret
                <input name="demo_api_secret" type="password" value={demoForm.api_secret} onChange={e => setDemoForm(s => ({ ...s, api_secret: e.target.value }))} placeholder={data?.okx.demo.api_secret_masked || '填写 OKX 模拟盘 API Secret'} />
              </label>
              <label>
                模拟盘 Passphrase
                <input name="demo_passphrase" type="password" value={demoForm.passphrase} onChange={e => setDemoForm(s => ({ ...s, passphrase: e.target.value }))} placeholder={data?.okx.demo.passphrase_masked || '填写 OKX 模拟盘 Passphrase'} />
              </label>
              <div className="risk-actions">
                <button className="primary" type="submit" disabled={busy}>保存模拟盘密钥</button>
                <button type="button" disabled={busy || (!demoDraft && !data?.okx.demo.configured)} onClick={() => testSlot('demo')}>测试模拟盘连接</button>
                <button type="button" disabled={busy} onClick={() => clearSlot('demo')}>清空</button>
              </div>
            </form>
            {demoTest && (
              <p className={demoTest.ok ? 'green' : 'error'}>
                {demoTest.ok
                  ? `模拟盘连通 (${demoTest.latency_ms}ms)：USDT ${number(demoTest.cash_usdt)}`
                  : `模拟盘测试失败：${demoTest.detail}`}
              </p>
            )}
          </article>

          <article className="strategy">
            <div className="section-head">
              <h3>OKX 实盘 API Key</h3>
              <span className={`tag ${data?.okx.live.configured ? 'green' : ''}`}>{data ? sourceLabel[data.okx.live.source] : '—'}</span>
            </div>
            <form onChange={()=>setOkxTests(prev=>({...prev,live:undefined}))} onSubmit={e => saveSlot('live', e)}>
              <label>
                实盘 API Key
                <input type="password" name="live_api_key" value={liveForm.api_key} onChange={e => setLiveForm(s => ({ ...s, api_key: e.target.value }))} placeholder={data?.okx.live.api_key_masked || '填写 OKX 实盘 API Key'} />
              </label>
              <label>
                实盘 API Secret
                <input name="live_api_secret" type="password" value={liveForm.api_secret} onChange={e => setLiveForm(s => ({ ...s, api_secret: e.target.value }))} placeholder={data?.okx.live.api_secret_masked || '填写 OKX 实盘 API Secret'} />
              </label>
              <label>
                实盘 Passphrase
                <input name="live_passphrase" type="password" value={liveForm.passphrase} onChange={e => setLiveForm(s => ({ ...s, passphrase: e.target.value }))} placeholder={data?.okx.live.passphrase_masked || '填写 OKX 实盘 Passphrase'} />
              </label>
              <div className="risk-actions">
                <button className="primary" type="submit" disabled={busy}>保存实盘密钥</button>
                <button type="button" disabled={busy || (!liveDraft && !data?.okx.live.configured)} onClick={() => testSlot('live')}>测试实盘连接</button>
                <button type="button" disabled={busy} onClick={() => clearSlot('live')}>清空</button>
              </div>
            </form>
            {liveTest && (
              <p className={liveTest.ok ? 'green' : 'error'}>
                {liveTest.ok
                  ? `实盘连通 (${liveTest.latency_ms}ms)：USDT ${number(liveTest.cash_usdt)}`
                  : `实盘测试失败：${liveTest.detail}`}
              </p>
            )}
          </article>
        </div>
      </section>

      <section className="panel" aria-labelledby="ai-integration-title">
        <div className="section-head">
          <div>
            <h2 id="ai-integration-title">AI 决策引擎</h2>
            <p className="muted">主模型负责选币与剧本。开启全自动和事件唤醒后，后端独立运行。</p>
          </div>
          <span className={`tag ${data?.ai.configured ? 'green' : ''}`}>{data?.ai.configured ? 'AI 已就绪' : '待配置'}</span>
        </div>

        <div className="mode-switcher" role="group" aria-label="AI 提供方选择">
          <button type="button" aria-pressed={provider === 'agy_cli'} onClick={() => chooseProvider('agy_cli')}>
            Antigravity CLI (agy 官方)
          </button>
          <button type="button" aria-pressed={provider === 'gemini_api'} onClick={() => chooseProvider('gemini_api')}>
            Google Gemini API
          </button>
          <button type="button" aria-pressed={provider === 'openai_compatible'} onClick={() => chooseProvider('openai_compatible')}>
            OpenAI 兼容 API
          </button>
        </div>

        <form className="integration-form" onSubmit={saveAiConfig}>
          <div className="intel-form-grid">
            {provider === 'agy_cli' && (
              <details><summary>AGY 高级设置</summary><label>自定义可执行路径
                <input value={agyBinaryPath} onChange={e => setAgyBinaryPath(e.target.value)} placeholder="agy" />
              </label></details>
            )}
            {provider === 'openai_compatible' && (
              <label>
                Base URL
                <input value={baseUrl} onChange={e => {setBaseUrl(e.target.value); setAiApiKey('')}} placeholder="留空使用 OpenAI 官方 Responses" />
              </label>
            )}
            <label>
              模型名称
              <input value={model} onChange={e => {setModel(e.target.value);if(provider==='gemini_api')setEffort('auto')}} placeholder={provider === 'gemini_api' ? 'gemini-2.5-flash' : provider === 'openai_compatible' ? 'gpt-4o-mini' : '留空使用 agy 默认模型'} />
            </label>
            <label>
              {provider === 'agy_cli' ? 'GEMINI_API_KEY（可选）' : 'AI API Key'}
              <input type="password" value={aiApiKey} onChange={e => setAiApiKey(e.target.value)} placeholder={provider === data?.ai.provider && baseUrl === data.ai.base_url && data.ai.api_key_masked || '填写 API Key'} />
            </label>
            <EffortSelect provider={provider} model={model} value={effort} label="主模型思维强度" onChange={setEffort}/>
            <label>
              主模型单次超时（秒）
              <input type="number" required min={5} max={600} value={timeoutSeconds || ''} onChange={e => setTimeoutSeconds(Number(e.target.value))} />
            </label>
            <label>压测或回放单次超时（秒）
              <input type="number" required min={5} max={300} value={toolTimeout || ''} onChange={e=>setToolTimeout(Number(e.target.value))}/>
            </label>
            <label>整轮超时（秒，0 为自动）
              <input type="number" required min={0} max={7200} value={decisionTimeout} onChange={e=>setDecisionTimeout(Number(e.target.value))}/>
            </label>
          </div>

          <div className="ai-policy-box">
            <h3>选币偏好</h3>
            {data?.external_intel ? <p>当前使用外部情报源，请在对应情报页调整置信度。</p> :
              <div className="threshold-control">
                <label>最低置信度（%）<input type="number" required min="0" max="100" step="any" value={threshold} onChange={e=>setThreshold(e.target.value)}/></label>
                <input type="range" aria-label="调整最低置信度" min="0" max="100" value={threshold} onChange={e=>setThreshold(e.target.value)}/>
                <button type="button" onClick={()=>setThreshold('62')}>恢复 62%</button>
              </div>}
            <small>降低门槛会扩大候选范围。行情失效、宏观静默和组合风险限制仍会拦截开仓。</small>
            <label>策略提示词<textarea rows={5} maxLength={6000} value={prompt} onChange={e=>setPrompt(e.target.value)}/></label>
            <div className="section-head"><small>用于选币和持仓复评。保留工具协议与风控约束。更高思维强度可能增加延迟和费用。</small>
              <button type="button" onClick={()=>setPrompt(data?.default_strategy_prompt || '')}>恢复默认提示词</button></div>
          </div>
          <div className="ai-policy-box">
            <h3>托管权限</h3>
            <div className="mode-switcher">
              <button type="button" aria-pressed={executionMode === 'auto'} onClick={() => setExecutionMode('auto')}>全自动托管</button>
              <button type="button" aria-pressed={executionMode === 'advisory'} onClick={() => setExecutionMode('advisory')}>人工审批</button>
            </div>
            <label className="intel-check"><input type="checkbox" checked={autoWake} onChange={e => setAutoWake(e.target.checked)}/>
              事件自动唤醒 · 新候选、大盘变化、关键价位、放量与冷却结束</label>
            <label className="intel-check"><input type="checkbox" checked={allowLiveAuto} onChange={e => setAllowLiveAuto(e.target.checked)}/>
              允许 OKX 实盘自动执行</label>
            <p className="muted">所有模式均执行逐仓、情报和组合风险限制。关闭自动唤醒后可主动扫描。</p>
            <label className="intel-check"><input type="checkbox" checked={aiRiskGateEnabled} onChange={e => setAiRiskGateEnabled(e.target.checked)}/>
              在风险接口显示情报闸门详情</label>
          </div>
          <div className="ai-policy-box">
            <h3>备用模型</h3>
            <small>主模型连接或响应异常时切换。备用模型遵守相同的工具、投票和交易限制。</small>
            {backup ? <div className="voter">
              <label>备用引擎<select value={backup.provider} onChange={e => setBackup({provider:e.target.value as AiProvider,model:'',base_url:''})}>
                <option value="openai_compatible">OpenAI 兼容 API</option><option value="gemini_api">Gemini API</option><option value="agy_cli">agy CLI</option>
              </select></label>
              <label>备用模型名<input value={backup.model} required={backup.provider !== 'agy_cli'} onChange={e => setBackup({...backup,model:e.target.value})}/></label>
              <EffortSelect {...backup} label="备用模型思维强度" value={backup.reasoning_effort} onChange={level=>setBackup({...backup,reasoning_effort:level})}/>
              {backup.provider === 'openai_compatible' && <label>备用 Base URL<input value={backup.base_url} placeholder="留空使用官方接口"
                onChange={e => setBackup({...backup,base_url:e.target.value,api_key:'',api_key_masked:''})}/></label>}
              {backup.provider === 'agy_cli' && <label>备用 agy 路径<input value={backup.agy_binary_path || 'agy'} onChange={e => setBackup({...backup,agy_binary_path:e.target.value})}/></label>}
              <label>备用单次超时（秒）<input type="number" required min={5} max={600} value={reserveTimeout || ''}
                onChange={e=>setBackup({...backup,timeout_seconds:Number(e.target.value)})}/></label>
              <label>备用 Key<input type="password" value={backup.api_key || ''} placeholder={backup.api_key_masked} onChange={e => setBackup({...backup,api_key:e.target.value})}/></label>
              <button type="button" disabled={busy} onClick={() => testAi(backup,true)}>测试备用</button>
              <button type="button" onClick={() => setBackup(undefined)}>移除备用</button>
            </div> : <button type="button" onClick={() => setBackup({provider:'openai_compatible',model:'',base_url:''})}>添加备用模型</button>}
          </div>
          <div className="ai-policy-box">
            <h3>多模型投票</h3>
            <div className="mode-switcher" role="group" aria-label="决策方式">
              <button type="button" aria-pressed={!voting} onClick={() => setVoting(false)}>快速 · 单模型</button>
              <button type="button" aria-pressed={voting && reviewMode==='balanced'} onClick={() => {setVoting(true); setReviewMode('balanced')}}>均衡 · 独立评审</button>
              <button type="button" aria-pressed={voting && reviewMode==='strict'} onClick={() => {setVoting(true); setReviewMode('strict')}}>严格 · 交叉审查</button>
            </div>
            {voting && <small>{reviewMode==='strict' ? '评审 1 负责风险否决，评审 2 提出反方意见。两轮审查，缺席则观望。' : '不可用的评审弃权，全部评审缺席则观望。'}</small>}
            <label className="intel-check"><input type="checkbox" checked={voting} onChange={e => setVoting(e.target.checked)}/>
              启用投票 · 主模型与有效评审合计严格过半才执行</label>
            {voters.map((v,i) => <div className="voter" key={i}>
              <label>评审引擎 {i+1}<select value={v.provider} onChange={e => updateVoter(i,{provider:e.target.value as AiProvider,reasoning_effort:'auto',api_key:'',api_key_masked:'',base_url:'',model:''})}>
                <option value="openai_compatible">OpenAI 兼容 API</option><option value="gemini_api">Gemini API</option><option value="agy_cli">agy CLI</option>
              </select></label>
              <label>评审模型 {i+1}<input value={v.model} onChange={e => updateVoter(i,{model:e.target.value})}/></label>
              <EffortSelect {...v} label={'评审 '+(i+1)+' 思维强度'} value={v.reasoning_effort} onChange={level=>updateVoter(i,{reasoning_effort:level})}/>
              {v.provider === 'openai_compatible' && <label>评审 Base URL {i+1}<input value={v.base_url} placeholder="留空使用官方接口" onChange={e => updateVoter(i,{base_url:e.target.value,api_key:'',api_key_masked:''})}/></label>}
              {v.provider === 'agy_cli' && <label>评审 agy 路径<input value={v.agy_binary_path || 'agy'} onChange={e => updateVoter(i,{agy_binary_path:e.target.value})}/></label>}
              <label>评审 {i+1} 单次超时（秒）<input type="number" required min={5} max={600} value={(v.timeout_seconds ?? 30) || ''}
                onChange={e=>updateVoter(i,{timeout_seconds:Number(e.target.value)})}/></label>
              <label>评审 Key {i+1}<input type="password" value={v.api_key || ''} placeholder={v.api_key_masked} onChange={e => updateVoter(i,{api_key:e.target.value})}/></label>
              <button type="button" disabled={busy} onClick={() => testAi(v)}>测试评审 {i+1}</button>
              <button type="button" onClick={() => setVoters(voters.filter((_,j) => j !== i))}>移除</button>
            </div>)}
            <button type="button" disabled={busy || voters.length >= 4} onClick={() => setVoters([...voters,{provider:'openai_compatible',model:'',base_url:''}])}>添加评审模型</button>
            {voting && voters.length < (reviewMode==='strict'?2:1) && <small className="red">请至少添加{reviewMode==='strict'?'两个':'一个'}评审模型</small>}
          </div>
          <div className="ai-policy-box">
            <h3>Modal 云端计算</h3>
            <label className="intel-check"><input type="checkbox" checked={modalEnabled} onChange={e => setModalEnabled(e.target.checked)}/>
              优先云端压测与回放，超时回退本地</label>
            <label>Modal 应用名称<input required value={modalApp} onChange={e => setModalApp(e.target.value)}/></label>
            <label>月度函数运行预算估算（USD）<input required type="number" min="0.001" step="any" value={budget} onChange={e => setBudget(e.target.value)}/></label>
            <small>达到估算预算后自动转本地，不含云端巡检、存储和容器空闲费用。</small>
            <small>云端最多等待 {Math.floor(toolTimeout * 3 / 4)} 秒（工具超时的 75%），剩余时间留给本地计算。止损始终在本地与交易所执行。</small>
          </div>

          <small>选币上限 {decisionTimeout || autoBudget} 秒 · 持仓复评上限 {decisionTimeout || 30+timeoutSeconds+reserveTimeout+voteTimeout} 秒。
            {decisionTimeout ? '整轮上限到达时将中止当前步骤。' : '自动预算包含最多七轮模型调用、一次备用切换、压测及回放、并行评审和 30 秒数据准备时间。'}
            手动刷新行情另计，最长 120 秒。高思维强度可调长各模型单次上限。</small>
          <div className="risk-actions">
            <button className="primary" type="submit" disabled={busy || (voting && voters.length < (reviewMode==='strict'?2:1))}>保存 AI 配置</button>
            <button type="button" disabled={busy} onClick={() => testAi()}>测试 AI 连通性</button>
            {data?.ai.api_key_masked && <button type="button" disabled={busy} onClick={clearAiKey}>清空 AI Key</button>}
          </div>
        </form>

      </section>
    </div>
  )
}
