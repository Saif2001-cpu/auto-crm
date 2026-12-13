import { tag } from './formFields.js'

function enquiryPath(row, action = '') {
  return '/enquiries/' + row.id + (action ? '/' + action : '')
}

function drivePath(row, action) {
  return '/test-drives/' + row.id + '/' + action
}

function customerSelection(values) {
  return {
    customer_id: values.customer_choice && values.customer_choice !== 'separate' ? values.customer_choice : null,
    separate_customer: values.customer_choice === 'separate',
  }
}

const commands = {
  new: (form, values, contact) => ['/enquiries', 'POST', {
    name: values.name, model: values.model, source: values.source,
    ...(values.owner && { owner: values.owner === '__queue__' ? null : values.owner }),
    company: values.company || null, fleet_account_id: values.fleet_account_id || null,
    preferred_language: values.preferred_language || null,
    purchase_timeframe: values.purchase_timeframe || null, powertrain: values.powertrain || null,
    budget_min: values.budget_min || null, budget_max: values.budget_max || null,
    finance_interest: values.finance_interest === 'on', trade_in_interest: values.trade_in_interest === 'on',
    ...contact, ...customerSelection(values),
  }],
  edit: ({ row }, values) => [enquiryPath(row), 'PATCH', { ...values, revision: row.revision }],
  claim: ({ row }, values) => [enquiryPath(row, 'claim'), 'POST', values, tag(row)],
  handoff: ({ row }, values) => [enquiryPath(row, 'handoff'), 'POST', values, tag(row)],
  assign: ({ row }, values) => [enquiryPath(row, 'assign'), 'POST', { ...values, owner: values.owner || null }, tag(row)],
  contact: ({ row }, values) => [enquiryPath(row, 'activities'), 'POST', {
    ...values, next_action: values.next_action || null,
    next_contact_at: values.next_contact_at ? values.next_contact_at + ':00+05:30' : null,
  }, tag(row)],
  convert: ({ row, key }, values) => [enquiryPath(row, 'convert'), 'POST', customerSelection(values),
    { ...tag(row), 'Idempotency-Key': key }],
  drive: (form, values) => ['/test-drives', 'POST', values],
  reschedule: ({ row }, values) => [drivePath(row, 'reschedule'), 'POST', values, tag(row)],
  cancel: ({ row }) => [drivePath(row, 'cancel'), 'POST'],
  checkIn: ({ row }, values) => [drivePath(row, 'check-in'), 'POST', { checks_confirmed: values.checks_confirmed === 'on' }],
  outcome: ({ row }, values) => [drivePath(row, 'outcome'), 'POST', {
    ...values, status: row.status === 'Checked in' ? 'Completed' : 'No-show',
  }],
}

function appointmentValues(payload, values, chosenSlot) {
  const { start, demonstrator_selection: selection, ...appointment } = values
  if (values.attendee_count) {
    appointment.attendee_count = Number(values.attendee_count)
    appointment.additional_advisors = payload.getAll('additional_advisors')
  }
  if (selection !== undefined) {
    appointment.demonstrator_ids = selection.split('\n').map(value => value.trim().toUpperCase()).filter(Boolean)
  }
  return { ...appointment, ...(chosenSlot ? { start: chosenSlot } : { local_start: start }) }
}

export function workspaceCommand(form, payload, contact, chosenSlot) {
  const values = Object.fromEntries(payload)
  const input = ['drive', 'reschedule'].includes(form.kind) ? appointmentValues(payload, values, chosenSlot) : values
  return commands[form.kind](form, input, contact)
}
