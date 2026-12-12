import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { AuthGate } from './AuthGate'
import { Dashboard } from './Dashboard'
import './styles.css'
import './console.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AuthGate>{(api, logout) => <Dashboard api={api} logout={logout} />}</AuthGate>
  </StrictMode>,
)
