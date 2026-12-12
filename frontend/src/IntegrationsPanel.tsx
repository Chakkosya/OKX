import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { payload, type Api } from './api'
import {
  number, modes, type Voter,

  type AgySessionView,
  type AgyStatusView,
  type AiExecutionMode,
  type AiProvider,
  type AiTestResult,
  type IntegrationsView,
  type OkxTestResult,
  type TradingMode,
} from './types'

import { LimitsPanel } from './LimitsPanel'

const sourceLabel = { ui: '控制台已保存', env: '来自 .env', none: '未配置' } as const

export function IntegrationsPanel({ api, onRefresh }: { api: Api; onRefresh: () => void }) {
  const [data, setData] = useState<IntegrationsView>()
  const [agyStatus, setAgyStatus] = useState<AgyStatusView>()
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<{ message: string; error: boolean }>()
  const [okxTests, setOkxTests] = useState<Partial<Record<'demo' | 'live', OkxTestResult>>>({})
  const [aiTest, setAiTest] = useState<AiTestResult>()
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
  const [authCode, setAuthCode] = useState('')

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
    setBaseUrl(view.ai.base_url)
    setAgyBinaryPath(view.ai.agy_binary_path)
    setTimeoutSeconds(view.ai.timeout_seconds)
    setExecutionMode(view.ai.execution_mode)
    setAllowLiveAuto(view.ai.allow_live_auto)
    setAiRiskGateEnabled(view.ai_risk_gate_enabled)
    setAiApiKey('')
  }, [])

  const loadAll = useCallback(async () => {
    const [viewRes, agyRes] = await Promise.allSettled([
      api<IntegrationsView>('/integrations'),
      api<AgyStatusView>('/integrations/ai/agy-status'),
    ])
    if (viewRes.status === 'fulfilled') {
      syncFromIntegrations(viewRes.value)
    } else {
      setFeedback({
        message: viewRes.reason instanceof Error ? viewRes.reason.message : '读取接入配置失败',
        error: true,
      })
    }
    if (agyRes.status === 'fulfilled') {
      setAgyStatus(agyRes.value)
    }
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
      await loadAll()
      onRefresh()
    }, `已切换交易通道至 ${modes[targetMode]}`)
  }

  function saveSlot(target: 'demo' | 'live', event: FormEvent) {
    event.preventDefault()
    const form = target === 'demo' ? demoForm : liveForm
    void runAction(async () => {
      const updated = await api<IntegrationsView>('/integrations/okx', payload('PATCH', { [target]: form }))
      syncFromIntegrations(updated)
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
      syncFromIntegrations(updated)
      setOkxTests(prev => ({ ...prev, [target]: undefined }))
      onRefresh()
    }, `已清空 OKX ${target === 'demo' ? '模拟盘' : '实盘'}凭证`)
  }

  function testSlot(target: 'demo' | 'live') {
    void runAction(async () => {
      const result = await api<OkxTestResult>('/integrations/okx/test', payload('POST', { target }))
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
        model,
        base_url: provider === 'openai_compatible' ? baseUrl : '',
        api_key: aiApiKey || null,
        agy_binary_path: agyBinaryPath,
        timeout_seconds: Number(timeoutSeconds) || 45,
        execution_mode: executionMode,
        allow_live_auto: allowLiveAuto,
        ai_risk_gate_enabled: aiRiskGateEnabled,
      }))
      syncFromIntegrations(updated)
      const nextAgy = await api<AgyStatusView>('/integrations/ai/agy-status')
      setAgyStatus(nextAgy)
      onRefresh()
    }, '已保存 AI 引擎与风控联动配置')
  }

  function clearAiKey() {
    void runAction(async () => {
      const updated = await api<IntegrationsView>('/integrations/ai', payload('PATCH', { clear_api_key: true }))
      syncFromIntegrations(updated)
      onRefresh()
    }, '已清空已保存的 AI API Key')
  }

  function chooseProvider(next: AiProvider) {
    if (next === provider) return
    setProvider(next)
    setModel(next === data?.ai.provider ? data.ai.model : '')
    setBaseUrl(next === data?.ai.provider ? data.ai.base_url : '')
    setAiApiKey('')
    setAiTest(undefined)
  }

  function updateVoter(index: number, fields: Partial<Voter>) {
    setVoters(previous => previous.map((v,i) => i === index ? { ...v, ...fields } : v))
  }

  function testAi(voter?: Voter, isBackup=false) {
    void runAction(async () => {
      const draft = voter ? {...voter, primary:false, backup:isBackup} : {
        provider, model, base_url: baseUrl, api_key: aiApiKey || null,
        agy_binary_path: agyBinaryPath, timeout_seconds: timeoutSeconds,
      }
      const result = await api<AiTestResult>('/integrations/ai/test', payload('POST', draft))
      setAiTest(result)

    })
  }

  function startAgyLogin() {
    void runAction(async () => {
      const session = await api<AgySessionView>('/integrations/ai/agy-login/start', { method: 'POST' })
      setAgyStatus(prev => (prev ? { ...prev, session } : prev))
    }, '已启动 agy 官方登录引导')
  }

  function refreshAgyStatus() {
    void runAction(async () => {
      const nextAgy = await api<AgyStatusView>('/integrations/ai/agy-status')
      setAgyStatus(nextAgy)
    })
  }

  function submitAgyCode(event: FormEvent) {
    event.preventDefault()
    void runAction(async () => {
      const session = await api<AgySessionView>('/integrations/ai/agy-login/submit', payload('POST', { code: authCode }))
      setAuthCode('')
      const nextAgy = await api<AgyStatusView>('/integrations/ai/agy-status')
      setAgyStatus({ ...nextAgy, session })
      onRefresh()
    }, '已提交授权码')
  }

  function cancelAgyLogin() {
    void runAction(async () => {
      const session = await api<AgySessionView>('/integrations/ai/agy-login/cancel', { method: 'POST' })
      setAgyStatus(prev => (prev ? { ...prev, session } : prev))
    }, '已取消 agy 登录会话')
  }

  const demoTest = okxTests.demo
  const liveTest = okxTests.live

  return (
    <div className="integration-stack">
      {feedback && <p className={`notice ${feedback.error ? 'error' : 'green'}`} role={feedback.error ? 'alert' : 'status'}>{feedback.message}</p>}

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

        <div className="integration-grid">
          <article className="strategy">
            <div className="section-head">
              <h3>OKX 模拟盘 API Key</h3>
              <span className={`tag ${data?.okx.demo.configured ? 'green' : ''}`}>{data ? sourceLabel[data.okx.demo.source] : '—'}</span>
            </div>
            <form onSubmit={e => saveSlot('demo', e)}>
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
                <button type="button" disabled={busy || !data?.okx.demo.configured} onClick={() => testSlot('demo')}>测试模拟盘连接</button>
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
            <form onSubmit={e => saveSlot('live', e)}>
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
                <button type="button" disabled={busy || !data?.okx.live.configured} onClick={() => testSlot('live')}>测试实盘连接</button>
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

        {provider === 'agy_cli' && (
          <div className="agy-box">
            <div className="section-head">
              <h3>官方 agy CLI 环境探测与登录引导</h3>
              <span className={`tag ${agyStatus?.logged_in ? 'green' : ''}`}>
                {agyStatus ? (agyStatus.installed ? (agyStatus.logged_in ? 'agy 已登录' : 'agy 未登录') : '容器未安装 agy') : '检测中…'}
              </span>
            </div>
            {agyStatus && (
              <ul className="intel-reasons">
                <li>可执行文件：{agyStatus.installed ? `${agyStatus.resolved_binary} (${agyStatus.version || '已检测到'})` : `未检测到 (${agyStatus.binary_path})`}</li>
                <li>凭证持久化目录：<span className="mono">{agyStatus.agy_home}</span>（Docker 下挂载到 `/data` 重启不丢失）</li>
                <li>登录态检测：{agyStatus.credentials_detected ? '已检测到 OAuth 缓存凭证' : agyStatus.env_auth_detected ? '已检测到 GEMINI_API_KEY / ADC 环境变量' : '尚未登录'} · 官方 Python SDK (`google.antigravity`)：{agyStatus.sdk_installed ? '已安装' : '未安装'}</li>
              </ul>
            )}
            <div className="risk-actions">
              <button type="button" disabled={busy || !agyStatus?.installed} onClick={startAgyLogin}>启动 agy 官方登录</button>
              <button type="button" disabled={busy} onClick={refreshAgyStatus}>刷新 agy 状态</button>
              {agyStatus?.session.running && <button type="button" className="danger" disabled={busy} onClick={cancelAgyLogin}>取消登录</button>}
            </div>
            {agyStatus?.session && agyStatus.session.state !== 'idle' && (
              <div className="agy-session">
                <p className="muted">会话状态：{agyStatus.session.state} · {agyStatus.session.message}</p>
                {agyStatus.session.auth_url && (
                  <p>
                    官方授权链接：{' '}
                    <a className="green" href={agyStatus.session.auth_url} target="_blank" rel="noreferrer">{agyStatus.session.auth_url}</a>
                  </p>
                )}
                {agyStatus.session.running && (
                  <form className="paper-controls" onSubmit={submitAgyCode}>
                    <label>
                      回填授权码
                      <input value={authCode} onChange={e => setAuthCode(e.target.value)} placeholder="粘贴浏览器授权后获得的授权码" required />
                    </label>
                    <button type="submit" disabled={busy}>提交授权码</button>
                  </form>
                )}
              </div>
            )}
            <p className="muted">
              提示：若当前 Docker 容器未预装 `agy`，可在宿主机运行 `agy` 完成官方浏览器登录后将 `~/.gemini` 挂载到容器 `/data/agy-home/.gemini`，或直接切换到「Google Gemini API / OpenAI 兼容 API」填写 API Key 开箱即用。
            </p>
          </div>
        )}

        <form className="integration-form" onSubmit={saveAiConfig}>
          <div className="intel-form-grid">
            {provider === 'agy_cli' && (
              <label>
                agy 可执行路径
                <input value={agyBinaryPath} onChange={e => setAgyBinaryPath(e.target.value)} placeholder="agy" />
              </label>
            )}
            {provider === 'openai_compatible' && (
              <label>
                Base URL
                <input value={baseUrl} onChange={e => {setBaseUrl(e.target.value); setAiApiKey(''); setAiTest(undefined)}} placeholder="留空使用 OpenAI 官方 Responses" />
              </label>
            )}
            <label>
              模型名称
              <input value={model} onChange={e => setModel(e.target.value)} placeholder={provider === 'gemini_api' ? 'gemini-2.5-flash' : provider === 'openai_compatible' ? 'gpt-4o-mini' : '留空使用 agy 默认模型'} />
            </label>
            <label>
              {provider === 'agy_cli' ? '备用 GEMINI_API_KEY（可选）' : 'AI API Key'}
              <input type="password" value={aiApiKey} onChange={e => setAiApiKey(e.target.value)} placeholder={provider === data?.ai.provider && baseUrl === data.ai.base_url && data.ai.api_key_masked || '填写 API Key'} />
            </label>
            <label>
              超时时间（秒）
              <input type="number" min={5} max={180} value={timeoutSeconds} onChange={e => setTimeoutSeconds(Number(e.target.value))} />
            </label>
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
              {backup.provider === 'openai_compatible' && <label>备用 Base URL<input value={backup.base_url} placeholder="留空使用官方接口"
                onChange={e => setBackup({...backup,base_url:e.target.value,api_key:'',api_key_masked:''})}/></label>}
              {backup.provider === 'agy_cli' && <label>备用 agy 路径<input value={backup.agy_binary_path || 'agy'} onChange={e => setBackup({...backup,agy_binary_path:e.target.value})}/></label>}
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
            {voting && <small>{reviewMode==='strict' ? '评审 1 负责风险否决，评审 2 提出反方意见。两轮审查，缺席则观望。' : '各评审独立判断，建议配置两个不同模型。'}</small>}
            <label className="intel-check"><input type="checkbox" checked={voting} onChange={e => setVoting(e.target.checked)}/>
              启用投票 · 主模型与评审模型合计严格过半才执行</label>
            {voters.map((v,i) => <div className="voter" key={i}>
              <label>评审引擎 {i+1}<select value={v.provider} onChange={e => updateVoter(i,{provider:e.target.value as AiProvider,api_key:'',api_key_masked:'',base_url:'',model:''})}>
                <option value="openai_compatible">OpenAI 兼容 API</option><option value="gemini_api">Gemini API</option><option value="agy_cli">agy CLI</option>
              </select></label>
              <label>评审模型 {i+1}<input value={v.model} onChange={e => updateVoter(i,{model:e.target.value})}/></label>
              {v.provider === 'openai_compatible' && <label>评审 Base URL {i+1}<input value={v.base_url} placeholder="留空使用官方接口" onChange={e => updateVoter(i,{base_url:e.target.value,api_key:'',api_key_masked:''})}/></label>}
              {v.provider === 'agy_cli' && <label>评审 agy 路径<input value={v.agy_binary_path || 'agy'} onChange={e => updateVoter(i,{agy_binary_path:e.target.value})}/></label>}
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
            <label>Modal 应用端点<input required value={modalApp} onChange={e => setModalApp(e.target.value)}/></label>
            <label>月度函数运行预算估算（USD）<input required type="number" min="0.001" step="any" value={budget} onChange={e => setBudget(e.target.value)}/></label>
            <small>达到估算预算后自动转本地，不含云端巡检、存储和容器空闲费用。</small>
            <small>使用后端 Modal SDK 凭证和已部署的应用名。止损始终在本地与交易所执行。</small>
          </div>

          <div className="risk-actions">
            <button className="primary" type="submit" disabled={busy || (voting && voters.length < (reviewMode==='strict'?2:1))}>保存 AI 配置</button>
            <button type="button" disabled={busy} onClick={() => testAi()}>测试 AI 连通性</button>
            {data?.ai.api_key_masked && <button type="button" disabled={busy} onClick={clearAiKey}>清空 AI Key</button>}
          </div>
        </form>

        {aiTest && (
          <p className={aiTest.ok ? 'green' : 'error'}>
            {aiTest.ok ? `AI 测试通过 (${aiTest.provider}/${aiTest.model}, ${aiTest.latency_ms}ms)：${aiTest.reply_preview}` : `AI 测试失败：${aiTest.detail}`}
          </p>
        )}
      </section>
      <LimitsPanel api={api} onRefresh={onRefresh}/>
    </div>
  )
}
