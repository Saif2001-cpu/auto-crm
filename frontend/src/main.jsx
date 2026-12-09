import React, { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

const pages = ['Overview', 'Enquiries', 'Test drives']
const statuses = ['New', 'Contacted', 'Qualified', 'Lost']
const models = ['Vela VX AT', 'Terra EV Long Range']
const advisors = ['Maya Rao', 'Arjun Mehta']
const dateFormat = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short',
})

async function request(path, method = 'GET', data) {
  const response = await fetch('/api/v1' + path, {
    method,
    headers: data ? { 'Content-Type': 'application/json' } : undefined,
    body: data ? JSON.stringify(data) : undefined,
  })
  const result = await response.json()
  if (!response.ok) {
    throw new Error(Array.isArray(result.detail)
      ? result.detail.map(item => item.loc.at(-1) + ' — ' + item.msg).join('. ')
      : result.detail || 'The request failed.')
  }
  return result
}

function Options({ values }) {
  return values.map(value => <option key={value}>{value}</option>)
}

function EnquiryTable({ rows, onSelect }) {
  if (!rows.length) return <p className="empty">No enquiries match this view.</p>
  return <div className="table-wrap" role="region" aria-label="Enquiries" tabIndex={0}>
    <table><thead><tr><th>Customer</th><th>Vehicle</th><th>Source</th><th>Status</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.id}>
        <td><button className="text-button" onClick={() => onSelect(row)}>{row.name}</button></td>
        <td>{row.model}</td><td>{row.source}</td><td><span className="badge">{row.status}</span></td>
      </tr>)}</tbody></table>
  </div>
}

