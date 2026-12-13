import React, { useEffect, useState } from 'react'
import { useWorkspaceFilters } from './navigation.jsx'
import { CustomerHistory } from './customer.jsx'
import { Pagination, useWorklist } from './worklists.jsx'
import { Card, Records, Resource } from './views/Records.jsx'
import { CustomerActivity } from './views/CustomerActivity.jsx'
import { CommandForm } from './views/CommandForm.jsx'
import { choice, field, note, tag } from './models/formFields.js'
import { useResource } from './queries.jsx'

export function CustomersPage({ request, canShare, canWrite }) {
  const { filter, record, update } = useWorkspaceFilters()
  const query = filter('q', 100)
  const rows = useWorklist(request, 'customers', { q: query.trim() })
  const accounts = useResource(request, '/fleet-accounts')
  const selected = record('customer')
  const [fleetId, setFleetId] = useState('')
  const contacts = useResource(request, fleetId ? '/fleet-accounts/' + fleetId + '/contacts' : null)
  const consent = useResource(request, selected ? '/customers/' + selected + '/consents' : null)
  const shares = useResource(request, selected && canShare ? '/customers/' + selected + '/shares' : null)
  const [command, setCommand] = useState(null)
  const contactLookup = {
    resource: 'customers', placeholder: 'Name, phone or email',
    label: customer => [customer.name, customer.phone || customer.email].filter(Boolean).join(' · '),
  }
  const account = accounts.value?.find(row => row.id === fleetId)
  return <>
    <Card title="Customers">
      <div className="work-body">
        <label>Search customers<input type="search" maxLength={100} value={query} placeholder="Name, phone or email"  onChange={event => update({ q: event.target.value }, true)} /></label>
      </div>
      <Resource data={rows}>{values => <Records label="Customers" columns={['Customer', 'Phone', 'Email']}
        rows={values.map(row => [row.id, <button className="text-button" onClick={() => update({ customer: row.id })}>{row.name}</button>,
          row.phone || '—', row.email || '—'])} />}</Resource>
      <Pagination data={rows} label="Customer pages" />
    </Card>
    {selected && <>
      <Card title="Customer history" action={<button onClick={() => update({ customer: '' })}>Close details</button>}><div className="work-body">
        <CustomerHistory key={selected} id={selected} request={request} />
      </div></Card>
      <CustomerActivity key={selected} customerId={selected} request={request} canWrite={canWrite} />
      {canShare && <Card title="Cross-branch access" action={<button onClick={() => setCommand({
        label: 'Share customer history with another branch', path: '/customers/' + selected + '/shares', fields: [
          field('destination', 'Destination branch identifier'),
          field('destination_advisor', 'Destination advisor, optional', { required: false }),
          note('reason', 'Reason for sharing'),
        ],
      })}>Share history</button>}>
        <Resource data={shares}>{rows => <Records label="Cross-branch access"
          columns={['Destination', 'Advisor', 'Status', 'Action']}
          rows={rows.map(row => [row.id, row.destination, row.destination_advisor || 'Branch scope', row.status,
            row.status === 'Active' && <button onClick={() => setCommand({
              label: 'Revoke access', path: '/customers/' + selected + '/shares/' + row.id + '/revoke', row,
              summary: 'Remove this destination’s access to the shared history.', submit: 'Revoke access',
            })}>Revoke</button>])} />}</Resource>
      </Card>}
      <Card title="Contact permissions" action={canWrite && <button onClick={() => setCommand({
        label: 'Record permission decision', path: '/customers/' + selected + '/consents', fields: [
          choice('channel', 'Channel', ['Phone', 'Email', 'Messaging']),
          choice('purpose', 'Purpose', ['Sales', 'Test-drive reminder', 'Finance sharing', 'Service', 'Promotion', 'Renewal']),
          choice('decision', 'Decision', ['Granted', 'Withdrawn']), note('source', 'Source and evidence'),
        ],
      })}>Record permission</button>}>
        <Resource data={consent}>{records => <Records label="Contact permission history"
          columns={['Purpose', 'Channel', 'Decision', 'Source']}
          rows={records.map(row => [row.id, row.purpose, row.channel, row.decision, row.source])} />}</Resource>
      </Card>
    </>}
    <Card title="Fleet accounts" action={canWrite && <button onClick={() => setCommand({
      label: 'Create fleet account', path: '/fleet-accounts', fields: [
        field('name', 'Company name'), field('company_reference', 'Company reference'),
        field('primary_contact_id', 'Primary contact', { lookup: contactLookup }),
      ],
    })}>Create fleet account</button>}>
      <Resource data={accounts}>{values => <Records label="Fleet accounts" columns={['Company', 'Reference']}
        rows={values.map(row => [row.id, <button className="text-button" onClick={() => setFleetId(row.id)}>{row.name}</button>,
          row.company_reference])} />}</Resource>
    </Card>
    {account && <Card title={account.name + ' contacts'} action={canWrite && <button onClick={() => setCommand({
      label: 'Add fleet contact', path: '/fleet-accounts/' + account.id + '/contacts', row: account, fields: [
        field('customer_id', 'Contact', { lookup: contactLookup }), field('role', 'Role for this company'),
      ],
    })}>Add contact</button>}>
      <Resource data={contacts}>{values => <Records label="Fleet contacts" columns={['Name', 'Company role']}
        rows={values.map(row => [row.id, row.name, row.role])} />}</Resource>
    </Card>}
    {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={() => {
      setCommand(null); rows.refresh(); accounts.refresh(); contacts.refresh(); consent.refresh(); shares.refresh()
    }} />}
  </>
}

