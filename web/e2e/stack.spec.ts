import { rmSync } from 'node:fs'
import { join } from 'node:path'
import type { Page } from '@playwright/test'
import { expect, expectBetweenArrows, expectMoving, test, timeOf, video, type Gallery } from './gallery'

/** Holds back the hash jobs, so that new copies stay separate items for now. */
const holdHashes = (gallery: Gallery) =>
  gallery.sql(`CREATE TRIGGER hold AFTER INSERT ON jobs WHEN NEW.kind = 'hash'
    BEGIN UPDATE jobs SET state = 'held' WHERE id = NEW.id; END`)

/** Lets the hash jobs run. The copies then merge into the first item. */
async function merge(gallery: Gallery, id: number, into: number) {
  await gallery.sql(`DROP TRIGGER hold; DELETE FROM jobs WHERE state = 'held'`)
  await gallery.api('POST', '/api/scans')
  await expect
    .poll(async () => (await gallery.api<{ id: number }>('GET', `/api/items/${id}`)).id, { timeout: 20_000 })
    .toBe(into)
}

/** The page asks for the status, as it does every 10 seconds. */
const askStatus = (page: Page) =>
  page.evaluate(() => void document.dispatchEvent(new Event('visibilitychange')))

async function twoCopies(gallery: Gallery, fixture: string): Promise<[first: number, copy: number]> {
  gallery.fixture(fixture, 'one/first.mp4')
  await gallery.add('one')
  await holdHashes(gallery)
  gallery.fixture(fixture, 'two/copy.mp4', '2024-02-01T12:00:00Z')
  gallery.photo('two/after.jpg', '2023-01-01T12:00:00Z')
  await gallery.add('two')
  return [await gallery.id('first.mp4'), await gallery.id('copy.mp4')]
}

test('the viewer shows all paths of a stack', async ({ page, gallery }) => {
  const content = gallery.photo('one/a.jpg')
  gallery.photo('one/sub/b.jpg', '2024-02-01T12:00:00Z', content)
  gallery.photo('two/c.jpg', '2024-03-01T12:00:00Z', content)
  await gallery.add('one')
  await gallery.add('two')
  await page.goto(gallery.url)
  await page.getByRole('link', { name: /3 copies/ }).click()
  await page.getByRole('button', { name: 'Details' }).click()
  const files = page.getByRole('complementary', { name: 'Details' }).getByRole('listitem')
  await expect(files).toHaveCount(3)
  for (const path of ['a.jpg', 'sub/b.jpg', 'c.jpg']) await expect(files.filter({ hasText: path }).first()).toBeVisible()
})

for (const [kind, fixture] of [
  ['direct', 'direct/h264_aac.mp4'],
  ['converted', 'mpeg4/mpeg4_mp3.avi'],
] as const) {
  test(`a ${kind} video plays on while its copy merges`, async ({ page, gallery }) => {
    const [first, copy] = await twoCopies(gallery, fixture)
    expect(first).not.toBe(copy)
    await page.goto(`${gallery.url}/item/${copy}`)
    await page.getByRole('button', { name: 'Play', exact: true }).click()
    await expectMoving(page)
    const source = await video(page).evaluate((node: HTMLVideoElement) => {
      node.loop = true // the merge can take longer than the video
      node.dataset.same = 'yes'
      return node.currentSrc
    })
    await merge(gallery, copy, first)
    await askStatus(page)
    await expect(page).toHaveURL(`${gallery.url}/item/${first}`)
    await page.getByRole('button', { name: 'Details' }).click()
    await expect(page.getByRole('complementary', { name: 'Details' }).getByRole('listitem')).toHaveCount(2)
    expect(await video(page).evaluate((node: HTMLVideoElement) => [node.dataset.same, node.currentSrc])).toEqual(['yes', source])
    // A seek still reaches the file or the session.
    await video(page).evaluate((node: HTMLVideoElement) => {
      node.loop = false
      node.currentTime = 6
    })
    await expectMoving(page, 6)
    await expect(page.getByRole('alert')).toHaveCount(0)
  })
}

test('a slideshow goes on while the copy on the screen merges', async ({ page, gallery }) => {
  const [first, copy] = await twoCopies(gallery, 'mpeg4/mpeg4_mp3.avi')
  await page.goto(`${gallery.url}/?folder=two`)
  await page.getByRole('button', { name: 'Start slideshow' }).click()
  await expectMoving(page)
  await video(page).evaluate((node: HTMLVideoElement) => {
    node.loop = true
    node.dataset.same = 'yes'
  })
  await merge(gallery, copy, first)
  await askStatus(page)
  const before = await timeOf(page)
  await expect.poll(async () => Math.abs((await timeOf(page)) - before)).toBeGreaterThan(0.5)
  await video(page).evaluate((node: HTMLVideoElement) => {
    node.loop = false
    node.currentTime = 9
  })
  await expect(page.getByRole('img', { name: 'after.jpg' })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(/skipped/i)).toHaveCount(0)
  expect(await video(page).evaluate((node) => node.dataset.same)).toBe('yes')
})

test('a video without a file has no download, and its message is not under the arrows', async ({ page, gallery }) => {
  await page.setViewportSize({ width: 384, height: 824 })
  gallery.photo('one/1.jpg', '2024-01-03T12:00:00Z')
  gallery.fixture('direct/h264_aac.mp4', 'one/2.mp4', '2024-01-02T12:00:00Z')
  gallery.photo('one/3.jpg', '2024-01-01T12:00:00Z')
  await gallery.add('one')
  const id = await gallery.id('2.mp4')
  rmSync(join(gallery.media, 'one/2.mp4'))
  const message = page.getByText('The file of this video cannot be read.')
  const download = page.getByRole('link', { name: 'Download original' })
  await page.goto(`${gallery.url}/item/${id}`)
  await expect(message).toBeVisible({ timeout: 20_000 })
  await expect(download).toHaveCount(2)
  await expectBetweenArrows(page, message)
  await gallery.scan()
  await page.goto(`${gallery.url}/item/${id}`)
  await expect(message).toBeVisible({ timeout: 20_000 })
  await expect(download).toHaveCount(0)
})
