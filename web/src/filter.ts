// Reads and writes the filter controls. The server alone decides which items match.
import type { MediaType, Order, SortKey } from './api'

export type Pair = [key: string, value: string]

/** The values that the controls show. */
export interface Controls {
  type: MediaType | null
  folder: string | null
  from: string | null
  to: string | null
  sort: SortKey | null
  order: Order | null
  missing: boolean
  /** Filters that have no control of their own. They are shown as labels that the user can remove. */
  labels: { key: string; value: string }[]
}

export const parsePairs = (search: string): Pair[] => [...new URLSearchParams(search)]

/** Keeps "/" readable, because folder names contain it. */
const encode = (text: string) => encodeURIComponent(text).replaceAll('%2F', '/')

/** Starts with "?", or is empty. */
export function toQuery(pairs: Pair[]): string {
  const text = pairs.map(([key, value]) => `${encode(key)}=${encode(value)}`).join('&')
  return text && `?${text}`
}

function isDay(text: string): boolean {
  if (!/^\d{4}-\d\d-\d\d$/.test(text)) return false
  const day = new Date(`${text}T00:00:00Z`)
  return !Number.isNaN(day.getTime()) && day.toISOString().startsWith(text)
}

const LABELS = ['album', 'tag', 'any', 'not']

export function readControls(search: string): Controls {
  const pairs = parsePairs(search)
  // As on the server, the first valid value counts.
  const first = (key: string, valid: (value: string) => boolean) =>
    pairs.find(([k, value]) => k === key && valid(value))?.[1] ?? null
  const oneOf = <T extends string>(key: string, ...choices: T[]) =>
    first(key, (value) => (choices as string[]).includes(value)) as T | null
  return {
    type: oneOf('type', 'photo', 'video'),
    folder: first('folder', (value) => value.split('/')[0]!.trim() !== ''),
    from: first('from', isDay),
    to: first('to', isDay),
    sort: oneOf('sort', 'date', 'name'),
    order: oneOf('order', 'asc', 'desc'),
    missing: oneOf('missing', '1') !== null,
    labels: pairs
      .filter(([key, value]) => LABELS.includes(key) && value.trim())
      .map(([key, value]) => ({ key, value })),
  }
}

/** A new querystring with other values for some keys. Null removes a key. The other keys stay. */
export function withValues(search: string, values: Record<string, string | null>): string {
  const kept = parsePairs(search).filter(([key]) => !(key in values))
  const added = Object.entries(values).filter((pair): pair is Pair => pair[1] !== null)
  return toQuery([...kept, ...added])
}

export const withoutPair = (search: string, key: string, value: string) =>
  toQuery(parsePairs(search).filter(([k, v]) => k !== key || v !== value))

export function withSort(search: string, sort: SortKey, order: Order): string {
  // Without an album, the default needs no keys. An album can have its own order.
  const isDefault = sort === 'date' && order === 'desc' && !parsePairs(search).some(([key]) => key === 'album')
  return withValues(search, { sort: isDefault ? null : sort, order: isDefault ? null : order })
}

/** How many filters are active. The sort order is not a filter. */
export function countActive(controls: Controls): number {
  const { type, folder, from, to, missing, labels } = controls
  return [type, folder, from ?? to, missing].filter(Boolean).length + labels.length
}
