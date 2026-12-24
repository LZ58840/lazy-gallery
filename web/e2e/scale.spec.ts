// The gate //bench:scale: 100,000 items, a network with 50 Mbit/s and 5 ms, and a CPU that is 4 times slower.
import { execFileSync } from 'node:child_process'
import { test as base, expect, type Page } from '@playwright/test'
import type { ItemPage } from '../src/api'
import { expectPlace, Gallery, placeOf, scrollPage, tiles, visibleNames } from './gallery'

const LIMIT_MS = 1000

const test = base.extend<{ slow: Page }, { gallery: Gallery }>({
  gallery: [
    async ({}, use) => {
      const gallery = new Gallery()
      try {
        execFileSync('cp', ['-r', '--no-dereference', '--no-preserve=mode', process.env.LG_SEED!, gallery.home])
        await gallery.start()
        await gallery.idle()
        await use(gallery)
      } finally {
        await gallery.stop()
      }
    },
    { scope: 'worker', timeout: 300_000 },
  ],
  slow: async ({ page }, use) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    page.setDefaultTimeout(20_000)
    const session = await page.context().newCDPSession(page)
    await session.send('Network.enable')
    const speed = (50 * 1_000_000) / 8
    await session.send('Network.emulateNetworkConditions', {
      offline: false,
      latency: 5,
      downloadThroughput: speed,
      uploadThroughput: speed,
    })
    await session.send('Network.setCacheDisabled', { cacheDisabled: true })
    await session.send('Emulation.setCPUThrottlingRate', { rate: 4 })
    await use(page)
  },
})

const countPages = (page: Page) => {
  const pages: string[] = []
  page.on('request', (request) => /\/api\/items\?/.test(request.url()) && pages.push(request.url()))
  return pages
}

/** All thumbnails in the window are there. */
const settle = (page: Page) =>
  expect
    .poll(
      () =>
        page.evaluate(() => {
          const near = [...document.querySelectorAll('.cells > *')].filter((cell) => {
            const { top, bottom } = cell.getBoundingClientRect()
            return bottom > 0 && top < innerHeight
          })
          return near.length > 0 && near.every((cell) => cell.querySelector('img.ready'))
        }),
      { timeout: 30_000 },
    )
    .toBe(true)

test('20 filter changes show the first new thumbnail within a second', async ({ slow: page, gallery }) => {
  test.setTimeout(300_000)
  await page.addInitScript(() => {
    const state = { start: 0, painted: 0 }
    Object.assign(window, { timing: state })
    const begin = () => Object.assign(state, { start: performance.now(), painted: 0 })
    addEventListener('click', begin, true)
    addEventListener('change', begin, true)
    // Before each change all images of the window are loaded, so the next one belongs to the new view.
    document.addEventListener(
      'load',
      ({ target }) => {
        if (!(target instanceof HTMLImageElement) || !target.closest('.cells') || state.painted) return
        // The frame with the image is painted before the task after its animation frame.
        requestAnimationFrame(() => setTimeout(() => (state.painted ||= performance.now())))
      },
      true,
    )
  })
  await page.goto(gallery.url)
  await settle(page)

  const dialog = page.getByRole('dialog')
  const type = (name: string) => () => page.getByText(name, { exact: true }).click()
  const open = (name: string | RegExp) => page.getByRole('button', { name }).click()
  const row = (name: string | RegExp) => () => dialog.getByRole('button', { name }).click()
  const find = async (name: string) => {
    await dialog.getByRole('combobox').fill(name)
    await expect(dialog.getByRole('option').first()).toContainText(name)
  }
  const pick = () => dialog.getByRole('option').first().click()
  const rule = (tag: string, label: string) => () =>
    dialog.getByRole('group', { name: `Rule for ${tag}` }).getByText(label).click()
  const tagButton = /^(Tags|\d+ tags?)$/
  /** What the user does before the change, without a time limit, and the click that makes the change. */
  const changes: [name: string, before: () => Promise<void>, change: () => Promise<unknown>][] = [
    ['videos', async () => {}, type('Videos')],
    ['photos', async () => {}, type('Photos')],
    ['all types', async () => {}, type('All')],
    ['+ all of tag 1', async () => (await open(tagButton), await find('tag 1')), pick],
    ['tag 1: none of', async () => {}, rule('tag 1', 'None of')],
    ['tag 1: any of', async () => {}, rule('tag 1', 'Any of')],
    ['+ all of tag 2', () => find('tag 2'), pick],
    ['tag 2: none of', async () => {}, rule('tag 2', 'None of')],
    ['- tag 1', async () => {}, row('Remove tag 1')],
    ['- tag 2', async () => {}, row('Remove tag 2')],
    ['album 1', async () => (await page.keyboard.press('Escape'), await open(/^Album:/)), row(/Album 1 \d+$/)],
    ['saved query', () => open(/^Album:/), row('Album 50')],
    ['all albums', () => open(/^Album:/), row('All albums')],
    ['large folder', async () => (await open(/^Folder:/), await row('Photos')()), row('Show this folder')],
    ['small folder', async () => (await open(/^Folder:/), await row('Up one folder')(), await row('Small')()), row('Show this folder')],
    ['all folders', () => open(/^Folder:/), row('All folders')],
    ['videos again', async () => {}, type('Videos')],
    ['+ all of tag 3', async () => (await open(tagButton), await find('tag 3')), pick],
    ['- tag 3', () => page.keyboard.press('Escape'), () => open('Remove filter Tag tag 3')],
    ['by name', async () => {}, () => page.getByLabel('Sort').selectOption('Name, A to Z')],
  ]
  expect(changes).toHaveLength(20)

  const times: number[] = []
  for (const [name, before, change] of changes) {
    await before()
    await settle(page)
    const address = page.url()
    await change()
    await expect(page).not.toHaveURL(address)
    const time = await page
      .waitForFunction(() => {
        const { start, painted } = (window as unknown as { timing: { start: number; painted: number } }).timing
        return painted && painted - start
      }, null, { timeout: 30_000 })
      .then((handle) => handle.jsonValue())
    times.push(Number(time))
    console.log(`${Number(time).toFixed(0).padStart(6)} ms  ${name}`)
    await settle(page)
  }
  console.log(`slowest: ${Math.max(...times).toFixed(0)} ms, limit ${LIMIT_MS} ms`)
  expect(Math.max(...times)).toBeLessThan(LIMIT_MS)
})

