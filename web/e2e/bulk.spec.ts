import type { Page } from '@playwright/test'
import { expect, scrollPage, test, tiles, visibleNames } from './gallery'

const bar = (page: Page) => page.getByRole('region', { name: 'Selection' })
const check = (page: Page, name: string) => page.getByRole('button', { name: `Select ${name}` })
const tile = (page: Page, name: string) => page.getByRole('link', { name: `${name},` })
const checked = (page: Page) => page.locator('.tile.selected').count()

test('tag and add 3 items in one action', async ({ page, gallery }) => {
  gallery.photos('one', 6)
  await gallery.add('one')
  const writes: string[] = []
  page.on('request', (request) => request.method() === 'POST' && writes.push(new URL(request.url()).pathname))
  await page.goto(gallery.url)
  await tile(page, '0001.jpg').hover()
  await check(page, '0001.jpg').click()
  await tile(page, '0003.jpg').click({ modifiers: ['ControlOrMeta'] })
  await tile(page, '0004.jpg').click() // while something is selected, a plain click selects
  await expect(bar(page)).toContainText('3 selected')
  await expect(page).toHaveURL(`${gallery.url}/`)

  await page.keyboard.press('t')
  const tags = page.getByRole('dialog', { name: 'Tags of 3 items' })
  await expect(tags).toBeVisible()
  await tags.getByRole('combobox').fill('beach')
  await page.keyboard.press('Enter')
  await tags.getByRole('combobox').fill('anna')
  await tags.getByRole('button', { name: 'Add to 3 items' }).click() // without Enter for the last one
  await expect(bar(page)).toContainText('Added “beach”, “anna” to 3 items.')
  expect(await gallery.names('?tag=beach&tag=anna')).toEqual(['0001.jpg', '0003.jpg', '0004.jpg'])

  await bar(page).getByRole('button', { name: 'Add to album' }).click()
  const albums = page.getByRole('dialog', { name: 'Add 3 items to album' })
  await albums.getByRole('textbox').fill('Holiday')
  await albums.getByRole('button', { name: 'New album Holiday' }).click()
  await expect(bar(page)).toContainText('Added 3 items to “Holiday”.')
  expect(writes).toEqual(['/api/items/tags', '/api/albums', '/api/albums/1/items'])

  await bar(page).getByRole('button', { name: 'Tags' }).click()
  await tags.getByText('Remove tags').click()
  await tags.getByRole('combobox').fill('ann')
  await page.keyboard.press('Enter')
  await page.keyboard.press('Enter') // the empty field sends the form
  await expect(bar(page)).toContainText('Removed “anna” from 3 items.')
  expect(await gallery.names('?tag=anna')).toEqual([])

  await page.keyboard.press('Escape')
  await expect(bar(page).getByText('3 selected')).toHaveCount(0)
  expect(await checked(page)).toBe(0)

  // Remove from the album that is shown.
  await page.goto(`${gallery.url}/?album=1`)
  await expect(tiles(page)).toHaveCount(3)
  await tile(page, '0003.jpg').click({ modifiers: ['ControlOrMeta'] })
  await bar(page).getByRole('button', { name: 'Remove from this album' }).click()
  await expect.poll(() => visibleNames(page)).toEqual(['0001.jpg', '0004.jpg'])
  expect(await gallery.names()).toHaveLength(6)
})

