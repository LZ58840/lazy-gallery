import { expect, test } from './gallery'

test('direct play creates no job', async ({ page, gallery }) => {
  gallery.fixture('direct/h264_aac.mp4', 'one/clip.mp4')
  await gallery.add('one')
  const sources = new Set<string>()
  page.on('request', (request) => request.url().includes('/original') && sources.add(request.url()))
  await page.goto(gallery.url)
  await page.getByRole('link', { name: /clip.mp4, video, 0:10/ }).click()
  const video = page.locator('video')
  await video.evaluate((node: HTMLVideoElement) => {
    node.muted = true
    return node.play()
  })
  await expect.poll(() => video.evaluate((node: HTMLVideoElement) => node.currentTime)).toBeGreaterThan(1)
  // Seek to a part that is not loaded in order.
  await video.evaluate((node: HTMLVideoElement) => void (node.currentTime = 8))
  await expect.poll(() => video.evaluate((node: HTMLVideoElement) => node.currentTime)).toBeGreaterThan(8.2)
  expect([...sources]).toEqual([expect.stringMatching(/\/original\?file=\d+$/)])
  const { jobs } = await gallery.status()
  expect(Object.values(jobs).every((job) => job.queued + job.running === 0)).toBe(true)
})
