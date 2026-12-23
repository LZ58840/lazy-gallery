// The address of the page is the only place that holds the view and its filters.
import { writable } from 'svelte/store'

export type View = 'grid' | 'viewer' | 'folders' | 'status' | 'unknown'

/** What a history entry remembers besides its address. */
export interface EntryState {
  /** Grid: the first visible item, and how many pixels of its row are above the top edge. */
  around?: number
  offset?: number
  /** Viewer: the page before this one is the grid. */
  fromGrid?: boolean
  /** Viewer: the place of the item in the view, also after the item has left the view. */
  position?: string
  /** Folders: open the dialog to add a folder. */
  add?: boolean
}

export interface Route {
  view: View
  id: number
  search: string
  state: EntryState
}

export function parseRoute(path: string, search: string, state: unknown = null): Route {
  const item = /^\/item\/(\d{1,15})\/?$/.exec(path)
  const names: Record<string, View> = { '/': 'grid', '/folders': 'folders', '/status': 'status' }
  return {
    view: item ? 'viewer' : (names[path.replace(/(.)\/$/, '$1')] ?? 'unknown'),
    id: Number(item?.[1] ?? 0),
    search,
    state: typeof state === 'object' && state !== null ? state : {},
  }
}

export const itemHref = (id: number, search: string) => `/item/${id}${search}`

const current = () => parseRoute(location.pathname, location.search, history.state)

export const route = writable<Route>(parseRoute('/', ''))

/** The grid saves its place here before the page changes. */
export const leaving = new Set<() => void>()

export function navigate(href: string, state: EntryState = {}, options: { replace?: boolean } = {}): void {
  for (const save of leaving) save()
  history[options.replace ? 'replaceState' : 'pushState'](state, '', href)
  route.set(current())
}

/** Changes what the entry remembers. It does not count as a change of the page. */
export function remember(state: EntryState): void {
  history.replaceState({ ...(history.state as EntryState | null), ...state }, '')
}

/** Handles a click on a link to another view of this page, without a reload. */
function followLink(event: MouseEvent): void {
  const link = event.target instanceof Element ? event.target.closest('a') : null
  const plain = event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey
  if (!link || !plain || event.defaultPrevented || link.target || link.hasAttribute('download')) return
  if (link.origin !== location.origin || link.pathname.startsWith('/api/')) return
  event.preventDefault()
  const from = current().view
  const next = parseRoute(link.pathname, link.search).view
  navigate(link.pathname + link.search, next === 'viewer' ? { fromGrid: from === 'grid' } : {})
}

export function startRouter(): void {
  history.scrollRestoration = 'manual'
  route.set(current())
  addEventListener('popstate', () => route.set(current()))
  document.addEventListener('click', followLink)
}
