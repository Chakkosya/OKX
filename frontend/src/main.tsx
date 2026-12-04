import { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { AuthGate } from './AuthGate'
import { Dashboard } from './Dashboard'
import { IntelApp } from './intel/IntelApp'
import './styles.css'

function App() {
  const [trading, setTrading] = useState(false)
  return <>
    <header className="topbar">
      <div className="top-inner intel-shell-inner">
        <span className="brand">OKX 量化控制台</span>
        <nav className="intel-nav intel-shell-nav" aria-label="控制台入口">
          <button type="button" aria-pressed={!trading} onClick={() => setTrading(false)}>市场情报与风控</button>
          <button type="button" aria-pressed={trading} onClick={() => setTrading(true)}>OKX 实盘交易</button>
        </nav>
      </div>
    </header>
    {trading ? <AuthGate>{(api, logout) => <Dashboard api={api} logout={logout} />}</AuthGate> : <IntelApp />}
  </>
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
