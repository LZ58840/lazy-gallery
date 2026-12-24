import { writeFileSync } from 'node:fs'
import { join } from 'node:path'
import type { Page } from '@playwright/test'
import { expect, expectMoving, isPaused, test, timeOf, video } from './gallery'

interface Slide {
  name: string
  at: number
}

/** Records each item that the show puts on the screen, and each video that ends. */
test.beforeEach(({ page }) =>
  page.addInitScript(() => {
    const own = window as unknown as { slides: { name: string; at: number }[]; ends: { name: string; at: number }[] }
    own.slides = []
    own.ends = []
    new MutationObserver(() => {
      const photo = [...document.querySelectorAll<HTMLImageElement>('.stage img')].at(-1)
      const film = document.querySelector('.stage video:not(.off)')
      const name = photo ? photo.classList.contains('ready') && photo.alt : film?.getAttribute('aria-label')
      if (name && location.pathname === '/play' && own.slides.at(-1)?.name !== name) {
        own.slides.push({ name, at: performance.now() })
      }
    }).observe(document, { subtree: true, childList: true, attributes: true })
    addEventListener(
      'ended',
      ({ target }) => {
        const film = target as HTMLVideoElement
        own.ends.push({ name: film.getAttribute('aria-label')!, at: film.currentTime })
      },
      true,
    )
  }),
)

const slides = (page: Page) => page.evaluate(() => (window as unknown as { slides: Slide[] }).slides)
const names = async (page: Page) => (await slides(page)).map(({ name }) => name)
const ends = (page: Page) => page.evaluate(() => (window as unknown as { ends: Slide[] }).ends)
const end = (page: Page) => page.getByRole('heading', { name: 'End of the slideshow' })
const show = (page: Page) => page.getByRole('dialog', { name: 'Slideshow' })

test('album, saved query, filter', async ({ page, gallery }) => {
  for (const [name, day] of [['a', 4], ['b', 3], ['c', 2], ['d', 1]] as const) {
    gallery.photo(`one/${name}.jpg`, `2024-01-0${day}T12:00:00Z`)
  }
  await gallery.add('one')
  const item_ids = [await gallery.id('d.jpg'), await gallery.id('a.jpg')]
  const album = (body: object) => gallery.api<{ id: number }>('POST', '/api/albums', body)
  const manual = await album({ name: 'Best', kind: 'manual', item_ids })
  const saved = await album({ name: 'Two days', kind: 'query', query: 'from=2024-01-02&to=2024-01-03&sort=name&order=desc' })
  for (const [query, expected] of [
    [`album=${manual.id}`, ['a.jpg', 'd.jpg']],
    [`album=${saved.id}`, ['c.jpg', 'b.jpg']],
    ['from=2024-01-03&sort=name&order=asc', ['a.jpg', 'b.jpg']],
  ] as const) {
    await page.goto(`${gallery.url}/?${query}`)
    await page.getByRole('button', { name: 'Start slideshow' }).click()
    await expect(page).toHaveURL(`${gallery.url}/play?${query}`)
    const field = page.getByRole('spinbutton', { name: 'Seconds per photo' })
    await expect(field).toHaveValue('5')
    await field.fill('1')
    await field.press('Enter')
    await expect(page).toHaveURL(`${gallery.url}/play?${query}&seconds=1`)
    await expect(end(page)).toBeVisible({ timeout: 20_000 })
    expect(await names(page)).toEqual(expected)
  }
})

test.describe('with 2 seconds in config.toml', () => {
  test.use({ config: 'slideshow_seconds = 2\n' })
  test('photo time', async ({ page, gallery }) => {
    gallery.photos('one', 4)
    await gallery.add('one')
    await page.goto(`${gallery.url}/play`)
    await expect(page.getByRole('spinbutton', { name: 'Seconds per photo' })).toHaveValue('2')
    await expect(end(page)).toBeVisible({ timeout: 30_000 })
    const shown = await slides(page)
    expect(shown.map(({ name }) => name)).toEqual(['0000.jpg', '0001.jpg', '0002.jpg', '0003.jpg'])
    // The status, and with it the setting, can arrive after the first photo.
    for (let i = 2; i < 4; i++) {
      const seconds = (shown[i]!.at - shown[i - 1]!.at) / 1000
      expect(seconds).toBeGreaterThan(1.9)
      expect(seconds).toBeLessThan(4)
    }
  })
})

