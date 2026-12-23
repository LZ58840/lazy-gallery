import type { Page } from '@playwright/test'
import { expect, test, tiles, type Gallery, visibleNames } from './gallery'

async function library(gallery: Gallery) {
  gallery.photo('one/2023/d.jpg', '2023-03-01T10:00:00Z')
  gallery.photo('one/2024/b.jpg', '2024-05-02T10:00:00Z')
  gallery.photo('one/2024/may/a.jpg', '2024-05-01T23:59:00Z')
  gallery.photo('two/c.jpg', '2024-06-01T10:00:00Z')
  gallery.fixture('direct/h264_aac.mp4', 'two/e.mp4', '2024-07-01T10:00:00Z')
  await gallery.add('one', 'Camera')
  await gallery.add('two', 'Phone')
}
const shows = (page: Page, ...names: string[]) => expect.poll(() => visibleNames(page)).toEqual(names)

test('type, folder with subfolders and dates', async ({ page, gallery }) => {
  await library(gallery)
  await page.goto(gallery.url)
  await shows(page, 'e.mp4', 'c.jpg', 'b.jpg', 'a.jpg', 'd.jpg')

  await page.getByText('Videos', { exact: true }).click()
  await shows(page, 'e.mp4')
  await expect(page).toHaveURL(/\?type=video$/)
  await page.getByText('All', { exact: true }).click()

  await page.getByRole('button', { name: 'Folder: all folders' }).click()
  const dialog = page.getByRole('dialog', { name: 'Show one folder' })
  await dialog.getByRole('button', { name: 'Camera' }).click()
  await dialog.getByRole('button', { name: '2024' }).click()
  await dialog.getByRole('button', { name: 'Show this folder' }).click()
  await shows(page, 'b.jpg', 'a.jpg')
  await expect(page).toHaveURL(/\?folder=Camera\/2024$/)

  // Both days are included.
  await page.getByLabel('From').fill('2024-05-01')
  await page.getByLabel('To', { exact: true }).fill('2024-05-01')
  await shows(page, 'a.jpg')
  await expect(page.getByText('1 item', { exact: true })).toBeVisible()

  // The dialog opens at the present folder.
  await page.getByRole('button', { name: 'Folder: Camera/2024' }).click()
  await expect(dialog.getByRole('button', { name: 'may' })).toBeVisible()
  await dialog.getByRole('button', { name: 'All folders', exact: true }).click()
  await page.getByLabel('From').fill('')
  await page.getByLabel('To', { exact: true }).fill('')
  await expect(page).toHaveURL(`${gallery.url}/`)
  await expect(tiles(page)).toHaveCount(5)
})

test('four sort orders', async ({ page, gallery }) => {
  await library(gallery)
  await page.goto(gallery.url)
  const sort = page.getByLabel('Sort')
  await expect(sort).toHaveValue('date desc')
  await sort.selectOption('Oldest first')
  await shows(page, 'd.jpg', 'a.jpg', 'b.jpg', 'c.jpg', 'e.mp4')
  await sort.selectOption('Name, A to Z')
  await shows(page, 'a.jpg', 'b.jpg', 'c.jpg', 'd.jpg', 'e.mp4')
  await sort.selectOption('Name, Z to A')
  await shows(page, 'e.mp4', 'd.jpg', 'c.jpg', 'b.jpg', 'a.jpg')
  await sort.selectOption('Newest first')
  await shows(page, 'e.mp4', 'c.jpg', 'b.jpg', 'a.jpg', 'd.jpg')
  await expect(page).toHaveURL(`${gallery.url}/`)
})

test('on a phone, the filters are in a sheet', async ({ page, gallery }) => {
  await library(gallery)
  await page.setViewportSize({ width: 384, height: 824 })
  await page.goto(gallery.url)
  const open = page.getByRole('button', { name: 'Filters' })
  await open.click()
  const sheet = page.getByRole('dialog', { name: 'Filters' })
  await sheet.getByText('Photos', { exact: true }).click()
  await sheet.getByRole('button', { name: 'Show 4 items' }).click()
  await expect(sheet).toHaveCount(0)
  await expect(open).toBeFocused()
  await expect(open).toContainText('1')
  await shows(page, 'c.jpg', 'b.jpg', 'a.jpg', 'd.jpg')
})

