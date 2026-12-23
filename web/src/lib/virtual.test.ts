import { expect, test } from 'vitest'
import type { ItemCard, ItemPage } from '../api'
import { append, cellsIn, layoutFor, loadedFrom, MAX_CELLS, nextStep, prepend, withTotal } from './virtual'

const card = (id: number): ItemCard => ({
  id,
  revision: 1,
  media_type: 'photo',
  name: `${id}.jpg`,
  taken_at: '2024-01-01T00:00:00',
  width: null,
  height: null,
  duration_ms: null,
  copies: 1,
  error: null,
  missing: false,
})

/** A page with the items first..end-1 of a view with `total` items. */
function page(first: number, end: number, total: number): ItemPage {
  return {
    items: Array.from({ length: end - first }, (_, i) => card(first + i)),
    prev_cursor: first > 0 ? `before ${first}` : null,
    next_cursor: end < total ? `after ${end}` : null,
    ignored: [],
    notices: [],
    sort: 'date',
    order: 'desc',
  }
}

test('cells fill the width', () => {
  for (const width of [320, 384, 1024, 1366, 1440, 2560, 3840]) {
    const { columns, size } = layoutFor(width)
    expect(columns * size + (columns - 1) * 2).toBeCloseTo(width)
  }
  expect(layoutFor(384).columns).toBe(3)
})

test('there are never more than 500 cells, and they cover the window', () => {
  for (const [width, height] of [[384, 824], [1366, 1024], [3840, 2160], [2160, 3840], [7680, 4320]] as const) {
    const layout = layoutFor(width)
    for (const top of [-60, 0, 5000.5, 1e7]) {
      const { first, end } = cellsIn(layout, top, height, 100_000)
      expect(end - first).toBeLessThanOrEqual(MAX_CELLS)
      expect(first % layout.columns).toBe(0)
      if (top < 1e6) {
        expect((first / layout.columns) * layout.row).toBeLessThanOrEqual(Math.max(0, top))
        expect((end / layout.columns) * layout.row).toBeGreaterThanOrEqual(top + height)
      }
    }
  }
})

test('cells of a short or empty view stay inside it', () => {
  const layout = layoutFor(384)
  expect(cellsIn(layout, 0, 800, 0)).toEqual({ first: 0, end: 0 })
  expect(cellsIn(layout, 0, 800, 4)).toEqual({ first: 0, end: 4 })
  expect(cellsIn(layout, 9999, 800, 4).end).toBe(4)
})

test('the total follows the count, but the end of the pages is certain', () => {
  let loaded = loadedFrom(page(0, 200, 450), 0)
  expect(loaded.total).toBe(201)
  loaded = withTotal(loaded, 450)
  expect(loaded.total).toBe(450)
  loaded = append(append(loaded, page(200, 400, 440)), page(400, 440, 440))
  expect(loaded.total).toBe(440)
  expect(loaded.items.map((item) => item.id)).toEqual(Array.from({ length: 440 }, (_, i) => i))
})

test('an item that moved into the next page is not shown twice', () => {
  const loaded = append(loadedFrom(page(0, 10, 30), 0), page(8, 20, 30))
  expect(loaded.items).toHaveLength(20)
})

test('pages before the loaded part keep the positions', () => {
  const loaded = withTotal(loadedFrom(page(300, 500, 900), 300), 900)
  const first = prepend(loaded, page(100, 300, 900))
  expect(first).toMatchObject({ shift: 0, loaded: { start: 100, total: 900 } })
  expect(prepend(first.loaded, page(0, 100, 900))).toMatchObject({ shift: 0, loaded: { start: 0 } })
})

test('items that were added before the loaded part move it', () => {
  const loaded = withTotal(loadedFrom(page(50, 100, 200), 48), 198)
  const result = prepend(loaded, page(0, 50, 200))
  expect(result.shift).toBe(2)
  expect(result.loaded).toMatchObject({ start: 0, total: 200 })
})

test('pages are chosen in both directions', () => {
  const loaded = withTotal(loadedFrom(page(300, 500, 900), 300), 900)
  expect(nextStep(loaded, { first: 320, end: 480 })).toBeNull()
  expect(nextStep(loaded, { first: 280, end: 440 })).toBe('previous')
  expect(nextStep(loaded, { first: 400, end: 520 })).toBe('next')
})

test('a far jump does not load the pages between', () => {
  const start = withTotal(loadedFrom(page(0, 200, 100_000), 0), 100_000)
  expect(nextStep(start, { first: 99_900, end: 100_000 })).toBe('jump')
  expect(nextStep(start, { first: 30_000, end: 30_100 })).toBe('jump')
  expect(nextStep(start, { first: 600, end: 700 })).toBe('next')
  const end = withTotal(loadedFrom(page(99_800, 100_000, 100_000), 99_800), 100_000)
  expect(nextStep(end, { first: 0, end: 100 })).toBe('jump')
  expect(nextStep(end, { first: 99_300, end: 99_400 })).toBe('previous')
})
