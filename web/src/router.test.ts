import { expect, test } from 'vitest'
import { itemHref, parseRoute } from './router'

test.each([
  ['/', 'grid'],
  ['/item/12', 'viewer'],
  ['/item/12/', 'viewer'],
  ['/item/x', 'unknown'],
  ['/item/12/x', 'unknown'],
  ['/albums', 'albums'],
  ['/folders', 'folders'],
  ['/folders/', 'folders'],
  ['/status', 'status'],
  ['/nothing', 'unknown'],
])('%s opens %s', (path, view) => {
  expect(parseRoute(path, '').view).toBe(view)
})

test('an item keeps the querystring of its view', () => {
  const [path, search] = itemHref(12, '?type=video').split(/(?=\?)/)
  expect(parseRoute(path!, search!)).toMatchObject({ view: 'viewer', id: 12, search: '?type=video' })
})

test('a history entry of another program gives an empty state', () => {
  expect(parseRoute('/', '', 'text').state).toEqual({})
  expect(parseRoute('/', '', { around: 4 }).state).toEqual({ around: 4 })
})