test('video plays to end with conversion', async ({ page, gallery }) => {
  test.setTimeout(150_000)
  gallery.photo('one/first.jpg', '2024-01-09T12:00:00Z')
  gallery.fixture('mpeg4/mpeg4_mp3.avi', 'one/converted.avi', '2024-01-08T12:00:00Z')
  gallery.fixture('remux/h264_aac.flv', 'one/copied.flv', '2024-01-07T12:00:00Z')
  gallery.fixture('direct/h264_aac.mp4', 'one/direct.mp4', '2024-01-06T12:00:00Z')
  gallery.photo('one/last.jpg', '2024-01-05T12:00:00Z')
  await gallery.add('one')
  const sent: string[] = []
  page.on('request', (request) => {
    if (request.method() !== 'POST') return
    if (request.url().endsWith('/playback')) sent.push(`prepare ${request.postDataJSON().prepare}`)
    if (request.url().endsWith('/activate')) sent.push('activate')
  })
  await page.goto(gallery.url)
  await page.getByRole('button', { name: 'Start slideshow' }).click()
  await video(page).evaluate((node) => (node.dataset.same = 'yes'))
  await expect(end(page)).toBeVisible({ timeout: 120_000 })
  expect(await names(page)).toEqual(['first.jpg', 'converted.avi', 'copied.flv', 'direct.mp4', 'last.jpg'])
  const ended = await ends(page)
  expect(ended.map(({ name }) => name)).toEqual(['converted.avi', 'copied.flv', 'direct.mp4'])
  for (const { at } of ended) expect(at).toBeGreaterThan(9.8)
  expect(await video(page).evaluate((node) => node.dataset.same)).toBe('yes')
  // Each conversion began while the item before it was on the screen, and only once.
  expect(sent.sort()).toEqual(['activate', 'activate', 'prepare true', 'prepare true'])
  expect(gallery.conversions()).toBe(2)
  await gallery.idle()
})

test('slow remux is not skipped', async ({ page, gallery }) => {
  test.setTimeout(150_000)
  const go = join(gallery.root, 'go')
  gallery.ffmpeg(`until [ -e ${go} ]; do sleep 0.1; done`)
  gallery.fixture('remux/h264_aac.flv', 'one/slow.flv', '2024-01-08T12:00:00Z')
  gallery.photo('one/last.jpg', '2024-01-05T12:00:00Z')
  await gallery.add('one')
  await page.goto(gallery.url)
  await page.getByRole('button', { name: 'Start slideshow' }).click()
  await expect(page.getByRole('progressbar', { name: 'Preparing the video' })).toBeVisible()
  await page.waitForTimeout(35_000)
  expect(await names(page)).toEqual(['slow.flv'])
  expect(await timeOf(page)).toBe(0)
  writeFileSync(go, '')
  await expectMoving(page)
  await expect(end(page)).toBeVisible({ timeout: 40_000 })
  expect(await names(page)).toEqual(['slow.flv', 'last.jpg'])
  expect((await ends(page))[0]!.at).toBeGreaterThan(9.8)
  await expect(page.getByText(/skipped/i)).toHaveCount(0)
})

test('skip broken item', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg', '2024-01-05T12:00:00Z')
  gallery.photo('one/b.jpg', '2024-01-04T12:00:00Z', Buffer.from('This is not a photo.'))
  gallery.fixture('mpeg4/mpeg4_mp3.avi', 'one/c.avi', '2024-01-03T12:00:00Z')
  gallery.photo('one/d.jpg', '2024-01-02T12:00:00Z')
  await gallery.add('one')
  gallery.ffmpeg('exit 1')
  await page.goto(`${gallery.url}/play?seconds=3`)
  await expect(page.getByRole('status').getByText(/Skipped b\.jpg/)).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole('status').getByText(/Skipped c\.avi\. The video could not be converted/)).toBeVisible()
  await expect(end(page)).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('2 items were skipped: b.jpg, c.avi')).toBeVisible()
  expect((await names(page)).filter((name) => name !== 'c.avi')).toEqual(['a.jpg', 'd.jpg'])
})

test.describe('with a stall limit of 2 seconds', () => {
  test.use({ config: 'stall_seconds = 2\n' })
  test('a conversion that stalls is skipped', async ({ page, gallery }) => {
    gallery.fixture('remux/h264_aac.flv', 'one/stalls.flv', '2024-01-08T12:00:00Z')
    gallery.photo('one/last.jpg', '2024-01-05T12:00:00Z')
    await gallery.add('one')
    gallery.ffmpeg('sleep 300')
    await page.goto(`${gallery.url}/play`)
    await expect(page.getByRole('img', { name: 'last.jpg' })).toBeVisible({ timeout: 20_000 })
    await expect(page.getByRole('status').getByText(/Skipped stalls\.flv.*no progress/)).toBeVisible()
  })
})