export function JobsPage({ request, download }) {
  const [preview, setPreview] = useState(null)
  const [job, setJob] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [kind, setKind] = useState('Bookings')
  const rows = useResource(request, job?.status === 'Completed' && job.kind === 'Enquiry import'
    ? '/jobs/' + job.id + '/rows' : null)

  async function run(action, data, headers) {
    setBusy(true)
    setError('')
    try { return await request(action, 'POST', data, headers) }
    catch (err) { setError(err.message); return null }
    finally { setBusy(false) }
  }

  useEffect(() => {
    if (!job || !['Queued', 'Running'].includes(job.status)) return
    let active = true
    const timer = setTimeout(() => {
      request('/jobs/' + job.id).then(result => { if (active) setJob(result) })
        .catch(err => { if (active) setError(err.message) })
    }, 2000)
    return () => { active = false; clearTimeout(timer) }
  }, [request, job])

  return <>
    <Card title="Enquiry CSV import">
      <form className="work-body" onSubmit={async event => {
        event.preventDefault()
        const file = new FormData(event.currentTarget).get('file')
        if (!file?.size || file.size > 1_000_000) {
          setError('Choose a CSV file up to 1 MB.')
          return
        }
        setPreview(await run('/imports/enquiries/preview', { csv_text: await file.text() }))
      }}>
        <p>Required columns are name, model, source and source_reference, plus phone or email. For historical enquiries, include an optional received_at timestamp with a time zone.</p>
        <label>Enquiry file<input type="file" name="file" accept=".csv,text/csv" required /></label>
        <div className="inline-actions"><button type="submit" disabled={busy}>Preview import</button></div>
      </form>
      {preview && <div className="work-body">
        <p role="status">{preview.valid_count} valid rows · {preview.errors.length} rows to correct</p>
        {!!preview.errors.length && <Records label="CSV validation" columns={['Row', 'Issue']}
          rows={preview.errors.slice(0, 100).map(row => [row.row, row.row, row.message])} />}
        <button disabled={busy || !!preview.errors.length || !preview.valid_count || preview.status !== 'Preview'}
          onClick={async () => {
            const result = await run('/imports/' + preview.id + '/confirm', {}, tag(preview))
            if (result) { setJob(result); setPreview(result) }
          }}>Queue import</button>
      </div>}
    </Card>
    <Card title="Branch export"><div className="work-body">
      <label>Export data<select value={kind} onChange={event => setKind(event.target.value)}>
        {['Bookings', 'Deliveries', 'Enquiries'].map(item => <option key={item}>{item}</option>)}
      </select></label>
      <div className="inline-actions">
        <button disabled={busy} onClick={async () => {
          const result = await run('/exports', { kind })
          if (result) setJob(result)
        }}>Queue CSV export</button>
      </div>
    </div></Card>
    {job && <Card title="Job progress"><div className="work-body">
      <p role="status">{job.kind} · {job.status}</p>
      {job.message && <p>{job.message}</p>}
      {job.status === 'Completed' && job.kind === 'Export' && <button onClick={() =>
        download('/jobs/' + job.id + '/download').catch(err => setError(err.message))}>Download CSV</button>}
      {job.status === 'Completed' && job.kind === 'Enquiry import' && <Resource data={rows}>{results =>
        <Records label="Import outcomes" columns={['Row', 'Status', 'Outcome']}
          rows={results.map(row => [row.id, row.row, row.status, row.message || row.enquiry_id])} />
      }</Resource>}
    </div></Card>}
    {error && <p className="error" role="alert">{error}</p>}
  </>
}

