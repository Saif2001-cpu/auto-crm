import React, { useState } from 'react'
import { useWorkspaceFilters } from '../navigation.jsx'
import { useResource } from '../queries.jsx'
import { Pagination, useWorklist } from '../worklists.jsx'
import { CommandForm } from './CommandForm.jsx'
import { Card, Records, Resource } from './Records.jsx'
import { currency, localDate } from '../models/display.js'
import { amount, choice, dateField, field, option } from '../models/formFields.js'

export function CataloguePage({ request, canWrite, onChange }) {
  const catalogue = useResource(request, '/catalogue')
  const [command, setCommand] = useState(null)

  function variantForm(row) {
    setCommand({
      label: row ? 'Edit variant' : 'Add variant', path: '/catalogue/variants',
      method: row ? 'PUT' : 'POST', row,
      fields: [
        ...(row ? [] : [field('id', 'Variant identifier')]),
        field('brand', 'Brand', { value: row?.brand }),
        field('model', 'Model', { value: row?.model }),
        field('variant', 'Variant', { value: row?.variant }),
        field('model_year', 'Model year', { type: 'number', min: 1900, value: row?.model_year }),
        field('powertrain', 'Powertrain', { value: row?.powertrain }),
        field('transmission', 'Transmission', { value: row?.transmission }),
        field('colours', 'Colours, one per line', {
          type: 'textarea', maxLength: 6049, value: row?.colours.join('\n'),
        }),
        choice('availability', 'Catalogue status', ['Active', 'Discontinued'], {
          value: row?.active === false ? 'Discontinued' : 'Active',
        }),
      ],
      payload: values => {
        const { availability, colours, ...fields } = values
        return { ...fields, id: row?.id || values.id, model_year: Number(values.model_year),
          active: availability === 'Active', colours: colours.split('\n').map(value => value.trim()).filter(Boolean) }
      },
    })
  }

  function priceForm(row) {
    setCommand({
      label: 'Publish price', path: '/catalogue/prices', data: { model: row.id }, summary: row.id,
      fields: [{ ...dateField('effective_from', 'Effective from'), value: localDate() },
        amount('price', 'Price (INR)'), field('reference', 'Price publication reference')],
    })
  }

  return <>
    <Card title="Vehicle catalogue" action={canWrite && <button onClick={() => variantForm(null)}>Add variant</button>}>
      <Resource data={catalogue}>{rows => <Records label="Vehicle catalogue"
        columns={['Identifier', 'Specification', 'Status', 'Current price', ...(canWrite ? ['Actions'] : [])]}
        rows={rows.map(row => [row.id, row.id, [row.brand, row.model, row.variant, row.model_year].join(' '),
          row.active ? 'Active' : 'Discontinued', row.price ? currency(row.price) : 'Awaiting price',
          ...(canWrite ? [<div className="inline-actions">
            {row.revision > 0 && <button onClick={() => variantForm(row)}>Edit variant</button>}
            <button onClick={() => priceForm(row)}>Publish price</button>
          </div>] : [])])} />}</Resource>
    </Card>
    {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={() => {
      setCommand(null); catalogue.refresh(); onChange()
    }} />}
  </>
}

