import React, { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { useWorkspaceFilters } from '../navigation.jsx'
import { useResource } from '../queries.jsx'
import { Pagination, useWorklist } from '../worklists.jsx'
import { CommandForm } from './CommandForm.jsx'
import { Card, Records, Resource } from './Records.jsx'
import { branchDate, currency } from '../models/display.js'
import { amount, choice, dateField, field, note, option, timeField } from '../models/formFields.js'

function stockLookup(name, label, eligibleModels, options = {}) {
  return field(name, label, { ...options, lookup: {
    resource: 'stock',
    filters: { status: 'Available', purpose: 'Sellable', model: eligibleModels.length === 1 ? eligibleModels[0] : '' },
    accept: unit => eligibleModels.includes(unit.model),
    label: unit => [unit.stock_number, unit.model, unit.colour].join(' · '),
    placeholder: 'Stock identifier, model or colour',
  } })
}

const quoteActions = {
  Draft: [['submit', 'Request discount approval'], ['issue', 'Issue quote']],
  'Pending approval': [['approve', 'Record approval'], ['reject', 'Record rejection']],
  Approved: [['issue', 'Issue quote']],
  Issued: [['accept', 'Record customer acceptance']],
}

function paymentFields() {
  return [
    field('reference', 'Verified receipt reference'), amount('amount', 'Amount (INR)'),
    choice('source', 'Verification source', ['Manual cashier record', 'Manual bank record']),
  ]
}

function DealPanel({ id, request, download, openBooking, refreshLists, models, scheduleDrive, permissions }) {
  const may = permission => !permissions || permissions.includes(permission)
  const deal = useResource(request, '/deals/' + id)
  const quotes = useResource(request, '/deals/' + id + '/quote-revisions')
  const receipts = useResource(request, may('payments.read') ? '/deals/' + id + '/receipts' : null)
  const [command, setCommand] = useState(null)
  const [downloadError, setDownloadError] = useState('')
  function done() {
    setCommand(null)
    deal.refresh()
    quotes.refresh()
    receipts.refresh()
    refreshLists()
  }
  return <Resource data={deal}>{row => <>
    <Card title={row.customer_name} action={row.booking_id && <button onClick={() => openBooking(row.booking_id)}>Open booking</button>}>
      <div className="work-body">
        <p>{row.model} · {row.owner}</p>
        {row.customer_type === 'Fleet' && <p>{row.fleet_demand?.map(line => line.quantity + ' × ' + line.model).join(' · ')
          || 'Enter the requested fleet quantities.'}</p>}
        <div className="inline-actions">
          {scheduleDrive && row.enquiry_id && <button onClick={() => scheduleDrive(row.enquiry_id)}>Schedule a drive</button>}
          {may('sales.write') && row.customer_type === 'Fleet' && !row.booking_id && <button onClick={() => setCommand({
            label: 'Record fleet quantities', path: '/deals/' + id + '/fleet-demand', row, method: 'PUT',
            fields: models.map((model, index) => field('quantity_' + index, model + ' quantity', {
              type: 'number', min: 0, required: false, value: row.fleet_demand?.find(line => line.model === model)?.quantity,
            })),
            payload: values => ({ lines: models.map((model, index) => ({ model, quantity: Number(values['quantity_' + index] || 0) }))
              .filter(line => line.quantity > 0) }),
          })}>Record fleet quantities</button>}
          {may('sales.write') && <button onClick={() => setCommand({
            label: 'Prepare quote revision', path: '/deals/' + id + '/quote-revisions', row,
            summary: row.quote_charges?.quote_charge_reference
              ? 'Branch charge policy ' + row.quote_charges.quote_charge_reference
              : 'The vehicle price comes from the catalogue. Registration and insurance are estimates.',
            fields: [{ ...dateField('valid_until', 'Valid through (' + row.quote_timezone + ')'),
              value: branchDate(row.quote_validity_days, row.quote_timezone) },
              ...(row.quote_charges?.registration_rate_percent == null ? [amount('registration', 'Registration estimate (INR)', false)] : []),
              amount('insurance', 'Insurance estimate (INR)', false),
              amount('accessories', 'Accessories (INR)', false), amount('discount', 'Discount (INR)', false)],
          })}>Prepare quote revision</button>}
          {may('payments.write') && <button onClick={() => setCommand({ label: 'Record payment expectation', path: '/receipt-expectations', once: true,
            data: { deal_id: id }, fields: [field('reference', 'Expectation reference'), amount('amount', 'Amount (INR)'),
              choice('status', 'Payment status', ['Expected', 'Pending verification'])] })}>Record expected payment</button>}
          {may('payments.write') && <button onClick={() => setCommand({ label: 'Record verified deposit', path: '/receipts', once: true,
            data: { deal_id: id }, fields: paymentFields() })}>Record deposit</button>}
          {may('quote.approve') && <button onClick={() => setCommand({ label: 'Record deposit waiver', path: '/deposit-waivers', once: true,
            data: { deal_id: id }, fields: [note('reason', 'Approved waiver reason')] })}>Record waiver</button>}
        </div>
        {may('payments.read') && <Resource data={receipts}>{ledger => <>
          <p>Verified balance {currency(ledger.verified_balance)} · Deposit {currency(ledger.minimum_deposit)}</p>
          <Records label="Ledger snapshot" columns={['Measure', 'Amount']}
            rows={Object.entries({ 'Total due': ledger.total_due, 'Verified receipts': ledger.verified_receipts,
              'Reversals': ledger.reversals, 'Refunds': ledger.refunds, 'Approved trade-in credit': ledger.approved_credit,
              'Remaining balance': ledger.remaining_balance }).filter(([, value]) => value != null)
              .map(([label, value]) => [label, label, currency(value)])} />
          {!!ledger.entries.length && <Records label="Payment evidence" columns={['Reference', 'Amount', 'Source', 'State', 'Action']}
            rows={ledger.entries.map(entry => [entry.id, entry.reference, currency(entry.amount), entry.source, entry.status,
              may('payments.write') && ['Expected', 'Pending verification'].includes(entry.status) &&
                !ledger.entries.some(item => item.expectation_id === entry.id) ?
                <button onClick={() => setCommand({
                  label: 'Verify expected payment', path: '/receipts', once: true,
                  data: { deal_id: id, expectation_id: entry.id }, fields: paymentFields(),
                })}>Verify payment</button> :
              may('payments.write') && entry.status === 'Verified' && !ledger.entries.some(item => item.original_receipt_id === entry.id) &&
              <button onClick={() => setCommand({ label: 'Reverse verified receipt', path: '/receipts/' + entry.id + '/reverse',
                once: true, summary: entry.reference + ' · ' + currency(entry.amount), fields: [note('reason', 'Reversal reason')] })}>Reverse</button>])} />}
        </>}</Resource>}
      </div>
    </Card>
    <Card title="Quote revisions">
      {downloadError && <p role="alert" className="error">{downloadError}</p>}
      <Resource data={quotes}>{records => records.length ? records.map(quote =>
        <div className="work-body operation-row" key={quote.id}>
          <h3>Revision {quote.number} · {quote.status} · {currency(quote.total)}</h3>
          <p>Valid through {quote.valid_until} ({quote.quote_timezone || 'Asia/Kolkata'}) · Catalogue {quote.price_revision}</p>
          {quote.charge_policy && <p>Charge policy {quote.charge_policy.reference}</p>}
          {quote.prior_offer && <p>Previous revision {quote.prior_offer.number} total {currency(quote.prior_offer.total)},
            discount {currency(quote.prior_offer.discount)}. Current discount {currency(quote.discount)}.</p>}
          <Records label={'Quote revision ' + quote.number} columns={['Line item', 'Amount']}
            rows={quote.lines.map(line => [line.description,
              line.description + (line.quantity > 1 ? ' × ' + line.quantity : '') + (line.estimated ? ' estimate' : ''), currency(line.amount)])} />
          {quote.accept_evidence && <p>Acceptance evidence {quote.accept_evidence}</p>}
          <div className="inline-actions">
            {quote.issue_at && <button onClick={() => {
              setDownloadError('')
              download('/quotes/' + quote.id + '/document', 'fieldwork-quotation.html').catch(err => setDownloadError(err.message))
            }}>Download quote</button>}
            {quote.id === row.latest_quote_id && (quoteActions[quote.status] || [])
              .filter(([action]) => may(['approve', 'reject'].includes(action) ? 'quote.approve' : 'sales.write'))
              .map(([action, label]) =>
              <button key={action} onClick={() => setCommand({ label, path: '/quotes/' + quote.id + '/' + action, row: quote,
                fields: [note('reference', 'Evidence or reason')], summary: 'Revision ' + quote.number + ' · ' + currency(quote.total)
                  + (quote.prior_offer ? ' · Previous ' + currency(quote.prior_offer.total) : '') })}>{label}</button>)}
            {may('sales.write') && quote.status === 'Accepted' && !row.booking_id && <button className="primary" onClick={() => setCommand({
              label: 'Confirm booking', path: '/bookings', row: quote, once: true, submit: 'Confirm booking',
              summary: row.customer_name + ' · Quote revision ' + quote.number + ' · ' + currency(quote.total),
              data: { quote_id: quote.id }, fields: [
                field('buyer_name', 'Buyer name', { value: row.customer_name }),
                dateField('requested_delivery', 'Requested delivery date', false),
                choice('payment_mode', 'Payment mode', ['Bank transfer', 'Card', 'Cash', 'Financing']),
                field('finance_required', 'Finance is a delivery dependency', { type: 'checkbox' }),
                field('trade_in_required', 'Trade-in is a delivery dependency', { type: 'checkbox' }),
                stockLookup(quote.fleet ? 'unit_ids' : 'unit_id',
                  quote.fleet ? 'Allocate compatible units' : 'Allocate compatible unit',
                  quote.fleet ? quote.vehicle_lines.map(line => line.model) : [row.model],
                  { required: false, multiple: quote.fleet }),
              ],
            })}>Confirm booking</button>}
          </div>
        </div>) : <p className="empty">Prepare the first quote for this deal.</p>}</Resource>
    </Card>
    {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={done} />}
  </>}</Resource>
}

const financeSteps = {
  Requested: ['Documents pending', 'Submitted', 'Withdrawn'], 'Documents pending': ['Submitted', 'Withdrawn'],
  Submitted: ['Approved', 'Declined', 'Documents pending', 'Withdrawn'], Approved: ['Disbursed', 'Withdrawn'],
  Declined: ['Requested'], Withdrawn: ['Requested'],
}

function DependencyActions({ row, values, open, consents, canEdit, canFund }) {
  const { finance, insurance, trade_in: trade } = values
  const path = '/bookings/' + row.id
  const consentOptions = (consents || []).map(item => option(item.id, item.channel + ' · ' + item.created_at.slice(0, 10)))
  const nextInsurance = insurance ? { Quoted: 'Accepted', Accepted: 'Issued' }[insurance.status] : 'Quoted'
  const tradeActions = trade ? { Pending: ['Approve', 'Reject'], Approved: ['Accept'], Accepted: ['Transfer title'] }[trade.status] : []
  return <>
    <p>Finance {finance?.status || 'No case'} · Insurance {insurance?.status || 'No case'} · Trade-in {trade?.status || 'No appraisal'}</p>
    <div className="inline-actions">
      {!finance && canEdit && <button disabled={!consentOptions.length} onClick={() => open({ label: 'Open finance case', path: path + '/finance', row,
        fields: [field('lender', 'Lender'), field('application_reference', 'Application reference'),
          amount('requested_amount', 'Requested amount (INR)'), choice('consent_reference', 'Recorded finance consent', consentOptions)] })}>Open finance case</button>}
      {canEdit && !!financeSteps[finance?.status]?.length && <button onClick={() => open({
        label: 'Record finance status', path: '/finance/' + finance.id + '/status', row: finance,
        fields: [choice('status', 'Finance status', financeSteps[finance.status]), field('evidence_reference', 'Lender evidence'),
          note('conditions', 'Funding conditions', false), dateField('approval_expiry', 'Approval expiry', false),
          choice('consent_reference', 'Renewed consent (if needed)', consentOptions, { required: false })],
      })}>Update finance</button>}
      {canFund && finance?.status === 'Approved' && <button onClick={() => open({
        label: 'Approve funding arrangement', path: path + '/funding', row, method: 'PUT',
        fields: [choice('kind', 'Funding method', ['Funding undertaking', 'Approved credit']),
          amount('amount', 'Approved funding (INR)'), dateField('valid_until', 'Valid through'), field('reference', 'Approval reference')],
      })}>Approve funding</button>}
      {canEdit && nextInsurance && <button onClick={() => open({
        label: 'Record insurance ' + nextInsurance.toLowerCase(), path: path + '/insurance', method: 'PUT', row,
        data: { status: nextInsurance }, fields: [field('provider', 'Provider', { value: insurance?.provider }),
          field('quote_reference', 'Quote reference', { value: insurance?.quote_reference }),
          field('evidence_reference', 'Evidence reference'), dateField('expires_on', 'Policy expiry', nextInsurance === 'Issued')],
      })}>Update insurance</button>}
      {canEdit && trade?.status !== 'Title transferred' && <button onClick={() => open({
        label: 'Prepare trade-in appraisal', path: path + '/trade-ins', row,
        fields: [field('vehicle', 'Offered vehicle'), field('owner_name', 'Current registered owner'),
          field('odometer_km', 'Odometer (km)', { type: 'number', min: 0 }),
          note('condition', 'Condition'), dateField('inspection_on', 'Inspection date'), amount('credit', 'Proposed credit (INR)')],
      })}>Prepare appraisal</button>}
      {canEdit && !!tradeActions?.length && <button onClick={() => open({
        label: 'Record appraisal decision', path: '/trade-ins/' + trade.id + '/decision', row: trade,
        fields: [choice('action', 'Action', tradeActions), field('evidence_reference', 'Evidence reference')],
      })}>Appraisal decision</button>}
    </div>
    {canEdit && !finance && !consentOptions.length && <p>Record finance-sharing consent in Customers before opening a case.</p>}
    {finance?.history?.length > 0 && <Records label="Lender status history" columns={['Status', 'Source', 'Occurred', 'Evidence']}
      rows={finance.history.map(item => [item.id, item.status, item.source, new Date(item.occurred_at).toLocaleString(),
        item.evidence_reference || '—'])} />}
  </>
}

function BookingPanel({ id, request, download, uploadEvidence, permissions, refreshLists }) {
  const path = '/bookings/' + id
  const booking = useResource(request, path)
  const [unitId, setUnitId] = useState('')
  const allocations = useResource(request, booking.value?.fleet ? path + '/allocations' : null)
  const unitParams = unitId ? '?unit_id=' + encodeURIComponent(unitId) : ''
  const readiness = useResource(request, path + '/readiness' + unitParams)
  const may = permission => !permissions || permissions.includes(permission)
  const dependencies = useResource(request, may('finance.read') ? path + '/dependencies' : null)
  const consents = useResource(request, may('finance.write') ? path + '/finance-consents' : null)
  const { filter } = useWorkspaceFilters()
  const panel = filter('panel')
  const gate = filter('gate')
  const gateUnit = filter('unit')
  const check = useResource(request, panel === 'check' && ['inspection', 'insurance', 'registration'].includes(gate)
    ? path + '/checks/' + gate + (gateUnit ? '?unit_id=' + encodeURIComponent(gateUnit) : '') : null)
  useEffect(() => {
    if (panel === 'dependencies' && dependencies.value) {
      document.getElementById('delivery-dependencies')?.scrollIntoView({ block: 'start' })
    } else if (panel === 'check' && (check.value || check.error)) {
      document.getElementById('readiness-source')?.scrollIntoView({ block: 'start' })
    }
  }, [panel, dependencies.value, check.value, check.error])
  function sourceLink(source, reference) {
    if (!source || (source.type === 'booking' && source.id === id)) return reference || 'Awaiting evidence'
    const query = new URLSearchParams()
    if (filter('scope')) query.set('scope', filter('scope'))
    const path = source.type === 'stock' ? '/vehicle-stock' : '/deals-and-bookings'
    query.set({ stock: 'unit', deal: 'deal', dependencies: 'booking', check: 'booking', booking: 'booking' }[source.type], source.id)
    if (source.type === 'dependencies') query.set('panel', 'dependencies')
    if (source.type === 'check') {
      query.set('panel', 'check')
      query.set('gate', source.gate)
      if (source.unit_id) query.set('unit', source.unit_id)
    }
    return <Link to={{ pathname: path, search: '?' + query }}>{reference || 'Open source record'}</Link>
  }
  const [command, setCommand] = useState(null)
  function done() {
    setCommand(null)
    booking.refresh()
    readiness.refresh()
    dependencies.refresh()
    consents.refresh()
    allocations.refresh()
    refreshLists()
  }
  return <Resource data={booking}>{row => <>
    <Card title={row.buyer_name + ' · ' + row.status}>
      <div className="work-body">
        <p>{row.model} · Quote revision {row.quote_number} · {currency(row.total)}</p>
        {row.verified_balance != null && <p>Verified receipts {currency(row.verified_balance)}
          {row.remaining_balance != null && ' · Outstanding before trade-in ' + currency(row.remaining_balance)}</p>}
        <div className="inline-actions">
          {['Confirmed', 'Partially delivered'].includes(row.status) && <>
            {(!row.unit_id || row.fleet) && <button onClick={() => setCommand({ label: 'Allocate stock', path: path + '/allocate', row,
              fields: [stockLookup('unit_id', 'Compatible available unit',
                row.fleet ? row.order_lines.map(line => line.model) : [row.model])],
            })}>Allocate stock</button>}
            <button onClick={() => setCommand({ label: 'Record verified payment', path: path + '/receipts', once: true,
              fields: paymentFields() })}>Record payment</button>
            {row.status === 'Confirmed' && <button onClick={() => setCommand({ label: 'Request booking cancellation', path: path + '/cancellation-request', row,
              summary: row.buyer_name + ' · ' + currency(row.total), fields: [note('reason', 'Cancellation reason')] })}>Request cancellation</button>}
          </>}
          {row.status === 'Cancellation requested' && <button onClick={() => setCommand({
            label: 'Approve cancellation', path: path + '/cancel', row, once: true,
            summary: row.buyer_name + ' · Booking total ' + currency(row.total)
              + (row.verified_balance != null ? ' · Verified receipts ' + currency(row.verified_balance) : ''),
            fields: [note('reason', 'Approval reason')],
          })}>Approve cancellation</button>}
          {row.delivery_id && <button onClick={() => setCommand({ label: 'Reverse mistaken delivery',
            path: '/deliveries/' + row.delivery_id + '/reverse', once: true, summary: row.buyer_name + ' · ' + row.model,
            fields: [note('reason', 'Reason for correction')] })}>Reverse delivery</button>}
        </div>
        {row.refund && <p>Refund {currency(row.refund.amount)} · {row.refund.status}</p>}
        {row.refund && row.refund.status !== 'Verified' && <button onClick={() => setCommand({
          label: 'Record refund result', path: path + '/refund', once: true, summary: currency(row.refund.amount),
          fields: [choice('status', 'Result', ['Failed', 'Verified']), field('reference', 'Refund reference'),
            note('reason', 'Processing evidence')],
        })}>Record refund result</button>}
      </div>
    </Card>
    {(!permissions || permissions.includes('documents.read')) && <BookingEvidence
      row={row} request={request} download={download} upload={uploadEvidence} permissions={permissions} />}
    {panel === 'check' && <Card title="Readiness source">
      <div id="readiness-source" className="work-body">
        <Resource data={check}>{item => <>
          <p>{item.label} · {item.status} · {item.reference}</p>
          {item.recorded_at && <p>Recorded {new Date(item.recorded_at).toLocaleString()} {item.recorded_by || ''}</p>}
          {item.reason && <p>{item.reason}</p>}
        </>}</Resource>
      </div>
    </Card>}
    {row.fleet && <Card title="Fleet allocation and handover">
      <Resource data={allocations}>{units => <>
        <Records label="Fleet quantities" columns={['Variant', 'Requested', 'Allocated', 'Delivered']}
          rows={row.order_lines.map(line => [line.model, line.model, line.quantity,
            units.filter(unit => unit.model === line.model && unit.status === 'Active').length,
            units.filter(unit => unit.model === line.model && unit.status === 'Delivered').length])} />
        <Records label="Fleet units" columns={['Stock ID', 'Model', 'Status', 'Action']}
          rows={units.map(unit => [unit.id, unit.stock_number, unit.model, unit.status,
            unit.status === 'Active' ? <button onClick={() => setUnitId(unit.unit_id)}>Review readiness</button> :
              <button onClick={() => setCommand({
                label: 'Reverse mistaken fleet delivery', path: '/deliveries/' + unit.delivery_id + '/reverse',
                once: true, summary: unit.stock_number, fields: [note('reason', 'Reason for correction')],
              })} disabled={!unit.delivery_id}>Reverse handover</button>])} />
      </>}</Resource>
    </Card>}
    {['Confirmed', 'Partially delivered'].includes(row.status) && <>
      {may('finance.read') && <Card title="Delivery dependencies"><div id="delivery-dependencies" className="work-body">
        <Resource data={dependencies}>{values => <DependencyActions row={row} values={values} open={setCommand}
          consents={consents.value} canEdit={may('finance.write')} canFund={may('finance.funding')} />}</Resource>
      </div></Card>}
      <Card title="Delivery readiness">
        {row.fleet && !unitId ? <p className="empty">Select an allocated unit to review its handover checks.</p> :
        <Resource data={readiness}>{state => <>
          <Records label="Delivery readiness" columns={['Check', 'Owner', 'Status', 'Evidence', 'Action']}
            rows={state.gates.map(gate => [gate.id, gate.label, gate.owner, gate.status, sourceLink(gate.source, gate.reference),
              ['inspection', 'registration', 'insurance'].includes(gate.id) && <button onClick={() => setCommand({
                label: gate.label, path: path + '/checks/' + gate.id + unitParams, method: 'PUT', row,
                fields: [choice('status', 'Evidence status', gate.id === 'inspection' ? ['Complete'] : ['Complete', 'Waived']),
                  field('reference', 'Evidence reference'), note('reason', 'Waiver reason', false)],
              })}>Record evidence</button>])} />
          <div className="work-body">
            {state.remaining_balance != null && <p>Delivery balance {currency(state.remaining_balance)}</p>}
            {state.trade_in_credit != null && <p>Trade-in credit {currency(state.trade_in_credit)}</p>}
            {state.approved_funding != null && <p>Approved funding {currency(state.approved_funding)}</p>}
            <button className="primary" disabled={!state.ready_to_record_handover} onClick={() => setCommand({
              label: 'Record handover', path: path + '/deliveries', row, once: true, data: unitId ? { unit_id: unitId } : undefined,
              summary: row.buyer_name + ' · ' + row.model + ' · ' + currency(row.total),
              fields: [timeField('actual_at', 'Actual handover time (IST)'),
                field('recipient', 'Recipient', { value: row.buyer_name }),
                field('odometer_km', 'Odometer (km)', { type: 'number', min: 0 }),
                field('acknowledgment_reference', 'Signed acknowledgment reference')],
            })}>Record handover</button>
          </div>
        </>}</Resource>}
      </Card>
    </>}
    {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={done} />}
  </>}</Resource>
}

export function DealsPage({ request, download, uploadEvidence, permissions, models, canSchedule, scheduleDrive }) {
  const { filter, record, update } = useWorkspaceFilters()
  const dealQuery = filter('deal_q', 100)
  const bookingQuery = filter('booking_q', 100)
  const bookingStatus = filter('status', 40)
  const deals = useWorklist(request, 'deals', { q: dealQuery.trim() })
  const bookings = useWorklist(request, 'bookings', { q: bookingQuery.trim(), status: bookingStatus })
  const dealId = record('deal')
  const bookingId = record('booking')
  const choose = (type, id) => update({ deal: '', booking: '', [type]: id })
  const refreshLists = () => { deals.refresh(); bookings.refresh() }
  return <>
    <Card title="Deals">
      <div className="filters work-body"><label>Search deals<input type="search" maxLength={100}
        value={dealQuery} onChange={event => update({ deal_q: event.target.value }, true)} placeholder="Deal ID, model or advisor" /></label></div>
      <Resource data={deals}>{rows => <Records label="Deals" columns={['Deal', 'Model', 'Advisor', 'Quotes']}
        rows={rows.map(row => [row.id,
          <button className="text-button" onClick={() => choose('deal', row.id)}>Open deal {row.id.slice(0, 8)}</button>,
          row.model, row.owner, row.quote_number || 0])} empty="No deals match this view." />}</Resource>
      <Pagination data={deals} label="Deal pages" />
    </Card>
    <Card title="Bookings">
      <div className="filters work-body">
        <label>Search bookings<input type="search" value={bookingQuery} maxLength={100}
          onChange={event => update({ booking_q: event.target.value }, true)} placeholder="Buyer, booking ID or model" /></label>
        <label>Booking status<select value={bookingStatus} onChange={event => update({ status: event.target.value })}>
          <option value="">All statuses</option>{['Confirmed', 'Cancellation requested', 'Cancelled', 'Partially delivered', 'Delivered']
            .map(status => <option key={status}>{status}</option>)}
        </select></label>
      </div>
      <Resource data={bookings}>{rows => <Records label="Bookings" columns={['Buyer', 'Model', 'Status', 'Total']}
        rows={rows.map(row => [row.id,
          <button className="text-button" onClick={() => choose('booking', row.id)}>{row.buyer_name}</button>,
          row.model, row.status, currency(row.total)])} />}</Resource>
      <Pagination data={bookings} label="Booking pages" />
    </Card>
    {(dealId || bookingId) && <button type="button" onClick={() => update({ deal: '', booking: '' })}>Close details</button>}
    {dealId && <DealPanel key={dealId} id={dealId} request={request} download={download}
      openBooking={id => choose('booking', id)} refreshLists={refreshLists} models={models}
      scheduleDrive={canSchedule ? scheduleDrive : null} permissions={permissions} />}
    {!dealId && bookingId && <BookingPanel key={bookingId} id={bookingId} request={request}
      download={download} uploadEvidence={uploadEvidence} permissions={permissions} refreshLists={refreshLists} />}
  </>
}

function BookingEvidence({ row, request, download, upload, permissions }) {
  const data = useResource(request, '/bookings/' + row.id + '/evidence')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const may = permission => !permissions || permissions.includes(permission)
  const categories = [
    ...may('sales.write') ? ['Commercial'] : [],
    ...may('delivery.write') ? ['Delivery'] : [],
    ...may('finance.write') ? ['Finance'] : [],
  ]

  async function submit(event) {
    event.preventDefault()
    const form = event.currentTarget
    const values = new FormData(form)
    setError('')
    setBusy(true)
    try {
      await upload(row.id, values.get('category'), values.get('file'))
      form.reset()
      data.refresh()
    } catch (err) { setError(err.message) }
    finally { setBusy(false) }
  }

  async function retrieve(record) {
    setError('')
    try {
      const authorization = await request('/evidence/' + record.id + '/ticket', 'POST')
      await download('/evidence/' + record.id + '/download', record.filename, {
        'X-Download-Ticket': authorization.ticket,
      })
    } catch (err) { setError(err.message) }
  }

  return <Card title="Private evidence">
    {error && <p role="alert" className="error">{error}</p>}
    {may('documents.write') && !!categories.length && <form className="work-body filters" onSubmit={submit}>
      <label>Evidence type<select name="category" required>{categories.map(category =>
        <option key={category}>{category}</option>)}</select></label>
      <label>PDF or image up to 5 MB<input type="file" name="file" accept="application/pdf,image/jpeg,image/png" required /></label>
      <button type="submit" disabled={busy}>{busy ? 'Scanning file…' : 'Upload evidence'}</button>
    </form>}
    <Resource data={data}>{records => <Records label="Private evidence" columns={['File', 'Category', 'Action']}
      rows={records.map(record => [record.id, record.filename, record.category,
        <button onClick={() => retrieve(record)}>Download</button>])} />}</Resource>
  </Card>
}
