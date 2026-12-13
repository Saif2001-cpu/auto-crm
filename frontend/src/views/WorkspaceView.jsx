import React from 'react'
import { ArrowUpRight, CalendarClock, CalendarPlus, ChevronRight, ClipboardList, Plus, UserRoundCheck } from 'lucide-react'
import { Link } from 'react-router'
import { contactValues, CustomerHistory, CustomerMatch } from '../customer.jsx'
import { AftersalesPage } from './Aftersales.jsx'
import { CataloguePage, StockPage } from './Vehicles.jsx'
import { DealsPage } from './Commercial.jsx'
import { OverviewActions } from './OverviewActions.jsx'
import { ReportsPage } from './Reports.jsx'
import { RecordEmpty, StatusBadge } from './Records.jsx'
import { WorkspaceSidebar } from './WorkspaceSidebar.jsx'
import { AdministrationPage, CustomersPage, JobsPage } from '../directory.jsx'
import { Pagination, WorklistStatus } from '../worklists.jsx'
import { dateFormat, driveDate } from '../models/appointmentTime.js'

const statuses = ['New', 'Contacted', 'Qualified', 'Lost']
const driveStatuses = ['Scheduled', 'Checked in', 'Completed', 'Cancelled', 'No-show']

function Options({ values }) {
  return values.map(value => <option key={value}>{value}</option>)
}

function EnquiryTable({ rows, onSelect }) {
  if (!rows.length) return <RecordEmpty>No enquiries match this view.</RecordEmpty>
  return <div className="table-wrap" role="region" aria-label="Enquiries" tabIndex={0}>
    <table><thead><tr><th>Customer</th><th>Vehicle</th><th>Source</th><th>Owner</th><th>Status</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.id}>
        <td><button className="text-button" onClick={() => onSelect(row)}>{row.name}</button></td>
        <td>{row.model}</td><td>{row.source}</td><td>{row.owner ?? (row.owner === null ? 'Team queue' : 'Maya Rao')}</td><td><StatusBadge status={row.status} />
          {row.response_overdue && <span className="overdue">Response overdue</span>}</td>
      </tr>)}</tbody></table>
  </div>
}

const metrics = [
  { label: 'Active enquiries', key: 'active_enquiries', icon: ClipboardList, tone: 'teal' },
  { label: 'Qualified enquiries', key: 'qualified_enquiries', icon: UserRoundCheck, tone: 'indigo' },
  { label: 'Scheduled drives', key: 'scheduled_drives', icon: CalendarClock, tone: 'amber' },
]