export function StockPage({ request, variants, canWrite }) {
  const models = variants.map(variant => variant.id)
  const colours = [...new Set(variants.flatMap(variant => variant.colours))].sort()
  const transfers = useResource(request, '/stock-transfers')
  const [command, setCommand] = useState(null)
  const { filter, record, update } = useWorkspaceFilters()
  const model = filter('model')
  const status = filter('status', 40)
  const query = filter('q', 100)
  const unitId = record('unit')
  const unit = useResource(request, unitId ? '/stock/' + unitId : null)
  const stock = useWorklist(request, 'stock', { q: query.trim(), model, status })
  const newUnit = { label: 'Add stock unit', path: '/stock', fields: [
    field('stock_number', 'VIN or stock identifier'), choice('model', 'Model and variant', models),
    choice('colour', 'Colour', colours), { ...dateField('arrival_date', 'Arrival date'), value: localDate() },
    choice('status', 'Availability', ['Available', 'In transit', 'Unavailable'], { value: 'Available' }),
    choice('purpose', 'Purpose', ['Sellable', 'Demonstrator'], { value: 'Sellable' }),
  ] }
  return <><Card title="Vehicle inventory" action={canWrite && <button disabled={!models.length} onClick={() => setCommand(newUnit)}>Add stock unit</button>}>
    <div className="filters work-body">
      <label>Search stock<input type="search" value={query} maxLength={100}
        onChange={event => update({ q: event.target.value }, true)} placeholder="Stock ID, model or colour" /></label>
      <label>Model<select value={model} onChange={event => update({ model: event.target.value })}>
        <option value="">All models</option>{models.map(item => <option key={item}>{item}</option>)}
      </select></label>
      <label>Availability<select value={status} onChange={event => update({ status: event.target.value })}>
        <option value="">All statuses</option>{['Available', 'In transit', 'Unavailable', 'Held', 'Allocated', 'Delivered'].map(item =>
          <option key={item}>{item}</option>)}
      </select></label>
    </div>
    <Resource data={stock}>{rows => <Records label="Vehicle inventory"
      columns={['VIN or stock ID', 'Model', 'Colour', 'Purpose', 'Status', 'Location', 'Updated', ...(canWrite ? ['Action'] : [])]}
      rows={rows.map(row =>
        [row.id, <button className="text-button" onClick={() => update({ unit: row.id })}>{row.stock_number}</button>,
          row.model, row.colour, row.purpose, row.status, row.location,
          <span title={row.inventory_source}>{new Date(row.synced_at).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' })}</span>,
          ...(canWrite ? [<div className="inline-actions">
            {['Available', 'Unavailable', 'In transit'].includes(row.status) && !row.transfer_id &&
              <button onClick={() => setCommand({ label: 'Update availability', path: '/stock/' + row.id, method: 'PATCH', row,
                fields: [choice('status', 'Status', ['Available', 'Unavailable', 'In transit']), field('reference', 'Source evidence')] })}>Update</button>}
            {row.status === 'Available' && row.purpose === 'Sellable' && <button onClick={() => setCommand({
              label: 'Hold stock', path: '/stock/' + row.id + '/hold', row, fields: [
                field('minutes', 'Hold length (minutes)', { type: 'number', min: 5, value: 30 }),
                field('reference', 'Hold reference'),
              ],
            })}>Hold</button>}
            {row.status === 'Available' && <button onClick={() => setCommand({
              label: 'Request stock transfer', path: '/stock/' + row.id + '/transfers', row, fields: [
                field('destination', 'Destination branch identifier'), field('reference', 'Transfer reference'),
              ],
            })}>Transfer</button>}
          </div>] : [])])} />}</Resource>
    <Pagination data={stock} label="Stock pages" />
    {unitId && <div className="work-body">
      <div className="section-title"><h3>Stock unit</h3>
        <button type="button" onClick={() => update({ unit: '' })}>Close details</button></div>
      <Resource data={unit}>{row => <dl className="record-summary">
        <dt>VIN or stock ID</dt><dd>{row.stock_number}</dd>
        <dt>Variant</dt><dd>{row.model} · {row.colour}</dd>
        <dt>Purpose and status</dt><dd>{row.purpose} · {row.status}</dd>
        <dt>Location</dt><dd>{row.location}</dd>
        <dt>Inventory source</dt><dd>{row.inventory_source}</dd>
      </dl>}</Resource>
    </div>}
  </Card>
  <Card title="Stock transfers"><Resource data={transfers}>{rows => <Records label="Stock transfers"
    columns={['Stock ID', 'Source branch', 'Destination branch', 'Status', 'Action']}
    rows={rows.map(row => [row.id, row.stock_number, row.source_branch, row.destination, row.status,
      canWrite && ['Requested', 'Acknowledged'].includes(row.status) && <button onClick={() => setCommand({
        label: row.status === 'Requested' ? 'Acknowledge transfer' : 'Receive stock',
        path: '/stock-transfers/' + row.id + '/' + (row.status === 'Requested' ? 'acknowledge' : 'receive'),
        row, fields: [field('reference', 'Evidence reference')],
      })}>{row.status === 'Requested' ? 'Acknowledge' : 'Receive'}</button>])} />}</Resource></Card>
  {command && <CommandForm command={command} request={request} close={() => setCommand(null)} done={() => {
    setCommand(null); stock.refresh(); transfers.refresh(); unit.refresh()
  }} />}
  </>
}
