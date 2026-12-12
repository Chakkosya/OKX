import { useEffect, useState } from 'react'
import { payload, type Api } from './api'
import type { AgySessionView, AgyStatusView, ModalLoginView } from './types'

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
  const [check,setCheck] = useState<{ok:boolean;detail:string}>()
  const session = agy?.session
  const report = (err:Error) => setError(err.message)

  useEffect(() => {
    void api<AgyStatusView>('/integrations/ai/agy-status').then(setAgy).catch(report)
    void api<ModalLoginView>('/integrations/modal/status').then(setModal).catch(report)
  },[api])
  useEffect(() => { setCheck(undefined) },[app])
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
        setCheck(await api('/integrations/modal/test',payload('POST',{app})))
      } else {
        setCheck(undefined)
        setModal(await api('/integrations/modal/'+action,payload('POST',action === 'token' ?
          {token_id:id,token_secret:secret} : {})))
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
        <p>登录后检查已部署的应用，再开启云端压测。当前应用 {app}</p>
        <div className="risk-actions">
          {modal?.running ? <button disabled={!!working} onClick={()=>run('cancel')}>取消 Modal 登录</button> :
            <button className="primary" disabled={!!working || !modal?.installed} onClick={()=>run('login')}>
              {working==='login'?'正在获取链接…':modal?.logged_in?'重新登录 Modal':'登录 Modal'}</button>}
          <button disabled={!!working || !modal?.installed} onClick={()=>run('test')}>{working==='test'?'检查中…':'检查云端应用'}</button>
          {modal?.logged_in && <button disabled={!!working} onClick={()=>run('disconnect')}>断开 Modal</button>}
        </div>
        {modal?.message && <p role="status">{modal.message}</p>}
        {modal?.running && modal.auth_url && <p><a className="green" href={modal.auth_url} target="_blank" rel="noreferrer">打开 Modal 授权页 ↗</a>
          {modal.code && <>　在授权页输入 <strong>{modal.code}</strong></>}</p>}
        {check && <p className={check.ok?'green':'red'}>{check.detail}</p>}
        <details><summary>使用 Modal Token 登录</summary>
          <form onSubmit={e=>{e.preventDefault();void run('token')}}>
            <label>Token ID<input required autoComplete="off" value={id} onChange={e=>setId(e.target.value)}/></label>
            <label>Token Secret<input type="password" required autoComplete="off" value={secret} onChange={e=>setSecret(e.target.value)}/></label>
            <button disabled={!!working || !modal?.installed}>验证并保存 Token</button>
          </form>
        </details>
      </div>
    </div>
    {error && <p role="alert" className="red">{error}</p>}
  </section>
}
