import { beforeEach, expect, test } from 'vitest'
import { Slideshow, type Clock, type Found, type Place, type Reports, type Stage, type View } from './slideshow'

interface Item {
  name: string
  media_type: 'photo' | 'video'
}

/** Time that moves only when the test says so. */
class FakeClock implements Clock {
  time = 0
  timers = new Set<{ at: number; run: () => void }>()
  now = () => this.time
  after = (ms: number, run: () => void) => {
    const timer = { at: this.time + ms, run }
    this.timers.add(timer)
    return () => void this.timers.delete(timer)
  }
  async pass(seconds: number) {
    const end = this.time + seconds * 1000
    for (;;) {
      await settle()
      const due = [...this.timers].filter(({ at }) => at <= end).sort((a, b) => a.at - b.at)[0]
      if (!due) break
      this.timers.delete(due)
      this.time = Math.max(this.time, due.at)
      due.run()
    }
    this.time = end
  }
}

const settle = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve()
}

let clock: FakeClock
let log: string[]
let view: View<Item>
let reports: Reports
let offline: boolean

/** A show of items with these names. A name that starts with "v" is a video. */
function show(names: string, seconds = 5) {
  const items = names.split(' ').filter(Boolean)
  const at = (index: number): Place | null => (items[index] ? { id: index, position: `p${index}` } : null)
  const stage: Stage<Item, string> = {
    async find(place) {
      if (offline) throw new Error('No answer.')
      const index = place?.id ?? 0
      const name = items[index]
      if (!name) return null
      return {
        item: { name, media_type: name.startsWith('v') ? 'video' : 'photo' },
        position: `p${index}`,
        previous: at(index - 1),
        next: at(index + 1),
        index,
        count: items.length,
      } satisfies Found<Item>
    },
    prepare(item) {
      log.push(`prepare ${item.name}`)
      return item.name
    },
    show(item, media, paused, report) {
      log.push(`show ${item.name}${media ? ' prepared' : ''}${paused ? ' paused' : ''}`)
      reports = report
    },
    retry: () => log.push('retry'),
    play: () => log.push('play'),
    pause: () => log.push('pause'),
    release: (media) => log.push(`release ${media}`),
    changed: (next) => (view = next),
  }
  return new Slideshow(stage, seconds, clock)
}

async function started(names: string, seconds?: number) {
  const slideshow = show(names, seconds)
  slideshow.start(null)
  await settle()
  return slideshow
}

const shown = () => view.shown?.item.name
const busy = { code: 'server_busy', message: 'Busy.' }

beforeEach(() => {
  clock = new FakeClock()
  log = []
  offline = false
})

test('a photo passes after its time, and the time starts when it can be seen', async () => {
  await started('p1 p2')
  await clock.pass(10)
  expect(shown()).toBe('p1')
  reports.ready()
  await clock.pass(4.9)
  expect(shown()).toBe('p1')
  await clock.pass(0.2)
  expect(shown()).toBe('p2')
})

test('the next item is prepared once, when the current one is ready', async () => {
  await started('p1 v2 p3')
  expect(log).toEqual(['show p1'])
  reports.ready()
  reports.ready()
  await clock.pass(5)
  expect(log).toEqual(['show p1', 'prepare v2', 'show v2 prepared'])
})

test('a photo that does not load in 15 seconds is skipped with a notice', async () => {
  await started('p1 p2')
  await clock.pass(14.9)
  expect(shown()).toBe('p1')
  await clock.pass(0.2)
  expect(shown()).toBe('p2')
  expect(view.notice).toContain('Skipped p1')
  expect(view.skipped).toEqual(['p1'])
})

test('a video passes at its end, not after a time', async () => {
  await started('v1 p2')
  reports.ready()
  for (let second = 0; second < 600; second += 10) {
    await clock.pass(10)
    reports.moved()
  }
  expect(shown()).toBe('v1')
  reports.ended()
  await settle()
  expect(shown()).toBe('p2')
})

test('a video waits for its conversion without a limit', async () => {
  await started('v1 p2')
  await clock.pass(3600)
  expect(shown()).toBe('v1')
  expect(view.phase).toBe('loading')
  reports.ready()
  expect(view.phase).toBe('showing')
})

