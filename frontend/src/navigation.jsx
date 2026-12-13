import { useSearchParams } from 'react-router'

export function useWorkspaceFilters() {
  const [params, setParams] = useSearchParams()
  function update(values, replace = false) {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    if (next.toString() !== params.toString()) {
      setParams(next, { replace, preventScrollReset: true })
    }
  }
  function filter(key, length = 120) {
    return (params.get(key) || '').slice(0, length)
  }
  function record(key) {
    const value = params.get(key)
    return value && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(value) ? value : ''
  }
  return { filter, record, update }
}
