import type { Page } from '@playwright/test'
import { expect, test, tiles } from './gallery'

/** Controls that are too small for a finger. A tile and a link inside a sentence have their own size. */
const small = (page: Page) =>
  page.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>('button, select, input:not([type=radio]), a.button, nav a')]
      .filter((node) => node.checkVisibility())
      .map((node) => ({ box: node.getBoundingClientRect(), text: node.ariaLabel ?? node.textContent }))
      .filter(({ box }) => box.width < 43.5 || box.height < 43.5)
      .map(({ box, text }) => `${text?.trim()}: ${box.width} x ${box.height}`),
  )

for (const [name, width, height] of [
  ['phone', 384, 824],
  ['upright tablet', 1024, 1366],
  ['tablet', 1366, 1024],
  ['laptop', 1440, 900],
  ['small laptop', 1280, 720],
] as const) {
  test(`every view fits a ${name}`, async ({ page, gallery }) => {
    const long = `${'a_very_long_name_without_spaces_'.repeat(5)}.jpg`
    gallery.photos('one', 40)
    gallery.photo(`one/${'folder/'.repeat(12)}${long}`, '2025-09-01T12:00:00Z') // the longest name of a month
    await gallery.add('one', 'A source folder with quite a long name')
    const tag = 'a tag with a very long name '.repeat(3).trim()
    const item_ids = [await gallery.id(long)]
    await gallery.api('POST', '/api/items/tags', { item_ids, add: [tag, 'beach'] })
    await gallery.api('POST', '/api/albums', { name: `Album ${tag}`, kind: 'manual', item_ids })
    await page.setViewportSize({ width, height })
    const fits = async () => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      expect(await small(page)).toEqual([])
    }

    // The month and the number of items take at most one line each.
    const countFits = async () => {
      const place = page.getByRole('region', { name: 'Filters' }).getByRole('paragraph')
      await expect(place).toContainText(/September 2025\s*\d+ items?/)
      expect((await place.boundingBox())!.height).toBeLessThan(45)
    }

    await page.goto(gallery.url)
    await expect(tiles(page).first()).toBeVisible()
    await fits()
    await countFits()
    // The cells fill the width.
    const cells = (await page.locator('.cells').boundingBox())!
    expect(cells.x).toBe(0)
    expect(cells.width).toBe(await page.evaluate(() => document.documentElement.clientWidth))
    if (width < 1280) await page.getByRole('button', { name: 'Filters' }).click()
    await fits()
    for (const button of ['Tags', 'Album: All albums']) {
      await page.getByRole('button', { name: button, exact: true }).click()
      await expect(page.getByRole('dialog').locator('[role=option], li button').first()).toBeVisible()
      await fits()
      await page.keyboard.press('Escape')
    }

    // With every filter in use, the bar and its labels still fit.
    await page.goto(`${gallery.url}/?album=1&folder=A%20source%20folder%20with%20quite%20a%20long%20name&tag=${tag}&not=x&from=2020-01-01&to=2030-01-01`)
    await tiles(page).first().click({ modifiers: ['ControlOrMeta'] })
    await expect(page.getByRole('button', { name: /^Remove/ }).last()).toBeVisible()
    await fits()
    await countFits()
    await page.getByRole('region', { name: 'Selection' }).getByRole('button', { name: 'Tags' }).click()
    await expect(page.getByRole('dialog').getByRole('listbox').getByRole('option').first()).toBeVisible()
    await fits()
    await page.goto(gallery.url)

    await tiles(page).first().click()
    await page.getByRole('button', { name: 'Details' }).click()
    await expect(page.getByRole('complementary')).toContainText(long)
    await fits()
    await expect(page.getByRole('list', { name: 'Tags', exact: true })).toContainText(tag)
    await page.goto(`${gallery.url}/albums`)
    await expect(page.getByRole('list', { name: 'Albums' }).getByRole('listitem')).toHaveCount(1)
    await fits()
    await page.goto(`${gallery.url}/folders`)
    await expect(page.getByRole('heading', { name: 'A source folder with quite a long name' })).toBeVisible()
    await fits()
    await page.getByRole('button', { name: 'Add a folder' }).click()
    await expect(page.getByRole('dialog').getByRole('listitem').first()).toBeVisible()
    await fits()
    await page.goto(`${gallery.url}/status`)
    await expect(page.getByRole('button', { name: 'Scan now' })).toBeVisible()
    await fits()
  })
}
