// The arithmetic of the virtual grid: which cells are visible, and which page to load next.
import type { ItemCard, ItemPage, Order, SortKey } from '../api'

export const GAP = 2
export const MAX_CELLS = 480

export interface Layout {
  columns: number
  /** Width and height of a cell. */
  size: number
  /** Height of a row with its gap. */
  row: number
}

export function layoutFor(width: number): Layout {
  // About 3 columns on a phone, 6 on an upright tablet and 9 on a laptop. Very wide windows get larger cells.
  const wanted = width < 600 ? 118 : width < 2000 ? 156 : width / 13
  const columns = Math.max(3, Math.floor((width + GAP) / (wanted + GAP)))
  const size = Math.max(1, (width - GAP * (columns - 1)) / columns)
  return { columns, size, row: size + GAP }
}

/** First index, and the index after the last one. */
export interface Range {
  first: number
  end: number
}

/** The cells to render. `top` is the position of the upper edge of the window inside the grid. */
export function cellsIn(layout: Layout, top: number, height: number, total: number): Range {
  const rows = Math.ceil(total / layout.columns)
  const firstRow = Math.min(Math.max(0, Math.floor(top / layout.row)), Math.max(0, rows - 1))
  const endRow = Math.min(rows, Math.max(firstRow + 1, Math.ceil((top + height) / layout.row)))
  const spare = Math.floor(MAX_CELLS / layout.columns) - (endRow - firstRow)
  const extra = Math.max(0, Math.min(3, Math.floor(spare / 2)))
  const from = Math.max(0, firstRow - extra)
  const to = Math.min(rows, endRow + extra, from + Math.floor(MAX_CELLS / layout.columns))
  return { first: from * layout.columns, end: Math.min(total, to * layout.columns) }
}

/** The part of the view that is loaded, without gaps. */
export interface Loaded {
  start: number
  items: ItemCard[]
  prev: string | null
  next: string | null
  total: number
  sort: SortKey
  order: Order
}

export function loadedFrom(page: ItemPage, start: number, total = 0): Loaded {
  const { items, prev_cursor: prev, next_cursor: next, sort, order } = page
  return settle({ start: prev === null ? 0 : start, items, prev, next, total, sort, order })
}

/** An open end counts as at least one more item. */
function settle(loaded: Loaded): Loaded {
  const end = loaded.start + loaded.items.length
  return { ...loaded, total: loaded.next === null ? end : Math.max(loaded.total, end + 1) }
}

export const withTotal = (loaded: Loaded, total: number): Loaded => settle({ ...loaded, total })

const unknownItems = (loaded: Loaded, page: ItemPage) => {
  const known = new Set(loaded.items.map((item) => item.id))
  return page.items.filter((item) => !known.has(item.id))
}

export function append(loaded: Loaded, page: ItemPage): Loaded {
  return settle({ ...loaded, items: [...loaded.items, ...unknownItems(loaded, page)], next: page.next_cursor })
}

/**
 * Adds the page before the loaded part. If items were added or removed there since the count,
 * the positions of all loaded items change by `shift`.
 */
export function prepend(loaded: Loaded, page: ItemPage): { loaded: Loaded; shift: number } {
  const added = unknownItems(loaded, page)
  const start = loaded.start - added.length
  const right = page.prev_cursor === null ? 0 : Math.max(1, start)
  const shift = right - start
  return {
    loaded: settle({
      ...loaded,
      start: right,
      items: [...added, ...loaded.items],
      prev: page.prev_cursor,
      total: loaded.total + shift,
    }),
    shift,
  }
}

export type Step = 'previous' | 'next' | 'start' | 'end'

/** Farther than this from the loaded part, it can be shorter to begin again from an end of the view. */
const JUMP = 1000

/** The page to load so that the wanted cells are there. Null: all of them are loaded. */
export function nextStep(loaded: Loaded, wanted: Range): Step | null {
  const end = loaded.start + loaded.items.length
  const before = loaded.prev !== null && wanted.first < loaded.start
  const after = loaded.next !== null && wanted.end > end
  if (!before && !after) return null
  const distance = before ? loaded.start - wanted.end : wanted.first - end
  // shortcut: the API finds a page only by an item, so a jump to the middle of a large view loads
  // all pages from the nearest end. Add a position to GET /api/items if that is too slow.
  if (distance > JUMP) {
    if (before && wanted.first < distance) return 'start'
    if (after && loaded.total - wanted.end < distance) return 'end'
  }
  return before ? 'previous' : 'next'
}
