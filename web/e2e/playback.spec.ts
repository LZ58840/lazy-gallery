import type { Page } from '@playwright/test'
import { expect, expectMoving, isPaused, test, timeOf, video, type Gallery } from './gallery'

async function open(page: Page, gallery: Gallery, fixture: string, query = '') {
  const name = fixture.split('/')[1]!
  gallery.fixture(fixture, `one/${name}`)
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id(name)}${query}`)
}

const showControls = async (page: Page) => {
  await page.mouse.move(300, 300)
  await page.mouse.move(310, 300)
}

async function press(page: Page, name: string) {
  await showControls(page)
  await page.getByRole('button', { name, exact: true }).click()
}

const play = (page: Page) => page.getByRole('button', { name: 'Play', exact: true }).click()

/** The tokens of the sessions that the page opens, in their order. */
function sessionsOf(page: Page): string[] {
  const tokens: string[] = []
  page.on('response', async (answer) => {
    if (answer.request().method() !== 'POST' || !answer.url().endsWith('/playback') || !answer.ok()) return
    tokens.push((await answer.json()).token)
  })
  return tokens
}

/** Moves the seek bar like a user who drops its handle at a part of the video. */
async function dropSeekBar(page: Page, part: number) {
  await showControls(page)
  const { x, y, width, height } = (await page.getByRole('slider', { name: 'Seek' }).boundingBox())!
  await page.mouse.click(x + 8 + (width - 16) * part, y + height / 2)
}

test('direct play creates no job', async ({ page, gallery }) => {
  gallery.fixture('direct/h264_aac.mp4', 'one/clip.mp4')
  await gallery.add('one')
  const media = new Set<string>()
  page.on('request', (request) => /original|playback/.test(request.url()) && media.add(request.url()))
  await page.goto(gallery.url)
  await page.getByRole('link', { name: /clip.mp4, video, 0:10/ }).click()
  await play(page)
  await expectMoving(page, 1)
  await dropSeekBar(page, 0.8)
  await expectMoving(page, 7.5)
  expect([...media]).toEqual([expect.stringMatching(/\/original\?file=\d+$/)])
  expect(gallery.conversions()).toBe(0)
  const { jobs } = await gallery.status()
  expect(jobs.remux ?? jobs.hls).toBeUndefined()
})

test('seek, pause, volume', async ({ page, gallery }) => {
  gallery.photo('one/newer.jpg', '2024-05-01T10:00:00Z')
  gallery.photo('one/older.jpg', '2023-05-01T10:00:00Z')
  await open(page, gallery, 'direct/h264_aac.mp4')
  const pause = page.getByRole('button', { name: 'Pause' })
  const seek = page.getByRole('slider', { name: 'Seek' })
  await play(page)
  await expectMoving(page)
  await expect(page.getByText(/^0:0\d \/ 0:10$/)).toBeVisible()
  await press(page, 'Pause')
  expect(await isPaused(page)).toBe(true)

  await dropSeekBar(page, 0.5)
  await expect.poll(() => timeOf(page)).toBeGreaterThan(4.8)
  expect(await timeOf(page)).toBeLessThan(5.2)
  await expect(seek).toHaveAttribute('aria-valuetext', /0:0[45] of 0:10/)
  // In a control of the player, the arrow keys seek. They do not leave the item.
  const middle = await timeOf(page)
  await seek.focus()
  await page.keyboard.press('ArrowLeft')
  await expect.poll(() => timeOf(page)).toBeLessThan(middle - 4)
  await page.keyboard.press('ArrowRight')
  await expect.poll(() => timeOf(page)).toBeCloseTo(middle, 0)

  const sound = () => video(page).evaluate((node: HTMLVideoElement) => [node.volume, node.muted])
  await page.getByRole('slider', { name: 'Volume' }).focus()
  await page.keyboard.press('ArrowLeft')
  await expect.poll(sound).toEqual([0.95, false])
  await press(page, 'Mute')
  await expect.poll(sound).toEqual([0.95, true])

  // Everywhere else, the arrow keys open the next item. The other keys work on the video.
  await page.getByRole('dialog').focus()
  await page.keyboard.press('m')
  await expect.poll(sound).toEqual([0.95, false])
  await page.keyboard.press('Space')
  await expect(pause).toBeVisible()
  await page.keyboard.press('Space')
  await expect(pause).toHaveCount(0)
  await page.keyboard.press('f')
  await expect(page.getByRole('button', { name: 'Leave full screen' })).toBeVisible()
  await page.keyboard.press('f')
  await expect(page.getByRole('button', { name: 'Full screen' })).toBeVisible()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('dialog', { name: 'older.jpg' })).toBeVisible()
})

test('FLV is remuxed', async ({ page, gallery }) => {
  gallery.ffmpeg('exec "$real" -readrate 3 "$@"') // about 3 seconds
  await open(page, gallery, 'remux/h264_aac.flv')
  expect(await video(page).evaluate((node: HTMLVideoElement) => node.canPlayType('video/x-flv'))).toBe('')
  expect(gallery.conversions()).toBe(0) // only when the user wants to play it
  await play(page)
  const progress = page.getByRole('progressbar', { name: 'Preparing the video' })
  await expect.poll(async () => Number(await progress.getAttribute('value'))).toBeGreaterThan(0.1)
  await expectMoving(page)
  await expect(progress).toHaveCount(0)
  expect(await video(page).evaluate((node: HTMLVideoElement) => node.currentSrc)).toMatch(/\/video\.mp4$/)
  await dropSeekBar(page, 0.7)
  await expectMoving(page, 6.5)
  expect(gallery.conversions()).toBe(1)
})

test('replay starts no job', async ({ page, gallery }) => {
  await open(page, gallery, 'mpeg4/mpeg4_mp3.avi')
  await play(page)
  await expectMoving(page)
  await gallery.idle() // converted to the end
  expect(gallery.conversions()).toBe(1)
  await page.keyboard.press('Escape')
  await page.getByRole('link', { name: /mpeg4_mp3.avi/ }).click()
  await play(page)
  await expectMoving(page)
  await dropSeekBar(page, 0.8)
  await expectMoving(page, 7.5)
  expect(gallery.conversions()).toBe(1)
})

test('seek past converted part', async ({ page, gallery }) => {
  await open(page, gallery, 'mpeg2_long/mpeg2_1080p_10min.mpg')
  await play(page)
  await expectMoving(page)
  await expect(page.getByText(/ \/ 10:00$/)).toBeVisible()
  for (const part of [0.5, 0.9, 0.2]) {
    await dropSeekBar(page, part)
    await expectMoving(page, 600 * part - 1)
    expect(await timeOf(page)).toBeLessThan(600 * part + 5)
  }
  const { jobs } = await gallery.status()
  expect(jobs.hls!.running).toBeLessThanOrEqual(1)
})

test('failure message', async ({ page, gallery }) => {
  gallery.ffmpeg('echo "This file is broken" >&2; exit 1')
  await open(page, gallery, 'mpeg4/mpeg4_mp3.avi')
  await play(page)
  await expect(page.getByRole('alert')).toContainText('The video could not be converted.')
  await expect(page.getByRole('alert')).toContainText('This file is broken')
  await expect(page.getByRole('alert').getByRole('link', { name: 'Download original' })).toBeVisible()
  gallery.ffmpeg()
  await page.getByRole('button', { name: 'Try again' }).click()
  await expectMoving(page)
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('a busy server is a message with a retry', async ({ page, gallery }) => {
  const others = ['edge_frame/odd_size.avi', 'edge_frame/rotated.mov', 'remux/h264_aac.flv']
  for (const fixture of others) gallery.fixture(fixture, `one/${fixture.split('/')[1]}`)
  await open(page, gallery, 'mpeg4/mpeg4_mp3.avi')
  gallery.ffmpeg('sleep 300')
  const tokens: string[] = []
  for (const fixture of others) {
    const id = await gallery.id(fixture.split('/')[1]!)
    const body = { mode: 'hls', start_seconds: 0, prepare: false }
    tokens.push((await gallery.api<{ token: string }>('POST', `/api/items/${id}/playback`, body)).token)
  }
  await play(page)
  await expect(page.getByRole('alert')).toContainText('The server is busy')
  for (const token of tokens) await gallery.api('DELETE', `/api/playback/${token}`)
  gallery.ffmpeg()
  await page.getByRole('button', { name: 'Try again' }).click()
  await expectMoving(page)
})

test.describe('with a small cache', () => {
  test.use({ config: 'cache_limit_gb = 1\ncache_grace_gb = 0\n' })
  test('a video that is too large for the cache names the settings', async ({ page, gallery }) => {
    await open(page, gallery, 'mpeg4/mpeg4_mp3.avi')
    await gallery.sql(`UPDATE items SET probe_json = json_set(probe_json, '$.format.duration', '3600')`)
    await play(page)
    await expect(page.getByRole('alert')).toContainText('cache_limit_gb')
    await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible()
    expect(gallery.conversions()).toBe(0)
  })
})

for (const [kind, fixture] of [
  ['repackaged', 'remux/h264_aac.flv'],
  ['converted', 'mpeg4/mpeg4_mp3.avi'],
] as const) {
  test(`a ${kind} video whose session has expired continues at the same position`, async ({ page, gallery }) => {
    const tokens = sessionsOf(page)
    await open(page, gallery, fixture)
    await play(page)
    await expectMoving(page)
    await gallery.idle()
    await press(page, 'Pause')
    await dropSeekBar(page, 0.6)
    await expect.poll(() => timeOf(page)).toBeGreaterThan(5.5)
    const before = await timeOf(page)
    await gallery.api('DELETE', `/api/playback/${tokens[0]}`)
    // The page asks for the session as soon as it is visible again.
    await page.evaluate(() => void document.dispatchEvent(new Event('visibilitychange')))
    await expect.poll(() => tokens.length).toBe(2)
    await expect.poll(() => timeOf(page), { timeout: 15_000 }).toBeCloseTo(before, 1)
    expect(await isPaused(page)).toBe(true)
    await press(page, 'Play')
    await expectMoving(page, before)
    await expect(page.getByRole('alert')).toHaveCount(0)
  })
}

test('a paused video survives two expired sessions', async ({ page, gallery }) => {
  const tokens = sessionsOf(page)
  await open(page, gallery, 'remux/h264_aac.flv')
  await play(page)
  await expectMoving(page)
  await press(page, 'Pause')
  for (const expired of [0, 1]) {
    await gallery.api('DELETE', `/api/playback/${tokens[expired]}`)
    await page.evaluate(() => void document.dispatchEvent(new Event('visibilitychange')))
    await expect.poll(() => tokens.length).toBe(expired + 2)
    await expect(page.getByRole('slider', { name: 'Seek' })).toBeEnabled()
  }
  await expect(page.getByRole('alert')).toHaveCount(0)
  await press(page, 'Play')
  await expectMoving(page)
})

test('a touch that moves a little shows the controls', async ({ page, gallery }) => {
  await open(page, gallery, 'mpeg2_long/mpeg2_1080p_10min.mpg')
  await play(page)
  await expectMoving(page)
  const player = page.locator('.player')
  await expect(player).toHaveClass(/hidden/, { timeout: 10_000 })
  await video(page).evaluate((node: HTMLElement) => {
    for (const type of ['pointerdown', 'pointermove', 'pointerup']) {
      node.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerType: 'touch' }))
    }
    node.click()
  })
  await expect(player).not.toHaveClass(/hidden/)
})

test('a refresh that fails does not stop the video', async ({ page, gallery }) => {
  await open(page, gallery, 'direct/h264_aac.mp4')
  const id = await gallery.id('h264_aac.mp4')
  await play(page)
  await expectMoving(page)
  await video(page).evaluate((node) => node.setAttribute('data-same', ''))
  let failed = 0
  await page.route(`**/api/items/${id}`, (route) => {
    failed++
    return route.fulfill({ status: 500, json: { error: { code: 'x', message: 'Something broke.' } } })
  })
  await gallery.api('POST', '/api/items/tags', { item_ids: [id], add: ['new'] })
  await page.evaluate(() => void document.dispatchEvent(new Event('visibilitychange')))
  await expect.poll(() => failed).toBeGreaterThan(0)
  await expectMoving(page, await timeOf(page))
  await expect(page.locator('video[data-same]')).toHaveCount(1)
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('the keys of the player do nothing in a dialog', async ({ page, gallery }) => {
  gallery.photo('one/film.mp4', '2024-01-02T12:00:00Z')
  gallery.photo('one/next.jpg')
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id('film.mp4')}`)
  const muted = () => video(page).evaluate((node: HTMLVideoElement) => node.muted)
  await expect(page.getByRole('dialog', { name: 'film.mp4' })).toBeVisible()
  await page.keyboard.press('m')
  await expect.poll(muted).toBe(true)
  await page.keyboard.press('m')
  await expect.poll(muted).toBe(false)
  // Two fast presses, before the video reports the first one.
  await page.evaluate(() => {
    for (const _ of [1, 2]) document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'm', bubbles: true }))
  })
  await page.waitForTimeout(100)
  expect(await muted()).toBe(false)
  await page.getByRole('button', { name: 'Details' }).click()
  await page.getByRole('button', { name: 'Add to album' }).click()
  const dialog = page.getByRole('dialog', { name: 'Add to album' })
  await dialog.getByRole('textbox').click()
  await page.keyboard.type('from me')
  await expect(dialog.getByRole('textbox')).toHaveValue('from me')
  expect(await muted()).toBe(false)
  // After a click on the text of the dialog, no control has the focus.
  await dialog.getByRole('heading').click()
  await page.keyboard.press('m')
  await page.keyboard.press('ArrowRight')
  await page.waitForTimeout(200)
  expect(await muted()).toBe(false)
  expect(await page.evaluate(() => document.fullscreenElement)).toBeNull()
  await expect(dialog).toBeVisible()
  await expect(page.getByRole('dialog', { name: 'next.jpg' })).toHaveCount(0)
})

