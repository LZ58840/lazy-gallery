import type { Page } from '@playwright/test'
import { expect, test, tiles, visibleNames } from './gallery'

const chips = (page: Page) => page.getByRole('list', { name: 'Tags', exact: true }).getByRole('listitem')
const field = (page: Page) => page.getByRole('combobox', { name: 'Add a tag' })
const picture = (page: Page, name: string) => page.getByRole('dialog', { name, exact: true })

test('add and remove a tag', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(gallery.url)
  await tiles(page).first().click()
  await page.getByRole('dialog').getByRole('button', { name: 'Tags', exact: true }).click()
  await expect(field(page)).toBeFocused()
  await field(page).fill('Beach')
  await expect(page.getByRole('option', { name: 'New tag Beach' })).toBeVisible()
  await page.keyboard.press('Enter')
  await expect(chips(page)).toHaveText(['Beach'])
  await expect(field(page)).toHaveValue('')
  await page.reload()
  await page.getByRole('button', { name: 'Details' }).click()
  await expect(chips(page)).toHaveText(['Beach'])

  await page.getByRole('button', { name: 'Remove tag Beach' }).click()
  await expect(chips(page)).toHaveCount(0)
  await page.reload()
  await page.getByRole('button', { name: 'Details' }).click()
  await expect(page.getByRole('button', { name: 'Add to album' })).toBeVisible()
  await expect(chips(page)).toHaveCount(0)
})

test('tag many photos in a row with the keyboard only', async ({ page, gallery }) => {
  gallery.photos('one', 4)
  await gallery.add('one')
  const old = await gallery.id('0003.jpg')
  await gallery.api('POST', '/api/items/tags', { item_ids: [old], add: ['mountain', 'beach'] })
  await page.goto(gallery.url)
  await tiles(page).first().focus()
  await page.keyboard.press('Enter')
  await expect(picture(page, '0000.jpg')).toBeVisible()

  await page.keyboard.press('t')
  await expect(field(page)).toBeFocused()
  // A few letters complete to the known tag. The letter "i" does not close the details.
  await page.keyboard.type('mountai')
  await expect(page.getByRole('option', { name: 'mountain' })).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('Enter')
  await expect(chips(page)).toHaveText(['mountain'])
  await page.keyboard.type('Anna')
  await page.keyboard.press('Enter')
  await expect(chips(page)).toHaveText(['Anna', 'mountain'])

  // The focus stays in the field on the next photo, and the last tags are offered first.
  await page.keyboard.press('ArrowRight')
  await expect(picture(page, '0001.jpg')).toBeVisible()
  await expect(field(page)).toBeFocused()
  await expect(chips(page)).toHaveCount(0)
  await expect(page.getByRole('listbox', { name: 'Suggested tags' }).getByRole('option')).toHaveText([/^ Anna/, /^ mountain/, /^ beach/])
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(chips(page)).toHaveText(['Anna'])
  await page.keyboard.press('ArrowRight')
  await expect(picture(page, '0002.jpg')).toBeVisible()
  await page.keyboard.type('bea')
  // With text, the arrow keys move in the text.
  await page.keyboard.press('ArrowLeft')
  await expect(picture(page, '0002.jpg')).toBeVisible()
  await page.keyboard.press('Enter')
  await expect(chips(page)).toHaveText(['beach'])

  // Escape empties the field, leaves it, and only then closes the viewer.
  await page.keyboard.type('x')
  await page.keyboard.press('Escape')
  await expect(field(page)).toHaveValue('')
  await expect(field(page)).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(field(page)).not.toBeFocused()
  await page.keyboard.press('Escape')
  await expect(page).toHaveURL(`${gallery.url}/`)

  expect(await gallery.names('?tag=Anna')).toEqual(['0000.jpg', '0001.jpg'])
  expect(await gallery.names('?tag=beach')).toEqual(['0002.jpg', '0003.jpg'])
  expect(await gallery.names('?tag=mountain')).toEqual(['0000.jpg', '0003.jpg'])
})

