import React, { useState } from 'react'
import { useResource } from '../queries.jsx'
import { CommandForm } from './CommandForm.jsx'
import { Card, Records, Resource } from './Records.jsx'
import { choice, dateField, field, note, timeField } from '../models/formFields.js'

const serviceSteps = { Requested: ['Confirmed', 'Cancelled'], Confirmed: ['Attended', 'No-show', 'Cancelled'], Attended: ['Completed'] }

export function AftersalesPage({ request, canWrite, canTransfer, canLookupCustomers, workshopConfirmsCapacity }) {
  const tasks = useResource(request, '/aftersales/tasks')
  const owned = useResource(request, '/ownerships')
  const service = useResource(request, '/service-requests')
  const retention = useResource(request, '/aftersales/retention')
  const [serviceId, setServiceId] = useState('')
  const serviceHistory = useResource(request, serviceId ? '/service-requests/' + serviceId + '/history' : null)
  const [command, setCommand] = useState(null)
  return <>
    <Card title="Follow-up tasks"><Resource data={tasks}>{rows => <Records label="Follow-up tasks"
      columns={['Task', 'Owner', 'Due', 'Status', 'Action']}
      rows={rows.map(row => [row.id, row.subject, row.owner, row.follow_up_due || row.due_on || '—', row.status,
        canWrite && row.kind === 'Satisfaction' && ['Open', 'Escalated'].includes(row.status) && <button onClick={() => setCommand({
          label: 'Record satisfaction feedback', path: '/aftersales/tasks/' + row.id + '/satisfaction', row,
          fields: [choice('category', 'Outcome', ['Satisfied', 'General concern', 'Quality concern', 'Safety concern']),
            note('feedback', 'Feedback'), note('resolution', 'Resolution', false),
            dateField('follow_up_due', 'Follow-up date', false)],
        })}>Record feedback</button>])} />}</Resource></Card>
    <Card title="Vehicle ownership"><Resource data={owned}>{rows => <Records label="Owned vehicles"
      columns={['Vehicle', 'VIN or stock ID', 'Ownership', 'Started', 'Ended', 'Next service', 'Action']}
      rows={rows.map(row => [row.id, row.model, row.stock_number, row.status, row.started_at?.slice(0, 10) || '—', row.ended_at?.slice(0, 10) || '—', row.next_service_on || '—',
        row.status === 'Active' && <div className="inline-actions">
          {canWrite && <button onClick={() => setCommand({
            label: 'Request service appointment', path: '/service-requests', data: { ownership_id: row.id },
            fields: [timeField('preferred_at', 'Preferred appointment time (IST)'), note('concern', 'Service request')],
          })}>Request service</button>}
          {canWrite && <button onClick={() => setCommand({
            label: 'Open retention enquiry', path: '/ownerships/' + row.id + '/retention', once: true,
            fields: [choice('kind', 'Follow-up type', row.delivery_id ? ['Insurance renewal', 'Upgrade enquiry'] : ['Upgrade enquiry']),
              choice('milestone_source', 'Upgrade milestone', ['Ownership', 'Warranty'], { value: 'Ownership' }),
              choice('channel', 'Authorized contact channel', ['Phone', 'Email', 'Messaging']), note('reason', 'Reason')],
          })}>Open follow-up</button>}
          {canWrite && <button onClick={() => setCommand({
            label: 'Record warranty milestone', path: '/ownerships/' + row.id + '/warranty', method: 'PUT', row,
            fields: [dateField('expires_on', 'Warranty expiry'), field('evidence_reference', 'Warranty evidence')],
          })}>Record warranty</button>}
          {canTransfer && <button onClick={() => setCommand({
            label: 'Transfer vehicle ownership', path: '/ownerships/' + row.id + '/transfer', row,
            once: true, summary: row.model + ' · ' + row.stock_number, submit: 'Transfer ownership',
            fields: [
              canLookupCustomers ? field('customer_id', 'New owner', { lookup: {
                resource: 'customers', placeholder: 'Name or contact',
                accept: customer => customer.id !== row.customer_id,
                label: customer => [customer.name, customer.phone || customer.email].filter(Boolean).join(' · '),
              } }) : field('customer_id', 'New owner customer ID'),
              field('evidence_reference', 'Transfer evidence reference'), note('reason', 'Reason for transfer'),
            ],
          })}>Transfer ownership</button>}
        </div>])} />}</Resource></Card>
    <Card title="Service requests"><Resource data={service}>{rows => <Records label="Service requests"
      columns={['Vehicle', 'Stock ID', 'Status', 'Source', 'Status time', 'Action']}
      rows={rows.map(row => [row.id, row.model, row.stock_number, row.status, row.source_reference || 'Awaiting workshop',
        new Date(row.provider_updated_at || row.state_at).toLocaleString('en-IN'),
        <div className="inline-actions">
          <button onClick={() => setServiceId(row.id)}>View history</button>
          {canWrite && serviceSteps[row.status] && <button onClick={() => setCommand({
          label: 'Record workshop status', path: '/service-requests/' + row.id + '/status', row,
            fields: [choice('status', 'Workshop outcome', serviceSteps[row.status]
              .filter(status => !workshopConfirmsCapacity || status !== 'Confirmed')), field('source_reference', 'Workshop evidence'),
            field('odometer_km', 'Odometer (km)', { type: 'number', min: 0, required: false }),
            dateField('next_due', 'Next service due', false), field('schedule_reference', 'Schedule source', { required: false })],
        })}>Update status</button>}</div>])} />}</Resource></Card>
    {serviceId && <Card title="Service status history" action={<button onClick={() => setServiceId('')}>Close</button>}>
      <Resource data={serviceHistory}>{entries => <Records label="Service status history"
        columns={['Status', 'Source', 'Occurred', 'Evidence']} rows={entries.map(item => [
          item.id, item.status, item.source, new Date(item.occurred_at).toLocaleString(), item.evidence_reference || '—',
        ])} />}</Resource>
    </Card>}
    <Card title="Renewal and upgrade outreach" action={<button onClick={retention.refresh}>Refresh</button>}>
      <Resource data={retention}>{rows => <Records label="Retention proposals"
        columns={['Type', 'Milestone', 'Channel', 'Status', 'Action']}
        rows={rows.map(row => [row.id, row.kind, row.milestone, row.channel,
          row.status === 'Queued' ? row.delivery_status || row.status : row.status,
          canWrite && ['Proposed', 'Queued', 'Send failed'].includes(row.status) && <button onClick={() => setCommand({
            label: 'Queue customer message', path: '/aftersales/retention/' + row.id + '/send',
            summary: row.kind + ' · ' + row.channel, submit: 'Queue message',
          })}>{row.status === 'Proposed' ? 'Queue message' : 'Check or retry send'}</button>])} />}</Resource>
    </Card>
    {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={() => {
      setCommand(null); tasks.refresh(); owned.refresh(); service.refresh(); serviceHistory.refresh(); retention.refresh()
    }} />}
  </>
}
