import React from 'react'
import { Link } from 'react-router'
import { useResource } from '../queries.jsx'
import { driveDate } from '../models/appointmentTime.js'
import { Card, Records, Resource, StatusBadge } from './Records.jsx'

export function OverviewActions({ request, scopedPath }) {
  const actions = useResource(request, '/workspace/actions')
  function openRecord(page, type, row, label) {
    const target = scopedPath(page)
    const query = new URLSearchParams(target.search)
    query.set(type, row.id)
    return <Link to={{ ...target, search: '?' + query }}>{label}</Link>
  }
  return <Resource data={actions}>{data => <div className="overview-actions grid items-start gap-4 md:grid-cols-2 xl:grid-cols-3">
    <Card title="Today’s test drives">
      <Records label="Today’s test drives" columns={['Vehicle', 'Start', 'Status']}
        rows={data.drives.map(row => [
          row.id, openRecord('Test drives', 'drive', row, row.model), driveDate(row.start, data.timezone), <StatusBadge status={row.status} />,
        ])} empty="No test drives are scheduled today." />
    </Card>
    <Card title="Bookings awaiting stock">
      <Records label="Bookings awaiting stock" columns={['Booking', 'Status']}
        rows={data.to_allocate.map(row => [row.id,
          openRecord('Deals and bookings', 'booking', row, row.model + ' · ' + row.id.slice(0, 8)), row.status,
        ])} empty="No bookings are waiting for stock." />
    </Card>
    <Card title="Recent handover checks">
      <Records label="Recent handover checks" columns={['Booking', 'Readiness']}
        rows={data.handovers.map(row => [row.id,
          openRecord('Deals and bookings', 'booking', row, row.model + ' · ' + row.id.slice(0, 8)),
          row.blockers.join(' · ') || 'Ready for handover',
        ])} empty="No allocated bookings are awaiting handover." />
    </Card>
  </div>}</Resource>
}
