// The gate //bench:start: a video that must be converted plays at most 5 seconds after the click.
import { execFileSync } from 'node:child_process'
import { linkSync, mkdirSync, utimesSync } from 'node:fs'
import { join } from 'node:path'
import type { Page } from '@playwright/test'
import type { ItemPage } from '../src/api'
import { expect, test, type Gallery } from './gallery'

const LIMIT_MS = 5000
const PLAYS = 10
const THUMBNAILS = 10_000

test.setTimeout(600_000)

/** The milliseconds from the click on Play to the first change of the time, for each play. */
async function measure(page: Page, gallery: Gallery): Promise<number[]> {
  const id = (await gallery.api<ItemPage>('GET', '/api/items?type=video')).items[0]!.id
  const times: number[] = []
  for (let i = 0; i < PLAYS; i++) {
    // The server deletes these files before the next conversion.
    await gallery.sql(`UPDATE cache_entries SET state = 'deleting' WHERE kind = 'hls'`)
    await page.goto(`${gallery.url}/item/${id}`)
    const button = page.getByRole('button', { name: 'Play', exact: true })
    await expect(button).toBeVisible()
    const time = page.evaluate(
      () =>
        new Promise<number>((done) => {
          document.addEventListener(
            'click',
            () => {
              const start = performance.now()
              const video = document.querySelector('video')!
              const look = () => (video.currentTime > 0 ? done(performance.now() - start) : requestAnimationFrame(look))
              look()
            },
            { capture: true, once: true },
          )
        }),
    )
    await button.click()
    times.push(Math.round(await time))
    const tokenGone = page.waitForResponse((answer) => answer.request().method() === 'DELETE')
    await page.keyboard.press('Escape')
    await tokenGone
  }
  expect(gallery.conversions()).toBe(PLAYS)
  return times
}

test.beforeEach(async ({ gallery }) => {
  gallery.fixture('mpeg2_long/mpeg2_1080p_10min.mpg', 'film/long.mpg')
  await gallery.add('film')
})

test('with an empty cache', async ({ page, gallery }) => {
  const times = await measure(page, gallery)
  console.log(`empty cache: ${times.join(', ')} ms`)
  expect(Math.max(...times)).toBeLessThan(LIMIT_MS)
})

test('with 10,000 thumbnails waiting', async ({ page, gallery }) => {
  // Links to one large photo. Without their hash jobs, they stay separate items.
  await gallery.sql(`CREATE TRIGGER hold AFTER INSERT ON jobs WHEN NEW.kind IN ('hash', 'probe', 'thumb')
    BEGIN UPDATE jobs SET state = 'held' WHERE id = NEW.id; END`)
  // The size of a camera photo: 12 megapixels.
  const photo = join(gallery.media, 'photo.jpg')
  execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=4000x3000', '-frames:v', '1', photo])
  utimesSync(photo, 1_600_000_000, 1_600_000_000) // a scan leaves out a file that was just written
  mkdirSync(join(gallery.media, 'many'))
  for (let i = 0; i < THUMBNAILS; i++) linkSync(photo, join(gallery.media, `many/${i}.jpg`))
  await gallery.add('many')
  await gallery.sql(`UPDATE jobs SET state = 'queued'
    WHERE id IN (SELECT min(id) FROM jobs WHERE state = 'held' AND kind = 'thumb' GROUP BY dedupe_key)`)
  const waiting = async () => (await gallery.status()).jobs.thumb?.queued ?? 0
  // With a long backlog, the number can be a second old.
  await expect.poll(waiting).toBeGreaterThan(THUMBNAILS - 100)
  await fetch(`${gallery.url}/api/items/${(await gallery.api<ItemPage>('GET', '/api/items?type=photo&limit=1')).items[0]!.id}/thumb`) // wakes the workers
  await expect.poll(waiting).toBeLessThan(THUMBNAILS)
  const times = await measure(page, gallery)
  const left = await waiting()
  console.log(`${THUMBNAILS} thumbnails waiting, ${left} at the end: ${times.join(', ')} ms`)
  expect(left).toBeGreaterThan(0)
  expect(Math.max(...times)).toBeLessThan(LIMIT_MS)
})
