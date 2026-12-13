import React, { createContext, useContext, useEffect, useState } from 'react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'

const ScopeContext = createContext('development')

export function WorkspaceQueries({ scope, children }) {
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  }))
  useEffect(() => () => client.clear(), [client])
  return <ScopeContext.Provider value={scope}>
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  </ScopeContext.Provider>
}

export function useWorkspaceQuery(key, queryFn, enabled = true) {
  const scope = useContext(ScopeContext)
  return useQuery({ queryKey: [scope, ...key], queryFn, enabled })
}

export function useResource(request, path) {
  const query = useWorkspaceQuery(['resource', path],
    ({ signal }) => request(path, 'GET', undefined, undefined, signal), !!path)
  return { value: path ? query.data ?? null : null, error: query.error?.message || '',
    fetching: query.isFetching, refresh: () => path && query.refetch() }
}
