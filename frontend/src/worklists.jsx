import React, { useEffect, useState } from 'react'
import { useWorkspaceQuery } from './queries.jsx'

const FIRST_PAGE = [null]

export function useWorklist(request, resource, filters = {}, enabled = true) {
  const params = new URLSearchParams(Object.entries(filters).filter(([, value]) => value))
  const query = params.toString()
  const search = params.get('q')
  params.delete('q')
  const [navigation, setNavigation] = useState({ query, cursors: FIRST_PAGE })
  const [settledSearch, setSettledSearch] = useState(search)
  const cursors = navigation.query === query ? navigation.cursors : FIRST_PAGE
  const cursor = cursors.at(-1)
  if (cursor) params.set('cursor', cursor)
  const path = '/worklists/' + resource + '?' + params
  useEffect(() => {
    const timer = setTimeout(() => setSettledSearch(search), search ? 160 : 0)
    return () => clearTimeout(timer)
  }, [search])

  const searching = search !== settledSearch
  const result = useWorkspaceQuery(['worklist', path, search], ({ signal }) => {
    const headers = search ? { 'X-Fieldwork-Search': encodeURIComponent(search) } : undefined
    return request(path, 'GET', undefined, headers, signal)
  }, enabled && !searching)
  const value = searching ? undefined : result.data?.items
  const nextCursor = searching ? null : result.data?.next_cursor
  return {
    value, error: result.error?.message, loading: enabled && (searching || result.isPending), page: cursors.length,
    hasNext: !!nextCursor, hasPrevious: cursors.length > 1,
    next: () => { if (nextCursor) setNavigation({ query, cursors: [...cursors, nextCursor] }) },
    previous: () => { if (cursors.length > 1) setNavigation({ query, cursors: cursors.slice(0, -1) }) },
    refresh: () => enabled && result.refetch(),
  }
}

export function WorklistStatus({ data }) {
  if (data.error) return <p className="error" role="alert">{data.error}{' '}
    <button type="button" onClick={data.refresh}>Retry</button>
  </p>
  if (data.loading) return <p className="work-body" role="status">Loading records…</p>
  return null
}

export function Pagination({ data, label }) {
  if (!data.hasNext && !data.hasPrevious) return null
  return <div className="pagination" role="group" aria-label={label}>
    <button type="button" disabled={!data.hasPrevious || data.loading} onClick={data.previous}>Previous</button>
    <span role="status">Page {data.page}</span>
    <button type="button" disabled={!data.hasNext || data.loading} onClick={data.next}>Next</button>
  </div>
}