const formTitles = {
  new: 'New enquiry', drive: 'Schedule a test drive', cancel: 'Cancel test drive',
  convert: 'Convert qualified enquiry', customer: 'Customer history', checkIn: 'Check in customer',
  claim: 'Claim enquiry from the team queue', handoff: 'Hand off to another branch', assign: 'Assign enquiry', contact: 'Record contact attempt', reschedule: 'Reschedule test drive', outcome: 'Record test-drive outcome', driveDetails: 'Test-drive details',
}
export function WorkspaceView({ session, switchScope, signOut, api, state }) {
  const { request, download, uploadEvidence } = api
  const { page, visiblePages, scopedPath, unexpectedPage, navigate, may } = state.navigation
  const { query, status, driveQuery, driveStatus, enquiriesPage, drivesPage, queue, update } = state.worklists
  const { directory, advisors, variants, activeModels, driveZone, locations, data, error, notice,
    salesAllowed, linkedRecord, scheduleRecord, selectedEnquiry, selectedDrive, scheduledEnquiry } = state.workspace
  const { form, busy, formError, formFields, slotOptions, driveStart, driveEnquiry, enquiryLookup, enquiryOptions,
    fleetVisit, fleetAccounts, readOnly, canConvert, staleConversion, enquiryPicker } = state.dialog
  const { refresh, open, closeForm, save, selectEnquiry, reloadConversion, scheduleDrive, changeDriveStart,
    chooseAlternative, chooseDriveEnquiry, setEnquiryLookup, clearSlotOptions } = state.actions
  const fieldError = name => formFields[name]
    ? <small className="field-error" id={'workspace-error-' + name}>{formFields[name]}</small> : null
  const fieldAccess = name => formFields[name]
    ? { 'aria-invalid': true, 'aria-describedby': 'workspace-error-' + name } : {}
  return <div className="app">
    <WorkspaceSidebar {...{ session, switchScope, signOut, page, visiblePages, scopedPath, navigate }} />
    <div className="min-w-0">
      <header className="workspace-header">
        <div className="workspace-breadcrumb flex items-center gap-2">
          <span>Workspace</span><ChevronRight size={14} aria-hidden="true" /><strong>{page}</strong>
        </div>
      </header>
      <main className="workspace-main">
        <div className={page === 'Overview' ? 'page-heading dashboard-hero' : 'page-heading'}>
          <div>
            {page === 'Overview' && <p className="branch-context">{session.requires_login ? session.scope : 'Horizon Motors · Indiranagar'}</p>}
            <h1>{page === 'Overview' ? 'Dealership workspace' : page}</h1>
            {page === 'Overview' && <p className="hero-description">Track your enquiries, test drives, and upcoming handovers.</p>}
          </div>
          {page === 'Test drives'
            ? may('sales.write') && <button className="primary" disabled={!directory.value} onClick={() => open('drive')}>
              <CalendarPlus size={17} aria-hidden="true" />Schedule a drive
            </button>
            : may('sales.write') && ['Overview', 'Enquiries'].includes(page) && <button className="primary" onClick={() => open('new')}>
              <Plus size={18} aria-hidden="true" />New enquiry
            </button>}
        </div>
        {unexpectedPage && <p role="alert">This page is unavailable in this workspace.</p>}
        {(selectedEnquiry || selectedDrive) && linkedRecord.error && <p className="error" role="alert">
          {linkedRecord.error}{' '}<button onClick={closeForm}>Close record</button>
        </p>}
        {(selectedEnquiry || selectedDrive) && !linkedRecord.value && !linkedRecord.error &&
          <p role="status">Loading selected record…</p>}
        {scheduledEnquiry && scheduleRecord.error && <p className="error" role="alert">
          {scheduleRecord.error}{' '}<button onClick={closeForm}>Close appointment request</button>
        </p>}
        {notice && <p className="message" role="status">{notice}</p>}
        {page === 'Test drives' && directory.error && <p className="error" role="alert">
          {directory.error}{' '}<button onClick={directory.refresh}>Retry branch options</button>
        </p>}
        {page === 'Overview' && error && <div className="error" role="alert">{error} <button onClick={refresh}>Retry</button></div>}
        {page === 'Overview' && !data && !error && salesAllowed && <p role="status">Loading workspace…</p>}
        {!visiblePages.length && <p>No workspace destinations are available for this membership.</p>}
        {data && page === 'Overview' && <>
          <div className="metrics grid gap-3 sm:grid-cols-3 sm:gap-4">
            {metrics.map(({ label, key, icon: Icon, tone }) =>
              <section className="card metric" key={key}>
                <span className="metric-icon" data-tone={tone}><Icon size={20} aria-hidden="true" /></span>
                <div className="metric-copy"><h2>{label}</h2><strong>{data.overview[key]}</strong></div>
              </section>)}
          </div>
          <section className="card operation-card">
            <div className="section-title">
              <h2>Recent enquiries</h2>
              {visiblePages.includes('Enquiries') && <Link className="section-link" to={scopedPath('Enquiries')}>
                View all enquiries <ArrowUpRight size={15} aria-hidden="true" />
              </Link>}
            </div>
            <EnquiryTable rows={data.enquiries.slice(0, 5)} onSelect={selectEnquiry} />
          </section>
          <OverviewActions request={request} scopedPath={scopedPath} />
        </>}
        {page === 'Enquiries' && <>
          <div className="filters">
            <label>Search enquiries<input maxLength={100} value={query} onChange={event => update({ q: event.target.value }, true)} placeholder="Name, contact or vehicle" /></label>
            <label>Status<select value={status} onChange={event => update({ status: event.target.value })}>
              <option value="">All statuses</option><Options values={[...statuses, 'Converted', 'Transferred']} />
            </select></label>
          </div>
          <section className="card">
            <WorklistStatus data={enquiriesPage} />
            {enquiriesPage.value && <EnquiryTable rows={enquiriesPage.value} onSelect={selectEnquiry} />}
            <Pagination data={enquiriesPage} label="Enquiry pages" />
          </section>
          {may('sales.write') && !!queue.value?.length && <section className="card operation-card">
            <h2>Team queue</h2>
            <ul className="history work-body">{queue.value.map(row => <li key={row.id}>
              <strong>{row.model}</strong><span>{row.source} · {dateFormat.format(new Date(row.created_at))}</span>
              <button className="text-button" onClick={() => open('claim', row)}>Claim enquiry</button>
            </li>)}</ul>
          </section>}
        </>}
        {page === 'Test drives' && <>
          <div className="filters">
            <label>Search appointments<input maxLength={100} value={driveQuery}
              onChange={event => update({ q: event.target.value }, true)} placeholder="Customer, advisor or demonstrator" /></label>
            <label>Appointment status<select value={driveStatus}
            onChange={event => update({ status: event.target.value })}>
            <option value="">All statuses</option><Options values={driveStatuses} />
          </select></label></div>
          <section className="card">
          <h2>Appointments <small>· 30-minute slots, IST</small></h2>
          <WorklistStatus data={drivesPage} />
          {drivesPage.value && (drivesPage.value.length ? <div className="table-wrap" role="region" aria-label="Appointments" tabIndex={0}>
            <table><thead><tr><th>Customer</th><th>Time</th><th>Advisor</th><th>Demonstrator</th><th>Status</th><th>Actions</th></tr></thead>
              <tbody>{drivesPage.value.map(row => <tr key={row.id}>
                <td><button className="text-button" onClick={() => update({ drive: row.id })}>{row.customer}</button></td>
                <td>{driveDate(row.start, row.timezone)}<br /><small>{row.timezone}</small></td>
                <td>{[row.advisor, ...row.additional_advisors || []].join(', ')}</td>
                <td>{(row.demonstrator_ids || [row.demonstrator]).join(', ')}</td><td><StatusBadge status={row.status} /></td>
                <td className="drive-actions">
                  {may('sales.write') && row.status === 'Scheduled' && <button className="text-button" onClick={() => open('checkIn', row)}>Check in</button>}
                  {may('sales.write') && row.status === 'Scheduled' && <button className="text-button" onClick={() => open('reschedule', row)}>Reschedule</button>}
                  {may('sales.write') && row.status === 'Scheduled' && Date.now() >= Date.parse(row.end) &&
                    <button className="text-button" onClick={() => open('outcome', row)}>Record no-show</button>}
                  {may('sales.write') && row.status === 'Checked in' && <button className="text-button" onClick={() => open('outcome', row)}>Complete drive</button>}
                  {may('sales.write') && ['Scheduled', 'Checked in'].includes(row.status) && <button className="text-button" onClick={() => open('cancel', row)}>Cancel drive</button>}
                </td>
              </tr>)}</tbody></table>
          </div> : <RecordEmpty>No appointments match this view.</RecordEmpty>)}
          <Pagination data={drivesPage} label="Appointment pages" />
        </section></>}
        {page === 'Vehicle stock' && <StockPage request={request} variants={variants} canWrite={may('stock.write')} />}
        {page === 'Catalogue' && <CataloguePage request={request} onChange={directory.refresh} canWrite={may('catalogue.write')} />}
        {page === 'Deals and bookings' && <DealsPage request={request} download={download} models={activeModels}
          canSchedule={may('sales.write')} scheduleDrive={scheduleDrive}
          uploadEvidence={uploadEvidence} permissions={session.requires_login ? session.permissions : null} />}
        {page === 'Customers' && <CustomersPage request={request} canShare={may('customers.share')} canWrite={may('sales.write')} />}
        {page === 'Imports and exports' && <JobsPage request={request} download={download} />}
        {page === 'Aftersales' && <AftersalesPage request={request} canWrite={may('service.write')}
          canTransfer={may('ownership.transfer')} canLookupCustomers={may('sales.read')}
          workshopConfirmsCapacity={directory.value?.workshop_confirms_capacity ?? session.requires_login} />}
        {page === 'Administration' && <AdministrationPage request={request}
          permissions={session.requires_login ? session.permissions : ['branch.rules.read', 'branch.rules.write']}
          onRulesChange={directory.refresh} />}
        {page === 'Reports' && <ReportsPage request={request} download={download} advisors={advisors} models={variants.map(variant => variant.id)} canExport={may('reports.export')} canReconcile={may('payments.read')} canOpen={may('sales.read')} scope={session.scope} />}
      </main>
    </div>
    {form && <dialog aria-labelledby="form-title" ref={node => { if (node && !node.open) {
      node.showModal()
      return () => { if (node.open) node.close() }
    } }}
      onCancel={event => { event.preventDefault(); if (!busy) closeForm() }}>
      <form onSubmit={event => {
        event.preventDefault()
        const element = event.currentTarget
        save(new FormData(element), form.kind === 'new' ? contactValues(element) : null)
      }}>
        <h2 id="form-title">{form.kind === 'edit' ? form.row.name : formTitles[form.kind]}</h2>
        <fieldset disabled={busy}>
          {form.kind === 'new' && <>
            <label>Customer name<input {...fieldAccess('name')} required maxLength={120} name="name" autoFocus />{fieldError('name')}</label>
            <CustomerMatch request={request} busy={busy} errors={formFields} />
            <label>Advisor<select name="owner" defaultValue="">
              <option value="">Use branch routing</option>
              {!session.advisor && <option value="__queue__">Leave in team queue</option>}
              <Options values={session.advisor ? advisors.filter(advisor => advisor === session.advisor) : advisors} />
            </select></label>
            <label>Vehicle<select {...fieldAccess('model')} name="model" required><option value="">Select a variant</option><Options values={activeModels} /></select>{fieldError('model')}</label>
            {!activeModels.length && <p role="status">No active catalogue variants are available.</p>}
            <label>Source<select name="source"><Options values={['Website','Showroom','Phone','Referral']} /></select></label>
            <details><summary>Purchase preferences</summary>
              <div className="preference-fields">
                <label>Company<input name="company" maxLength={120} /></label>
                {!!fleetAccounts.value?.length && <label>Fleet account<select name="fleet_account_id">
                  <option value="">Retail buyer</option>
                  {fleetAccounts.value.map(account => <option key={account.id} value={account.id}>{account.name}</option>)}
                </select></label>}
                <label>Preferred language<input name="preferred_language" maxLength={120} /></label>
                <label>Purchase timeframe<input name="purchase_timeframe" maxLength={120} /></label>
                <label>Powertrain<select name="powertrain"><option value="">Any preference</option>
                  <Options values={['Petrol', 'Diesel', 'Electric', 'Hybrid']} /></select></label>
                <label>Minimum budget (INR)<input type="number" name="budget_min" min="0" step="0.01" /></label>
                <label>Maximum budget (INR)<input type="number" name="budget_max" min="0" step="0.01" /></label>
                <label className="checkbox"><input type="checkbox" name="finance_interest" /> Interested in finance</label>
                <label className="checkbox"><input type="checkbox" name="trade_in_interest" /> Interested in trade-in</label>
              </div>
            </details>
          </>}
          {form.kind === 'edit' && <>
            <p>{[form.row.model, form.row.phone, form.row.email].filter(Boolean).join(' · ')}</p>
            {readOnly ? <>
              <p>{form.row.status === 'Transferred' ? 'Transferred to another branch'
                : form.row.status === 'Converted' ? 'Converted · Deal ' + form.row.deal_id : form.row.status}</p>
              <p>{form.row.note}</p>
            </> : <>
              <label>Status<select name="status" defaultValue={form.row.status}><Options values={statuses} /></select></label>
              <label>Qualification note or loss reason<textarea name="note" maxLength={1000} defaultValue={form.row.note} /></label>
            </>}
            {form.row.next_action && <p>Next action {form.row.next_action}
              {form.row.next_contact_at && ' · ' + dateFormat.format(new Date(form.row.next_contact_at))}</p>}
            <div className="actions">
              {form.row.customer_id && <button type="button" onClick={() => open('customer', form.row)}>Customer history</button>}
              {may('sales.write') && !['Converted', 'Lost', 'Transferred'].includes(form.row.status) &&
                <button type="button" onClick={() => open('assign', form.row)}>Assign advisor</button>}
              {may('customers.share') && form.row.customer_id && !['Converted', 'Lost', 'Transferred'].includes(form.row.status) &&
                <button type="button" onClick={() => open('handoff', form.row)}>Hand off enquiry</button>}
              {may('sales.write') && <button type="button" onClick={() => open('contact', form.row)}>Record contact</button>}
              {may('sales.write') && form.row.status === 'Qualified' && <button type="button" onClick={() => open('convert', form.row)}>Convert to deal</button>}
            </div>
          </>}
          {form.kind === 'claim' && <>
            <p>{form.row.model} · {form.row.source}</p>
            <label>Incoming advisor<select name="owner" defaultValue={session.advisor || advisors[0]}>
              <Options values={session.advisor ? [session.advisor] : advisors} />
            </select></label>
          </>}
          {form.kind === 'handoff' && <>
            <p>{form.row.name} · {form.row.model}</p>
            <label>Destination branch identifier<input name="destination" maxLength={120} required /></label>
            <label>Destination advisor<input name="destination_advisor" maxLength={120} required /></label>
            <label>Handoff reason<textarea name="reason" maxLength={1000} required /></label>
          </>}
          {form.kind === 'assign' && <>
            <p>{form.row.name}</p>
            <label>Advisor<select name="owner" defaultValue={form.row.owner ?? ''}>
              {!session.advisor && <option value="">Team queue</option>}
              <Options values={session.advisor ? [session.advisor] : advisors} /></select></label>
            <label>Assignment reason<textarea name="reason" maxLength={1000} required /></label>
          </>}
          {form.kind === 'contact' && <>
            <p>{form.row.name}</p>
            <label>Channel<select name="channel"><Options values={['Phone', 'Email', 'Showroom', 'Messaging']} /></select></label>
            <label>Contact notes<textarea name="note" maxLength={1000} required /></label>
            <label>Next action<textarea name="next_action" maxLength={1000} /></label>
            <label>Next contact time (IST)<input type="datetime-local" name="next_contact_at" /></label>
          </>}
          {form.kind === 'convert' && <>
            <p>{form.row.name} · {form.row.model}</p>
            <p>{form.row.note}</p>
            <small>Status {form.row.status} · Revision {form.row.revision}</small>
            {form.row.status === 'Qualified' && !form.row.customer_id &&
              <CustomerMatch key={form.row.revision} request={request} busy={busy} contact={form.row} />}
            {staleConversion && <button type="button" onClick={reloadConversion}>Refresh enquiry</button>}
          </>}
          {form.kind === 'customer' && <CustomerHistory id={form.row.customer_id} request={request} />}
          {['drive', 'reschedule'].includes(form.kind) && <>
            {form.kind === 'drive' ? <>
              <label>Find an enquiry<input type="search" maxLength={100} value={enquiryLookup}
                onChange={event => setEnquiryLookup(event.target.value)} /></label>
              <WorklistStatus data={enquiryPicker} />
              <label>Enquiry<select required name="enquiry_id" value={driveEnquiry?.id || ''} onChange={event => chooseDriveEnquiry(event.target.value)}>
                <option value="">Select an enquiry</option>
                {enquiryOptions.map(row => <option key={row.id} value={row.id}>{row.name} · {row.model}</option>)}
              </select></label>
              <Pagination data={enquiryPicker} label="Enquiry search pages" />
            </> :
              <p>{form.row.customer} · {form.row.demonstrator}</p>}
            <label>Advisor<select name="advisor" required defaultValue={form.row?.advisor || ''}
              onChange={clearSlotOptions}>
              <option value="">Select an advisor</option><Options values={advisors} />
            </select></label>
            <label>Location<select name="location" required defaultValue={form.row?.location || ''}>
              <option value="">Choose a location</option>
              <Options values={[...new Set([form.row?.location, ...locations].filter(Boolean))]} /></select></label>
            {form.kind === 'reschedule' && <label>Rescheduling reason<textarea name="reason" maxLength={1000} required /></label>}
            {fleetVisit && <details open>
              <summary>Fleet attendees and resources</summary>
              <div className="preference-fields">
                <label>Number of attendees<input name="attendee_count" type="number" min="1" max="25"
                  defaultValue={form.row?.attendee_count || 1} required /></label>
                <label>Additional advisors<select name="additional_advisors" multiple defaultValue={form.row?.additional_advisors || []}>
                  <Options values={advisors} /></select></label>
              </div>
            </details>}
            <label>{fleetVisit ? 'Demonstrator stock IDs, one per line (optional)' : 'Demonstrator stock ID (optional)'}
              <textarea name="demonstrator_selection" rows={fleetVisit ? 3 : 1}
                defaultValue={form.row?.demonstrator_ids?.join('\n') || form.row?.demonstrator || ''}
                maxLength={fleetVisit ? 604 : 120} onChange={clearSlotOptions} />
            </label>
            <label>Local start time ({driveZone})<input required type="datetime-local" name="start" {...fieldAccess(formFields.local_start ? 'local_start' : 'start')} step={1800} value={driveStart}
              onChange={event => changeDriveStart(event.target.value)} />{fieldError(formFields.local_start ? 'local_start' : 'start')}</label>
            <small>Choose a half-hour slot within branch hours ({directory.value?.opens_at?.slice(0, 5)}–{directory.value?.closes_at?.slice(0, 5)}). The demonstrator is assigned by model.</small>
          </>}
          {form.kind === 'cancel' && <p>Cancel the appointment for {form.row.customer} on {driveDate(form.row.start, form.row.timezone)}?</p>}
          {form.kind === 'checkIn' && <>
            <p>{form.row.customer} · {form.row.demonstrator}</p>
            <label className="checkbox"><input type="checkbox" name="checks_confirmed" required />
              I completed the branch’s driver eligibility and vehicle safety checks.
            </label>
          </>}
          {form.kind === 'outcome' && <>
            <p>{form.row.customer} · {form.row.status === 'Checked in' ? 'Completed' : 'No-show'}</p>
            <label>{form.row.status === 'Checked in' ? 'Vehicle feedback' : 'No-show notes'}
              <textarea name="feedback" maxLength={1000} required />
            </label>
            {form.row.status === 'Checked in' &&
              <label>Purchase objections<textarea name="objections" maxLength={1000} /></label>}
            <label>Next action<textarea name="next_action" maxLength={1000} required /></label>
          </>}
          {form.kind === 'driveDetails' && <>
            <p>{form.row.customer} · {form.row.status}</p>
            <p>{driveDate(form.row.start, form.row.timezone)} · {form.row.timezone} · {form.row.location}</p>
            {form.row.outcome && <>
              <div><strong>Feedback</strong><p>{form.row.outcome.feedback}</p></div>
              {form.row.outcome.objections && <div><strong>Purchase objections</strong><p>{form.row.outcome.objections}</p></div>}
              <div><strong>{form.row.follow_up.subject}</strong><p>{form.row.follow_up.owner} · {form.row.outcome.next_action}</p></div>
            </>}
          </>}
          {formError && <p className="error" role="alert">{formError}</p>}
          {!!slotOptions.length && <div>
            <strong>Available alternatives ({driveZone})</strong>
            <div className="slot-options">{slotOptions.map(slot =>
              <button type="button" key={slot} onClick={() => chooseAlternative(slot)}>
                {driveDate(slot, driveZone)}
              </button>)}</div>
          </div>}
          <div className="actions dialog-actions"><button type="button" onClick={closeForm}>Close</button>
            {!readOnly && <button className="primary" type="submit" disabled={!canConvert}>
              {{ cancel: 'Confirm cancellation', convert: 'Create deal', checkIn: 'Confirm check-in',
                outcome: 'Save outcome' }[form.kind] || 'Save'}
            </button>}</div>
        </fieldset>
      </form>
    </dialog>}
  </div>
}

