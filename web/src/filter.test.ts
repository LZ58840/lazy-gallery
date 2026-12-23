import { expect, test } from 'vitest'
import { countActive, readControls, withoutTag, withSort, withTag, withValues } from './filter'

test('controls show the first valid value of each key', () => {
  const controls = readControls('?type=cat&type=video&from=2024-02-30&to=2024-02-29&sort=size&order=asc&missing=2&folder=/x')
  expect(controls).toMatchObject({
    type: 'video',
    folder: null,
    from: null,
    to: '2024-02-29',
    sort: null,
    order: 'asc',
    missing: false,
  })
})

test('a change keeps the other filters, also those without a control', () => {
  const search = '?tag=beach&any=anna&any=ben&type=photo'
  expect(withValues(search, { type: 'video' })).toBe('?tag=beach&any=anna&any=ben&type=video')
  expect(withValues(search, { type: null })).toBe('?tag=beach&any=anna&any=ben')
  expect(withoutTag(search, 'any', 'anna')).toBe('?tag=beach&any=ben&type=photo')
  expect(withValues('?type=photo', { type: null })).toBe('')
})

test('a tag has one of three rules', () => {
  const search = '?type=photo&tag=beach&any=anna'
  expect(readControls(search).tags).toEqual([{ key: 'tag', value: 'beach' }, { key: 'any', value: 'anna' }])
  expect(withTag(search, 'a & b', null, 'tag')).toBe(`${search}&tag=a%20%26%20b`)
  expect(withTag(search, 'beach', 'tag', 'not')).toBe('?type=photo&any=anna&not=beach')
  expect(withTag(search, 'beach', 'tag', null)).toBe('?type=photo&any=anna')
  expect(withTag('?tag=a&not=a', 'a', 'tag', 'not')).toBe('?not=a')
})

test('names survive the way through the address, and a folder stays readable', () => {
  const name = 'Photos/a & b=c + 100% ü#?/<img>'
  const search = withValues('', { folder: name })
  expect(search).toMatch(/^\?folder=Photos\/a%20/)
  expect(readControls(search).folder).toBe(name)
})

test('the default order needs no keys, except in an album', () => {
  expect(withSort('?sort=name&order=asc', 'date', 'desc')).toBe('')
  expect(withSort('', 'date', 'asc')).toBe('?sort=date&order=asc')
  expect(withSort('?album=3', 'date', 'desc')).toBe('?album=3&sort=date&order=desc')
})

test('a date range counts as one filter, and the order as none', () => {
  expect(countActive(readControls('?from=2024-01-01&to=2024-02-01&sort=name'))).toBe(1)
  expect(countActive(readControls('?type=photo&tag=a&not=b&missing=1&album=3'))).toBe(5)
})

test('a repeated tag counts once, as on the server', () => {
  const search = '?tag=beach&tag=beach&any=anna&tag=%20BEACH&not=beach'
  expect(readControls(search).tags).toEqual([
    { key: 'tag', value: 'beach' },
    { key: 'any', value: 'anna' },
    { key: 'not', value: 'beach' },
  ])
  expect(withoutTag(search, 'tag', 'beach')).toBe('?any=anna&not=beach')
  expect(withTag(search, 'Beach', null, 'tag')).toBe(search)
})
