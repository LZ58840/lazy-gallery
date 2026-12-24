import { expect } from '@playwright/test'
import { test } from './static'

test('Media Source Extensions accept H.264 and AAC', async ({ page, site }) => {
  await page.goto(site)
  const type = 'video/mp4; codecs="avc1.64001f, mp4a.40.2"'
  expect(await page.evaluate((type) => MediaSource.isTypeSupported(type), type)).toBe(true)
})

test('an H.264 and AAC file plays past 1 second', async ({ page, site }) => {
  await page.goto(site)
  const result = await page.evaluate(async (source) => {
    const video = document.createElement('video')
    video.muted = true
    video.src = source
    document.body.append(video)
    await video.play()
    await new Promise<void>((done, failed) => {
      video.onerror = () => failed(new Error(video.error?.message))
      video.ontimeupdate = () => video.currentTime > 1 && done()
    })
    // Each browser has its own way to report that it decodes the sound.
    const own = video as unknown as { webkitAudioDecodedByteCount?: number; mozHasAudio?: boolean }
    return {
      time: video.currentTime,
      width: video.videoWidth,
      frames: video.getVideoPlaybackQuality().totalVideoFrames,
      sound: Boolean(own.webkitAudioDecodedByteCount ?? own.mozHasAudio),
    }
  }, `${site}/fixtures/direct/h264_aac.mp4`)
  console.log(JSON.stringify(result))
  expect(result.time).toBeGreaterThan(1)
  expect(result.width).toBe(1280)
  expect(result.frames).toBeGreaterThan(10)
  expect(result.sound).toBe(true)
})
