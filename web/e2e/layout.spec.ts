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
] as const) {
  test(`every view fits a ${name}`, async ({ page, gallery }) => {
    const long = `${'a_very_long_name_without_spaces_'.repeat(5)}.jpg`
    gallery.photos('one', 40)
    gallery.photo(`one/${'folder/'.repeat(12)}${long}`, '2025-01-01T12:00:00Z')
    await gallery.add('one', 'A source folder with quite a long name')
    await page.setViewportSize({ width, height })
    const fits = async () => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      expect(await small(page)).toEqual([])
    }

    await page.goto(gallery.url)
    await expect(tiles(page).first()).toBeVisible()
    await fits()
    // The cells fill the width.
    const cells = (await page.locator('.cells').boundingBox())!
    expect(cells.x).toBe(0)
    expect(cells.width).toBe(await page.evaluate(() => document.documentElement.clientWidth))
    if (width < 900) {
      await page.getByRole('button', { name: 'Filters' }).click()
      await fits()
      await page.keyboard.press('Escape')
    }

    await tiles(page).first().click()
    await page.getByRole('button', { name: 'Details' }).click()
    await expect(page.getByRole('complementary')).toContainText(long)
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
