import { rmSync } from 'node:fs'
import { join } from 'node:path'
import type { Locator } from '@playwright/test'
import { expect, expectBetweenArrows, expectPlace, placeOf, scrollPage, test, visibleNames } from './gallery'

async function swipe(stage: Locator, distance: number) {
  await stage.evaluate((node, distance) => {
    const { left, top, width, height } = node.getBoundingClientRect()
    const target = node.querySelector('.media')!
    const send = (type: string, moved: number) =>
      target.dispatchEvent(
        new PointerEvent(type, {
          bubbles: true,
          isPrimary: true,
          pointerId: 7,
          pointerType: 'touch',
          clientX: left + width / 2 + moved,
          clientY: top + height / 2,
        }),
      )
    send('pointerdown', 0)
    for (const part of [0.3, 0.7, 1]) send('pointermove', distance * part)
    send('pointerup', distance)
  }, distance)
}

test('next and previous follow view order', async ({ page, gallery }) => {
  gallery.photo('one/c.jpg', '2024-05-03T10:00:00Z')
  gallery.photo('one/a.jpg', '2024-05-02T10:00:00Z')
  gallery.photo('one/b.jpg', '2024-05-01T10:00:00Z')
  await gallery.add('one')
  await page.goto(`${gallery.url}/?sort=name&order=asc`)
  await page.getByRole('link', { name: 'a.jpg,' }).click()
  const viewer = (name: string) => page.getByRole('dialog', { name })
  await expect(viewer('a.jpg').getByRole('img', { name: 'a.jpg' })).toBeVisible()
  await expect(page.getByText('1 of 3')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Previous' })).toHaveCount(0)

  await page.keyboard.press('ArrowRight')
  await expect(viewer('b.jpg')).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/item/${await gallery.id('b.jpg')}\\?sort=name&order=asc$`))
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(viewer('c.jpg')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Next' })).toHaveCount(0)

  await swipe(page.locator('.stage'), 150)
  await expect(viewer('b.jpg')).toBeVisible()
  await expect(page.getByText('2 of 3')).toBeVisible()
  await swipe(page.locator('.stage'), 20) // too short
  await expect(viewer('b.jpg')).toBeVisible()
  await swipe(page.locator('.stage'), -150)
  await expect(viewer('c.jpg')).toBeVisible()
  await page.keyboard.press('ArrowLeft')
  await expect(viewer('b.jpg')).toBeVisible()
})

test('shows folder and relative path of every copy', async ({ page, gallery }) => {
  const content = gallery.photo('one/2024/a.jpg')
  gallery.photo('two/backup/deep/a copy.jpg', undefined, content)
  await gallery.add('one', 'Camera')
  await gallery.add('two', 'Backup')
  await expect.poll(() => gallery.names()).toHaveLength(1)
  await page.goto(gallery.url)
  await page.getByRole('link', { name: /2 copies/ }).click()
  await page.getByRole('button', { name: /Camera/ }).click()
  const details = page.getByRole('complementary', { name: 'Details' })
  await expect(details.getByRole('listitem')).toHaveCount(2)
  await expect(details.getByRole('listitem').filter({ hasText: 'Camera' })).toContainText('2024/a.jpg')
  await expect(details.getByRole('listitem').filter({ hasText: 'Backup' })).toContainText('backup/deep/a copy.jpg')
})

test('Escape and Back return to the grid at the same place', async ({ page, gallery }) => {
  gallery.photos('many', 500)
  await gallery.add('many')
  await page.goto(`${gallery.url}/?type=photo`)
  await expect(page.getByText('500 items')).toBeVisible()
  await scrollPage(page, { top: 3000 })
  const name = (await visibleNames(page))[14]!
  const place = await placeOf(page, name)
  for (const leave of [() => page.keyboard.press('Escape'), () => page.goBack()]) {
    await page.getByRole('link', { name: `${name},` }).click()
    await expect(page.getByRole('dialog', { name })).toBeVisible()
    await page.keyboard.press('ArrowRight')
    await expect(page.getByRole('dialog', { name })).toHaveCount(0)
    await leave()
    await expect(page).toHaveURL(/\/\?type=photo$/)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expectPlace(page, name, place)
    await expect(page.getByRole('link', { name: `${name},` })).toBeFocused()
  }
})

test('a link to an item opens it, and Escape shows its place in the grid', async ({ page, gallery }) => {
  gallery.photos('many', 500)
  await gallery.add('many')
  await page.goto(`${gallery.url}/item/${await gallery.id('0400.jpg')}`)
  await expect(page.getByRole('dialog', { name: '0400.jpg' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page).toHaveURL(`${gallery.url}/`)
  await expect(page.getByRole('link', { name: '0400.jpg,' })).toBeInViewport()
})

test('an answer that arrives after Escape does not open the item again', async ({ page, gallery }) => {
  gallery.photos('many', 3)
  await gallery.add('many')
  const id = await gallery.id('0001.jpg')
  let answered = false
  await page.route(`**/api/items/${id}`, async (route) => {
    await new Promise((done) => setTimeout(done, 700))
    await route.continue().catch(() => {}) // the page can have stopped the request
    answered = true
  })
  await page.goto(`${gallery.url}/item/${id}`)
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('link', { name: '0001.jpg,' })).toBeVisible()
  await expect.poll(() => answered).toBe(true)
  await page.waitForTimeout(300)
  await expect(page).toHaveURL(`${gallery.url}/`)
})

test('an item that leaves the view keeps its place between its neighbors', async ({ page, gallery }) => {
  gallery.photos('many', 5)
  await gallery.add('many')
  const id = await gallery.id('0002.jpg')
  await page.goto(`${gallery.url}/item/${id}?not=blurry`)
  await expect(page.getByText('3 of 5')).toBeVisible()
  await gallery.sql(
    `INSERT INTO tags(id, name, name_key) VALUES (1, 'blurry', 'blurry');
     INSERT INTO item_tags(item_id, tag_id, created_at) VALUES (${id}, 1, '2024-01-01T00:00:00Z');`,
  )
  await page.reload()
  await expect(page.getByRole('dialog', { name: '0002.jpg' })).toBeVisible()
  await expect(page.getByText('3 of 5')).toHaveCount(0)
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('dialog', { name: '0003.jpg' })).toBeVisible()
  await page.keyboard.press('ArrowLeft')
  await expect(page.getByRole('dialog', { name: '0001.jpg' })).toBeVisible()
})

test('an old id opens the item and changes to the new id', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg')
  await gallery.add('one')
  const id = await gallery.id('a.jpg')
  await gallery.sql(`INSERT INTO item_redirects(old_id, item_id) VALUES (900, ${id});`)
  await page.goto(`${gallery.url}/item/900?type=photo`)
  await expect(page.getByRole('dialog', { name: 'a.jpg' })).toBeVisible()
  await expect(page).toHaveURL(`${gallery.url}/item/${id}?type=photo`)
})

test('the original can be downloaded', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg')
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id('a.jpg')}`)
  const download = page.waitForEvent('download')
  await page.getByRole('link', { name: 'Download original' }).click()
  expect((await download).suggestedFilename()).toBe('a.jpg')
})

