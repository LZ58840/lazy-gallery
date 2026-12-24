// Requests that fail, answers that come late, and what the user does in the meantime.
import type { Page } from '@playwright/test'
import { expect, test, tiles, visibleNames, type Gallery } from './gallery'

const bar = (page: Page) => page.getByRole('region', { name: 'Selection' })
const picture = (page: Page, name: string) => page.getByRole('dialog', { name, exact: true })
const chips = (page: Page) => page.getByRole('list', { name: 'Tags', exact: true }).getByRole('listitem')
const field = (page: Page) => page.getByRole('combobox', { name: 'Add a tag' })
const count = async (gallery: Gallery, query: string) =>
  (await gallery.api<{ count: number }>('GET', `/api/items/count?${query}`)).count
const tag = async (gallery: Gallery, name: string, add: string[]) =>
  gallery.api('POST', '/api/items/tags', { item_ids: [await gallery.id(name)], add })

const BROKEN = { status: 500, json: { error: { code: 'x', message: 'Something broke.' } } }

/** The next request to this address fails. Returns how many have failed. */
async function failOnce(page: Page, address: string | RegExp) {
  let failed = 0
  await page.route(address, (route) => (failed ? route.fallback() : (failed++, route.fulfill(BROKEN))))
  return () => failed
}

/** Holds the requests to this address until the returned function is called. */
async function hold(page: Page, address: string | RegExp) {
  let release = () => {}
  const released = new Promise<void>((done) => (release = done))
  await page.route(address, async (route) => {
    await released
    await route.fallback().catch(() => {}) // the page can have stopped the request
  })
  return () => release()
}

/** The page asks for the status now, and sees each change of the library. */
const askStatus = async (page: Page) => {
  const answer = page.waitForResponse('**/api/status')
  await page.evaluate(() => void document.dispatchEvent(new Event('visibilitychange')))
  await answer
}

/** Two albums with the same 600 items. The page shows the first one, with all of them selected. */
async function twoAlbums(page: Page, gallery: Gallery) {
  gallery.photos('many', 600)
  await gallery.add('many')
  const pages = [await gallery.api<{ items: { id: number }[] }>('GET', '/api/items?limit=500')]
  pages.push(await gallery.api('GET', '/api/items?limit=500&position=500'))
  for (const name of ['First', 'Second']) {
    const { id } = await gallery.api<{ id: number }>('POST', '/api/albums', { name, kind: 'manual' })
    for (const { items } of pages) {
      await gallery.api('POST', `/api/albums/${id}/items`, { add: items.map((item) => item.id) })
    }
    expect(await count(gallery, `album=${id}`)).toBe(600)
  }
  await page.goto(`${gallery.url}/?album=1`)
  await page.getByRole('link', { name: '0000.jpg,' }).click({ modifiers: ['ControlOrMeta'] })
  await bar(page).getByRole('button', { name: 'Select all 600' }).click()
  await expect(bar(page)).toContainText('600 selected')
}

/** The second group of a removal waits for the returned function, and then fails. */
async function failSecondGroup(page: Page) {
  let release = () => {}
  const released = new Promise<void>((done) => (release = done))
  let groups = 0
  await page.route('**/api/albums/*/items', async (route) => {
    if (++groups !== 2) return route.fallback()
    await released
    return route.fulfill(BROKEN)
  })
  return () => release()
}

