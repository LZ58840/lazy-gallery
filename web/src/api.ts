// The JSON API of the server. Every answer has the shape that the server sends.
import { parsePairs, toQuery } from './filter'

export type MediaType = 'photo' | 'video'
export type SortKey = 'date' | 'name'
export type Order = 'asc' | 'desc'

export interface ItemCard {
  id: number
  revision: number
  media_type: MediaType
  name: string
  taken_at: string
  width: number | null
  height: number | null
  duration_ms: number | null
  copies: number
  error: string | null
  missing: boolean
}

export interface ItemPage {
  items: ItemCard[]
  prev_cursor: string | null
  next_cursor: string | null
  ignored: { key: string; value: string }[]
  notices: { code: string; message: string }[]
  sort: SortKey
  order: Order
}

export interface PageAt extends ItemPage {
  first_position: number
}

export interface PageAround extends PageAt {
  position: number | null
  id: number
}

export interface ItemFile {
  id: number
  folder: string
  rel_path: string
  present: boolean
  size: number
  mtime: string
}

export interface ItemDetails extends ItemCard {
  taken_from: string
  tags: string[]
  /** Manual albums only. */
  albums: { id: number; name: string }[]
  files: ItemFile[]
  display_url: string
  /** MIME types with codecs, for the original file and for a repackaged one. Null: not read yet. */
  playback: null | { original_type: string | null; remux_type: string | null; duration_ms: number | null }
  has_audio: boolean
}

export interface Tag {
  name: string
  count: number
}

export interface Album {
  id: number
  name: string
  kind: 'manual' | 'query'
  /** The filter of a saved query, without "?". */
  query: string | null
  count: number
  cover: { id: number; revision: number } | null
  created_at: string
}

export interface PlaybackStatus {
  state: 'waiting' | 'running' | 'ready' | 'failed'
  progress: number | null
  error: null | { code: string; message: string }
}

export interface Neighbor {
  id: number
  position: string
}

export interface Neighbors {
  id: number
  position: string
  previous: Neighbor | null
  next: Neighbor | null
  index: number | null
  count: number
}

export interface SourceFolder {
  id: number
  name: string
  path: string
  state: 'ok' | 'unavailable'
  state_detail: string | null
  count: number
  last_scan_at: string | null
  looks_empty: boolean
}

export interface FolderEntry {
  name: string
  path: string
}

/** One level of a folder tree. `path` is null for the start list. */
export interface FolderListing {
  path: string | null
  parent: string | null
  folders: FolderEntry[]
  truncated: boolean
}

export interface ScanIssue {
  folder: string | null
  rel_path: string | null
  kind: string
  detail: string | null
  first_seen_at: string
  last_seen_at: string
  /** The item that `detail` names. */
  item_id: number | null
}

export interface FailedJob {
  kind: string
  item_id: number | null
  name: string | null
  error: string | null
  finished_at: string
}

export interface Status {
  scan: null | { state: 'queued' | 'running'; progress: number | null }
  jobs: Record<string, { queued: number; running: number; failed: number }>
  failed_jobs: FailedJob[]
  issues: ScanIssue[]
  issue_count: number
  cache: { bytes: number; limit_bytes: number; grace_bytes: number }
  folders: number
  items: number
  missing: number
  slideshow_seconds: number
  change: number
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message)
  }
}

/** The sentence to show for a failed request. */
export function errorText(error: unknown): string {
  return error instanceof ApiError ? error.message : 'The server does not answer. Check that it is running.'
}

/** Null in `body` sends a write without content. */
async function send<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { 'X-Lazy-Gallery': '1' }
  if (method !== 'GET') headers['Content-Type'] = 'application/json'
  const response = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
    keepalive: method === 'DELETE', // the end of a playback is sent while the page closes
  })
  const answer =
    response.status === 204
      ? undefined
      : await response.json().catch((reason: unknown) => {
          if (response.ok) throw reason // the connection broke off, or the page is closing
        })
  if (response.ok) return answer as T
  const { error } = (answer ?? {}) as { error?: { code: string; message: string } }
  throw new ApiError(response.status, error?.code ?? 'unknown', error?.message ?? `The server answered ${response.status}.`)
}

// These keys select a page, not a view. In the address of the page they must have no effect.
// `native` is the debug setting of the video player.
const PAGE_KEYS = new Set(['cursor', 'limit', 'around', 'position', 'native'])

export function itemsQuery(search: string, page: Record<string, string | number | undefined> = {}): string {
  const filter = parsePairs(search).filter(([key]) => !PAGE_KEYS.has(key))
  const own = Object.entries(page).flatMap(([key, value]): [string, string][] =>
    value === undefined ? [] : [[key, String(value)]],
  )
  return toQuery([...filter, ...own])
}

export const getItems = (search: string, page: { cursor?: string; limit: number }, signal?: AbortSignal) =>
  send<ItemPage>('GET', `/api/items${itemsQuery(search, page)}`, undefined, signal)

export const getItemsAround = (search: string, around: number, limit: number, signal?: AbortSignal) =>
  send<PageAround>('GET', `/api/items${itemsQuery(search, { around, limit })}`, undefined, signal)

