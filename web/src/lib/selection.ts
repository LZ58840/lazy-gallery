// Finds the ids of many items, and changes them in groups.
import { getItems, getItemsAround, getItemsAt } from '../api'
import type { Loaded } from './virtual'

/** The server takes at most this many items in one request. Each request succeeds or fails as a whole. */
export const GROUP = 500

/** Sends the ids group by group, and stops at the first failure. `done` gets the number of finished items. */
export async function inGroups(
  ids: number[],
  send: (group: number[]) => Promise<unknown>,
  done: (count: number) => void,
): Promise<void> {
  for (let start = 0; start < ids.length; start += GROUP) {
    const group = ids.slice(start, start + GROUP)
    await send(group)
    done(start + group.length)
  }
}

/** All items of a view, in its order. `progress` gets the number of items found so far. */
export async function allIds(
  search: string,
  progress: (count: number) => void,
  signal: AbortSignal,
): Promise<number[]> {
  const ids = new Set<number>()
  for (let cursor: string | undefined; ; ) {
    const page = await getItems(search, { cursor, limit: GROUP }, signal)
    for (const { id } of page.items) ids.add(id)
    progress(ids.size)
    if (!page.next_cursor) return [...ids]
    cursor = page.next_cursor
  }
}

/** The items from one item to another one that is loaded, with both ends. The first one can be far away. */
export async function idsBetween(
  search: string,
  loaded: Loaded,
  from: number,
  to: number,
): Promise<number[]> {
  const place = (id: number) => loaded.items.findIndex((item) => item.id === id)
  const end = place(to)
  const start = place(from)
  if (start >= 0) {
    return loaded.items.slice(Math.min(start, end), Math.max(start, end) + 1).map(({ id }) => id)
  }
  const { position } = await getItemsAround(search, from, 1)
  if (position === null) return [to] // it has left the view
  const first = Math.min(position, loaded.start + end)
  const count = Math.abs(position - loaded.start - end) + 1
  const page = await getItemsAt(search, first, Math.min(count, GROUP))
  const ids = page.items.map(({ id }) => id)
  for (let cursor = page.next_cursor; cursor && ids.length < count; ) {
    const next = await getItems(search, { cursor, limit: Math.min(count - ids.length, GROUP) })
    ids.push(...next.items.map(({ id }) => id))
    cursor = next.next_cursor
  }
  return ids
}
