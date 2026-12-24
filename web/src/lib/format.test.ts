import { expect, test } from 'vitest'
import { formatBytes, formatDuration, formatMonth, plural } from './format'

test('texts for people', () => {
  expect(formatDuration(9_600)).toBe('0:10')
  expect(formatDuration(3_725_000)).toBe('1:02:05')
  expect(formatBytes(1)).toBe('1 byte')
  expect(formatBytes(2_340_000)).toBe('2.3 MB')
  expect(formatBytes(56_000)).toBe('56 kB')
  expect(formatMonth('2021-06-30T23:59:59')).toBe('Jun 2021')
  expect(plural(1, 'item')).toBe('1 item')
  expect(plural(1200, 'item')).toBe('1,200 items')
})
