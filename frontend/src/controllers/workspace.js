import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router'
import { useWorkspaceFilters } from '../navigation.jsx'
import { useResource } from '../queries.jsx'
import { useWorklist } from '../worklists.jsx'
import { driveInput } from '../models/appointmentTime.js'
import { workspaceCommand } from '../models/workspaceCommands.js'

const pagePermissions = {
  Overview: 'sales.read', Enquiries: 'sales.read', 'Test drives': 'sales.read',
  'Vehicle stock': 'stock.read', Catalogue: 'catalogue.read', 'Deals and bookings': 'sales.read',
  Customers: 'sales.read', Aftersales: 'service.read', Reports: 'reports.read', 'Imports and exports': 'sales.write',
}
const pages = ['Overview', 'Enquiries', 'Test drives', 'Vehicle stock', 'Catalogue', 'Deals and bookings', 'Customers', 'Aftersales', 'Reports', 'Imports and exports']

const messages = {
  new: 'Enquiry created.', edit: 'Enquiry saved.', drive: 'Test drive scheduled.',
  cancel: 'Test drive cancelled.', convert: 'Enquiry converted. A deal was created.',
  claim: 'Enquiry claimed.', handoff: 'Enquiry handed off.', assign: 'Enquiry assignment saved.', contact: 'Contact attempt recorded.', reschedule: 'Test drive rescheduled.', checkIn: 'Customer checked in.', outcome: 'Outcome saved and follow-up task created.',
}

const pagePath = page => '/' + page.toLowerCase().replaceAll(' ', '-')