test('1,200 items with a failed group', async ({ page, gallery }) => {
  gallery.photos('many', 1200)
  await gallery.add('many')
  await page.goto(gallery.url)
  await expect(page.getByText('1,200 items')).toBeVisible()
  await tile(page, '0000.jpg').click({ modifiers: ['ControlOrMeta'] })
  await bar(page).getByRole('button', { name: 'Select all 1,200' }).click()
  await expect(bar(page)).toContainText('1,200 selected')

  const groups: number[] = []
  await page.route('**/api/items/tags', async (route) => {
    groups.push((route.request().postDataJSON() as { item_ids: number[] }).item_ids.length)
    if (groups.length === 2) {
      await route.fulfill({ status: 500, json: { error: { code: 'x', message: 'The disk is full.' } } })
    } else await route.continue()
  })
  await page.keyboard.press('t')
  await expect(page.getByRole('dialog').getByRole('combobox')).toBeFocused()
  await page.keyboard.type('trip')
  await page.keyboard.press('Enter')
  await page.keyboard.press('Enter')
  await expect(bar(page)).toContainText('500 of 1,200 done')
  await expect(bar(page).getByRole('alert')).toHaveText('The disk is full.')
  // The failed group changed nothing, and nothing was sent after it.
  expect(groups).toEqual([500, 500])
  expect(await gallery.api('GET', '/api/items/count?tag=trip')).toEqual({ count: 500 })

  await bar(page).getByRole('button', { name: 'Try the other 700' }).click()
  await expect(bar(page)).toContainText('Added “trip” to 1,200 items.')
  expect(groups).toEqual([500, 500, 500, 200])
  expect(await gallery.api('GET', '/api/items/count?tag=trip')).toEqual({ count: 1200 })
})

test('a range, also across pages that are not loaded', async ({ page, gallery }) => {
  gallery.photos('many', 2500)
  await gallery.add('many')
  await page.goto(gallery.url)
  await expect(page.getByText('2,500 items')).toBeVisible()
  await tile(page, '0002.jpg').hover()
  await check(page, '0002.jpg').click()
  await tile(page, '0006.jpg').click({ modifiers: ['Shift'] })
  await expect(bar(page)).toContainText('5 selected')
  await scrollPage(page, { part: 0.9 })
  const last = (await visibleNames(page))[20]!
  await tile(page, last).click({ modifiers: ['Shift'] })
  await expect(bar(page)).toContainText(`${(Number(last.slice(0, 4)) - 1).toLocaleString('en')} selected`)
  await bar(page).getByRole('button', { name: 'Clear the selection' }).click()
  await expect(bar(page)).toHaveCount(0)
})

test('the keyboard selects with Space', async ({ page, gallery }) => {
  gallery.photos('one', 6)
  await gallery.add('one')
  await page.goto(gallery.url)
  await tile(page, '0000.jpg').focus()
  await page.keyboard.press('Space')
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('Shift+Space')
  await expect(bar(page)).toContainText('3 selected')
  await expect(page.getByRole('link', { name: /0001\.jpg.*selected/ })).toBeVisible()
  // Escape in a dialog closes only the dialog.
  await page.keyboard.press('t')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(bar(page)).toContainText('3 selected')
  await expect(tile(page, '0002.jpg')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(bar(page)).toHaveCount(0)
})

test('another view and an open item', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(gallery.url)
  await tile(page, '0000.jpg').click({ modifiers: ['ControlOrMeta'] })
  await page.getByLabel('Sort').selectOption('Oldest first')
  await expect(bar(page)).toHaveCount(0)
  await tile(page, '0000.jpg').click()
  await expect(page).toHaveURL(/\/item\//)
})

test.describe('with touch', () => {
  test.use({ hasTouch: true, viewport: { width: 384, height: 824 } })
  test('a long press selects, and then a tap', async ({ page, gallery, browserName }) => {
    gallery.photos('one', 30)
    await gallery.add('one')
    await page.goto(gallery.url)
    const box = (await tile(page, '0004.jpg').boundingBox())!
    const at = { clientX: box.x + 30, clientY: box.y + 60, pointerType: 'touch', isPrimary: true, bubbles: true }
    const link = tile(page, '0004.jpg')
    // A finger that moves is a scroll.
    await link.dispatchEvent('pointerdown', at)
    await link.dispatchEvent('pointermove', { ...at, clientY: at.clientY - 30 })
    await page.waitForTimeout(600)
    expect(await checked(page)).toBe(0)
    if (browserName === 'chromium') {
      // Real touch events, with the click that the browser makes of them.
      const session = await page.context().newCDPSession(page)
      const touchPoints = [{ x: at.clientX, y: at.clientY }]
      await session.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints })
      await expect(bar(page)).toContainText('1 selected')
      await session.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
    } else {
      await link.dispatchEvent('pointerdown', at)
      await expect(bar(page)).toContainText('1 selected')
      await link.dispatchEvent('pointerup', at)
      await link.dispatchEvent('click')
    }
    await page.waitForTimeout(100)
    await expect(bar(page)).toContainText('1 selected')
    await tile(page, '0005.jpg').tap()
    await expect(bar(page)).toContainText('2 selected')
    await tile(page, '0004.jpg').tap()
    await expect(bar(page)).toContainText('1 selected')
    await expect(page).toHaveURL(`${gallery.url}/`)
    await bar(page).getByRole('button', { name: 'Clear the selection' }).tap()
    await tile(page, '0005.jpg').tap()
    await expect(page).toHaveURL(/\/item\//)
  })
})

