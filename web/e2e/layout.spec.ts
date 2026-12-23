import { expect } from '@playwright/test'
import { test } from './static'

for (const width of [360, 1280]) {
  test(`the page fits a window of ${width} px`, async ({ page, site }) => {
    await page.setViewportSize({ width, height: 800 })
    await page.goto(site)
    const heading = page.getByRole('heading', { name: 'Lazy Gallery' })
    await expect(heading).toBeVisible()
    expect((await heading.boundingBox())!.height).toBeGreaterThan(10)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  })
}
