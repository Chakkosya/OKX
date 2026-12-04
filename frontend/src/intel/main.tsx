import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { IntelApp } from './IntelApp'
import '../styles.css'

createRoot(document.getElementById('root')!).render(<StrictMode><IntelApp /></StrictMode>)