test('a long press with a pen selects, one with the mouse does not', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(gallery.url)
  const link = tile(page, '0001.jpg')
  const box = (await link.boundingBox())!
  const at = { clientX: box.x + 30, clientY: box.y + 60, isPrimary: true, bubbles: true }
  await link.dispatchEvent('pointerdown', { ...at, pointerType: 'mouse' })
  await page.waitForTimeout(600)
  expect(await checked(page)).toBe(0)
  await link.dispatchEvent('pointerup', { ...at, pointerType: 'mouse' })

  await link.dispatchEvent('pointerdown', { ...at, pointerType: 'pen' })
  await expect(bar(page)).toContainText('1 selected')
  // The long press must not open the menu of the browser.
  expect(await link.evaluate((node) => node.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true })))).toBe(false)
  await link.dispatchEvent('pointerup', { ...at, pointerType: 'pen' })
  await link.dispatchEvent('click')
  await expect(bar(page)).toContainText('1 selected')
  await expect(page).toHaveURL(`${gallery.url}/`)
})

test('Enter and the button take exactly the name that is typed', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  const id = await gallery.id('0001.jpg')
  await gallery.api('POST', '/api/albums', { name: 'Winter 2019', kind: 'manual' })
  await gallery.api('POST', '/api/items/tags', { item_ids: [id], add: ['Annabel'] })
  await page.goto(gallery.url)
  await tile(page, '0000.jpg').click({ modifiers: ['ControlOrMeta'] })
  await bar(page).getByRole('button', { name: 'Add to album' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('textbox').fill('winter 2019')
  await expect(dialog.getByRole('button', { name: 'Winter 2019' })).toHaveAttribute('aria-current', 'true')
  await dialog.getByRole('textbox').fill('Winter')
  await expect(dialog.getByRole('button', { name: 'Winter 2019' })).not.toHaveAttribute('aria-current')
  await expect(dialog.getByRole('button', { name: 'New album Winter' })).toHaveAttribute('aria-current', 'true')
  await dialog.getByRole('textbox').press('Enter')
  await expect(bar(page)).toContainText('Added 1 item to “Winter”.')

  await bar(page).getByRole('button', { name: 'Tags' }).click()
  await dialog.getByRole('combobox').fill('Anna')
  await dialog.getByRole('button', { name: 'Add to 1 item' }).click()
  await expect(bar(page)).toContainText('Added “Anna” to 1 item.')
  await bar(page).getByRole('button', { name: 'Tags' }).click()
  await dialog.getByText('Remove tags').click()
  await dialog.getByRole('combobox').fill('Ann')
  await dialog.getByRole('button', { name: 'Remove from 1 item' }).click()
  await expect(dialog.getByRole('alert')).toHaveText('No tag is named “Ann”. Choose one from the list.')
  await dialog.getByRole('option', { name: /^Anna \d/ }).click()
  await dialog.getByRole('button', { name: 'Remove from 1 item' }).click()
  await expect(bar(page)).toContainText('Removed “Anna” from 1 item.')
})
