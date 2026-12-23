// Reads and writes the filter controls. The server alone decides which items match.
import type { MediaType, Order, SortKey } from './api'
import { tagKey } from './lib/tags'

export type Pair = [key: string, value: string]

/** The values that the controls show. */
export interface Controls {
  type: MediaType | null
  folder: string | null
  /** The number of an album. */
  album: string | null
  from: string | null
  to: string | null
  sort: SortKey | null
  order: Order | null
  missing: boolean
  tags: { key: TagRule; value: string }[]
}

/** How a tag filters: items have all of `tag`, at least one of `any`, and none of `not`. */
export type TagRule = 'tag' | 'any' | 'not'
const RULES: string[] = ['tag', 'any', 'not'] satisfies TagRule[]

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

const isSameTag = (a: { key: string; value: string }, b: { key: string; value: string }) =>
  a.key === b.key && tagKey(a.value) === tagKey(b.value)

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
    album: first('album', (value) => /^\d{1,18}$/.test(value)),
    from: first('from', isDay),
    to: first('to', isDay),
    sort: oneOf('sort', 'date', 'name'),
    order: oneOf('order', 'asc', 'desc'),
    missing: oneOf('missing', '1') !== null,
    tags: pairs
      .filter(([key, value]) => RULES.includes(key) && value.trim())
      .map(([key, value]) => ({ key: key as TagRule, value }))
      .filter((tag, i, tags) => i === tags.findIndex((other) => isSameTag(other, tag))),
  }
}

/** A new querystring with other values for some keys. Null removes a key. The other keys stay. */
export function withValues(search: string, values: Record<string, string | null>): string {
  const kept = parsePairs(search).filter(([key]) => !(key in values))
  const added = Object.entries(values).filter((pair): pair is Pair => pair[1] !== null)
  return toQuery([...kept, ...added])
}

/** Removes a tag, in all its spellings. */
export const withoutTag = (search: string, key: TagRule, value: string) =>
  toQuery(parsePairs(search).filter(([k, v]) => !isSameTag({ key: k, value: v }, { key, value })))

/** Gives a tag another rule, adds it (`from` is null) or removes it (`to` is null). */
export function withTag(search: string, name: string, from: TagRule | null, to: TagRule | null): string {
  const pairs = parsePairs(from ? withoutTag(search, from, name) : search)
  if (to && !pairs.some(([key, value]) => isSameTag({ key, value }, { key: to, value: name }))) pairs.push([to, name])
  return toQuery(pairs)
}

export function withSort(search: string, sort: SortKey, order: Order): string {
  // Without an album, the default needs no keys. An album can have its own order.
  const isDefault = sort === 'date' && order === 'desc' && !parsePairs(search).some(([key]) => key === 'album')
  return withValues(search, { sort: isDefault ? null : sort, order: isDefault ? null : order })
}

/** How many filters are active. The sort order is not a filter. */
export function countActive(controls: Controls): number {
  const { type, folder, album, from, to, missing, tags } = controls
  return [type, folder, album, from ?? to, missing].filter(Boolean).length + tags.length
}