test('a tag that removes the item from the view keeps the place', async ({ page, gallery }) => {
  gallery.photos('one', 4)
  await gallery.add('one')
  await gallery.api('POST', '/api/items/tags', { item_ids: [await gallery.id('0003.jpg')], add: ['done'] })
  await page.goto(`${gallery.url}/?not=done`)
  await tiles(page).nth(1).click()
  await page.keyboard.press('t')
  await page.keyboard.type('done')
  await page.keyboard.press('Enter')
  await expect(page.getByText(/ of 3$/)).toHaveCount(0) // it has no number in the view any more
  await page.keyboard.press('ArrowRight')
  await expect(picture(page, '0002.jpg')).toBeVisible()
  await page.keyboard.press('ArrowLeft')
  await expect(picture(page, '0000.jpg')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  await expect.poll(() => visibleNames(page)).toEqual(['0000.jpg', '0002.jpg'])
})

test('a refused tag says why, and names the photo', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(gallery.url)
  await tiles(page).first().click()
  await page.keyboard.press('t')
  await page.route('**/api/items/tags', (route) =>
    route.fulfill({ status: 400, json: { error: { code: 'invalid_name', message: 'The name is not good.' } } }),
  )
  await page.keyboard.type('bad')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('alert')).toHaveText('“bad” was not added to 0000.jpg. The name is not good.')
  await expect(chips(page)).toHaveCount(0)
  await page.unroute('**/api/items/tags')
  await page.keyboard.type('good')
  await page.keyboard.press('Enter')
  await expect(chips(page)).toHaveText(['good'])
  await expect(page.getByRole('alert')).toHaveCount(0)
  await page.keyboard.type('good')
  await expect(page.getByText('This tag is already there.')).toBeVisible()
})

test('keys that an input method uses do not reach the viewer', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id('0000.jpg')}`)
  await expect(picture(page, '0000.jpg')).toBeVisible()
  await page.keyboard.press('t')
  await expect(field(page)).toBeFocused()
  // Safari marks the key that ends the composition only with the code 229.
  for (const mark of [{ isComposing: true }, { keyCode: 229 }]) {
    for (const key of ['ArrowRight', 'i', 'Escape']) {
      await field(page).evaluate(
        (node, init) => node.dispatchEvent(new KeyboardEvent('keydown', { ...init, bubbles: true, cancelable: true })),
        { key, ...mark },
      )
      await expect(field(page)).toBeVisible({ timeout: 2000 })
    }
  }
  await page.waitForTimeout(200)
  await expect(picture(page, '0000.jpg')).toBeVisible()
  await expect(field(page)).toBeVisible()
})

test('albums of one item', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await gallery.api('POST', '/api/albums', { name: 'Holiday', kind: 'manual' })
  await gallery.api('POST', '/api/albums', { name: 'All photos', kind: 'query', query: 'type=photo' })
  await page.goto(gallery.url)
  await tiles(page).first().click()
  await page.getByRole('button', { name: 'Details' }).click()
  await page.getByRole('button', { name: 'Add to album' }).click()
  const dialog = page.getByRole('dialog', { name: 'Add to album' })
  // A saved query takes no items.
  await expect(dialog.getByRole('listitem')).toHaveText([/Holiday/])
  await dialog.getByRole('button', { name: 'Holiday' }).click()
  await expect(dialog).toHaveCount(0)

  await page.getByRole('button', { name: 'Add to album' }).click()
  // The keys of the viewer do nothing while the dialog is open.
  await dialog.getByRole('textbox').fill('Win')
  await page.keyboard.type('ti')
  await page.keyboard.press('ArrowLeft')
  await expect(dialog.getByRole('textbox')).toHaveValue('Winti')
  await dialog.getByRole('textbox').fill('Winter')
  await page.keyboard.press('Enter')
  await expect(dialog).toHaveCount(0)
  await expect(picture(page, '0000.jpg')).toBeVisible()
  const albums = page.getByRole('list', { name: 'Albums' })
  await expect(albums).toContainText('Winter')
  await expect(albums).toContainText('Holiday')
  await albums.getByRole('button', { name: 'Remove from album Holiday' }).click()
  await expect(albums).not.toContainText('Holiday')
  await page.reload()
  await page.getByRole('button', { name: 'Details' }).click()
  await expect(albums).toContainText('Winter')
  await expect(albums).not.toContainText('Holiday')
})

test.describe('with touch', () => {
  test.use({ hasTouch: true, viewport: { width: 384, height: 824 } })
  test('a tap on a suggestion adds a tag, and does not open the keyboard', async ({ page, gallery }) => {
    gallery.photos('one', 2)
    await gallery.add('one')
    await gallery.api('POST', '/api/items/tags', { item_ids: [await gallery.id('0001.jpg')], add: ['beach'] })
    await page.goto(gallery.url)
    await tiles(page).first().tap()
    await page.getByRole('button', { name: 'Details' }).tap()
    await page.getByRole('option', { name: 'beach' }).tap()
    await expect(chips(page)).toHaveText(['beach'])
    await expect(field(page)).not.toBeFocused()
    await page.getByRole('button', { name: 'Remove tag beach' }).tap()
    await expect(chips(page)).toHaveCount(0)
    await expect(field(page)).not.toBeFocused()
    await field(page).tap()
    await page.keyboard.type('be')
    await page.getByRole('option', { name: 'New tag be' }).tap()
    await expect(chips(page)).toHaveText(['be'])
  })
})
