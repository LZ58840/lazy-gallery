import { expect, test } from 'vitest'
import { modesFor } from './playback'

const H264 = 'video/mp4; codecs="avc1.64001F, mp4a.40.2"'
const FLV = 'video/x-flv; codecs="avc1.64001F, mp4a.40.2"'
const HEVC = 'video/mp4; codecs="hvc1.2.4.L153.B0"'
const canPlay = (type: string) => (type.includes('avc1') && type.startsWith('video/mp4') ? 'maybe' : '')
const item = (original_type: string | null, remux_type: string | null) => ({
  playback: { original_type, remux_type, duration_ms: 1000 },
})

test('the first mode is the cheapest one that the browser can play', () => {
  expect(modesFor(item(H264, H264), canPlay)).toEqual(['direct', 'remux', 'hls'])
  expect(modesFor(item(FLV, H264), canPlay)).toEqual(['remux', 'hls'])
  expect(modesFor(item(null, H264), canPlay)).toEqual(['remux', 'hls'])
  expect(modesFor(item(HEVC, HEVC), canPlay)).toEqual(['hls'])
  expect(modesFor(item(null, null), canPlay)).toEqual(['hls'])
})

test('a file that the server has not read yet is tried as it is', () => {
  expect(modesFor({ playback: null }, canPlay)).toEqual(['direct', 'hls'])
})
