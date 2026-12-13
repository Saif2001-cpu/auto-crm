import React from 'react'
import { Inbox } from 'lucide-react'

const statusTones = {
  New: 'blue', Contacted: 'indigo', Qualified: 'teal', Converted: 'teal',
  Lost: 'red', Transferred: 'neutral', Scheduled: 'blue',
  'Checked in': 'indigo', Completed: 'teal', Cancelled: 'neutral', 'No-show': 'red',
}

export function StatusBadge({ status }) {
  return <span className="badge" data-tone={statusTones[status] || 'neutral'}>{status}</span>
}

export function RecordEmpty({ children }) {
  return <div className="record-empty">
    <span><Inbox size={20} aria-hidden="true" /></span>
    <p>{children}</p>
  </div>
}

export function Resource({ data, children }) {
  if (data.error) return <p className="error" role="alert">{data.error}{' '}
    <button type="button" onClick={data.refresh}>Retry</button></p>
  if (data.value == null) return <p className="work-body" role="status">Loading…</p>
  return children(data.value)
}

export function Records({ label, columns, rows, empty = 'No records to display.' }) {
  if (!rows.length) return <RecordEmpty>{empty}</RecordEmpty>
  return <div className="table-wrap" role="region" aria-label={label} tabIndex={0}>
    <table><thead><tr>{columns.map(column => <th key={column}>{column}</th>)}</tr></thead>
      <tbody>{rows.map(([id, ...cells]) => <tr key={id}>{cells.map((cell, index) => <td key={columns[index]}>{cell}</td>)}</tr>)}</tbody>
    </table>
  </div>
}

export function Card({ title, children, action }) {
  return <section className="card operation-card">
    <div className="section-title"><h2>{title}</h2>{action}</div>{children}
  </section>
}