test('a view without items says why and offers a way out', async ({ page, gallery }) => {
  await library(gallery)
  await page.goto(`${gallery.url}/?from=2030-01-01`)
  await expect(page.getByRole('heading', { name: 'Nothing matches these filters' })).toBeVisible()
  await page.getByRole('button', { name: 'Clear all filters' }).click()
  await expect(tiles(page)).toHaveCount(5)
})

test('tags match all, any and none, and combine with other filters', async ({ page, gallery }) => {
  await library(gallery)
  const tag = async (name: string, ...tags: string[]) =>
    gallery.api('POST', '/api/items/tags', { item_ids: [await gallery.id(name)], add: tags })
  await tag('a.jpg', 'beach', 'anna')
  await tag('b.jpg', 'beach', 'ben')
  await tag('c.jpg', 'beach', 'ben', 'blurry')
  await tag('d.jpg', 'beach')
  await tag('e.mp4', 'anna', 'beach')
  await page.goto(gallery.url)
  await page.getByRole('button', { name: 'Tags', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Filter by tags' })
  const add = async (name: string, rule?: string) => {
    await dialog.getByRole('combobox', { name: 'Find a tag' }).fill(name.slice(0, 3))
    await page.keyboard.press('Enter')
    if (rule) await dialog.getByRole('group', { name: `Rule for ${name}` }).getByText(rule).click()
  }
  await add('beach')
  await shows(page, 'e.mp4', 'c.jpg', 'b.jpg', 'a.jpg', 'd.jpg')
  await add('anna', 'Any of')
  await shows(page, 'e.mp4', 'a.jpg')
  await add('ben', 'Any of')
  await shows(page, 'e.mp4', 'c.jpg', 'b.jpg', 'a.jpg')
  await add('blurry', 'None of')
  await shows(page, 'e.mp4', 'b.jpg', 'a.jpg')
  await expect(dialog).toContainText(
    'Items that have “beach”, and have at least one of “anna” or “ben”, and do not have “blurry”.',
  )
  await dialog.getByRole('button', { name: 'Show 3 items' }).click()
  await expect(page).toHaveURL(/\?tag=beach&any=anna&any=ben&not=blurry$/)
  // Another type of filter combines with AND.
  await page.getByText('Photos', { exact: true }).click()
  await shows(page, 'b.jpg', 'a.jpg')
  await page.getByRole('button', { name: 'Remove filter Any of ben' }).click()
  await shows(page, 'a.jpg')
  // A tag that no item has cannot be chosen.
  await page.getByRole('button', { name: '3 tags' }).click()
  await dialog.getByRole('combobox').fill('nothing')
  await expect(dialog.getByText('No tag has this name.')).toBeVisible()
})

test('album', async ({ page, gallery }) => {
  await library(gallery)
  const item_ids = [await gallery.id('a.jpg'), await gallery.id('e.mp4')]
  await gallery.api('POST', '/api/albums', { name: 'Best', kind: 'manual', item_ids })
  await gallery.api('POST', '/api/albums', { name: 'By name', kind: 'query', query: 'type=photo&sort=name' })
  await page.goto(gallery.url)
  const open = page.getByRole('button', { name: /^Album:/ })
  await open.click()
  const dialog = page.getByRole('dialog', { name: 'Show one album' })
  await dialog.getByRole('button', { name: 'Best' }).click()
  await shows(page, 'e.mp4', 'a.jpg')
  await expect(open).toHaveText('Album: Best')
  await page.getByText('Photos', { exact: true }).click()
  await shows(page, 'a.jpg')
  await page.getByText('All', { exact: true }).click()
  await open.click()
  await dialog.getByRole('textbox', { name: 'Find an album' }).fill('by')
  await page.keyboard.press('Enter')
  await shows(page, 'd.jpg', 'c.jpg', 'b.jpg', 'a.jpg')
  await expect(page.getByLabel('Sort')).toHaveValue('name desc')
  await open.click()
  await dialog.getByRole('button', { name: 'All albums' }).click()
  await expect(tiles(page)).toHaveCount(5)
})