function App() {
  const [page, setPage] = useState('Overview')
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('')
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const refresh = useCallback(async () => {
    setError('')
    try {
      const [overview, enquiries, drives] = await Promise.all([
        request('/workspace'), request('/enquiries'), request('/test-drives'),
      ])
      setData({ overview, enquiries, drives })
    } catch (err) { setError(err.message) }
  }, [])
  useEffect(() => { refresh() }, [refresh])

  function open(kind, row) {
    setFormError('')
    setForm({ kind, row })
  }

  async function save(event) {
    event.preventDefault()
    setBusy(true)
    setFormError('')
    const values = Object.fromEntries(new FormData(event.currentTarget))
    try {
      if (form.kind === 'new') await request('/enquiries', 'POST', values)
      if (form.kind === 'edit') await request('/enquiries/' + form.row.id, 'PATCH', {
        ...values, revision: form.row.revision,
      })
      if (form.kind === 'drive') await request('/test-drives', 'POST', {
        ...values, start: values.start + ':00+05:30',
      })
      if (form.kind === 'cancel') await request('/test-drives/' + form.row.id + '/cancel', 'POST')
      setForm(null)
      setNotice({ new: 'Enquiry created.', edit: 'Enquiry saved.', drive: 'Test drive scheduled.', cancel: 'Test drive cancelled.' }[form.kind])
      await refresh()
    } catch (err) { setFormError(err.message) }
    finally { setBusy(false) }
  }

  const rows = data?.enquiries.filter(row =>
    (!status || row.status === status) &&
    [row.name, row.model, row.phone].some(value => value.toLowerCase().includes(query.toLowerCase()))
  ) || []
  const available = data?.enquiries.filter(row => row.status !== 'Lost') || []
  return <div className="app">
    <aside>
      <div className="brand"><span aria-hidden="true">F</span>Fieldwork</div>
      <div className="branch"><strong>Horizon Motors</strong><small>Indiranagar · IST</small></div>
      <nav aria-label="Workspace">{pages.map(item => <button key={item}
        aria-current={item === page ? 'page' : undefined}
        onClick={() => { setPage(item); setNotice('') }}>{item}</button>)}</nav>
      <small className="local">Local development workspace</small>
    </aside>
    <div className="content">
      <header>Sales operations <span>{page}</span></header>
      <main>
        <div className="hero">
          <div><small>HORIZON MOTORS · INDIRANAGAR</small>
            <h1>{page === 'Overview' ? 'Dealership workspace' : page}</h1></div>
          {page === 'Test drives'
            ? <button onClick={() => open('drive')} disabled={!available.length}>Schedule a drive</button>
            : <button onClick={() => open('new')}>New enquiry</button>}
        </div>
        {notice && <p className="message" role="status">{notice}</p>}
        {error && <div className="error" role="alert">{error} <button onClick={refresh}>Retry</button></div>}
        {!data && !error && <p role="status">Loading workspace…</p>}
        {data && page === 'Overview' && <>
          <div className="metrics">
            {[['Active enquiries', data.overview.active_enquiries],
              ['Qualified enquiries', data.overview.qualified_enquiries],
              ['Scheduled drives', data.overview.scheduled_drives]].map(([label, value]) =>
              <section className="card metric" key={label}><small>{label}</small><strong>{value}</strong></section>)}
          </div>
          <section className="card"><h2>Recent enquiries</h2>
            <EnquiryTable rows={data.enquiries.slice(0, 5)} onSelect={row => open('edit', row)} />
          </section>
        </>}
        {data && page === 'Enquiries' && <>
          <div className="filters">
            <label>Search recent enquiries<input value={query} onChange={event => setQuery(event.target.value)} placeholder="Name, phone or vehicle" /></label>
            <label>Status<select value={status} onChange={event => setStatus(event.target.value)}>
              <option value="">All statuses</option><Options values={statuses} />
            </select></label>
          </div>
          <section className="card"><EnquiryTable rows={rows} onSelect={row => open('edit', row)} /></section>
        </>}
        {data && page === 'Test drives' && <section className="card">
          <h2>Appointments <small>· 30-minute slots, IST</small></h2>
          {data.drives.length ? <div className="table-wrap" role="region" aria-label="Appointments" tabIndex={0}>
            <table><thead><tr><th>Customer</th><th>Time</th><th>Advisor</th><th>Demonstrator</th><th>Status</th><th>Actions</th></tr></thead>
              <tbody>{data.drives.map(row => <tr key={row.id}>
                <td>{row.customer}</td><td>{dateFormat.format(new Date(row.start))}</td>
                <td>{row.advisor}</td><td>{row.demonstrator}</td><td>{row.status}</td>
                <td>{row.status === 'Scheduled' && <button className="text-button" onClick={() => open('cancel', row)}>Cancel drive</button>}</td>
              </tr>)}</tbody></table>
          </div> : <p className="empty">No test drives scheduled. Create an enquiry to get started.</p>}
        </section>}
      </main>
    </div>
    {form && <dialog aria-labelledby="form-title" ref={node => { if (node && !node.open) node.showModal() }}
      onCancel={event => { event.preventDefault(); if (!busy) setForm(null) }}>
      <form onSubmit={save}>
        <h2 id="form-title">{{new: 'New enquiry', edit: form.row?.name, drive: 'Schedule a test drive', cancel: 'Cancel test drive'}[form.kind]}</h2>
        <fieldset disabled={busy}>
          {form.kind === 'new' && <>
            <label>Customer name<input required maxLength={120} name="name" autoFocus /></label>
            <label>Phone<input required type="tel" name="phone" placeholder="+91 90000 00000" /></label>
            <label>Vehicle<select name="model"><Options values={models} /></select></label>
            <label>Source<select name="source"><Options values={['Website','Showroom','Phone','Referral']} /></select></label>
          </>}
          {form.kind === 'edit' && <>
            <p>{form.row.model} · {form.row.phone}</p>
            <label>Status<select name="status" defaultValue={form.row.status}><Options values={statuses} /></select></label>
            <label>Qualification note or loss reason<textarea name="note" maxLength={1000} defaultValue={form.row.note} /></label>
          </>}
          {form.kind === 'drive' && <>
            <label>Enquiry<select required name="enquiry_id">{available.map(row =>
              <option key={row.id} value={row.id}>{row.name} · {row.model}</option>)}</select></label>
            <label>Advisor<select name="advisor"><Options values={advisors} /></select></label>
            <label>Local start time (IST)<input required type="datetime-local" name="start" step={1800} /></label>
            <small>Choose a half-hour slot between 09:00 and 17:30. The demonstrator is assigned by model.</small>
          </>}
          {form.kind === 'cancel' && <p>Cancel the appointment for {form.row.customer} on {dateFormat.format(new Date(form.row.start))}?</p>}
          {formError && <p className="error" role="alert">{formError}</p>}
          <div className="actions"><button type="button" onClick={() => setForm(null)}>Close</button>
            <button className="primary" type="submit">{form.kind === 'cancel' ? 'Confirm cancellation' : 'Save'}</button></div>
        </fieldset>
      </form>
    </dialog>}
  </div>
}

createRoot(document.getElementById('root')).render(<App />)