export function AdministrationPage({ request, permissions, onRulesChange }) {
  const allowed = permission => permissions.includes(permission)
  const rules = useResource(request, allowed('branch.rules.read') ? '/branch-rules' : null)
  const members = useResource(request, allowed('identity.admin') ? '/access/memberships' : null)
  const options = useResource(request, allowed('identity.admin') ? '/access/permissions' : null)
  const jobs = useResource(request, allowed('operations.read') ? '/operations/jobs' : null)
  const [auditSearch, setAuditSearch] = useState('')
  const audit = useResource(request, allowed('audit.read') ? '/audit/events' + auditSearch : null)
  const [command, setCommand] = useState(null)

  function membershipForm(row) {
    setCommand({
      label: row ? 'Edit membership' : 'Add membership',
      path: '/access/memberships', method: 'PUT',
      summary: row ? row.subject + ' · ' + row.branch_id : undefined,
      fields: [
        ...(row ? [] : [field('subject', 'Identity provider subject'), field('branch_id', 'Branch identifier')]),
        choice('record_scope', 'Record scope', ['Branch', 'Assigned'], { value: row?.record_scope || 'Assigned' }),
        field('advisor', 'Assigned advisor', { value: row?.advisor, required: false }),
        choice('permissions', 'Permissions', options.value || [],
          { multiple: true, value: row?.permissions, required: false }),
        choice('activity', 'Membership state', ['Active', 'Inactive'], { value: row?.active === false ? 'Inactive' : 'Active' }),
      ],
      payload: values => {
        const { activity, ...membership } = values
        return { ...membership, ...(row && { subject: row.subject, branch_id: row.branch_id }),
          active: activity === 'Active' }
      },
    })
  }

  return <>
    {allowed('branch.rules.read') && <Card title="Branch roster"><Resource data={rules}>{policy =>
      <div className="work-body">
        <p>{policy.advisors.length ? policy.advisors.join(' · ') : 'No active advisors configured.'}</p>
        <p>Intake routing · {policy.intake_assignment}</p>
        <p>Appointment hours · {policy.opens_at.slice(0, 5)}–{policy.closes_at.slice(0, 5)} · {policy.timezone}</p>
        <p>Test-drive locations · {policy.drive_locations.join(' · ')}</p>
        {allowed('branch.rules.write') && <button onClick={() => setCommand({
          label: 'Edit branch settings', path: '/branch-rules', method: 'PUT', row: policy,
          fields: [
            field('advisors', 'Active advisors, one per line', {
              type: 'textarea', maxLength: 12099, value: policy.advisors.join('\n'), required: false,
            }),
            choice('intake_assignment', 'New enquiry routing', ['Manual', 'Team queue', 'Rotation'], {
              value: policy.intake_assignment,
            }),
            field('timezone', 'Branch time zone (IANA identifier)', { value: policy.timezone }),
            field('opens_at', 'Opening time', { type: 'time', value: policy.opens_at }),
            field('closes_at', 'Closing time', { type: 'time', value: policy.closes_at }),
            field('drive_locations', 'Test-drive locations, one per line', {
              type: 'textarea', maxLength: 3629, value: policy.drive_locations.join('\n'),
            }),
            field('late_drive_cancellation_minutes', 'Drive late-cancellation window (minutes)', {
              type: 'number', min: 0, value: policy.late_drive_cancellation_minutes,
            }),
            field('advisor_discount_limit', 'Advisor discount limit (INR)', {
              type: 'number', min: 0, step: '0.01', value: policy.advisor_discount_limit,
            }),
            field('reviewer_discount_limit', 'Reviewer discount limit (INR, optional)', {
              type: 'number', min: 0, step: '0.01', value: policy.reviewer_discount_limit, required: false,
            }),
            field('registration_rate_percent', 'Registration as percent of vehicle subtotal', {
              type: 'number', min: 0, step: '0.0001', value: policy.registration_rate_percent, required: false,
            }),
            field('tax_rate_percent', 'Tax as percent of vehicle subtotal', {
              type: 'number', min: 0, step: '0.0001', value: policy.tax_rate_percent, required: false,
            }),
            field('quote_charge_reference', 'Approved charge policy reference', {
              value: policy.quote_charge_reference, required: false,
            }),
            choice('allowed_funding_arrangements', 'Permitted funding arrangements', ['Funding undertaking', 'Approved credit'], {
              value: policy.allowed_funding_arrangements, multiple: true, required: false,
            }),
            field('rotation_advisors', 'Rotation order, one advisor per line', {
              type: 'textarea', maxLength: 12099, value: policy.rotation_advisors.join('\n'), required: false,
            }),
          ],
          payload: values => {
            const { revision, ...settings } = policy
            const names = value => (value || '').split('\n').map(name => name.trim()).filter(Boolean)
            return { ...settings, advisors: names(values.advisors), intake_assignment: values.intake_assignment,
              rotation_advisors: names(values.rotation_advisors), drive_locations: names(values.drive_locations),
              timezone: values.timezone, opens_at: values.opens_at, closes_at: values.closes_at,
              late_drive_cancellation_minutes: Number(values.late_drive_cancellation_minutes),
              allowed_funding_arrangements: values.allowed_funding_arrangements,
              advisor_discount_limit: values.advisor_discount_limit, reviewer_discount_limit: values.reviewer_discount_limit ?? null,
              registration_rate_percent: values.registration_rate_percent ?? null, tax_rate_percent: values.tax_rate_percent ?? null,
              quote_charge_reference: values.quote_charge_reference ?? null }
          },
        })}>Edit branch settings</button>}
      </div>
    }</Resource></Card>}
    {allowed('identity.admin') && <Card title="Branch memberships" action={
      <button disabled={!options.value} onClick={() => membershipForm(null)}>Add membership</button>
    }>
      <Resource data={members}>{values => <Records label="Branch memberships"
        columns={['Identity subject', 'Branch', 'Record scope', 'Status', 'Action']}
        rows={values.map(row => [row.branch_id + '/' + row.subject, row.subject, row.branch_id,
          row.record_scope || 'Branch', row.active ? 'Active' : 'Inactive',
          <button disabled={!options.value} onClick={() => membershipForm(row)}>Edit</button>])} />}</Resource>
    </Card>}
    {allowed('operations.read') && <Card title="Worker activity"><Resource data={jobs}>{record =>
      <div className="work-body">
        <Records label="Job counts" columns={['State', 'Count']}
          rows={Object.entries(record.job_counts).map(([state, count]) => [state, state, count])} />
        <p>Queued over 15 minutes {record.eligible_jobs_delayed_over_15_minutes}</p>
        <p>Latest report snapshot {record.last_report_snapshot_at
          ? new Date(record.last_report_snapshot_at).toLocaleString() : 'Unavailable'}</p>
        {!!record.alerts?.length && <Records label="Operational alerts" columns={['Severity', 'Alert', 'Count']}
          rows={record.alerts.map(item => [item.code, item.severity, item.message, item.count])} />}
        <Records label="Provider queue" columns={['Source', 'Pending', 'Oldest pending (seconds)']}
          rows={record.provider_queue.map(row => [row.source, row.source, row.pending, row.oldest_pending_seconds])}
          empty="No provider events are pending." />
        <button onClick={jobs.refresh}>Refresh</button>
      </div>
    }</Resource></Card>}
    {allowed('audit.read') && <Card title="Audit history">
      <form className="filters work-body" onSubmit={event => {
        event.preventDefault()
        const params = new URLSearchParams()
        for (const [key, value] of new FormData(event.currentTarget)) if (value) params.set(key, value)
        setAuditSearch('?' + params)
      }}>
        <label>Event type<input name="event" maxLength={120} placeholder="booking.confirmed" /></label>
        <label>From (IST)<input name="start" type="date" /></label>
        <label>Through (IST)<input name="end" type="date" /></label>
        <button type="submit">Apply filters</button>
      </form>
      <Resource data={audit}>{rows => <Records label="Audit history" columns={['Event', 'Actor', 'Record', 'Request', 'Change', 'Time']}
        rows={rows.map(row => [row.id, row.event, row.actor, row.record_id || '—', row.request_id || '—',
          Object.entries(row.change_summary || {}).map(([key, value]) => key.replaceAll('_', ' ') + ' ' + value).join(' · ') || '—',
          new Date(row.created_at).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' })])} />}</Resource>
    </Card>}
    {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={() => {
      setCommand(null); members.refresh(); audit.refresh(); rules.refresh(); onRulesChange()
    }} />}
  </>
}
