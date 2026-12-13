import React, { useState } from 'react'
import { useResource } from '../queries.jsx'
import { note, timeField } from '../models/formFields.js'
import { Card, Records, Resource } from './Records.jsx'
import { CommandForm } from './CommandForm.jsx'

function displayTime(value) {
  return value ? new Date(value).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' }) + ' IST' : '—'
}

export function CustomerActivity({ customerId, request, canWrite }) {
  const path = '/customers/' + customerId + '/activities'
  const records = useResource(request, path)
  const [command, setCommand] = useState(null)

  function add(followUp) {
    const kind = followUp ? 'Customer follow-up' : 'Customer note'
    setCommand({
      label: followUp ? 'Schedule customer follow-up' : 'Record customer note', path, data: { kind },
      fields: [note('note', followUp ? 'Follow-up details' : 'Note'),
        ...(followUp ? [timeField('due_at', 'Due time (IST)')] : [])],
    })
  }

  return <Card title="Notes and follow-ups" action={canWrite && <div className="inline-actions">
    <button onClick={() => add(false)}>Record note</button>
    <button onClick={() => add(true)}>Schedule follow-up</button>
  </div>}>
    <Resource data={records}>{rows => <Records label="Notes and follow-ups"
      columns={['Type', 'Details', 'Due', 'Status', 'Action']}
      rows={rows.map(row => [row.id, row.kind, <>{row.note}{row.resolution && <p>{row.resolution}</p>}</>,
        displayTime(row.due_at), row.status || 'Recorded',
        canWrite && row.status === 'Open' && <button onClick={() => setCommand({
          label: 'Complete customer follow-up', path: path + '/' + row.id + '/complete', row,
          fields: [note('resolution', 'What happened?')],
        })}>Complete</button>])} />}</Resource>
    {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={() => {
      setCommand(null)
      records.refresh()
    }} />}
  </Card>
}
