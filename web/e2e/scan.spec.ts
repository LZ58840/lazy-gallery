import { renameSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { expect, expectPlace, placeOf, scrollPage, test, tiles, visibleNames } from './gallery'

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
  await scrollPage(page, { top: 2000 })
  const name = (await visibleNames(page))[0]!
  const place = await placeOf(page, name)
  // One complete row, so that the columns stay the same too.
  const columns = await page.locator('.cells').evaluate((node) => getComputedStyle(node).gridTemplateColumns.split(' ').length)
  for (let i = 0; i < columns; i++) gallery.photo(`one/new-${i}.jpg`, '2025-01-01T12:00:00Z')
  await gallery.scan()
  await expect(page.getByText(`${400 + columns} items`)).toBeVisible({ timeout: 20_000 })
  await expectPlace(page, name, place)
  await scrollPage(page, { top: 0 })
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

test('the status page leads to the missing items', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg')
  gallery.photo('one/lost.jpg')
  await gallery.add('one')
  await page.goto(`${gallery.url}/status`)
  await expect(page.getByText('2 items in 1 source folder')).toBeVisible()
  await expect(page.getByRole('link', { name: /missing/ })).toHaveCount(0)
  await expect(page.getByText('0 bytes of 50 GB')).toBeVisible()
  const lost = await gallery.id('lost.jpg')
  rmSync(join(gallery.media, 'one/lost.jpg'))
  await gallery.scan()
  await gallery.sql(
    `INSERT INTO scan_issues(folder_id, rel_path, kind, detail, first_seen_at, last_seen_at)
     VALUES (1, 'lost.jpg', 'overwritten', 'Item ${lost} is missing.', '2024-01-01T00:00:00Z', '2024-01-01T00:00:00Z');`,
  )
  await page.reload()
  await page.getByRole('link', { name: '1 missing item' }).click()
  await expect(page).toHaveURL(`${gallery.url}/?missing=1`)
  await expect(tiles(page)).toHaveCount(1)
  await expect(page.getByText(/^A missing item has no file/)).toBeVisible()

  await page.goto(`${gallery.url}/status`)
  await page.getByRole('list', { name: 'Files with problems' }).getByRole('link', { name: 'Show the item' }).click()
  await expect(page.getByRole('dialog', { name: 'lost.jpg' })).toBeVisible()
  await page.goto(gallery.url)
  await expect(tiles(page)).toHaveCount(1)
  await expect(page.getByText(/^A missing item has no file/)).toHaveCount(0)
})