test('a paused player sends a heartbeat', async ({ page, gallery }) => {
  await open(page, gallery, 'remux/h264_aac.flv')
  await play(page)
  await expectMoving(page)
  await press(page, 'Pause')
  for (let i = 0; i < 2; i++) {
    const answer = await page.waitForResponse(/\/heartbeat$/, { timeout: 20_000 })
    expect(answer.status()).toBe(204)
  }
  expect(await isPaused(page)).toBe(true)
})

test('leaving ends the session and its conversion', async ({ page, gallery }) => {
  const tokens = sessionsOf(page)
  const ended = (token: string) => fetch(`${gallery.url}/api/playback/${token}`).then((answer) => answer.status)
  await open(page, gallery, 'mpeg2_long/mpeg2_1080p_10min.mpg')
  await play(page)
  await expectMoving(page)
  await page.keyboard.press('Escape')
  await expect.poll(() => ended(tokens[0]!)).toBe(404)
  await gallery.idle()
  await page.getByRole('link', { name: /mpeg2/ }).click()
  await play(page)
  await expectMoving(page)
  await page.goto('about:blank')
  await expect.poll(() => ended(tokens[1]!)).toBe(404)
  await gallery.idle()
})

test('a mode that fails gives way to the next one', async ({ page, gallery }) => {
  // The browser says that it can play everything, as some do.
  await page.addInitScript(() => (HTMLMediaElement.prototype.canPlayType = () => 'maybe'))
  await open(page, gallery, 'remux/h264_aac.flv')
  await play(page)
  await expectMoving(page)
  expect(await video(page).evaluate((node: HTMLVideoElement) => node.currentSrc)).toMatch(/\/video\.mp4$/)
})