test('a server that is busy for 10 seconds does not skip the video', async ({ page, gallery }) => {
  const others = ['edge_frame/odd_size.avi', 'edge_frame/rotated.mov', 'remux/h264_aac.flv']
  for (const fixture of others) gallery.fixture(fixture, `busy/${fixture.split('/')[1]}`)
  gallery.fixture('mpeg4/mpeg4_mp3.avi', 'one/wanted.avi')
  await gallery.add('busy')
  await gallery.add('one')
  gallery.ffmpeg('sleep 300')
  const tokens: string[] = []
  for (const fixture of others) {
    const id = await gallery.id(fixture.split('/')[1]!)
    const body = { mode: 'hls', start_seconds: 0, prepare: false }
    tokens.push((await gallery.api<{ token: string }>('POST', `/api/items/${id}/playback`, body)).token)
  }
  await page.goto(`${gallery.url}/?folder=one`)
  await page.getByRole('button', { name: 'Start slideshow' }).click()
  await expect(page.getByRole('status')).toContainText('The server is busy')
  await page.waitForTimeout(10_000)
  await expect(page.getByRole('status')).toContainText('The server is busy')
  gallery.ffmpeg()
  for (const token of tokens) await gallery.api('DELETE', `/api/playback/${token}`)
  await expectMoving(page)
  await expect(page.getByText(/busy|skipped/i)).toHaveCount(0)
})

