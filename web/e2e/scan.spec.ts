import { renameSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { expect, expectPlace, placeOf, test, tiles, visibleNames } from './gallery'

test('Scan now shows a new file', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg')
  await gallery.add('one')
  await page.goto(`${gallery.url}/status`)
  await expect(page.getByText('1 item in 1 source folder')).toBeVisible()
  gallery.photo('one/new.jpg')
  await page.getByRole('button', { name: 'Scan now' }).click()
  await expect(page.getByText('2 items in 1 source folder')).toBeVisible({ timeout: 15_000 })
  await page.getByRole('link', { name: 'Library' }).click()
  await expect(page.getByRole('link', { name: 'new.jpg,' })).toBeVisible()
})

test('new files appear without a reload and do not move the grid', async ({ page, gallery }) => {
  gallery.photos('one', 400)
  await gallery.add('one')
  await page.goto(gallery.url)
  await expect(page.getByText('400 items')).toBeVisible()
  await page.evaluate(() => scrollTo(0, 2000))
  await expect.poll(() => page.locator('.plain').count()).toBe(0)
  const name = (await visibleNames(page))[0]!
  const place = await placeOf(page, name)
  // One complete row, so that the columns stay the same too.
  const columns = await page.locator('.cells').evaluate((node) => getComputedStyle(node).gridTemplateColumns.split(' ').length)
  for (let i = 0; i < columns; i++) gallery.photo(`one/new-${i}.jpg`, '2025-01-01T12:00:00Z')
  await gallery.scan()
  await expect(page.getByText(`${400 + columns} items`)).toBeVisible({ timeout: 20_000 })
  await expectPlace(page, name, place)
  await page.evaluate(() => scrollTo(0, 0))
  await expect(page.getByRole('link', { name: 'new-0.jpg,' })).toBeVisible()
})

test('a new file appears at once while the start of the grid is shown', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(gallery.url)
  await expect(tiles(page)).toHaveCount(3)
  gallery.photo('one/new.jpg', '2025-01-01T12:00:00Z')
  await gallery.scan()
  await expect(tiles(page).first()).toHaveAccessibleName(/^new.jpg/, { timeout: 20_000 })
})

test('files with problems are listed', async ({ page, gallery }) => {
  gallery.photo('one/sub/broken.jpg', undefined, Buffer.from('This is text.'))
  await gallery.add('one', 'Camera')
  await page.goto(`${gallery.url}/status`)
  const list = page.getByRole('list', { name: /Files with problems|Failed work/ })
  await expect(list.getByRole('listitem').filter({ hasText: 'broken.jpg' }).first()).toBeVisible()
})

test('a folder that is suddenly empty needs a confirmation', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg')
  gallery.photo('two/b.jpg')
  await gallery.add('one', 'Disk')
  await gallery.add('two')
  rmSync(join(gallery.media, 'one/a.jpg'))
  await gallery.scan()
  await page.goto(gallery.url)
  await expect(tiles(page)).toHaveCount(2)
  await page.goto(`${gallery.url}/status`)
  const folder = page.getByRole('region', { name: 'Folder Disk' })
  await expect(folder).toContainText('held 1 item')
  await folder.getByRole('button', { name: 'The folder is really empty' }).click()
  await expect(folder).toHaveCount(0, { timeout: 15_000 })
  await page.getByRole('link', { name: 'Library' }).click()
  await expect(tiles(page)).toHaveCount(1)
})

test('an unavailable folder keeps its items and says so', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg')
  await gallery.add('one', 'Disk')
  renameSync(join(gallery.media, 'one'), join(gallery.media, 'gone'))
  await gallery.scan()
  await page.goto(`${gallery.url}/status`)
  await expect(page.getByRole('region', { name: 'Folder Disk' })).toContainText('Not available')
  await page.goto(`${gallery.url}/?type=video`)
  await expect(page.getByText('The folder “Disk” is not available now.')).toBeVisible()
})