test('a video without a picture gives way to the next mode at the same position', async ({ page, gallery }) => {
  // Some browsers play only the sound of a file whose picture they do not know.
  await page.addInitScript(() => {
    const { get } = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, 'videoWidth')!
    Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', {
      get(this: HTMLVideoElement) {
        return /original|video\.mp4/.test(this.currentSrc) ? 0 : get!.call(this)
      },
    })
  })
  await open(page, gallery, 'direct/h264_aac.mp4')
  await play(page)
  await expectMoving(page)
  expect(await video(page).evaluate((node: HTMLVideoElement) => node.currentSrc)).toMatch(/^blob:/)
  expect(gallery.conversions()).toBe(2)
})

/** Chromium has its own HLS player and Firefox has none. Then the message must appear. */
async function expectNativeHls(page: Page) {
  const hasOwn = await video(page).evaluate((node: HTMLVideoElement) =>
    Boolean(node.canPlayType('application/vnd.apple.mpegurl')),
  )
  expect(hasOwn).toBe(process.env.LG_BROWSER === 'chromium')
  if (!hasOwn) return expect(page.getByRole('alert')).toContainText('This browser cannot play this video.')
  await expectMoving(page)
  expect(await video(page).evaluate((node: HTMLVideoElement) => node.currentSrc)).toMatch(/index\.m3u8$/)
  await dropSeekBar(page, 0.7)
  await expectMoving(page, 6)
}

test('?native=1 plays HLS without hls.js', async ({ page, gallery }) => {
  await open(page, gallery, 'mpeg4/mpeg4_mp3.avi', '?native=1')
  await play(page)
  await expectNativeHls(page)
})

test('without hls.js the player of the browser takes over', async ({ page, gallery }) => {
  await page.addInitScript(() => {
    MediaSource.prototype.addSourceBuffer = () => {
      throw new DOMException('broken', 'NotSupportedError')
    }
  })
  await open(page, gallery, 'mpeg4/mpeg4_mp3.avi')
  await play(page)
  await expectNativeHls(page)
})