test('a photo without a file has no download, and its message is not under the arrows', async ({ page, gallery }) => {
  await page.setViewportSize({ width: 384, height: 824 })
  gallery.photo('one/1.jpg', '2024-01-03T12:00:00Z')
  gallery.photo('one/2.jpg', '2024-01-02T12:00:00Z', Buffer.from('This is text.'))
  gallery.photo('one/3.jpg', '2024-01-01T12:00:00Z')
  await gallery.add('one')
  const id = await gallery.id('2.jpg')
  const message = page.getByText('This photo cannot be shown.')
  const download = page.getByRole('link', { name: 'Download original' })
  await page.goto(`${gallery.url}/item/${id}`)
  await expect(message).toBeVisible()
  await expect(download).toHaveCount(2)
  await expectBetweenArrows(page, message)
  rmSync(join(gallery.media, 'one/2.jpg'))
  await gallery.scan()
  await page.goto(`${gallery.url}/item/${id}`)
  await expect(message).toBeVisible()
  await expect(download).toHaveCount(0)
})

test('a photo that the browser cannot show uses the display copy', async ({ page, gallery }) => {
  gallery.fixture('photos/photo.heic', 'one/photo.heic')
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id('photo.heic')}`)
  const image = page.getByRole('img', { name: 'photo.heic' })
  await expect
    .poll(() => image.evaluate((node: HTMLImageElement) => node.naturalWidth), { timeout: 15_000 })
    .toBe(640)
})

test('an unknown item says so', async ({ page, gallery }) => {
  gallery.photo('one/a.jpg')
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/999`)
  await expect(page.getByText('This item does not exist.')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('link', { name: 'a.jpg,' })).toBeVisible()
})

test('a photo without room on the server says why, and appears later', async ({ page, gallery }) => {
  gallery.photos('one', 1)
  await gallery.add('one')
  const message = 'There is no room for the large preview.'
  let room = false
  let asked = 0
  await page.route(/\/api\/items\/\d+\/(display|original)/, async (route) => {
    if (room) return route.continue()
    asked += 1
    await route.fulfill({ status: 503, headers: { 'Retry-After': '30' }, json: { error: { code: 'no_room', message } } })
  })
  await page.goto(`${gallery.url}/item/${await gallery.id('0000.jpg')}`)
  const viewer = page.getByRole('dialog', { name: '0000.jpg' })
  await expect(viewer.getByRole('status')).toHaveText(message)
  const before = asked
  await page.waitForTimeout(5000) // not every 2 seconds
  expect(asked).toBe(before)
  room = true
  await expect(viewer.getByRole('img', { name: '0000.jpg' })).toHaveClass(/ready/, { timeout: 15_000 })
  await expect(viewer.getByRole('status')).toHaveCount(0)
})
