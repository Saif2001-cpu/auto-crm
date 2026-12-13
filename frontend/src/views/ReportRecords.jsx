import React, { useState } from 'react'
import { Link } from 'react-router'
import { useResource } from '../queries.jsx'
import { Records, Resource } from './Records.jsx'
import { currency } from '../models/display.js'

const recordRoutes = {
  enquiries: ['enquiries', 'enquiry'],
  response_sla: ['enquiries', 'enquiry'],
  confirmations: ['deals-and-bookings', 'booking'],
  cancellations: ['deals-and-bookings', 'booking'],
  delivered: ['deals-and-bookings', 'booking'],
  drive_attendance: ['test-drives', 'drive'],
}

export function ReportRecords({ request, snapshotId, measure, timezone, scope, canOpen }) {
  const [offset, setOffset] = useState(0)
  const data = useResource(request, '/reports/sales/' + snapshotId + '/' + measure + '?offset=' + offset)
  const [path, key] = recordRoutes[measure]
  return <Resource data={data}>{result => <>
    <p role="status">{result.count ? `${offset + 1}–${offset + result.items.length} of ${result.count} records` : 'No source records.'}</p>
    <Records label="Source records" columns={['Record', 'Vehicle', 'Recorded date', 'Current status', 'Value']}
      rows={result.items.map((row, index) => {
        if (row.unavailable) return [offset + index, 'Record unavailable', '—', '—', '—', '—']
        const params = new URLSearchParams({ [key]: measure === 'delivered' ? row.booking_id : row.id })
        if (scope) params.set('scope', scope)
        return [row.id, canOpen ?
          <Link to={'/' + path + '?' + params} aria-label={'Open record ' + row.id}>{row.id.slice(0, 8)}</Link> :
          row.id.slice(0, 8), row.model || '—',
        row.date ? new Date(row.date).toLocaleString('en-IN', { timeZone: timezone }) : '—',
        row.status || '—', row.total != null && measure === 'delivered' ? currency(row.total) : '—']
      })} />
    <div className="inline-actions" role="group" aria-label="Source record pages">
      <button type="button" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 25))}>Previous</button>
      <button type="button" disabled={result.next_offset == null} onClick={() => setOffset(result.next_offset)}>Next</button>
    </div>
  </>}</Resource>
}
