import React from 'react'
import { createRoot } from 'react-dom/client'
import { HashRouter } from 'react-router'
import { AccessShell } from './controllers/AccessShell.jsx'
import '@fontsource-variable/inter/index.css'
import './styles.css'

createRoot(document.getElementById('root')).render(<HashRouter><AccessShell /></HashRouter>)