test('position 80,000, an open item, and Back', async ({ slow: page, gallery }) => {
  test.setTimeout(120_000)
  const pages = countPages(page)
  await page.goto(gallery.url)
  await settle(page)
  await expect(page.getByText('99,000 items')).toBeVisible()
  pages.length = 0
  const top = await page.evaluate(() => {
    const grid = document.querySelector<HTMLElement>('.grid')!
    return (80_000 / 99_000) * grid.offsetHeight + grid.getBoundingClientRect().top + scrollY
  })
  await scrollPage(page, { top })
  console.log(`the jump to 80,000: ${pages.length} pages`)
  expect(pages.length).toBeLessThanOrEqual(3)
  await page.waitForTimeout(400)
  const name = (await visibleNames(page))[20]!
  const place = await placeOf(page, name)
  const link = page.getByRole('link', { name: `${name},` })

  await link.click()
  await expect(page.getByText(/^(79|80),\d{3} of 99,000$/)).toBeVisible()
  pages.length = 0
  await page.goBack()
  await expectPlace(page, name, place)
  await page.waitForTimeout(500)
  await expectPlace(page, name, place)
  const direct = pages.length

  // The harder way: after a reload of the item, no grid is left behind it.
  await link.click()
  await expect(page.getByText(/ of 99,000$/)).toBeVisible()
  await page.reload()
  await expect(page.getByText(/ of 99,000$/)).toBeVisible()
  pages.length = 0
  await page.goBack()
  await expectPlace(page, name, place)
  await page.waitForTimeout(500)
  await expectPlace(page, name, place)
  console.log(`Back: ${direct} pages, after a reload: ${pages.length} pages`)
  expect(Math.max(direct, pages.length)).toBeLessThanOrEqual(3)
})

test('a scroll through 5,000 items has no gaps, no repeats and few cells', async ({ slow: page, gallery }) => {
  test.setTimeout(300_000)
  const expected: number[] = []
  for (let cursor: string | null = ''; cursor !== null && expected.length < 5000; ) {
    const answer: ItemPage = await gallery.api('GET', `/api/items?limit=500${cursor && `&cursor=${cursor}`}`)
    expected.push(...answer.items.map(({ id }) => id))
    cursor = answer.next_cursor
  }
  await page.goto(gallery.url)
  await expect(tiles(page).first()).toBeVisible()

  const seen: number[] = []
  let most = 0
  while (seen.filter(Boolean).length < 5000) {
    await expect.poll(() => page.locator('.plain').count(), { intervals: [20] }).toBe(0)
    const { first, ids } = await page.evaluate(() => {
      const cells = document.querySelector<HTMLElement>('.cells')!
      const { gridTemplateColumns, gridAutoRows, rowGap } = getComputedStyle(cells)
      const row = parseFloat(gridAutoRows) + parseFloat(rowGap)
      const first = Math.round(cells.offsetTop / row) * gridTemplateColumns.split(' ').length
      const ids = [...cells.children].map((cell) => Number(cell.querySelector<HTMLElement>('[data-id]')?.dataset.id))
      scrollBy(0, innerHeight * 0.8)
      return { first, ids }
    })
    most = Math.max(most, ids.length)
    ids.forEach((id, i) => {
      if (seen[first + i] !== undefined) expect(id).toBe(seen[first + i])
      seen[first + i] = id
    })
  }
  console.log(`most cells at once: ${most}`)
  expect(most).toBeLessThanOrEqual(500)
  expect(seen.slice(0, 5000)).toEqual(expected.slice(0, 5000))
  expect(new Set(seen.slice(0, 5000)).size).toBe(5000)
})
