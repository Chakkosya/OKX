import { useEffect, useState } from 'react'
import { payload, type Api } from './api'
import type { AgySessionView, AgyStatusView, ModalCheck, ModalLoginView } from './types'

interface Props {
  api:Api
  app:string
  onRefresh:()=>void
  onDisconnect:()=>void
}

export function ProviderAccounts({api,app,onRefresh,onDisconnect}: Props) {
  const [agy,setAgy] = useState<AgyStatusView>()
  const [modal,setModal] = useState<ModalLoginView>()
  const [code,setCode] = useState('')
  const [id,setId] = useState('')
  const [secret,setSecret] = useState('')
  const [working,setWorking] = useState('')
  const [error,setError] = useState('')
  const deploying = modal?.state === 'deploying'
  const connected = modal?.logged_in || modal?.external
  const testing = modal?.state === 'testing' || working === 'test'
  const sameApp = !modal?.deployment_app || modal.deployment_app === app
  const check = !testing && sameApp ? modal?.check : undefined
  const showStatus = !check && !working && (modal?.running || sameApp)
  const session = agy?.session
  const report = (err:Error) => setError(err.message)

  useEffect(() => {
    void api<AgyStatusView>('/integrations/ai/agy-status').then(setAgy).catch(report)
    void api<ModalLoginView>('/integrations/modal/status').then(setModal).catch(report)
  },[api])
  useEffect(() => {
    if (!session?.running && !modal?.running) return
    const timer = window.setInterval(async () => {
      try {
        if (session?.running) {
          const next = await api<AgySessionView>('/integrations/ai/agy-login/status')
          if (next.running) setAgy(prev => prev && {...prev,session:next})
          else { setAgy(await api('/integrations/ai/agy-status')); onRefresh() }
        }
        if (modal?.running) setModal(await api('/integrations/modal/status'))
      } catch (e) { report(e as Error) }
    },1800)
    return () => window.clearInterval(timer)
  },[api,session?.running,modal?.running,onRefresh])

  async function run(action:string) {
    setError(''); setWorking(action)
    try {
      if (action.startsWith('agy-')) {
        const verb = action.slice(4)
        if (verb !== 'status') {
          const next = await api<AgySessionView>('/integrations/ai/agy-login/'+verb,
            payload('POST', verb === 'submit' ? {code} : {}))
          setCode('')
          if (next.running) {
            setAgy(prev=>prev && {...prev,session:next})
            return
          }
        }
        setAgy(await api('/integrations/ai/agy-status'))
        onRefresh()
      } else if (action === 'test') {
        const result = await api<ModalCheck>('/integrations/modal/test',payload('POST',{app}))
        setModal(prev=>prev && {...prev,check:result,deployment_app:app,message:result.detail})
      } else if (action === 'deploy') {
        if (!window.confirm(`向 Modal 工作区 ${modal?.workspace || '（当前凭证）'} 的「${check?.environment || '默认环境'}」部署 ${app}？\n将上传项目的 backend 和 intel Python 源码，创建压测和回放函数并使用云端存储。计算和存储可能产生费用。`)) return
        setModal(await api('/integrations/modal/deploy',payload('POST',{app})))
      } else {
        setModal(await api('/integrations/modal/'+action,payload('POST',action === 'token' ?
          {token_id:id,token_secret:secret,app} : action === 'login' ? {app} : {})))
        setId(''); setSecret('')
        if (action === 'disconnect') onDisconnect()
      }
    } catch(e) { report(e as Error) }
    finally { setWorking('') }
  }

  return <section className="panel">
    <h2>账号登录</h2>
    <div className="account-access">
      <div className="inset">
        <div className="section-head"><h3>AGY · 模型服务</h3>
          <span className={agy?.logged_in?'green':'muted'}>{!agy?'检测中':agy.logged_in?'已登录':agy.installed?'未登录':'未检测到 AGY'}</span></div>
        <p>{agy?.installed ? '已就绪 '+agy.version+' · 登录后可在下方选择 AGY 模型' : 'Docker 新版镜像内置 AGY，可直接在此授权。'}</p>
        <div className="risk-actions">
          {session?.running ? <button disabled={!!working} onClick={()=>run('agy-cancel')}>取消 AGY 登录</button> :
            <button className="primary" disabled={!!working || !agy?.installed} onClick={()=>run('agy-start')}>
              {working==='agy-start'?'正在获取链接…':agy?.logged_in?'重新登录 AGY':'登录 AGY'}</button>}
          <button disabled={!!working} onClick={()=>run('agy-status')}>刷新登录状态</button>
        </div>
        {session?.message && <p role="status">{session.message}</p>}
        {session?.running && session.auth_url && <>
          <a className="green" href={session.auth_url} target="_blank" rel="noreferrer">打开 Google 授权页 ↗</a>
          <form onSubmit={e=>{e.preventDefault();void run('agy-submit')}}>
            <label>授权码<input required autoComplete="off" type="password" value={code} onChange={e=>setCode(e.target.value)} placeholder="粘贴 Google 返回的授权码"/></label>
            <button disabled={!!working}>完成 AGY 登录</button>
          </form></>}
      </div>
      <div className="inset">
        <div className="section-head"><h3>Modal · 云端计算</h3>
          <span className={modal?.logged_in?'green':'muted'}>{!modal?'检测中':modal.logged_in?'已登录 '+modal.workspace:modal.external?'使用外部凭证':modal.installed?'未登录':'未检测到 SDK'}</span></div>
        <p>当前应用 <strong>{app}</strong>。登录、部署和检查时会用固定样例调用云端压测与回放，可能产生费用，试算不会下单。</p>
        <div className="risk-actions">
          {deploying ? <button disabled>部署中…</button> : testing ? <button disabled>云端试算中…</button> :
            modal?.running ? <button disabled={!!working} onClick={()=>run('cancel')}>取消 Modal 登录</button> :
            <button className="primary" disabled={!!working || !modal?.installed} onClick={()=>run('login')}>
              {working==='login'?'正在获取链接…':modal?.logged_in?'重新登录 Modal':'登录 Modal'}</button>}
          <button disabled={!!working || !modal?.installed || !connected || modal?.running} onClick={()=>run('test')}>{working==='test'?'检查中…':'检查云端应用'}</button>
          {modal?.logged_in && <button disabled={!!working || deploying || testing} onClick={()=>run('disconnect')}>断开 Modal</button>}
        </div>
        {showStatus && modal?.message && <p role="status" className={modal.state==='failed'?'red':modal.state==='deployed'?'green':''}>{modal.message}</p>}
        {modal?.running && modal.auth_url && <p><a className="green" href={modal.auth_url} target="_blank" rel="noreferrer">打开 Modal 授权页 ↗</a>
          {modal.code && <>　在授权页输入 <strong>{modal.code}</strong></>}</p>}
        {check && <p role="status" className={!check.ok?'red':check.history_missing?'yellow':'green'}>{check.detail}</p>}
        {check?.reason === 'app_not_found' && connected && <>
          <p>仅部署压测与回放函数，保留已有应用。云端没有历史行情时使用本地回放。</p>
          <button className="primary" disabled={!!working || modal?.running} onClick={()=>run('deploy')}>部署云端计算</button>
        </>}
        {(check?.ok || (showStatus && modal?.state === 'deployed')) && <p>可在下方勾选「优先云端压测与回放」，再保存 AI 配置。</p>}
        <details><summary>使用 Modal Token 登录</summary>
          <form onSubmit={e=>{e.preventDefault();void run('token')}}>
            <label>Token ID<input required autoComplete="off" value={id} onChange={e=>setId(e.target.value)}/></label>
            <label>Token Secret<input type="password" required autoComplete="off" value={secret} onChange={e=>setSecret(e.target.value)}/></label>
            <button disabled={!!working || !modal?.installed || deploying || testing}>验证并保存 Token</button>
          </form>
        </details>
      </div>
    </div>
    {error && <p role="alert" className="red">{error}</p>}
  </section>
}
