import { afterEach, expect, test, vi } from 'vitest'
import type { Loaded } from './virtual'
import { allIds, idsBetween, inGroups } from './selection'

afterEach(() => vi.unstubAllGlobals())
const { signal } = new AbortController()

/** A server with the items 0 to total - 1. The cursor is the next id. */
function serve(total: number) {
  const fetch = vi.fn(async (url: string) => {
    const query = new URL(url, 'http://x').searchParams
    const limit = Number(query.get('limit'))
    const around = query.get('around')
    const first = Number(query.get('cursor') ?? query.get('position') ?? around ?? 0)
    const items = Array.from({ length: Math.min(limit, total - first) }, (_, i) => ({ id: first + i }))
    const end = first + items.length
    return Response.json({ items, next_cursor: end < total ? String(end) : null, position: around && first, first_position: first })
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const loaded = (start: number, end: number) =>
  ({ start, items: Array.from({ length: end - start }, (_, i) => ({ id: start + i })) }) as Loaded
const numbers = (first: number, last: number) => Array.from({ length: last - first + 1 }, (_, i) => first + i)

test('groups stop at the first failure', async () => {
  const sent: number[] = []
  const done: number[] = []
  const send = async (group: number[]) => {
    sent.push(group.length)
    if (sent.length === 2) throw new Error('no')
  }
  await expect(inGroups(numbers(1, 1200), send, (count) => done.push(count))).rejects.toThrow('no')
  expect([sent, done]).toEqual([[500, 500], [500]])
  sent.length = done.length = 0
  await inGroups(numbers(1, 200), send, (count) => done.push(count))
  expect([sent, done]).toEqual([[200], [200]])
})

test('all items of a view', async () => {
  serve(1200)
  const progress = vi.fn()
  expect(await allIds('?type=photo', progress, signal)).toEqual(numbers(0, 1199))
  expect(progress.mock.calls).toEqual([[500], [1000], [1200]])
})

test('a range in both directions, also from an item that is not loaded', async () => {
  const fetch = serve(5000)
  expect(await idsBetween('', loaded(10, 200), 20, 15)).toEqual(numbers(15, 20))
  expect(fetch).not.toHaveBeenCalled()
  expect(await idsBetween('', loaded(3000, 3500), 1700, 3010)).toEqual(numbers(1700, 3010))
  expect(await idsBetween('', loaded(10, 200), 1700, 15)).toEqual(numbers(15, 1700))
})