test('a video that should play and does not move for 30 seconds is skipped', async () => {
  await started('v1 p2')
  reports.ready()
  await clock.pass(20)
  reports.moved()
  await clock.pass(29.9)
  expect(shown()).toBe('v1')
  await clock.pass(0.2)
  expect(shown()).toBe('p2')
  expect(view.notice).toContain('stopped playing')
})

test('the 30 seconds stop while a later segment is converted', async () => {
  await started('v1 p2')
  reports.ready()
  await clock.pass(20)
  reports.converting(true)
  await clock.pass(500)
  expect(shown()).toBe('v1')
  reports.converting(false)
  await clock.pass(9.9)
  expect(shown()).toBe('v1')
  await clock.pass(0.2)
  expect(shown()).toBe('p2')
})

test('the 30 seconds do not count while a video loads again', async () => {
  await started('v1 p2')
  reports.ready()
  await clock.pass(20)
  reports.loading()
  await clock.pass(500)
  expect(shown()).toBe('v1')
  reports.ready()
  await clock.pass(29)
  expect(shown()).toBe('v1')
})

test('a failed conversion is skipped at once', async () => {
  await started('v1 p2')
  reports.failed({ code: 'conversion_failed', message: 'It is broken.' })
  await settle()
  expect(shown()).toBe('p2')
  expect(view.notice).toBe('Skipped v1. It is broken.')
})

test('a busy server is asked every 5 seconds for 60 seconds, then the video is skipped', async () => {
  await started('v1 p2')
  reports.failed(busy)
  expect(view).toMatchObject({ phase: 'retrying', waiting: 'Busy.' })
  for (let i = 1; i <= 12; i++) {
    await clock.pass(4.9)
    expect(log.filter((line) => line === 'retry')).toHaveLength(i - 1)
    await clock.pass(0.1)
    expect(log.filter((line) => line === 'retry')).toHaveLength(i)
    expect(shown()).toBe('v1')
    reports.failed(busy)
    await settle()
  }
  expect(clock.time).toBe(60_000)
  expect(shown()).toBe('p2')
  expect(view.notice).toContain('Busy.')
})

test('a video plays when the server is free again', async () => {
  await started('v1 p2')
  reports.failed(busy)
  await clock.pass(5)
  reports.ready()
  expect(view).toMatchObject({ phase: 'showing', waiting: '', notice: '' })
})

test.each(['cache_full', 'disk_full', 'video_too_large'])('%s is skipped at once with a notice', async (code) => {
  await started('v1 p2')
  reports.failed({ code, message: 'No room.' })
  await settle()
  expect(shown()).toBe('p2')
  expect(view.notice).toContain('No room.')
})

test('without a connection the show waits and skips nothing', async () => {
  await started('v1 v2')
  reports.failed({ code: 'offline', message: 'No answer.' })
  for (let i = 0; i < 50; i++) {
    await clock.pass(5)
    reports.failed({ code: 'offline', message: 'No answer.' })
  }
  expect(shown()).toBe('v1')
  offline = true
  await clock.pass(5)
  reports.ready()
  reports.ended()
  await clock.pass(100)
  expect(view).toMatchObject({ phase: 'finding', waiting: 'No answer.' })
  offline = false
  await clock.pass(5)
  expect(shown()).toBe('v2')
  expect(view.skipped).toEqual([])
})

test('pause keeps the rest of the time of a photo', async () => {
  const slideshow = await started('p1 p2')
  reports.ready()
  await clock.pass(3)
  slideshow.pause()
  await clock.pass(100)
  expect(shown()).toBe('p1')
  slideshow.resume()
  await clock.pass(1.9)
  expect(shown()).toBe('p1')
  await clock.pass(0.2)
  expect(shown()).toBe('p2')
})

test('a paused video is not skipped, and resume plays it', async () => {
  const slideshow = await started('v1 p2')
  reports.ready()
  slideshow.pause()
  await clock.pass(100)
  expect(shown()).toBe('v1')
  slideshow.resume()
  expect(log.filter((line) => /^(play|pause)$/.test(line))).toEqual(['pause', 'play'])
})

