import { writable } from 'svelte/store'
import type { Tag } from '../api'

/** The form in which two names are the same tag. The server decides; this only chooses what to offer. */
export const tagKey = (name: string) => name.trim().toLowerCase()

const RECENT = 8
/** The tags that were added last, the newest first. */
export const recent = writable<string[]>([])
export const used = (name: string) =>
  recent.update((names) => [name, ...names.filter((other) => tagKey(other) !== tagKey(name))].slice(0, RECENT))

export interface Suggestion {
  name: string
  /** Null: no item has this tag yet. */
  count: number | null
}

const SHOWN = 8

/** Without text: the recent tags, then the most common ones. With text: the best match first, a new tag last. */
export function suggest(
  tags: Tag[],
  recent: string[],
  text: string,
  exclude: string[],
  allowNew: boolean,
): Suggestion[] {
  const key = tagKey(text)
  const excluded = new Set(exclude.map(tagKey))
  const order = new Map(recent.map((name, i) => [tagKey(name), i]))
  const rank = (name: string) => {
    const other = tagKey(name)
    if (!key) return order.get(other) ?? RECENT
    if (other === key) return 0
    if (other.startsWith(key)) return 1
    return other.includes(key) ? 2 : null
  }
  const found = tags
    .filter(({ name }) => !excluded.has(tagKey(name)))
    .flatMap((tag) => {
      const place = rank(tag.name)
      return place === null ? [] : [{ ...tag, place }]
    })
    .sort((a, b) => a.place - b.place || b.count - a.count)
    .slice(0, SHOWN)
    .map(({ name, count }): Suggestion => ({ name, count }))
  const known = excluded.has(key) || tags.some(({ name }) => tagKey(name) === key)
  if (key && allowNew && !known) found.push({ name: text.trim(), count: null })
  return found
}
