import { spawn, type ChildProcess } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  utimesSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { delimiter, dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
import { test as base, expect, type Locator, type Page } from '@playwright/test'
import type { ItemPage, SourceFolder, Status } from '../src/api'

/** An image of 8 x 8 pixels. */
const JPEG = Buffer.from(
  '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABsSFBcUERsXFhceHBsgKEIrKCUlKFE6PTBCYFVlZF9VXVtqeJmBanGQc1tdhbWGkJ6jq62rZ4C8ybqmx5moq6T/2wBDARweHigjKE4rK06kbl1upKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKT/wAARCAAIAAgDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAH/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFQEBAQAAAAAAAAAAAAAAAAAAAQP/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCAFB//2Q==',
  'base64',
)

function program(name: string): string {
  const folder = process.env.PATH!.split(delimiter).find((folder) => existsSync(join(folder, name)))
  if (!folder) throw new Error(`${name} is not on PATH.`)
  return join(folder, name)
}

/** A real server with its own app home, and a folder for media. */
export class Gallery {
  readonly root = realpathSync(mkdtempSync(join(tmpdir(), 'gallery-')))
  readonly media = join(this.root, 'media')
  readonly home = join(this.root, 'home')
  url = ''
  #server: ChildProcess | undefined
  #log = ''
  readonly #bin = join(this.root, 'bin')

  /** `config` is the content of config.toml. */
  async start(config = ''): Promise<void> {
    mkdirSync(this.media)
    mkdirSync(this.home, { recursive: true }) // it exists if a test has put a database there
    mkdirSync(this.#bin)
    writeFileSync(join(this.home, 'config.toml'), config)
    this.ffmpeg()
    const options = ['-m', 'lazy_gallery', '--home', this.home, '--host', '127.0.0.1', '--port', '0']
    const server = spawn(process.env.LG_PYTHON!, [...options, '--dist', process.env.LG_DIST!], {
      // HOME is the first folder in the folder browser. Times of files are read in this time zone.
      env: { ...process.env, HOME: this.media, TZ: 'UTC', PATH: this.#bin + delimiter + process.env.PATH },
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    this.#server = server
    server.stderr.on('data', (text) => (this.#log += text))
    this.url = await new Promise((found, failed) => {
      createInterface(server.stdout).on('line', (line) => {
        const address = /^Lazy Gallery: (http:\S+)$/.exec(line)?.[1]
        if (address) found(address)
      })
      server.on('exit', () => failed(new Error(`The server stopped.\n${this.#log}`)))
    })
  }

  async stop(): Promise<void> {
    const server = this.#server
    if (server && server.exitCode === null) {
      const stopped = new Promise((done) => server.once('exit', done))
      server.kill('SIGTERM')
      const late = setTimeout(() => server.kill('SIGKILL'), 8000)
      await stopped
      clearTimeout(late)
    }
    rmSync(this.root, { recursive: true, force: true })
  }

  /** Writes a photo with its own content. Its date is the time of the file. */
  photo(path: string, taken = '2024-01-01T12:00:00Z', content: Uint8Array = Buffer.concat([JPEG, randomBytes(8)])): Uint8Array {
    const file = join(this.media, path)
    mkdirSync(dirname(file), { recursive: true })
    writeFileSync(file, content)
    utimesSync(file, new Date(taken), new Date(taken))
    return content
  }

  /** `count` photos, one for each hour, the newest first: 0000.jpg is the newest. */
  photos(folder: string, count: number, newest = '2024-06-30T12:00:00Z'): void {
    for (let i = 0; i < count; i++) {
      const taken = new Date(Date.parse(newest) - i * 3_600_000).toISOString()
      this.photo(`${folder}/${String(i).padStart(4, '0')}.jpg`, taken)
    }
  }

  fixture(name: string, path: string, taken = '2024-01-01T12:00:00Z'): void {
    const file = join(this.media, path)
    mkdirSync(dirname(file), { recursive: true })
    copyFileSync(join(process.env.LG_FIXTURES!, name), file)
    utimesSync(file, new Date(taken), new Date(taken))
  }

  /** The server runs these shell lines before each conversion of a video. "$real" is the real ffmpeg. */
  ffmpeg(lines = ''): void {
    const script = join(this.#bin, 'ffmpeg.new')
    writeFileSync(
      script,
      `#!${program('bash')}
real=${program('ffmpeg')}
case "$*" in *" -f hls "*|*" video.mp4") echo "$*" >> ${join(this.root, 'conversions')}
${lines}
esac
exec "$real" "$@"
`,
      { mode: 0o755 },
    )
    renameSync(script, join(this.#bin, 'ffmpeg'))
  }

  /** How many conversions of videos have started. */
  conversions(): number {
    const log = join(this.root, 'conversions')
    return existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n').length : 0
  }

  async api<T>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await fetch(this.url + path, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-Lazy-Gallery': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
    if (!response.ok) throw new Error(`${method} ${path}: ${response.status} ${await response.text()}`)
    return (response.status === 204 ? undefined : await response.json()) as T
  }

  status = () => this.api<Status>('GET', '/api/status')

  /** Waits until no job is left, so that nothing changes during the test. */
  async idle(): Promise<void> {
    await expect
      .poll(
        async () => {
          const { scan, jobs } = await this.status()
          return scan ? 1 : Object.values(jobs).reduce((sum, job) => sum + job.queued + job.running, 0)
        },
        { timeout: 60_000, intervals: [100] },
      )
      .toBe(0)
  }

  /** Makes a folder inside `media` a source folder and waits for its items. */
  async add(folder: string, name = folder): Promise<SourceFolder> {
    mkdirSync(join(this.media, folder), { recursive: true })
    const added = await this.api<SourceFolder>('POST', '/api/folders', { path: join(this.media, folder), name })
    await this.idle()
    return added
  }

  async scan(): Promise<void> {
    await this.api('POST', '/api/scans')
    await this.idle()
  }

  async names(query = ''): Promise<string[]> {
    return (await this.api<ItemPage>('GET', `/api/items${query}`)).items.map((item) => item.name)
  }

  async id(name: string): Promise<number> {
    const { items } = await this.api<ItemPage>('GET', '/api/items?limit=500')
    return items.find((item) => item.name === name)!.id
  }

  /** Runs SQL on the database of the server, for states that take long to reach. */
  async sql(statement: string): Promise<void> {
    const code = 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.executescript(sys.argv[2]); c.close()'
    const child = spawn(process.env.LG_PYTHON!, ['-c', code, join(this.home, 'gallery.db'), statement], {
      stdio: ['ignore', 'inherit', 'inherit'],
    })
    const code_ = await new Promise((done) => child.on('exit', done))
    if (code_ !== 0) throw new Error('The SQL failed.')
  }
}

/** Every test fails on an error in the page and on anything that the security policy blocks. */
export const test = base.extend<{ config: string; gallery: Gallery; watch: void }>({
  config: ['', { option: true }],
  gallery: async ({ config }, use) => {
    const gallery = new Gallery()
    try {
      await gallery.start(config)
      await use(gallery)
    } finally {
      await gallery.stop()
    }
  },
  watch: [
    async ({ context }, use) => {
      const errors: string[] = []
      context.on('weberror', (error) => errors.push(String(error.error())))
      context.on('console', (message) => {
        if (/content.security.policy/i.test(message.text())) errors.push(message.text())
      })
      await use()
      expect(errors).toEqual([])
    },
    { auto: true },
  ],
})

export { expect }

export const tiles = (page: Page) => page.getByRole('region', { name: 'Photos and videos' }).getByRole('link')

/** The names of the tiles in the window, in their order. */
export const visibleNames = (page: Page) =>
  page.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>('[data-id]')]
      .filter((tile) => {
        const { top, bottom } = tile.getBoundingClientRect()
        return bottom > 120 && top < innerHeight
      })
      .map((tile) => tile.getAttribute('aria-label')!.split(',')[0]!),
  )

/** The place of a tile in the window. After a new layout it can differ by a part of a pixel. */
export const placeOf = async (page: Page, name: string) =>
  Math.round((await page.getByRole('link', { name: `${name},` }).boundingBox())!.y)

export const expectPlace = (page: Page, name: string, place: number) =>
  expect.poll(async () => Math.abs((await placeOf(page, name)) - place), { timeout: 20_000 }).toBeLessThanOrEqual(1)

/** The arrows of the viewer must not lie over a text. */
export async function expectBetweenArrows(page: Page, text: Locator) {
  const box = (await text.boundingBox())!
  const previous = (await page.getByRole('button', { name: 'Previous' }).boundingBox())!
  const next = (await page.getByRole('button', { name: 'Next' }).boundingBox())!
  expect(box.x).toBeGreaterThanOrEqual(previous.x + previous.width)
  expect(box.x + box.width).toBeLessThanOrEqual(next.x)
}

/** Scrolls to a height in pixels, or to a part of the page, and waits for the items there. */
export async function scrollPage(page: Page, to: { top: number } | { part: number }) {
  await page.evaluate((to) => {
    scrollTo(0, 'top' in to ? to.top : document.documentElement.scrollHeight * to.part)
  }, to)
  await expect
    .poll(
      () =>
        page.evaluate(() => {
          // The cells follow a moment after the scroll, so look what is near the middle of the window.
          // Two points, because one of them can be in a gap.
          const points = [0.5, 0.52].map((part) => document.elementFromPoint(innerWidth * part, innerHeight * part))
          return points.some((node) => node?.closest('[data-id]')) && !document.querySelector('.plain')
        }),
      { timeout: 20_000 },
    )
    .toBe(true)
}

export const video = (page: Page) => page.locator('video')
export const timeOf = (page: Page) => video(page).evaluate((node: HTMLVideoElement) => node.currentTime)
export const isPaused = (page: Page) => video(page).evaluate((node: HTMLVideoElement) => node.paused)

/** Waits until the picture moves at or after a time. */
export async function expectMoving(page: Page, from = 0) {
  await expect.poll(() => timeOf(page), { timeout: 30_000, intervals: [100] }).toBeGreaterThan(from + 0.2)
  const before = await timeOf(page)
  await expect.poll(() => timeOf(page), { timeout: 30_000, intervals: [100] }).toBeGreaterThan(before)
  expect(await video(page).evaluate((node: HTMLVideoElement) => node.videoWidth)).toBeGreaterThan(0)
}
