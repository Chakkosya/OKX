import { useEffect, useState } from 'react'
import { NewsPolicy } from '../NewsPolicy'
import type { FormEvent } from 'react'
import { actionCooldownSeconds, aiContextPath, errorMessage, IntelApiError, intelApi, remainingCooldown } from './api'
import { dateTime, num, probability } from './format'
import type {
  AiContext, ConfigPatch, IntelConfig, MacroEventInput, NotificationPatch, NotifyResult, Preset,
} from './types'

const presetNames: Record<Preset, string> = { conservative: '极度保守', balanced: '稳健平衡', active: '积极观察' }
const channels = {
  telegram: { label: 'Telegram Bot Token', key: 'telegram_bot_token', name: 'Telegram' },
  feishu: { label: '飞书 Webhook', key: 'feishu_webhook_url', name: '飞书' },
  dingtalk: { label: '钉钉 Webhook', key: 'dingtalk_webhook_url', name: '钉钉' },
  generic: { label: '通用 Webhook', key: 'generic_webhook_url', name: '通用 Webhook' },
} as const
const channelKeys = Object.keys(channels) as (keyof typeof channels)[]
const toggles = {
  enabled: '启用事件通知',
  notify_on_red_light: '大盘红灯',
  notify_on_depeg: '稳定币脱锚',
  notify_on_black_swan: '高危新闻',
  notify_on_signal: '入选信号',
} as const
const toggleKeys = Object.keys(toggles) as (keyof typeof toggles)[]

type NumberKey = { [Key in keyof IntelConfig]: IntelConfig[Key] extends number ? Key : never }[keyof IntelConfig]
const sliders: { key: NumberKey; label: string; min: number; max: number; step: number; unit?: string; percent?: boolean }[] = [
  { key: 'universe_size', label: '重点观察池大小', min: 15, max: 50, step: 1, unit: ' 个' },
  { key: 'max_candidates', label: '最多入选数量', min: 1, max: 10, step: 1, unit: ' 个' },
  { key: 'min_confidence_threshold', label: '最低信号置信度', min: 0, max: 1, step: .01, percent: true },
  { key: 'correlation_dedup_threshold', label: '相关性去重阈值', min: 0, max: 1, step: .01 },
  { key: 'stablecoin_depeg_threshold_pct', label: '稳定币脱锚阈值', min: .05, max: 2, step: .05, unit: '%' },
  { key: 'macro_blackout_before_hours', label: '事件前静默', min: 0, max: 24, step: .5, unit: ' 小时' },
  { key: 'macro_blackout_after_hours', label: '事件后静默', min: 0, max: 24, step: .5, unit: ' 小时' },
]
const intervals = {
  stablecoin_poll_minutes: '稳定币巡检（分钟）',
  news_poll_minutes: '新闻巡检（分钟）',
  full_scan_minutes: '完整巡检（分钟）',
} as const
const intervalKeys = Object.keys(intervals) as (keyof typeof intervals)[]

function ContextPreview({ active, snapshot }: { active: boolean; snapshot?: AiContext }) {
  const [data, setData] = useState<AiContext | null>(null)
  const [error, setError] = useState('')
  const [copyStatus, setCopyStatus] = useState('')
  const [attempt, setAttempt] = useState(0)
  const url = new URL(aiContextPath, window.location.origin).href
  const json = data ? JSON.stringify(data, null, 2) : ''

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    void intelApi.context(controller.signal).then(context => {
      if (!controller.signal.aborted) { setData(context); setError('') }
    }).catch(error => {
      if (!controller.signal.aborted) setError(errorMessage(error))
    })
    return () => controller.abort()
  }, [active, snapshot, attempt])

  async function copy(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text)
      setCopyStatus(`已复制 ${label}`)
    } catch {
      setCopyStatus('浏览器无法访问剪贴板，请选中文本手动复制。')
    }
  }

  return <section className="panel intel-stack">
    <h2>AI 交易参考接口</h2>
    <p className="muted">下游 AI 可读取这份快照，先检查是否允许新增仓位，再评估信号。</p>
    <label>接口 URL<input readOnly value={url} onFocus={event => event.target.select()} /></label>
    <div className="intel-actions">
      <button onClick={() => void copy(url, 'URL')}>复制 URL</button>
      <button onClick={() => void copy(json, 'JSON')} disabled={!json}>复制 JSON</button>
      <button onClick={() => { setCopyStatus(''); setAttempt(attempt + 1) }}>重新读取 JSON</button>
    </div>
    {copyStatus && <p className="muted" role="status">{copyStatus}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    <label>实时 JSON 预览<textarea readOnly value={json} rows={15} placeholder={error ? '暂时无法读取接口' : '正在读取接口…'} /></label>
  </section>
}

