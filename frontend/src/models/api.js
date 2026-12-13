const apiBase = import.meta.env.VITE_API_ORIGIN
  ? import.meta.env.VITE_API_ORIGIN.replace(/\/+$/, '') + '/api/v1'
  : '/api/v1'

function validationMessage(issue) {
  if (issue.type === 'string_pattern_mismatch' && issue.loc.at(-1) === 'phone') {
    return 'Enter a phone number with 8 to 15 digits.'
  }
  if (issue.type === 'string_pattern_mismatch' && issue.loc.at(-1) === 'email') {
    return 'Enter an email address in the format name@example.com.'
  }
  return issue.msg
}

export function createApi({ accessHeaders = {}, onSessionExpired, transport = fetch } = {}) {
  async function request(path, method = 'GET', data, headers, signal) {
    const response = await transport(apiBase + path, {
      method,
      signal,
      headers: { ...accessHeaders, ...(data && { 'Content-Type': 'application/json' }), ...headers },
      body: data ? JSON.stringify(data) : undefined,
    })
    if ((response.status === 401 || response.headers.get('X-Fieldwork-Access') === 'revoked') && !path.startsWith('/access/')) {
      onSessionExpired?.()
    }
    const result = response.headers.get('content-type')?.includes('json') ? await response.json() : null
    if (!response.ok) {
      const detail = result?.detail
      const error = new Error(Array.isArray(detail)
        ? detail.map(item => validationMessage(item)).join(' ')
        : detail?.message || detail || (response.status >= 500 ? 'The server is temporarily unavailable.' : 'The request failed.'))
      error.status = response.status
      error.alternatives = detail?.alternatives
      error.fields = Array.isArray(detail)
        ? Object.fromEntries(detail.filter(item => item.loc?.length > 1).map(item => [item.loc[1], validationMessage(item)]))
        : detail?.field_errors || {}
      error.requestId = response.headers.get('X-Request-ID')
      throw error
    }
    return result
  }

  async function download(path, filename = 'fieldwork-export.csv', headers = {}) {
    const response = await transport(apiBase + path, { headers: { ...accessHeaders, ...headers } })
    if (!response.ok) throw new Error('The export is unavailable.')
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 500)
  }

  async function uploadEvidence(bookingId, category, file) {
    const query = new URLSearchParams({ category, filename: file.name })
    const response = await transport(apiBase + '/bookings/' + bookingId + '/evidence?' + query, {
      method: 'POST', headers: { ...accessHeaders, 'Content-Type': file.type }, body: file,
    })
    const result = await response.json()
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not upload the file.')
    return result
  }

  return { request, download, uploadEvidence }
}