export function useWorkspaceController({ session, api }) {
  const { request } = api
  const may = permission => !session.requires_login || session.permissions.includes(permission)
  const visiblePages = session.requires_login ? pages.filter(item => session.permissions.includes(pagePermissions[item])) : [...pages]
  if (['identity.admin', 'audit.read', 'operations.read', 'branch.rules.read'].some(may)) {
    visiblePages.push('Administration')
  }
  const salesAllowed = visiblePages.includes('Overview')
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const { filter, record, update } = useWorkspaceFilters()
  const page = visiblePages.find(item => pagePath(item) === pathname) || visiblePages[0] || 'Workspace'
  const unexpectedPage = pathname !== '/' && pathname !== pagePath(page)
  const selectedEnquiry = !unexpectedPage && page === 'Enquiries' ? record('enquiry') : ''
  const selectedDrive = !unexpectedPage && page === 'Test drives' ? record('drive') : ''
  const scheduledEnquiry = !unexpectedPage && page === 'Test drives' && may('sales.write') ? record('schedule') : ''
  const linkedRecord = useResource(request, selectedEnquiry ? '/enquiries/' + selectedEnquiry
    : selectedDrive ? '/test-drives/' + selectedDrive : null)
  const scheduleRecord = useResource(request, scheduledEnquiry ? '/enquiries/' + scheduledEnquiry : null)
  const scopedPath = page => ({ pathname: pagePath(page),
    search: session.scope ? '?' + new URLSearchParams({ scope: session.scope }) : '' })
  const directory = useResource(request, '/workspace/options')
  const advisors = directory.value?.advisors || []
  const driveZone = directory.value?.timezone || 'Asia/Kolkata'
  const locations = directory.value?.drive_locations || []
  const variants = directory.value?.variants || []
  const activeModels = variants.filter(variant => variant.active).map(variant => variant.id)
  const fleetAccounts = useResource(request, salesAllowed ? '/fleet-accounts' : null)
  const queue = useResource(request, page === 'Enquiries' ? '/queue/enquiries' : null)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const query = filter('q', 100)
  const status = filter('status', 40)
  const driveQuery = query
  const driveStatus = status
  const [form, setForm] = useState(null)
  const openedRecord = useRef(null)
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const [formFields, setFormFields] = useState({})
  const [slotOptions, setSlotOptions] = useState([])
  const [driveStart, setDriveStart] = useState('')
  const [chosenSlot, setChosenSlot] = useState(null)
  const [driveEnquiry, setDriveEnquiry] = useState(null)
  const [enquiryLookup, setEnquiryLookup] = useState('')
  const enquiriesPage = useWorklist(request, 'enquiries', { q: query.trim(), status }, page === 'Enquiries')
  const drivesPage = useWorklist(request, 'test-drives', { q: driveQuery.trim(), status: driveStatus }, page === 'Test drives')
  const enquiryPicker = useWorklist(request, 'enquiries', { q: enquiryLookup.trim() }, form?.kind === 'drive')
  const [staleConversion, setStaleConversion] = useState(false)
  const refresh = useCallback(async () => {
    if (!salesAllowed || page !== 'Overview') return
    setError('')
    try {
      const [overview, enquiries] = await Promise.all([
        request('/workspace'), request('/enquiries?limit=5'),
      ])
      setData({ overview, enquiries })
    } catch (err) { setError(err.message) }
  }, [page, request, salesAllowed])
  useEffect(() => { refresh() }, [refresh])

  useEffect(() => {
    openedRecord.current = null
    setForm(null)
  }, [page, selectedEnquiry, selectedDrive, scheduledEnquiry])
  useEffect(() => { setNotice('') }, [page])

  useEffect(() => {
    if (linkedRecord.value && !linkedRecord.fetching && !linkedRecord.error && !openedRecord.current) {
      openedRecord.current = linkedRecord.value.id
      open(selectedEnquiry ? 'edit' : 'driveDetails', linkedRecord.value)
    }
  }, [linkedRecord.value?.id, linkedRecord.fetching, linkedRecord.error, selectedEnquiry, selectedDrive])

  useEffect(() => {
    if (scheduledEnquiry && !selectedDrive && scheduleRecord.value && !scheduleRecord.fetching
        && !scheduleRecord.error && !openedRecord.current) {
      openedRecord.current = scheduleRecord.value.id
      open('drive')
      setDriveEnquiry(scheduleRecord.value)
    }
  }, [scheduledEnquiry, selectedDrive, scheduleRecord.value?.id, scheduleRecord.fetching, scheduleRecord.error])

  function selectEnquiry(row) {
    if (page === 'Enquiries') update({ enquiry: row.id })
    else {
      const params = new URLSearchParams(scopedPath('Enquiries').search)
      params.set('enquiry', row.id)
      navigate({ pathname: pagePath('Enquiries'), search: '?' + params })
    }
  }

  function closeForm() {
    setForm(null)
    if (selectedEnquiry || selectedDrive || scheduledEnquiry) update({ enquiry: '', drive: '', schedule: '' }, true)
  }

  function open(kind, row) {
    setFormError('')
    setFormFields({})
    setSlotOptions([])
    setDriveEnquiry(null)
    setEnquiryLookup('')
    setChosenSlot(null)
    setDriveStart(kind === 'reschedule' ? driveInput(row.start, driveZone) : '')
    setStaleConversion(false)
    if (kind === 'new') fleetAccounts.refresh()
    setForm({ kind, row, key: kind === 'convert' ? crypto.randomUUID() : undefined })
  }

  async function save(payload, contact) {
    setBusy(true)
    setFormError('')
    setFormFields({})
    try {
      await request(...workspaceCommand(form, payload, contact, chosenSlot))
      closeForm()
      setNotice(messages[form.kind])
      if (['claim', 'assign', 'new', 'handoff'].includes(form.kind)) queue.refresh()
      enquiriesPage.refresh()
      drivesPage.refresh()
      await refresh()
    } catch (err) {
      setFormError(err.message)
      setFormFields(err.fields || {})
      setSlotOptions(err.alternatives || [])
      setStaleConversion(form.kind === 'convert' && err.status === 412)
    }
    finally { setBusy(false) }
  }

  async function reloadConversion() {
    setBusy(true)
    try {
      const row = await request('/enquiries/' + form.row.id)
      setForm({ ...form, row })
      setStaleConversion(false)
      setFormError('')
      setFormFields({})
    } catch (err) { setFormError(err.message) }
    finally { setBusy(false) }
  }

  const available = (enquiryPicker.value || []).filter(row => !['Lost', 'Transferred'].includes(row.status))
  const enquiryOptions = driveEnquiry && !available.some(row => row.id === driveEnquiry.id)
    ? [driveEnquiry, ...available] : available
  const fleetVisit = form?.kind === 'reschedule' ? form.row.fleet : !!driveEnquiry?.fleet_account_id
  const readOnly = ['customer', 'driveDetails'].includes(form?.kind) ||
    (form?.kind === 'edit' && (!may('sales.write') || ['Converted', 'Transferred'].includes(form.row.status)))
  const canConvert = form?.kind !== 'convert' || (!staleConversion && form.row.status === 'Qualified')
  function scheduleDrive(id) {
    const params = new URLSearchParams(scopedPath('Test drives').search)
    params.set('schedule', id)
    navigate({ pathname: pagePath('Test drives'), search: '?' + params })
  }

  function changeDriveStart(value) {
    setDriveStart(value)
    setChosenSlot(null)
    setSlotOptions([])
  }

  function chooseAlternative(slot) {
    setDriveStart(driveInput(slot, driveZone))
    setChosenSlot(slot)
    setFormError('')
    setFormFields({})
  }

  function chooseDriveEnquiry(id) {
    setDriveEnquiry(enquiryOptions.find(row => row.id === id) || null)
    setSlotOptions([])
  }

  return {
    navigation: { page, visiblePages, scopedPath, unexpectedPage, navigate, may },
    worklists: { query, status, driveQuery, driveStatus, enquiriesPage, drivesPage, queue, update },
    workspace: { directory, advisors, variants, activeModels, driveZone, locations, data, error, notice,
      salesAllowed, linkedRecord, scheduleRecord, selectedEnquiry, selectedDrive, scheduledEnquiry },
    dialog: { form, busy, formError, formFields, slotOptions, driveStart, driveEnquiry, enquiryLookup, enquiryOptions,
      fleetVisit, fleetAccounts, readOnly, canConvert, staleConversion, enquiryPicker },
    actions: { refresh, open, closeForm, save, selectEnquiry, reloadConversion, scheduleDrive, changeDriveStart,
      chooseAlternative, chooseDriveEnquiry, setEnquiryLookup, clearSlotOptions: () => setSlotOptions([]) },
  }
}