/** The page that starts at a position of the view. After the end, it is the last page. */
export const getItemsAt = (search: string, position: number, limit: number, signal?: AbortSignal) =>
  send<PageAt>('GET', `/api/items${itemsQuery(search, { position, limit })}`, undefined, signal)

export const countItems = (search: string, signal?: AbortSignal) =>
  send<{ count: number }>('GET', `/api/items/count${itemsQuery(search)}`, undefined, signal)

export const getItem = (id: number, signal?: AbortSignal) =>
  send<ItemDetails>('GET', `/api/items/${id}`, undefined, signal)

export const getNeighbors = (id: number, search: string, position?: string, signal?: AbortSignal) =>
  send<Neighbors>('GET', `/api/items/${id}/neighbors${itemsQuery(search, { position })}`, undefined, signal)

export const thumbUrl = (item: { id: number; revision: number }) =>
  `/api/items/${item.id}/thumb?r=${item.revision}`

export const originalUrl = (id: number, file?: number) =>
  `/api/items/${id}/original${file === undefined ? '' : `?file=${file}`}`

export const getTags = () => send<{ tags: Tag[] }>('GET', '/api/tags').then((a) => a.tags)
export const changeTags = (item_ids: number[], change: { add?: string[]; remove?: string[] }) =>
  send<{ updated: number }>('POST', '/api/items/tags', { item_ids, ...change })

export const getAlbums = () => send<{ albums: Album[] }>('GET', '/api/albums').then((a) => a.albums)
export const createAlbum = (name: string) => send<Album>('POST', '/api/albums', { name, kind: 'manual' })
/** A saved query: the album always holds what matches the filter of this view. */
export const saveView = (name: string, search: string) =>
  send<Album>('POST', '/api/albums', { name, kind: 'query', query: itemsQuery(search).slice(1) })
export const renameAlbum = (id: number, name: string) => send<Album>('PATCH', `/api/albums/${id}`, { name })
export const deleteAlbum = (id: number) => send<void>('DELETE', `/api/albums/${id}`)
export const changeAlbumItems = (id: number, change: { add?: number[]; remove?: number[] }) =>
  send<{ count: number }>('POST', `/api/albums/${id}/items`, change)

export const openPlayback = (id: number, mode: 'remux' | 'hls', start_seconds: number, prepare: boolean) =>
  send<{ token: string; url: string }>('POST', `/api/items/${id}/playback`, { mode, start_seconds, prepare })
export const getPlayback = (token: string, signal?: AbortSignal) =>
  send<PlaybackStatus>('GET', `/api/playback/${token}`, undefined, signal)
export const activatePlayback = (token: string) => send<void>('POST', `/api/playback/${token}/activate`)
export const beatPlayback = (token: string) => send<void>('POST', `/api/playback/${token}/heartbeat`)
export const closePlayback = (token: string) => send<void>('DELETE', `/api/playback/${token}`)

export const getStatus = () => send<Status>('GET', '/api/status')
export const startScan = () => send<unknown>('POST', '/api/scans')

export const getFolders = () => send<{ folders: SourceFolder[] }>('GET', '/api/folders').then((a) => a.folders)
export const addFolder = (path: string, name: string) => send<SourceFolder>('POST', '/api/folders', { path, name })
export const changeFolder = (id: number, change: { name?: string; path?: string }) =>
  send<SourceFolder>('PATCH', `/api/folders/${id}`, change)
export const removeFolder = (id: number) => send<{ hidden: number }>('DELETE', `/api/folders/${id}`)
export const countHiddenByRemoval = (id: number) =>
  send<{ hidden: number }>('GET', `/api/folders/${id}/removal`).then((a) => a.hidden)
export const confirmEmpty = (id: number) => send<unknown>('POST', `/api/folders/${id}/confirm-empty`)

/** Subfolders inside the source folders, for the filter. A path is "<folder name>/<sub/path>". */
export async function getFolderTree(path: string | null): Promise<FolderListing> {
  const { folders } = await send<{ folders: FolderEntry[] }>(
    'GET',
    `/api/folders/tree${toQuery(path === null ? [] : [['folder', path]])}`,
  )
  const parent = path?.includes('/') ? path.slice(0, path.lastIndexOf('/')) : null
  return { path, parent, folders, truncated: false }
}

/** Folders on the server, to choose a source folder. */
export async function getServerFolders(path: string | null): Promise<FolderListing> {
  const listing = await send<FolderListing>(
    'GET',
    `/api/server-folders${toQuery(path === null ? [] : [['path', path]])}`,
  )
  return { ...listing, path: path === null ? null : listing.path }
}

/** `noRoom` is the sentence of the server: it cannot make the image before there is room again. */
export type ImageState = 'ready' | 'later' | 'failed' | { noRoom: string }

/** Asks why an image did not load. After 'ready', the image is in the browser cache. */
export async function probeImage(url: string, signal?: AbortSignal): Promise<ImageState> {
  try {
    const response = await fetch(url, { signal })
    if (response.status === 503) {
      const { error } = (await response.json()) as { error?: { code: string; message: string } }
      return error?.code === 'no_room' ? { noRoom: error.message } : 'later'
    }
    await response.arrayBuffer()
    return response.ok ? 'ready' : 'failed'
  } catch {
    return 'later' // no connection, or no readable answer
  }
}
