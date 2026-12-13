import React, { useEffect, useState } from 'react'

export function contactValues(form) {
  const { phone, email } = Object.fromEntries(new FormData(form))
  return { phone: phone?.trim() || null, email: email?.trim() || null }
}

export function CustomerMatch({ contact, request, busy, errors = {} }) {
  const [matches, setMatches] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [choice, setChoice] = useState('')
  const [phone, setPhone] = useState(contact?.phone || '')
  const [email, setEmail] = useState(contact?.email || '')

  function clearMatches() {
    setMatches(null)
    setChoice('')
    setError('')
  }

  async function checkMatches() {
    setLoading(true)
    setError('')
    try {
      setMatches(await request('/customers/matches', 'POST', {
        phone: phone.trim() || null, email: email.trim() || null,
      }))
    } catch (err) { setError(err.message) }
    finally { setLoading(false) }
  }

  return <>
    {!contact && <>
      <label>Phone<input aria-invalid={!!errors.phone} aria-describedby={errors.phone ? "contact-phone-error" : undefined} type="tel" name="phone" autoComplete="tel" maxLength={24} value={phone}
        disabled={loading} onChange={event => { setPhone(event.target.value); clearMatches() }} placeholder="+91 90000 00000" />{errors.phone && <small id="contact-phone-error" className="field-error">{errors.phone}</small>}</label>
      <label>Email<input aria-invalid={!!errors.email} aria-describedby={errors.email ? "contact-email-error" : undefined} type="email" name="email" autoComplete="email" maxLength={254} value={email}
        disabled={loading} onChange={event => { setEmail(event.target.value); clearMatches() }} />{errors.email && <small id="contact-email-error" className="field-error">{errors.email}</small>}</label>
      <small>Enter at least one contact method.</small>
    </>}
    <button type="button" disabled={busy || loading || !(phone.trim() || email.trim())} onClick={checkMatches}>
      {loading ? 'Checking customer matches…' : 'Check for existing customers'}
    </button>
    {error && <p className="error" role="alert">{error}</p>}
    {matches?.length === 0 && <small role="status">No matching customers. This enquiry can start a new customer record.</small>}
    {!!matches?.length && <label>Customer match
      <select name="customer_choice" value={choice} onChange={event => setChoice(event.target.value)} required>
        <option value="">Choose who this enquiry belongs to</option>
        {matches.map(customer => <option key={customer.id} value={customer.id}>
          {[customer.name, customer.phone, customer.email].filter(Boolean).join(' · ')}
        </option>)}
        <option value="separate">Create a separate customer with shared contact details</option>
      </select>
    </label>}
  </>
}

export function CustomerHistory({ id, request }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    request('/customers/' + id).then(result => { if (active) setData(result) })
      .catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [id, request, attempt])

  if (error) return <p role="alert" className="error">{error}{' '}
    <button type="button" onClick={() => { setError(''); setAttempt(attempt + 1) }}>Retry</button>
  </p>
  if (!data) return <p role="status">Loading customer history…</p>
  return <>
    <div><strong>{data.customer.name}</strong>
      <p>{[data.customer.phone, data.customer.email].filter(Boolean).join(' · ')}</p>
    </div>
    <h3>Vehicles</h3>
    {data.vehicles?.length ? <ul className="history">{data.vehicles.map(vehicle =>
      <li key={vehicle.id}><strong>{vehicle.model}</strong>
        <span>{vehicle.stock_number} · {vehicle.status}
          {vehicle.started_at && ' · From ' + vehicle.started_at.slice(0, 10)}
          {vehicle.ended_at && ' · Through ' + vehicle.ended_at.slice(0, 10)}</span></li>)}</ul> : <p>No vehicles recorded.</p>}
    <h3>Purchase enquiries</h3>
    <ul className="history">{data.enquiries.map(row =>
      <li key={row.id}><strong>{row.model}</strong><span>{row.source} · {row.status}</span>
        {row.note && <p>{row.note}</p>}</li>)}</ul>
    {!!data.drives?.length && <>
      <h3>Test drives</h3>
      <ul className="history">{data.drives.map(drive => <li key={drive.id}>
        <strong>{drive.model}</strong><span>{drive.status}</span>{drive.feedback && <p>{drive.feedback}</p>}
      </li>)}</ul>
    </>}
    {!!data.accepted_offers?.length && <>
      <h3>Accepted offers</h3>
      <ul className="history">{data.accepted_offers.map(offer => <li key={offer.id}>
        <strong>{offer.model}</strong><span>Revision {offer.number} · {offer.currency} {offer.total}</span>
      </li>)}</ul>
    </>}
    {!!data.service?.length && <>
      <h3>Service history</h3>
      <ul className="history">{data.service.map(record => <li key={record.id}>
        <strong>{record.model}</strong><span>{record.status}</span>
      </li>)}</ul>
    </>}
  </>
}
