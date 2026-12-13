import React, { useState } from 'react'
import { Pagination, useWorklist, WorklistStatus } from '../worklists.jsx'
import { option, tag, withKey } from '../models/formFields.js'

function LookupField({ input, request, error, describedBy }) {
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState([])
  const lookup = input.lookup
  const results = useWorklist(request, lookup.resource, { ...lookup.filters, q: query.trim(), limit: 8 })
  const candidates = (results.value || []).filter(row => !lookup.accept || lookup.accept(row))

  function toggle(row) {
    setSelected(items => items.some(item => item.id === row.id) ? items.filter(item => item.id !== row.id)
      : input.multiple ? [...items, row] : [row])
  }

  return <div className="lookup">
    <label>{input.label}<input type="search" maxLength={100} value={query}
      onChange={event => setQuery(event.target.value)} placeholder={lookup.placeholder} aria-invalid={!!error} aria-describedby={describedBy} /></label>
    {selected.map(row => <input key={row.id} type="hidden" name={input.name} value={row.id} />)}
    {!!selected.length && <div className="inline-actions" aria-label="Selected records">
      {selected.map(row => <button key={row.id} type="button" onClick={() => toggle(row)}
        aria-label={'Remove ' + lookup.label(row)}>{lookup.label(row)} · Remove</button>)}
    </div>}
    {error && <small className="field-error" id={describedBy}>{error}</small>}
    <WorklistStatus data={results} />
    {results.value && (candidates.length ? <ul className="lookup-options">
      {candidates.map(row => <li key={row.id}><button type="button" onClick={() => toggle(row)}
        aria-pressed={selected.some(item => item.id === row.id)}>{lookup.label(row)}</button></li>)}
    </ul> : <p>No eligible records on this page.</p>)}
    <Pagination data={results} label={input.label + ' pages'} />
  </div>
}

export function CommandForm({ command, request, done, close }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [errors, setErrors] = useState({})
  const [key] = useState(() => crypto.randomUUID())

  async function save(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setErrors({})
    const values = {}
    for (const input of command.fields || []) {
      const value = form.get(input.name)
      if (input.lookup && input.required !== false && !value) {
        const message = 'Choose a record for ' + input.label.toLowerCase() + '.'
        setError(message)
        setErrors({ [input.name]: message })
        return
      }
      if (input.multiple) values[input.name] = form.getAll(input.name)
      else if (input.type === 'checkbox') values[input.name] = value === 'on'
      else if (value != null && value !== '') {
        values[input.name] = input.type === 'datetime-local' ? value + ':00+05:30' : value
      }
    }
    setError('')
    setBusy(true)
    try {
      await request(command.path, command.method || 'POST',
        command.payload ? command.payload(values) : { ...values, ...command.data },
        command.once ? withKey(command.row, key) : command.row ? tag(command.row) : undefined)
      done()
    } catch (err) { setError(err.message); setErrors(err.fields || {}) }
    finally { setBusy(false) }
  }

  return <dialog ref={node => { if (node && !node.open) node.showModal() }} aria-labelledby="operation-title"
    onCancel={event => { event.preventDefault(); if (!busy) close() }}>
    <form onSubmit={save}>
      <h2 id="operation-title">{command.label}</h2>
      {command.summary && <p>{command.summary}</p>}
      <fieldset disabled={busy}>
        {command.fields?.map(input => {
          const message = errors[input.name]
          const describedBy = message ? 'field-error-' + input.name : undefined
          const accessibility = { 'aria-invalid': !!message, 'aria-describedby': describedBy }
          return input.lookup ? <LookupField key={input.name} input={input} request={request}
            error={message} describedBy={describedBy} /> :
          <label key={input.name} className={input.type === 'checkbox' ? 'checkbox' : undefined}>
          {input.type !== 'checkbox' && input.label}
          {input.options ? <select {...accessibility} name={input.name} multiple={input.multiple}
            defaultValue={input.value ?? (input.multiple ? [] : '')} required={input.required !== false}>
            {!input.multiple && <option value="">{input.placeholder || 'Choose an option'}</option>}
            {input.options.map(item => {
              const { label, value } = typeof item === 'string' ? option(item, item) : item
              return <option key={value} value={value}>{label}</option>
            })}
          </select> : input.type === 'textarea'
            ? <textarea {...accessibility} name={input.name} required={input.required !== false} maxLength={input.maxLength || 1000} defaultValue={input.value} />
            : <input {...accessibility} name={input.name} type={input.type || 'text'} min={input.min} step={input.step}
              maxLength={input.type ? undefined : 120} defaultValue={input.value}
              required={input.type !== 'checkbox' && input.required !== false} />}
          {input.type === 'checkbox' && input.label}
          {message && <small className="field-error" id={describedBy}>{message}</small>}
        </label>
        })}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="actions dialog-actions"><button type="button" onClick={close}>Close</button>
          <button type="submit" className="primary">{busy ? 'Saving…' : command.submit || 'Save'}</button>
        </div>
      </fieldset>
    </form>
  </dialog>
}
