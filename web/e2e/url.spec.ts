import { expect, test, tiles, visibleNames } from './gallery'

test('second browser context, reload, back, forward', async ({ page, gallery, browser }) => {
  gallery.photo('one/a.jpg', '2024-05-01T10:00:00Z')
  gallery.photo('one/sub/b.jpg', '2024-05-02T10:00:00Z')
  gallery.photo('one/sub/c.jpg', '2024-05-03T10:00:00Z')
  await gallery.add('one', 'My & photos')
  await page.goto(gallery.url)
  await expect(tiles(page)).toHaveCount(3)

  await page.getByLabel('Sort').selectOption('Name, A to Z')
  await expect.poll(() => visibleNames(page)).toEqual(['a.jpg', 'b.jpg', 'c.jpg'])
  await page.getByRole('button', { name: /^Folder/ }).click()
  await page.getByRole('button', { name: 'My & photos' }).click()
  await page.getByRole('button', { name: 'sub' }).click()
  await page.getByRole('button', { name: 'Show this folder' }).click()
  await expect.poll(() => visibleNames(page)).toEqual(['b.jpg', 'c.jpg'])
  await expect(page).toHaveURL(/folder=My%20%26%20photos\/sub/)
  const address = page.url()

  const same = async (other: typeof page) => {
    await expect.poll(() => visibleNames(other)).toEqual(['b.jpg', 'c.jpg'])
    await expect(other.getByLabel('Sort')).toHaveValue('name asc')
    await expect(other.getByRole('button', { name: 'Folder: My & photos/sub' })).toBeVisible()
  }
  await page.reload()
  await same(page)
  const second = await browser.newContext()
  const other = await second.newPage()
  await other.goto(address)
  await same(other)
  await second.close()

  await page.goBack()
  await expect.poll(() => visibleNames(page)).toEqual(['a.jpg', 'b.jpg', 'c.jpg'])
  await page.goBack()
  await expect.poll(() => visibleNames(page)).toEqual(['c.jpg', 'b.jpg', 'a.jpg'])
  await expect(page.getByLabel('Sort')).toHaveValue('date desc')
  await page.goForward()
  await page.goForward()
  await expect(page).toHaveURL(address)
  await same(page)
})

test('invalid values', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(`${gallery.url}/?type=cat&from=2024-99-99&unknown=%zz&cursor=bad&limit=1&around=x`)
  await expect(tiles(page)).toHaveCount(3)
  await expect(page.getByText('type=cat')).toBeVisible()
  await expect(page.getByText('from=2024-99-99')).toBeVisible()
  await page.getByRole('button', { name: 'Dismiss' }).click()
  await expect(page.getByText('type=cat')).toHaveCount(0)
  await expect(tiles(page)).toHaveCount(3)
})

test('a valid value that does not exist matches nothing and says so', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(`${gallery.url}/?tag=unknown`)
  await expect(page.getByRole('heading', { name: 'Nothing matches these filters' })).toBeVisible()
  await expect(page.getByText('There is no tag “unknown”.')).toBeVisible()
  await page.getByRole('button', { name: 'Remove filter Tag unknown' }).click()
  await expect(tiles(page)).toHaveCount(3)
})

test('tags and an album survive a second browser, and an unknown album says so', async ({ page, gallery, browser }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  const ids = [await gallery.id('0000.jpg'), await gallery.id('0001.jpg')]
  await gallery.api('POST', '/api/items/tags', { item_ids: ids, add: ['a & b', 'Größe'] })
  await gallery.api('POST', '/api/items/tags', { item_ids: [ids[1]], add: ['x+y'] })
  const { id } = await gallery.api<{ id: number }>('POST', '/api/albums', { name: 'Best', kind: 'manual', item_ids: ids })
  await page.goto(gallery.url)
  await page.getByRole('button', { name: 'Album: All albums' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Best 2' }).click()
  for (const [tag, rule] of [['a & b', 'All of'], ['Größe', 'Any of'], ['x+y', 'None of']] as const) {
    await page.getByRole('button', { name: /^(Tags|\d tags?)$/ }).click()
    await page.getByRole('option', { name: tag }).click()
    await page.getByRole('group', { name: `Rule for ${tag}` }).getByText(rule).click()
    await page.keyboard.press('Escape')
  }
  await expect.poll(() => visibleNames(page)).toEqual(['0000.jpg'])

  const second = await browser.newContext()
  const other = await second.newPage()
  await expect(page).toHaveURL(/not=x%2By/)
  await other.goto(page.url())
  await expect.poll(() => visibleNames(other)).toEqual(['0000.jpg'])
  await expect(other.getByRole('button', { name: 'Album: Best' })).toBeVisible()
  await expect(other.getByRole('button', { name: 'Remove filter Without x+y' })).toBeVisible()
  await second.close()

  await page.goBack()
  await expect(page.getByRole('button', { name: 'Remove filter Tag x+y' })).toBeVisible()
  await expect.poll(() => visibleNames(page)).toEqual(['0001.jpg'])

  await page.goto(`${gallery.url}/?album=${id + 7}`)
  await expect(page.getByText(`There is no album with the number ${id + 7}.`)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Album: Unknown album' })).toBeVisible()
})

test('an unknown page offers the library', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(`${gallery.url}/nothing/here`)
  await page.getByRole('link', { name: 'Open the library' }).click()
  await expect(tiles(page)).toHaveCount(3)
})

test('a tag that is twice in the address is one filter', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await gallery.api('POST', '/api/items/tags', { item_ids: [await gallery.id('0000.jpg')], add: ['beach'] })
  await page.goto(`${gallery.url}/?tag=beach&tag=beach&tag=%20Beach`)
  await expect(tiles(page)).toHaveCount(1)
  await page.getByRole('button', { name: '1 tag' }).click()
  await expect(page.getByRole('list', { name: 'Chosen tags' }).getByRole('listitem')).toHaveCount(1)
  await page.keyboard.press('Escape')
  await page.getByRole('list', { name: 'More filters' }).getByRole('button').click()
  await expect(page).toHaveURL(`${gallery.url}/`)
  await expect(tiles(page)).toHaveCount(2)
})