test('a removal stays with its album after a change of the view', async ({ page, gallery }) => {
  await twoAlbums(page, gallery)
  const fail = await failSecondGroup(page)
  await bar(page).getByRole('button', { name: 'Remove from this album' }).click()
  await expect(bar(page)).toContainText('500 of 600 done')
  await page.getByRole('button', { name: 'Album: First' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Second' }).click()
  await expect(page).toHaveURL(`${gallery.url}/?album=2`)
  fail()
  await bar(page).getByRole('button', { name: 'Try the other 100' }).click()
  await expect(bar(page)).toContainText('Removed 600 items')
  expect(await count(gallery, 'album=2')).toBe(600)
  expect(await count(gallery, 'album=1')).toBe(0)
  await expect(bar(page)).toContainText('from “First”.')
})

test('a bulk change goes on in another view, and its failure is shown there', async ({ page, gallery }) => {
  await twoAlbums(page, gallery)
  const fail = await failSecondGroup(page)
  await bar(page).getByRole('button', { name: 'Remove from this album' }).click()
  await expect(bar(page)).toContainText('500 of 600 done')
  await page.getByRole('link', { name: 'Albums', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Albums' })).toBeVisible()
  await expect(bar(page)).toContainText('500 of 600 done')
  fail()
  await expect(bar(page).getByRole('alert')).toHaveText('Something broke.')
  await bar(page).getByRole('button', { name: 'Try the other 100' }).click()
  await expect(bar(page)).toContainText('Removed 600 items from “First”.')
  expect(await count(gallery, 'album=1')).toBe(0)
})

test('after a failed filter change, "Try again" opens the new view', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  gallery.photo('one/film.mp4')
  await gallery.add('one')
  await page.goto(gallery.url)
  await expect(tiles(page)).toHaveCount(3)
  const failed = await failOnce(page, /\/api\/items\?.*type=video/)
  await page.getByText('Videos', { exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Something broke.')
  expect(failed()).toBe(1)
  await expect(tiles(page)).toHaveCount(0) // the items of the old filter would look like the result
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect.poll(() => visibleNames(page)).toEqual(['film.mp4'])
  await expect(page.getByText('1 item', { exact: true })).toBeVisible()
})

for (const [kind, address] of [
  ['list', /\/api\/items\?/],
  ['count', /\/api\/items\/count/],
] as const) {
  test(`a grid whose ${kind} request failed recovers`, async ({ page, gallery }) => {
    gallery.photos('one', 3)
    await gallery.add('one')
    const failed = await failOnce(page, address)
    await page.goto(gallery.url)
    await expect(page.getByRole('alert')).toContainText('Something broke.')
    expect(failed()).toBe(1)
    await page.getByRole('button', { name: 'Try again' }).click()
    await expect(tiles(page)).toHaveCount(3)
    await expect(page.getByText('3 items')).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
  })

  test(`a refresh of the grid whose ${kind} request failed is done later`, async ({ page, gallery }) => {
    gallery.photos('one', 3)
    await gallery.add('one')
    await page.goto(gallery.url)
    await expect(page.getByText('3 items')).toBeVisible()
    await askStatus(page)
    gallery.photo('one/new.jpg', '2025-01-01T12:00:00Z')
    await gallery.scan()
    const failed = await failOnce(page, address)
    await askStatus(page)
    await expect.poll(failed).toBe(1)
    await expect(page.getByRole('alert')).toHaveCount(0)
    await askStatus(page)
    await expect(tiles(page)).toHaveCount(4)
    await expect(page.getByText('4 items')).toBeVisible()
  })
}

for (const [kind, address] of [
  ['item', /\/api\/items\/\d+$/],
  ['neighbors', /\/neighbors/],
] as const) {
  test(`an item whose ${kind} request failed recovers`, async ({ page, gallery }) => {
    gallery.photos('one', 3)
    await gallery.add('one')
    await page.goto(gallery.url)
    const failed = await failOnce(page, address)
    await tiles(page).first().click()
    await expect(page.getByRole('alert')).toContainText('Something broke.')
    expect(failed()).toBe(1)
    await page.getByRole('button', { name: 'Try again' }).click()
    await expect(picture(page, '0000.jpg')).toBeVisible()
    await expect(page.getByText('1 of 3')).toBeVisible()
    await page.keyboard.press('ArrowRight')
    await expect(picture(page, '0001.jpg')).toBeVisible()
  })

  test(`a failed ${kind} request in the background keeps the item and the typed text`, async ({ page, gallery }) => {
    gallery.photo('one/film.jpg')
    await gallery.add('one')
    await page.goto(`${gallery.url}/item/${await gallery.id('film.jpg')}`)
    await expect(picture(page, 'film.jpg')).toBeVisible()
    await page.keyboard.press('t')
    await expect(field(page)).toBeFocused()
    await page.keyboard.type('bea')
    await askStatus(page)
    await tag(gallery, 'film.jpg', ['new'])
    const failed = await failOnce(page, address)
    await askStatus(page)
    await expect.poll(failed).toBe(1)
    await page.waitForTimeout(200)
    await expect(picture(page, 'film.jpg')).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    await askStatus(page) // it tries again, although nothing else has changed
    await expect(chips(page)).toHaveText(['new'])
    await expect(field(page)).toHaveValue('bea')
  })
}

test('changes while the next item loads never reach the wrong item', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  for (const name of ['0000.jpg', '0001.jpg']) await tag(gallery, name, ['same'])
  const ids = [await gallery.id('0000.jpg'), await gallery.id('0001.jpg')]
  await gallery.api('POST', '/api/albums', { name: 'Both', kind: 'manual', item_ids: ids })
  await page.goto(`${gallery.url}/item/${ids[0]}`)
  await expect(picture(page, '0000.jpg')).toBeVisible()
  await page.keyboard.press('t')
  await expect(field(page)).toBeFocused()
  await expect(chips(page)).toHaveText(['same'])
  const release = await hold(page, `**/api/items/${ids[1]}/neighbors*`)
  await page.keyboard.press('ArrowRight')
  // The page says that it shows no item now, and the tags and albums of the old one are gone.
  await expect(page.getByText('Loading the next item')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Remove tag same' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Remove from album Both' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Add to album' })).toHaveAttribute('aria-disabled', 'true')
  // A fast user types on. The tag is for the item that loads.
  await page.keyboard.type('fast')
  await page.keyboard.press('Enter')
  await expect(page.getByText('Added fast to the next item')).toBeVisible()
  await page.keyboard.type('slo')
  release()
  await expect(picture(page, '0001.jpg')).toBeVisible()
  await expect(chips(page)).toHaveText(['fast', 'same'])
  await expect(field(page)).toHaveValue('slo')
  await expect(page.getByText('Loading the next item')).toHaveCount(0)
  expect(await gallery.names('?tag=fast')).toEqual(['0001.jpg'])
  await page.getByRole('button', { name: 'Remove tag same' }).click()
  await expect(chips(page)).toHaveText(['fast'])
  await expect.poll(() => gallery.names('?tag=same')).toEqual(['0000.jpg'])
  await page.getByRole('button', { name: 'Remove from album Both' }).click()
  await expect.poll(() => count(gallery, 'album=1')).toBe(1)
})

test('the tags of the old item are offered for the next one while it loads', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await tag(gallery, '0000.jpg', ['beach', 'sea'])
  await tag(gallery, '0002.jpg', ['beach party'])
  await page.goto(`${gallery.url}/item/${await gallery.id('0000.jpg')}`)
  await expect(picture(page, '0000.jpg')).toBeVisible()
  await page.keyboard.press('t')
  await expect(chips(page)).toHaveText(['beach', 'sea'])
  const release = await hold(page, `**/api/items/${await gallery.id('0001.jpg')}/neighbors*`)
  await page.keyboard.press('ArrowRight')
  await expect(page.getByText('Loading the next item')).toBeVisible()
  await page.keyboard.type('beach')
  await page.keyboard.press('Enter')
  await expect(page.getByText('Added beach to the next item')).toBeVisible()
  await page.keyboard.type('sea')
  await expect(page.getByText('This tag is already there')).toHaveCount(0)
  await page.keyboard.press('Enter')
  await expect(page.getByText('Added sea to the next item')).toBeVisible()
  release()
  await expect(picture(page, '0001.jpg')).toBeVisible()
  await expect(chips(page)).toHaveText(['beach', 'sea'])
  expect(await gallery.names('?tag=beach%20party')).toEqual(['0002.jpg'])
})

test('a late tag error names the item of the tag', async ({ page, gallery }) => {
  gallery.photos('one', 4)
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id('0000.jpg')}`)
  await expect(picture(page, '0000.jpg')).toBeVisible()
  await page.keyboard.press('t')
  await expect(field(page)).toBeFocused()
  await failOnce(page, '**/api/items/tags')
  const fail = await hold(page, '**/api/items/tags')
  const release = await hold(page, `**/api/items/${await gallery.id('0001.jpg')}/neighbors*`)
  await page.keyboard.press('ArrowRight')
  await expect(page.getByText('Loading the next item')).toBeVisible()
  await page.keyboard.type('late')
  await page.keyboard.press('Enter')
  release()
  await expect(picture(page, '0001.jpg')).toBeVisible()
  await page.keyboard.press('ArrowRight')
  await expect(picture(page, '0002.jpg')).toBeVisible()
  fail()
  await expect(page.getByRole('alert')).toHaveText('“late” was not added to 0001.jpg. Something broke.')
})

test('a late album error names its item', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  const item_ids = [await gallery.id('0000.jpg')]
  await gallery.api('POST', '/api/albums', { name: 'Best', kind: 'manual', item_ids })
  await page.goto(`${gallery.url}/item/${item_ids[0]}`)
  await page.getByRole('button', { name: 'Details' }).click()
  await failOnce(page, '**/api/albums/*/items')
  const fail = await hold(page, '**/api/albums/*/items')
  await page.getByRole('button', { name: 'Remove from album Best' }).click()
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(picture(page, '0001.jpg')).toBeVisible()
  fail()
  await expect(page.getByRole('alert')).toHaveText('The albums of 0000.jpg were not changed. Something broke.')
})

/** Holds the album change of one item until the returned function is called. */
async function holdAlbumChange(page: Page, id: number) {
  let release = () => {}
  const released = new Promise<void>((done) => (release = done))
  await page.route('**/api/albums/*/items', async (route) => {
    if ((route.request().postDataJSON() as { add: number[] }).add[0] === id) await released
    await route.fallback()
  })
  return () => release()
}

/** Opens 0000.jpg, adds it to the album Best, and goes to 0001.jpg while the answer is held. */
async function addAndGoOn(page: Page, gallery: Gallery) {
  gallery.photos('one', 2)
  await gallery.add('one')
  await gallery.api('POST', '/api/albums', { name: 'Best', kind: 'manual' })
  const ids = [await gallery.id('0000.jpg'), await gallery.id('0001.jpg')] as const
  const release = await holdAlbumChange(page, ids[0])
  await page.goto(`${gallery.url}/item/${ids[0]}`)
  await page.getByRole('button', { name: 'Details' }).click()
  const dialog = page.getByRole('dialog', { name: 'Add to album' })
  await page.getByRole('button', { name: 'Add to album' }).click()
  await dialog.getByRole('button', { name: 'Best' }).click()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(picture(page, '0001.jpg')).toBeVisible()
  await page.getByRole('button', { name: 'Add to album' }).click()
  await expect(dialog).toBeVisible()
  const finish = async () => {
    const answer = page.waitForResponse('**/api/albums/*/items')
    release()
    await answer
    await page.waitForTimeout(300)
  }
  return { dialog, finish, next: ids[1] }
}

test('a late album change does not close the dialog of the next item', async ({ page, gallery }) => {
  const { dialog, finish } = await addAndGoOn(page, gallery)
  await dialog.getByRole('textbox').fill('Bes')
  await finish()
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('textbox')).toHaveValue('Bes')
  expect(await gallery.names('?album=1')).toEqual(['0000.jpg'])
})

test('a late album change does not touch the change of the next item', async ({ page, gallery }) => {
  const { dialog, finish, next } = await addAndGoOn(page, gallery)
  const best = dialog.getByRole('button', { name: 'Best' })
  await expect(best).toBeEnabled()
  await failOnce(page, '**/api/albums/*/items')
  await best.click()
  await expect(dialog.getByRole('alert')).toHaveText('The albums of 0001.jpg were not changed. Something broke.')
  const release = await holdAlbumChange(page, next)
  await best.click()
  await expect(best).toBeDisabled()
  await finish()
  await expect(best).toBeDisabled()
  release()
  await expect(dialog).toHaveCount(0)
  await expect.poll(() => count(gallery, 'album=1')).toBe(2)
})

/** Selects 0000.jpg and sends a new album for it, which waits for the returned function. */
async function holdNewAlbum(page: Page, gallery: Gallery, broken = false) {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(`${gallery.url}/status`)
  await page.getByRole('link', { name: 'Library', exact: true }).click()
  await page.getByRole('link', { name: '0000.jpg,' }).click({ modifiers: ['ControlOrMeta'] })
  await bar(page).getByRole('button', { name: 'Add to album' }).click()
  if (broken) {
    await page.route('**/api/albums', (route) =>
      route.request().method() === 'POST' ? route.fulfill(BROKEN) : route.fallback(),
    )
  }
  const release = await hold(page, '**/api/albums')
  const sent = page.waitForRequest((request) => request.method() === 'POST' && request.url().endsWith('/api/albums'))
  await page.getByRole('dialog').getByRole('textbox').fill('Late')
  await page.keyboard.press('Enter')
  await sent
  return release
}

async function closeDialog(page: Page) {
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
}

test('an album that could not be made is named after the dialog is closed', async ({ page, gallery }) => {
  const release = await holdNewAlbum(page, gallery, true)
  await closeDialog(page)
  release()
  await expect(bar(page)).toContainText('The album “Late” was not made. Something broke.')
})

test('an album that could not be made is named in another view, also next to a failed change', async ({ page, gallery }) => {
  const release = await holdNewAlbum(page, gallery, true)
  await page.goBack() // the dialog is still open
  await expect(page).toHaveURL(`${gallery.url}/status`)
  await page.getByRole('link', { name: 'Library', exact: true }).click()
  await failTag(page)
  await page.getByRole('link', { name: 'Status', exact: true }).click()
  release()
  await expect(bar(page)).toContainText('The album “Late” was not made. Something broke.')
  await expect(bar(page).getByRole('button', { name: 'Try the other 1' })).toBeVisible()
})

/** Adds a tag to 0001.jpg in the grid, which fails. */
async function failTag(page: Page) {
  await page.getByRole('link', { name: '0001.jpg,' }).click({ modifiers: ['ControlOrMeta'] })
  await failOnce(page, '**/api/items/tags')
  await bar(page).getByRole('button', { name: 'Tags' }).click()
  await page.getByRole('dialog').getByRole('combobox').fill('trip')
  await page.getByRole('dialog').getByRole('button', { name: 'Add to 1 item' }).click()
  await expect(bar(page).getByRole('alert')).toHaveText('Something broke.')
}

test('no other bulk change can start while an album is made', async ({ page, gallery }) => {
  const release = await holdNewAlbum(page, gallery)
  await closeDialog(page)
  await expect(bar(page).getByRole('button', { name: 'Tags' })).toBeDisabled()
  await expect(bar(page).getByRole('button', { name: 'Add to album' })).toBeDisabled()
  release()
  await expect(bar(page)).toContainText('Added 1 item to “Late”.')
  await expect(bar(page).getByRole('button', { name: 'Tags' })).toBeEnabled()
})

test('a late album waits for a bulk change that failed', async ({ page, gallery }) => {
  const release = await holdNewAlbum(page, gallery)
  await closeDialog(page)
  await page.getByRole('link', { name: 'Status', exact: true }).click()
  await expect(tiles(page)).toHaveCount(0)
  await page.getByRole('link', { name: 'Library', exact: true }).click()
  await failTag(page)
  const made = page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith('/api/albums'))
  release()
  await made
  await page.waitForTimeout(300)
  await expect(bar(page).getByRole('alert')).toHaveText('Something broke.')
  expect(await count(gallery, 'album=1')).toBe(0)
  await bar(page).getByRole('button', { name: 'Try the other 1' }).click()
  await expect(bar(page)).toContainText('Added 1 item to “Late”.')
  expect(await gallery.names('?tag=trip')).toEqual(['0001.jpg'])
  expect(await gallery.names('?album=1')).toEqual(['0000.jpg'])
})

test('the focus stays on "Next" while the items load', async ({ page, gallery }) => {
  gallery.photos('one', 3)
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id('0000.jpg')}`)
  const next = page.getByRole('button', { name: 'Next' })
  await next.focus()
  const release = await hold(page, `**/api/items/${await gallery.id('0001.jpg')}/neighbors*`)
  await page.keyboard.press('Enter')
  await expect(next).toHaveAttribute('aria-disabled', 'true')
  await expect(next).toBeFocused()
  await page.keyboard.press('Enter') // nothing happens
  release()
  await expect(picture(page, '0001.jpg')).toBeVisible()
  await expect(next).toHaveAttribute('aria-disabled', 'false')
  await expect(next).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(picture(page, '0002.jpg')).toBeVisible()
  // The last item has no next one. The focus must not leave the viewer.
  await expect(next).toHaveCount(0)
  await expect(picture(page, '0002.jpg')).toBeFocused()
})

test('a double click on close goes back one page', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(gallery.url)
  await page.getByText('Photos', { exact: true }).click()
  await expect(page).toHaveURL(`${gallery.url}/?type=photo`)
  await tiles(page).first().click()
  await expect(picture(page, '0000.jpg')).toBeVisible()
  await page.getByRole('button', { name: 'Back to the grid' }).evaluate((button: HTMLElement) => {
    button.click()
    button.click()
  })
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForTimeout(300)
  await expect(page).toHaveURL(`${gallery.url}/?type=photo`)
})

test('the dialog to remove a folder shows only the number of this folder', async ({ page, gallery }) => {
  gallery.photos('one', 1)
  gallery.photos('two', 3)
  const { id } = await gallery.add('one')
  await gallery.add('two')
  await page.goto(`${gallery.url}/folders`)
  const release = await hold(page, `**/api/folders/${id}/removal`)
  await page.getByRole('button', { name: 'Remove one' }).click()
  await page.getByRole('button', { name: 'Cancel' }).click()
  await page.getByRole('button', { name: 'Remove two' }).click()
  await expect(page.getByRole('dialog')).toContainText('3 items will be hidden')
  const late = page.waitForResponse(`**/api/folders/${id}/removal`)
  release()
  await late
  await page.waitForTimeout(200)
  await expect(page.getByRole('dialog')).toContainText('3 items will be hidden')
})

test('the keys of the viewer do nothing in a dialog', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(`${gallery.url}/item/${await gallery.id('0000.jpg')}`)
  await page.getByRole('button', { name: 'Details' }).click()
  await page.getByRole('button', { name: 'Add to album' }).click()
  const dialog = page.getByRole('dialog', { name: 'Add to album' })
  // After a click on the text of the dialog, no control has the focus.
  await dialog.getByRole('heading').click()
  await page.keyboard.press('ArrowRight')
  await page.waitForTimeout(200)
  await expect(dialog).toBeVisible()
  await expect(picture(page, '0001.jpg')).toHaveCount(0)
})

test('a touch that moves a little shows the controls of the slideshow', async ({ page, gallery }) => {
  gallery.photos('one', 2)
  await gallery.add('one')
  await page.goto(`${gallery.url}/play?seconds=60`)
  const opacity = () =>
    page.getByRole('button', { name: 'Pause' }).evaluate((node) => getComputedStyle(node.parentElement!).opacity)
  const touch = () =>
    page.locator('.stage').evaluate((node: HTMLElement) => {
      for (const type of ['pointerdown', 'pointermove', 'pointerup']) {
        node.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerType: 'touch' }))
      }
      node.click()
    })
  await expect.poll(opacity).toBe('0')
  await touch()
  await expect.poll(opacity).toBe('1')
  await touch()
  await expect.poll(opacity, { timeout: 1500 }).toBe('0')
})
