import React, { useEffect, useMemo, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'
import { useWorkspaceFilters } from '../navigation.jsx'
import { WorkspaceQueries } from '../queries.jsx'
import { createApi } from '../models/api.js'
import { WorkspaceView } from '../views/WorkspaceView.jsx'
import { FieldworkBrand } from '../views/WorkspaceSidebar.jsx'
import { useWorkspaceController } from './workspace.js'

const publicApi = createApi()

function Workspace(props) {
  const state = useWorkspaceController(props)
  return <WorkspaceView {...props} state={state} />
}

export function AccessShell() {
  const location = useLocation()
  const navigate = useNavigate()
  const { filter, update } = useWorkspaceFilters()
  const desiredScope = filter('scope', 241)
  const [access, setAccess] = useState(null)
  const [attempt, setAttempt] = useState(0)
  const [notice, setNotice] = useState('')
  const retry = () => setAttempt(value => value + 1)
  const pendingKey = 'fieldwork-return-route'

  useEffect(() => {
    const saved = sessionStorage.getItem(pendingKey)
    if (saved) {
      sessionStorage.removeItem(pendingKey)
      if (location.pathname === '/' && !location.search && /^\/[a-z-]+(?:\?|$)/.test(saved)) {
        navigate(saved, { replace: true })
      }
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    publicApi.request('/access/session', 'GET', undefined,
      desiredScope ? { 'X-Fieldwork-Scope': desiredScope } : undefined, controller.signal)
      .then(session => {
        if (controller.signal.aborted) return
        setAccess({ desiredScope, attempt, session })
      })
      .catch(error => {
        if (!controller.signal.aborted) setAccess({ desiredScope, attempt, error })
      })
    return () => controller.abort()
  }, [desiredScope, attempt])

  useEffect(() => {
    window.addEventListener('fieldwork-session-expired', retry)
    return () => window.removeEventListener('fieldwork-session-expired', retry)
  }, [])

  async function signOut() {
    setNotice('')
    try {
      await api.request('/access/logout', 'POST')
      sessionStorage.removeItem(pendingKey)
      retry()
    } catch (error) { setNotice(error.message) }
  }

  const current = access?.desiredScope === desiredScope && access.attempt === attempt ? access : null
  const session = current?.session
  const api = useMemo(() => createApi({
    accessHeaders: session?.requires_login ? { 'X-Fieldwork-Scope': session.scope, 'X-CSRF-Token': session.csrf } : {},
    onSessionExpired: retry,
  }), [session])
  useEffect(() => {
    if (session?.requires_login && !desiredScope) update({ scope: session.scope }, true)
  }, [session, desiredScope])

  if (!session) return <main className="access-page">
    <div className="card access-card">
      <FieldworkBrand as="h1" />
      {current?.error ? <><p className="error" role="alert">{current.error.message}</p>
        <div className="flex flex-wrap items-center gap-3">
          {current.error.status === 401 && <a className="primary" href="/api/v1/access/start" onClick={() =>
            sessionStorage.setItem(pendingKey, location.pathname + location.search)}>Sign in</a>}
          {desiredScope && [403, 404].includes(current.error.status) &&
            <Link to="/">Open default workspace</Link>}
          <button onClick={retry}>Retry</button>
        </div></> : <p className="m-0" role="status">Loading workspace…</p>}
    </div>
  </main>
  return <>{notice && <p className="error" role="alert">{notice}</p>}
    <WorkspaceQueries key={session.scope || 'development'} scope={session.scope || 'development'}>
      <Workspace session={session} api={api} switchScope={scope => {
        const next = new URLSearchParams({ scope })
        navigate({ pathname: location.pathname, search: '?' + next })
      }} signOut={signOut} />
    </WorkspaceQueries></>
}