export function SettingsTab({ cooldown, lockFor, active, snapshot, configChanged }: {
  cooldown: number
  lockFor: (seconds: number) => void
  active: boolean
  snapshot?: AiContext
  configChanged: () => void
}) {
  const [config, setConfig] = useState<IntelConfig | null>(null)
  const [patch, setPatch] = useState<ConfigPatch>({})
  const [loadError, setLoadError] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [busy, setBusy] = useState(false)
  const [eventTitle, setEventTitle] = useState('')
  const [eventTime, setEventTime] = useState('')
  const [notifyBusy, setNotifyBusy] = useState(false)
  const [notifyError, setNotifyError] = useState('')
  const [notifyResult, setNotifyResult] = useState<NotifyResult | null>(null)
  const dirty = Object.keys(patch).length > 0

  useEffect(() => {
    const controller = new AbortController()
    void intelApi.config(controller.signal).then(data => {
      if (!controller.signal.aborted) setConfig(data)
    }).catch(error => {
      if (!controller.signal.aborted) setLoadError(errorMessage(error))
    })
    return () => controller.abort()
  }, [attempt])

  async function update(action: () => Promise<IntelConfig>, message: string, resetDraft: boolean) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      setConfig(await action())
      if (resetDraft) setPatch({})
      setNotice(message)
      configChanged()
    } catch (error) {
      setError(errorMessage(error))
    } finally {
      setBusy(false)
    }
  }

  function updateNotification(next: NotificationPatch) {
    setPatch(current => ({ ...current, notifications: { ...current.notifications, ...next } }))
  }

  function save(event: FormEvent) {
    event.preventDefault()
    if (!dirty || busy) return
    const notifications = patch.notifications && { ...patch.notifications }
    if (notifications) {
      for (const channel of channelKeys) {
        const { key } = channels[channel]
        if (!notifications[key]?.trim() || notifications[`clear_${channel}`]) delete notifications[key]
        else notifications[key] = notifications[key]?.trim()
      }
    }
    void update(() => intelApi.patchConfig({ ...patch, notifications }), '设置已保存。', true)
  }

  function addEvent(event: FormEvent) {
    event.preventDefault()
    if (!eventTitle.trim() || !eventTime || busy) return
    const parsed = new Date(eventTime + '+08:00')
    if (Number.isNaN(parsed.getTime())) {
      setError('请选择有效的事件时间。')
      return
    }
    const body: MacroEventInput = { title: eventTitle.trim(), timestamp: parsed.toISOString() }
    void update(async () => {
      await intelApi.addEvent(body)
      setEventTitle('')
      setEventTime('')
      return intelApi.config()
    }, '宏观事件已添加。', false)
  }

  function deleteEvent(id: string) {
    void update(async () => {
      await intelApi.deleteEvent(id)
      return intelApi.config()
    }, '宏观事件已删除。', false)
  }

  async function sendTest() {
    if (notifyBusy || cooldown > 0) return
    const startedAt = Date.now()
    setNotifyBusy(true)
    setNotifyError('')
    setNotifyResult(null)
    try {
      setNotifyResult(await intelApi.testNotification())
      lockFor(remainingCooldown(startedAt))
    } catch (error) {
      if (error instanceof IntelApiError && error.status === 429) lockFor(error.retryAfter ?? actionCooldownSeconds)
      setNotifyError(errorMessage(error))
    } finally {
      setNotifyBusy(false)
    }
  }

  const settings = config && { ...config, ...patch }
  const notificationSettings = config && { ...config.notifications, ...patch.notifications }

  return <div className="intel-stack">
    {loadError && <div className="panel intel-stack"><p role="alert" className="error">{loadError}</p>
      <button onClick={() => { setLoadError(''); setAttempt(attempt + 1) }}>重新加载设置</button></div>}
    {!config && !loadError && <p className="notice" role="status">正在读取设置…</p>}
    {config && settings && notificationSettings && <>
      {(error || notice) && <p className={error ? 'notice error' : 'notice green'} role={error ? 'alert' : 'status'}>{error || notice}</p>}
      <form className="intel-stack" onSubmit={save}>
        <section className="panel intel-stack">
          <div className="intel-panel-head">
            <h2>风控预设</h2><span className="intel-pill">{config.preset === 'custom' ? '自定义' : presetNames[config.preset]}</span>
          </div>
          <div className="intel-actions" aria-label="风控预设">
            {(Object.entries(presetNames) as [Preset, string][]).map(([preset, label]) =>
              <button type="button" key={preset} aria-pressed={preset === config.preset} disabled={busy || dirty}
                onClick={() => void update(() => intelApi.preset(preset), `已切换到${label}。`, true)}>{label}</button>)}
          </div>
          {dirty && <p className="muted">保存或舍弃当前修改后，可以切换预设。</p>}
          <fieldset className="intel-form-grid" disabled={busy}>
            {sliders.map(({ key, label, min, max, step, unit, percent }) => <div className="intel-slider" key={key}>
              <div><label htmlFor={`intel-${key}`}>{label}</label>
                <output htmlFor={`intel-${key}`}>{percent ? probability(settings[key]) : `${num(settings[key])}${unit ?? ''}`}</output></div>
              <input id={`intel-${key}`} type="range" min={Math.min(min, config[key])} max={Math.max(max, config[key])}
                step={step} value={settings[key]} onChange={event => setPatch({ ...patch, [key]: event.target.valueAsNumber })} />
            </div>)}
            <NewsPolicy config={settings} disabled={busy} onChange={next=>setPatch({...patch,...next})}/>
            {intervalKeys.map(key => <label key={key}>{intervals[key]}
              <input type="number" min={1} max={1440} step={1} required value={Number.isNaN(settings[key]) ? '' : settings[key]}
                onChange={event => setPatch({ ...patch, [key]: event.target.valueAsNumber })} />
            </label>)}
          </fieldset>
          <p className="muted">Modal 的定时触发频率由部署时的 Cron 配置决定。</p>
        </section>
        <section className="panel intel-stack">
          <h2>通知渠道</h2>
          <fieldset className="intel-actions" disabled={busy}>
            {toggleKeys.map(key => <label key={key} className="intel-check">
              <input type="checkbox" checked={notificationSettings[key]}
                onChange={event => updateNotification({ [key]: event.target.checked })} />{toggles[key]}
            </label>)}
          </fieldset>
          <p className="muted">密钥留空可继续使用已保存的值。填写新值可替换，勾选清空后保存可移除。</p>
          <fieldset className="intel-form-grid" disabled={busy}>
            {channelKeys.map(channel => {
              const { label, key, name } = channels[channel]
              const hasSecret = config.notifications[`has_${channel}`]
              const clear = `clear_${channel}` as const
              return <div className="intel-stack intel-secret" key={channel}>
                <label>{label}<input type="password" autoComplete="new-password" spellCheck={false}
                  value={patch.notifications?.[key] ?? ''} disabled={Boolean(patch.notifications?.[clear])}
                  placeholder={hasSecret ? config.notifications[key] || '已配置' : '未配置'}
                  onChange={event => updateNotification({ [key]: event.target.value })} /></label>
                {hasSecret && <label className="intel-check">
                  <input type="checkbox" checked={Boolean(patch.notifications?.[clear])}
                    onChange={event => updateNotification({ [clear]: event.target.checked })} />清空 {name} 密钥
                </label>}
              </div>
            })}
            <label>Telegram Chat ID<input value={notificationSettings.telegram_chat_id} onChange={event => updateNotification({ telegram_chat_id: event.target.value })} /></label>
          </fieldset>
          <div className="intel-actions">
            <button className="primary" disabled={busy || !dirty}>保存设置</button>
            {dirty && <button type="button" disabled={busy} onClick={() => setPatch({})}>舍弃修改</button>}
            <button type="button" disabled={busy || notifyBusy || cooldown > 0}
              onClick={() => void sendTest()}>{notifyBusy ? '正在发送…' : cooldown > 0 ? `通知冷却 · ${cooldown} 秒` : '发送测试通知'}</button>
          </div>
          {dirty && <p className="muted">测试通知使用已保存的渠道配置。</p>}
          {notifyError && <p className="error" role="alert">{notifyError}</p>}
          {notifyResult && <div role="status" className="intel-stack">
            <p className={notifyResult.ok ? 'green' : 'intel-yellow'}>{notifyResult.ok ? '测试通知发送成功' : '测试通知未全部送达'}</p>
            {notifyResult.results.length ? <ul className="intel-reasons">
              {notifyResult.results.map(({ channel, ok, detail }) => <li key={channel}>
                {channels[channel as keyof typeof channels]?.name ?? channel} · {ok ? '成功' : '失败'}{detail ? ` · ${detail}` : ''}
              </li>)}
            </ul> : <p className="muted">请先保存至少一个通知渠道。</p>}
          </div>}
        </section>
      </form>
      <section className="panel intel-stack">
        <h2>自定义宏观事件</h2>
        <p className="muted">请按北京时间（UTC+8）填写事件时间，静默窗口以此为准。</p>
        <form onSubmit={addEvent}>
          <fieldset className="intel-form-grid" disabled={busy}>
            <label>事件名称<input value={eventTitle} required onChange={event => setEventTitle(event.target.value)} /></label>
            <label>事件时间<input type="datetime-local" value={eventTime} required onChange={event => setEventTime(event.target.value)} /></label>
          </fieldset>
          <button disabled={busy}>添加事件</button>
        </form>
        {config.custom_macro_events.length ? <ul className="intel-event-list">
          {config.custom_macro_events.map(event => <li key={event.id}>
            <span>{event.title} <small>{dateTime(event.timestamp)}</small></span>
            <button type="button" disabled={busy} aria-label={`删除 ${event.title}`} onClick={() => deleteEvent(event.id)}>删除</button>
          </li>)}
        </ul> : <p className="muted">尚未添加自定义事件。</p>}
      </section>
    </>}
    <ContextPreview active={active} snapshot={snapshot} />
  </div>
}
