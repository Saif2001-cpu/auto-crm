import React, { useEffect, useState } from 'react'
import { useWorkspaceFilters } from '../navigation.jsx'
import { useResource } from '../queries.jsx'
import { Card, Records, Resource } from './Records.jsx'
import { currency, localDate } from '../models/display.js'
import { ReportRecords } from './ReportRecords.jsx'

export function ReportsPage({ request, download, advisors, models, canExport, canOpen, canReconcile, scope }) {
  const { filter, update } = useWorkspaceFilters()
  const names = ['start', 'end', 'model', 'advisor', 'source', 'customer_type', 'cutoff']
  const filters = new URLSearchParams(names.map(name => [name, filter(name)]).filter(([, value]) => value))
  const report = useResource(request, '/reports/sales?' + filters)
  const [showReconciliation, setShowReconciliation] = useState(false)
  const financeFilters = new URLSearchParams()
  for (const name of ['start', 'end']) {
    if (filter(name)) financeFilters.set(name, filter(name))
  }
  const reconciliation = useResource(request, canReconcile && showReconciliation ? '/reports/reconciliation?' + financeFilters : null)
  const [measure, setMeasure] = useState('enquiries')
  const [showSources, setShowSources] = useState(false)
  const [exportJob, setExportJob] = useState(null)
  const [exportError, setExportError] = useState('')
  useEffect(() => {
    if (!exportJob || !['Queued', 'Running'].includes(exportJob.status)) return
    const timer = setTimeout(() => {
      request('/jobs/' + exportJob.id).then(setExportJob).catch(error => setExportError(error.message))
    }, 2000)
    return () => clearTimeout(timer)
  }, [request, exportJob])
  return <><Card title="Sales activity">
    <form key={filters.toString() || 'default-report'} className="filters work-body" onSubmit={event => {
      event.preventDefault()
      update(Object.fromEntries(new FormData(event.currentTarget)))
    }}>
      <label>From (IST)<input type="date" name="start" defaultValue={filter('start') || localDate().slice(0, 8) + '01'} /></label>
      <label>Through (IST)<input type="date" name="end" defaultValue={filter('end') || localDate()} /></label>
      <label>Vehicle<select name="model" defaultValue={filter('model')}><option value="">All models</option>{models.map(model => <option key={model}>{model}</option>)}</select></label>
      <label>Advisor<input name="advisor" defaultValue={filter('advisor')} list="report-advisors" placeholder="All advisors" maxLength={120} /></label>
      <datalist id="report-advisors">{advisors.map(advisor => <option key={advisor} value={advisor} />)}</datalist>
      <label>Source<select name="source" defaultValue={filter('source')}><option value="">All sources</option>
        {['Website', 'Showroom', 'Phone', 'Referral'].map(source => <option key={source}>{source}</option>)}</select></label>
      <label>Customer type<select name="customer_type" defaultValue={filter('customer_type')}><option value="">All buyers</option><option>Retail</option><option>Fleet</option></select></label>
      <label>Conversion cutoff (IST)<input type="date" name="cutoff" defaultValue={filter('cutoff')} /></label>
      <button type="submit">Apply filters</button>
    </form>
    <Resource data={report}>{row => <div className="work-body">
      <p>{row.start} through {row.end} · {row.timezone}</p>
      {canExport && row.snapshot_id && <div className="inline-actions">
        <button disabled={['Queued', 'Running'].includes(exportJob?.status)} onClick={async () => {
          setExportError('')
          try { setExportJob(await request('/exports', 'POST', { kind: 'Sales report', snapshot_id: row.snapshot_id })) }
          catch (error) { setExportError(error.message) }
        }}>Queue this report as CSV</button>
        {exportJob?.export_kind === 'Sales report' && <span role="status">{exportJob.status}</span>}
        {exportJob?.export_kind === 'Sales report' && exportJob.status === 'Completed' && <button onClick={() => {
          download('/jobs/' + exportJob.id + '/download').catch(error => setExportError(error.message))
        }}>Download report</button>}
      </div>}
      {exportError && <p role="alert" className="error">{exportError}</p>}
      <p>Computed {new Date(row.computed_at).toLocaleString('en-IN', { timeZone: row.timezone })}</p>
      <Records label="Sales measures" columns={['Measure', 'Count', 'Date basis']}
        rows={['enquiries', 'confirmations', 'cancellations', 'delivered'].map(key =>
          [key, key[0].toUpperCase() + key.slice(1), row[key].count, row[key].basis])} />
      <p>First contact within {row.response_sla?.target_business_minutes} business minutes ·{' '}
        {row.response_sla?.count} of {row.response_sla?.eligible} enquiries · {row.response_sla?.historical_imports || 0} historical imports</p>
      {row.response_sla?.hours && <p>Response hours {row.response_sla.hours.opens_at.slice(0, 5)}–{
        row.response_sla.hours.closes_at.slice(0, 5)} {row.timezone} on {
        row.response_sla.hours.weekdays.map(day => ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][day]).join(', ')
      }.</p>}
      <p>Active confirmations {row.active_confirmation_cohort}</p>
      {row.activity_ratio && <p>Same-period activity · {row.activity_ratio.confirmations} confirmations for {
        row.activity_ratio.enquiries} enquiries received.</p>}
      {row.conversion_cohort && <p>Intake cohort as of {row.conversion_cohort.cutoff} ·{' '}
        {row.conversion_cohort.enquiries} enquiries · {row.conversion_cohort.booked} booked · {row.conversion_cohort.delivered} delivered</p>}
      {row.drive_attendance && <p>Drive attendance · {row.drive_attendance.completed} of {row.drive_attendance.eligible} eligible appointments · {row.drive_attendance.late_cancellations} late cancellations</p>}
      {row.model_demand && <Records label="Model demand and stock"
        columns={['Model', 'Active enquiries', 'Available', 'Allocated', 'Unallocated bookings', 'Stock under 30 days', '30–59 days', '60+ days', 'Unknown age']}
        rows={row.model_demand.map(item =>
          [item.model, item.model, item.active_enquiries, item.available, item.allocated, item.unallocated_bookings, item.stock_age.under_30, item.stock_age.days_30_to_59, item.stock_age.days_60_plus, item.stock_age.unknown])} />}
      {row.data_quality && <p>Excluded across the branch for missing dates · {
        row.data_quality.bookings_without_confirmation_date} bookings · {row.data_quality.handovers_without_actual_date} handovers.</p>}
      <p>Delivered order value {currency(row.delivered.quote_value)} · {row.delivered.unknown_quote_values} handovers with unknown value</p>
      <details onToggle={event => setShowSources(event.currentTarget.open)}><summary>Source records</summary>
        <label>Measure<select value={measure} onChange={event => setMeasure(event.target.value)}>
          <option value="enquiries">Enquiry intake</option>
          <option value="confirmations">Booking confirmations</option>
          <option value="cancellations">Cancellations</option>
          <option value="delivered">Delivered units</option>
          <option value="drive_attendance">Drive attendance</option>
          <option value="response_sla">Responses within target</option>
        </select></label>
        {showSources && <ReportRecords key={row.snapshot_id + measure} request={request} snapshotId={row.snapshot_id}
          measure={measure} timezone={row.timezone} scope={scope} canOpen={canOpen} />}
      </details>
    </div>}</Resource>
  </Card>
    {canReconcile && <Card title="Finance reconciliation" action={<button onClick={() => setShowReconciliation(value => !value)}>
      {showReconciliation ? 'Hide reconciliation' : 'Run reconciliation'}
    </button>}>
      {showReconciliation && <Resource data={reconciliation}>{report => <div className="work-body">
        <p>{report.start} through {report.end} · {report.timezone} · {report.basis}</p>
        {canExport && <div className="inline-actions"><button
          disabled={['Queued', 'Running'].includes(exportJob?.status)}
          onClick={async () => {
            setExportError('')
            try {
              setExportJob(await request('/exports', 'POST', { kind: 'Finance reconciliation', snapshot_id: report.snapshot_id }))
            } catch (error) { setExportError(error.message) }
          }}>Queue reconciliation CSV</button>
          {exportJob?.export_kind === 'Finance reconciliation' && <span role="status">{exportJob.status}</span>}
          {exportJob?.export_kind === 'Finance reconciliation' && exportJob.status === 'Completed' &&
            <button onClick={() => download('/jobs/' + exportJob.id + '/download').catch(error => setExportError(error.message))}>
              Download reconciliation
            </button>}
        </div>}
        <p>Net verified {currency(report.net_verified)} · Entries excluded for missing dates {report.entries_without_date}</p>
        <Records label="Finance reconciliation" columns={['Ledger entry', 'Count', 'Amount']}
          rows={report.lines.map(row => [row.status, row.status, row.count, currency(row.amount)])} />
      </div>}</Resource>}
    </Card>}
  </>
}
