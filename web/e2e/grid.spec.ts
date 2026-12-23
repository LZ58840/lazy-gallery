import { expect, expectPlace, placeOf, scrollPage, test, tiles, visibleNames } from './gallery'

test('two source folders with subfolders are one grid', async ({ page, gallery }) => {
  gallery.photo('one/2024/may/a.jpg', '2024-05-03T10:00:00Z')
  gallery.photo('one/b.jpg', '2024-05-02T10:00:00Z')
  gallery.photo('two/deep/er/c.jpg', '2024-04-02T10:00:00Z')
  await gallery.add('one')
  await gallery.add('two')
  await page.goto(gallery.url)
  await expect(tiles(page)).toHaveCount(3)
  expect(await visibleNames(page)).toEqual(['a.jpg', 'b.jpg', 'c.jpg'])
  await expect(page.getByText('3 items')).toBeVisible()
  // The first item of each month names the month.
  await expect(tiles(page).nth(0)).toContainText('May 2024')
  await expect(tiles(page).nth(1)).not.toContainText('2024')
  await expect(tiles(page).nth(2)).toContainText('Apr 2024')
})

test('scrolling loads pages in both directions, without gaps and with few cells', async ({ page, gallery }) => {
  gallery.photos('many', 900)
  await gallery.add('many')
  await page.setViewportSize({ width: 390, height: 800 })
  await page.goto(gallery.url)
  await expect(page.getByText('900 items')).toBeVisible()

  const seen = new Set<string>()
  const walk = async (step: number) => {
    for (;;) {
      await expect.poll(() => page.locator('.plain').count()).toBe(0)
      for (const name of await visibleNames(page)) seen.add(name)
      expect(await page.locator('.cells > *').count()).toBeLessThanOrEqual(500)
      const moved = await page.evaluate((step) => {
        const before = scrollY
        scrollBy(0, step)
        return scrollY !== before
      }, step)
      if (!moved) return
      await page.waitForTimeout(16)
    }
  }
  await walk(600)
  expect(seen.size).toBe(900)

  // Now begin in the middle: the pages before it load too.
  await scrollPage(page, { part: 0.5 })
  await expect(tiles(page).first()).toBeVisible()
  await page.waitForTimeout(400)
  await page.reload()
  await expect(tiles(page).first()).toBeVisible()
  seen.clear()
  await walk(-600)
  expect(seen.has('0000.jpg')).toBe(true)
  expect(seen.size).toBeGreaterThan(440)
})

test('the scroll bar shows the whole view, and a jump to the end loads few pages', async ({ page, gallery }) => {
  gallery.photos('many', 2500)
  await gallery.add('many')
  await page.goto(gallery.url)
  await expect(page.getByText('2,500 items')).toBeVisible()
  const pages: string[] = []
  page.on('request', (request) => /\/api\/items\?/.test(request.url()) && pages.push(request.url()))
  await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight))
  await expect(page.getByRole('link', { name: '2499.jpg,' })).toBeInViewport()
  expect(pages.length).toBeLessThanOrEqual(3)
})

test('a far drag of the scroll bar loads one page, and it is at the right place', async ({ page, gallery }) => {
  gallery.photos('many', 2500)
  await gallery.add('many')
  await page.goto(gallery.url)
  await expect(page.getByText('2,500 items')).toBeVisible()
  const pages: string[] = []
  page.on('request', (request) => /\/api\/items\?/.test(request.url()) && pages.push(request.url()))
  const columns = await page.locator('.cells').evaluate((node) => getComputedStyle(node).gridTemplateColumns.split(' ').length)
  for (const part of [0.5, 0.95, 0.4]) {
    pages.length = 0
    await scrollPage(page, { part })
    const first = await page.evaluate(() => {
      const { height, top } = document.querySelector('.grid')!.getBoundingClientRect()
      return { rows: Math.round(height), above: 121 - top }
    })
    const row = first.rows / Math.ceil(2500 / columns)
    // The files are numbered in the order of the view.
    expect((await visibleNames(page))[0]).toBe(`${String(Math.floor(first.above / row) * columns).padStart(4, '0')}.jpg`)
    expect(pages.length).toBe(1)
  }
})

