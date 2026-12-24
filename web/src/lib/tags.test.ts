import { expect, test } from 'vitest'
import { suggest } from './tags'

const tags = [
  { name: 'beach', count: 3 },
  { name: 'Anna', count: 9 },
  { name: 'be', count: 1 },
  { name: 'long beach', count: 50 },
]
const names = (...args: Parameters<typeof suggest>) => suggest(...args).map(({ name }) => name)

test('without text, the recent tags come before the common ones', () => {
  expect(names(tags, ['be', 'beach'], ' ', [], true)).toEqual(['be', 'beach', 'long beach', 'Anna'])
  expect(names(tags, [], '', ['ANNA'], true)).toEqual(['long beach', 'beach', 'be'])
})

test('the best match is first, and a new tag is last', () => {
  expect(names(tags, [], 'BE', [], true)).toEqual(['be', 'beach', 'long beach'])
  expect(names(tags, [], 'bea', [], true)).toEqual(['beach', 'long beach', 'bea'])
  expect(suggest(tags, [], ' New ', [], true)).toEqual([{ name: 'New', count: null }])
})

test('a tag that is not allowed is not offered', () => {
  expect(names(tags, [], 'new', [], false)).toEqual([])
  // The item already has it, so it is not a new one either.
  expect(names(tags, [], 'anna', ['Anna'], true)).toEqual([])
})