test('pause', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg', '2024-01-05T12:00:00Z')
  gallery.fixture('direct/h264_aac.mp4', 'one/b.mp4', '2024-01-04T12:00:00Z')
  gallery.photo('one/c.jpg', '2024-01-03T12:00:00Z')
  await gallery.add('one')
  await page.goto(gallery.url)
  await page.getByRole('button', { name: 'Start slideshow' }).click()
  await expect(page.getByRole('img', { name: 'a.jpg' })).toBeVisible()
  await page.keyboard.press('Space')
  await page.waitForTimeout(6000) // longer than the time of a photo
  expect(await names(page)).toEqual(['a.jpg'])
  await expect(page.getByRole('button', { name: 'Continue' })).toBeVisible()
  // The show stays paused at the next item.
  await page.keyboard.press('ArrowRight')
  await expect.poll(() => names(page)).toEqual(['a.jpg', 'b.mp4'])
  expect(await isPaused(page)).toBe(true)
  await page.getByRole('button', { name: 'Continue' }).click()
  await expectMoving(page)
  await page.getByRole('button', { name: 'Pause' }).click()
  const time = await timeOf(page)
  await page.waitForTimeout(1000)
  expect(await timeOf(page)).toBeCloseTo(time, 1)
  await page.getByRole('button', { name: 'Previous' }).click()
  await expect(page.getByRole('img', { name: 'a.jpg' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Previous' })).toBeDisabled()
})

test('leave', async ({ page, gallery }) => {
  gallery.photos('one', 5)
  gallery.fixture('mpeg4/mpeg4_mp3.avi', 'one/video.avi', '2020-01-01T12:00:00Z')
  await gallery.add('one')
  // From the viewer, the show begins at its item. It ends at the item that is shown then.
  await page.goto(`${gallery.url}/?sort=date&order=desc`)
  await page.getByRole('link', { name: '0002.jpg,' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Start slideshow' }).click()
  await expect(page).toHaveURL(new RegExp(`/play\\?sort=date&order=desc&at=${await gallery.id('0002.jpg')}$`))
  await expect(page.getByText('3 of 6')).toBeVisible()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('img', { name: '0003.jpg' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog', { name: '0003.jpg' })).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/item/${await gallery.id('0003.jpg')}\\?sort=date&order=desc$`))
  await page.keyboard.press('Escape')
  await expect(page).toHaveURL(`${gallery.url}/?sort=date&order=desc`)
  await expect(page.getByRole('dialog')).toHaveCount(0)

  // The end of the show also ends the conversion that it has prepared.
  gallery.ffmpeg('sleep 300')
  await page.goto(`${gallery.url}/play?at=${await gallery.id('0004.jpg')}`)
  await expect.poll(() => gallery.conversions()).toBe(1)
  await page.getByRole('button', { name: 'Leave the slideshow' }).click()
  await expect(page.getByRole('dialog', { name: '0004.jpg' })).toBeVisible()
  await gallery.idle()
})

test('refused sound waits for a tap', async ({ page, gallery }) => {
  // Like a browser that lets a page play with sound only after a click.
  await page.addInitScript(() => {
    const play = HTMLMediaElement.prototype.play
    let clicked = false
    addEventListener('click', () => (clicked = true), true)
    HTMLMediaElement.prototype.play = function () {
      return clicked ? play.call(this) : Promise.reject(new DOMException('No click.', 'NotAllowedError'))
    }
  })
  gallery.fixture('direct/h264_aac.mp4', 'one/a.mp4', '2024-01-05T12:00:00Z')
  gallery.photo('one/b.jpg', '2024-01-04T12:00:00Z')
  await gallery.add('one')
  await page.goto(`${gallery.url}/play`)
  const button = page.getByRole('button', { name: 'Tap to continue with sound' })
  await expect(button).toBeVisible()
  await page.waitForTimeout(2000)
  expect(await names(page)).toEqual(['a.mp4'])
  await button.click()
  await expectMoving(page)
  await expect(button).toHaveCount(0)
})

test('refused sound waits for a tap, also with a managed media source', async ({ page, gallery }) => {
  // As in WebKit on a phone: hls.js then uses a <source> element instead of the attribute.
  await page.addInitScript(() => {
    const Own = MediaSource
    Object.assign(window, { ManagedMediaSource: class extends Own {}, MediaSource: undefined })
    const play = HTMLMediaElement.prototype.play
    let clicked = false
    addEventListener('click', () => (clicked = true), true)
    HTMLMediaElement.prototype.play = function () {
      return clicked ? play.call(this) : Promise.reject(new DOMException('No click.', 'NotAllowedError'))
    }
  })
  gallery.fixture('mpeg4/mpeg4_mp3.avi', 'one/a.avi')
  await gallery.add('one')
  await page.goto(`${gallery.url}/play`)
  const button = page.getByRole('button', { name: 'Tap to continue with sound' })
  await expect(button).toBeVisible({ timeout: 15_000 })
  await expect(video(page).locator('source')).toHaveCount(1)
  await button.click()
  await expectMoving(page)
})

test('hidden controls come back for a key and a touch', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(`${gallery.url}/play?seconds=60`)
  const pause = page.getByRole('button', { name: 'Pause' })
  const opacity = () => pause.evaluate((node) => getComputedStyle(node.parentElement!).opacity)
  await expect.poll(opacity).toBe('0')
  await page.keyboard.press('Tab')
  await expect.poll(opacity).toBe('1')
  await page.waitForTimeout(3500)
  expect(await opacity()).toBe('1') // while a control has the focus
  await show(page).focus()
  await expect.poll(opacity).toBe('0')
  await page.locator('.stage').evaluate((node) => {
    node.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch' }))
    ;(node as HTMLElement).click()
  })
  await expect.poll(opacity).toBe('1')
})

test('a wrong address still gives a show', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(`${gallery.url}/play?seconds=99999&at=777`)
  await expect(page.getByRole('img', { name: '0000.jpg' })).toBeVisible()
  await expect(page.getByRole('spinbutton', { name: 'Seconds per photo' })).toHaveValue('5')
  await page.goto(`${gallery.url}/play?tag=nothing`)
  await expect(page.getByRole('heading', { name: 'Nothing to show' })).toBeVisible()
  await page.getByRole('button', { name: 'Close', exact: true }).click()
  await expect(page).toHaveURL(`${gallery.url}/?tag=nothing`)
})

test.describe('with touch', () => {
  test.use({ hasTouch: true })
  test('a tap on the picture after a tap on a button shows the controls', async ({ page, gallery }) => {
    gallery.photos('one', 2)
    await gallery.add('one')
    await page.goto(`${gallery.url}/play?seconds=60`)
    const footer = show(page).locator('footer')
    const opacity = () => footer.evaluate((node) => getComputedStyle(node).opacity)
    await page.getByRole('button', { name: 'Pause' }).tap()
    await page.getByRole('button', { name: 'Continue' }).tap()
    await expect.poll(opacity).toBe('0')
    const { width, height } = page.viewportSize()!
    await page.touchscreen.tap(width / 2, height / 2)
    await expect.poll(opacity).toBe('1')
    await page.touchscreen.tap(width / 2, height / 2)
    await expect.poll(opacity, { timeout: 1500 }).toBe('0')
  })
})