test('next and previous work in a paused show and keep it paused', async () => {
  const slideshow = await started('p1 p2 p3')
  slideshow.previous()
  slideshow.pause()
  slideshow.next()
  await settle()
  slideshow.next()
  await settle()
  expect(shown()).toBe('p3')
  slideshow.previous()
  await settle()
  expect(shown()).toBe('p2')
  expect(view.paused).toBe(true)
  expect(log).toContain('show p2 paused')
})

test('the pause of the system pauses the show', async () => {
  await started('v1 p2')
  reports.ready()
  reports.paused(true)
  expect(view.paused).toBe(true)
  await clock.pass(100)
  expect(shown()).toBe('v1')
})

test('new seconds count for the photo on the screen too', async () => {
  const slideshow = await started('p1 p2 p3')
  reports.ready()
  await clock.pass(3)
  slideshow.setSeconds(10)
  await clock.pass(6.9)
  expect(shown()).toBe('p1')
  await clock.pass(0.2)
  expect(shown()).toBe('p2')
  reports.ready()
  await clock.pass(3)
  slideshow.setSeconds(1)
  await settle()
  await clock.pass(0)
  expect(shown()).toBe('p3')
})

test('sound that the browser refuses waits for a tap and does not skip', async () => {
  const slideshow = await started('v1 p2')
  reports.ready()
  reports.blocked()
  await clock.pass(1000)
  expect(shown()).toBe('v1')
  expect(view.phase).toBe('blocked')
  slideshow.resume()
  expect(log.at(-1)).toBe('play')
  expect(view.phase).toBe('showing')
  await clock.pass(31)
  expect(shown()).toBe('p2')
})

test('a video that is refused before it is converted still waits for its conversion', async () => {
  const slideshow = await started('v1 p2')
  reports.blocked()
  slideshow.resume()
  await clock.pass(1000)
  expect(view.phase).toBe('loading')
  expect(shown()).toBe('v1')
})

test('the show stops at the last item', async () => {
  const slideshow = await started('p1 p2')
  slideshow.next()
  await settle()
  reports.ready()
  await clock.pass(5)
  expect(view.phase).toBe('ended')
  expect(shown()).toBe('p2')
  await clock.pass(1000)
  expect(log.filter((line) => line.startsWith('show'))).toHaveLength(2)
  slideshow.previous()
  await settle()
  expect(shown()).toBe('p1')
})

test('back over a broken item goes on backwards', async () => {
  const slideshow = await started('p1 v2 p3')
  slideshow.next()
  await settle()
  slideshow.next()
  await settle()
  slideshow.previous()
  await settle()
  expect(shown()).toBe('v2')
  reports.failed({ code: 'unsupported', message: 'No.' })
  await settle()
  expect(shown()).toBe('p1')
})

test('a show in which nothing works ends', async () => {
  await started('v1')
  reports.failed({ code: 'unsupported', message: 'No.' })
  await settle()
  expect(view).toMatchObject({ phase: 'ended', skipped: ['v1'] })
})

test('a view without items says so', async () => {
  await started('')
  expect(view.phase).toBe('empty')
})

test('reports of an item that is gone have no effect', async () => {
  const slideshow = await started('v1 p2 p3')
  const old = reports
  slideshow.next()
  await settle()
  old.ended()
  old.failed({ code: 'unsupported', message: 'No.' })
  await settle()
  expect(shown()).toBe('p2')
  expect(view.skipped).toEqual([])
})

test('a page in the background holds the time', async () => {
  const slideshow = await started('p1 p2')
  reports.ready()
  slideshow.hide(true)
  await clock.pass(100)
  expect(shown()).toBe('p1')
  slideshow.hide(false)
  await clock.pass(5)
  expect(shown()).toBe('p2')
})

test('leaving stops the time and releases the prepared item', async () => {
  const slideshow = await started('p1 p2')
  reports.ready()
  await settle()
  slideshow.stop()
  await clock.pass(100)
  expect(log).toEqual(['show p1', 'prepare p2', 'release p2'])
  expect(clock.timers.size).toBe(0)
})