test('reload and Back return to the same place with at most 3 pages', async ({ page, gallery }) => {
  gallery.photos('many', 2500)
  await gallery.add('many')
  await page.goto(gallery.url)
  await expect(page.getByText('2,500 items')).toBeVisible()
  await scrollPage(page, { part: 0.9 })
  await page.waitForTimeout(400)
  const name = (await visibleNames(page))[12]!
  const place = await placeOf(page, name)

  const pages: string[] = []
  page.on('request', (request) => /\/api\/items\?/.test(request.url()) && pages.push(request.url()))
  await page.reload()
  await expectPlace(page, name, place)
  await page.waitForTimeout(300)
  expect(pages.length).toBeLessThanOrEqual(3)

  await page.getByRole('link', { name: 'Status' }).evaluate((link: HTMLElement) => link.click())
  await expect(page.getByRole('heading', { name: 'Status' })).toBeVisible()
  pages.length = 0
  await page.goBack()
  await expectPlace(page, name, place)
  await page.waitForTimeout(300)
  await expectPlace(page, name, place)
  expect(pages.length).toBeLessThanOrEqual(3)
})

test('a reload keeps the place of a jump whose items came late', async ({ page, gallery }) => {
  gallery.photos('many', 2500)
  await gallery.add('many')
  await page.goto(gallery.url)
  await expect(page.getByText('2,500 items')).toBeVisible()
  await page.route(/\/api\/items\?/, async (route) => {
    await new Promise((done) => setTimeout(done, 500))
    await route.continue().catch(() => {}) // the page can have stopped the request
  })
  await scrollPage(page, { part: 0.9 })
  const name = (await visibleNames(page))[12]!
  const place = await placeOf(page, name)
  await page.reload()
  await expectPlace(page, name, place)
})

test('a new width keeps the first item in the window', async ({ page, gallery }) => {
  gallery.photos('many', 600)
  await gallery.add('many')
  await page.setViewportSize({ width: 1024, height: 1366 })
  await page.goto(gallery.url)
  await expect(page.getByText('600 items')).toBeVisible()
  await scrollPage(page, { top: 5000 })
  const first = (await visibleNames(page))[0]!
  await page.setViewportSize({ width: 1366, height: 1024 })
  await expect(page.getByRole('link', { name: `${first},` })).toBeInViewport()
})

test('a preview that is not ready comes later, and a broken file shows its name', async ({ page, gallery }) => {
  gallery.photo('one/good.jpg')
  gallery.photo('one/broken.jpg', undefined, Buffer.from('This is text.'))
  await gallery.add('one')
  let refused = 0
  await page.route(`**/api/items/${await gallery.id('good.jpg')}/thumb*`, async (route) => {
    if (refused++ < 2) await route.fulfill({ status: 503, headers: { 'Retry-After': '2' } })
    else await route.continue()
  })
  await page.goto(gallery.url)
  await expect(page.getByRole('link', { name: 'broken.jpg,' })).toContainText('broken.jpg')
  await expect(page.getByRole('link', { name: /broken.jpg.*no preview/ })).toBeVisible()
  const image = page.getByRole('link', { name: 'good.jpg,' }).locator('img')
  await expect.poll(() => image.evaluate((node: HTMLImageElement) => node.naturalWidth)).toBeGreaterThan(0)
  expect(refused).toBeGreaterThan(2)
})

test('the arrow keys move between items', async ({ page, gallery }) => {
  gallery.photos('many', 60)
  await gallery.add('many')
  await page.setViewportSize({ width: 390, height: 800 })
  await page.goto(gallery.url)
  await page.getByRole('link', { name: '0000.jpg,' }).focus()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('link', { name: '0001.jpg,' })).toBeFocused()
  for (let i = 1; i <= 12; i++) {
    await page.keyboard.press('ArrowDown')
    const name = `${String(1 + 3 * i).padStart(4, '0')}.jpg,`
    await expect(page.getByRole('link', { name })).toBeFocused()
    await expect(page.getByRole('link', { name })).toBeInViewport({ ratio: 1 })
  }
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/item\/\d+$/)
})
