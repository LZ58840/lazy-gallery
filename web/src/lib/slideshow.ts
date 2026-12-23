// The rules of the slideshow, without page, network or real time: section 3.8 of the plan.
// The page is the stage. It finds, loads and shows items, and reports what happens to them.
import type { Failure } from './playback'

export interface Place {
  id: number
  position?: string
}

/** One item of the view, with its neighbors at the place that is shown. */
export interface Found<Item> {
  item: Item
  position: string
  previous: Place | null
  next: Place | null
  index: number | null
  count: number
}

/** What the stage reports about one item. Reports about an item that is gone have no effect. */
export interface Reports {
  /** The video loads again, for example because its session has expired. */
  loading: () => void
  /** A photo is on the screen, or a video can play. */
  ready: () => void
  /** The picture of the video moves. */
  moved: () => void
  /** The server still converts the part that the video needs next. */
  converting: (active: boolean) => void
  ended: () => void
  failed: (failure: Failure) => void
  /** The browser wants a tap before it plays with sound. */
  blocked: () => void
  /** The system has paused or continued the video, for example with the keys of a headset. */
  paused: (paused: boolean) => void
}

export interface Stage<Item, Media> {
  /** Null as a place means the first item. The answer is null if there is none. */
  find: (place: Place | null) => Promise<Found<Item> | null>
  /** Starts to load the next item. A conversion must not use the grace of the cache. */
  prepare: (item: Item) => Media
  /** Shows an item, and plays it unless `paused`. */
  show: (item: Item, media: Media | null, paused: boolean, reports: Reports) => void
  /** Tries the item on the stage again, at the same position. */
  retry: () => void
  play: () => void
  pause: () => void
  /** The prepared item is not needed. */
  release: (media: Media) => void
  changed: (view: View<Item>) => void
}

export interface View<Item> {
  /** `loading`: the item is not ready yet. `retrying`: the server is busy, or it does not answer. */
  phase: 'finding' | 'loading' | 'showing' | 'retrying' | 'blocked' | 'ended' | 'empty'
  paused: boolean
  shown: Found<Item> | null
  /** Why the show waits. */
  waiting: string
  /** Items that were left out since the last one that worked. */
  notice: string
  skipped: string[]
}

export interface Clock {
  now: () => number
  /** Returns a function that stops it. */
  after: (ms: number, run: () => void) => () => void
}

export const realClock: Clock = {
  now: () => performance.now(),
  after: (ms, run) => {
    const timer = setTimeout(run, ms)
    return () => clearTimeout(timer)
  },
}

const PHOTO_LOAD_MS = 15_000
const STUCK_MS = 30_000
const RETRY_MS = 5_000
const BUSY_RETRIES = 12 // 60 seconds
/** The server can take the item a moment later. */
const BUSY = ['server_busy', 'not_ready']

/** One timer that can stop and go on. */
class Countdown {
  #left = 0
  #startedAt = 0
  #run: (() => void) | null = null
  #stop: (() => void) | null = null

  constructor(readonly clock: Clock) {}

  set(ms: number, run: () => void): void {
    this.clear()
    this.#left = ms
    this.#run = run
  }

  clear(): void {
    this.hold()
    this.#run = null
  }

  add(ms: number): void {
    const running = this.#stop !== null
    this.hold()
    this.#left += ms
    if (running) this.go()
  }

  hold(): void {
    if (!this.#stop) return
    this.#stop()
    this.#stop = null
    this.#left -= this.clock.now() - this.#startedAt
  }

  go(): void {
    const run = this.#run
    if (this.#stop || !run) return
    this.#startedAt = this.clock.now()
    this.#stop = this.clock.after(Math.max(0, this.#left), () => {
      this.#stop = null
      this.#run = null
      run()
    })
  }
}

export class Slideshow<Item extends { name: string; media_type: 'photo' | 'video' }, Media> {
  readonly #stage: Stage<Item, Media>
  readonly #timer: Countdown
  #seconds: number
  #view: View<Item> = { phase: 'finding', paused: false, shown: null, waiting: '', notice: '', skipped: [] }
  #ahead: { found: Found<Item>; media: Media } | null = null
  #turn = 0 // rises with each item, so that late answers have no effect
  #back = false
  #busy = 0
  #ready = false // the item can be seen
  #preparedFor = 0
  #photoTimer = false
  #converting = false
  #hidden = false

  constructor(stage: Stage<Item, Media>, seconds: number, clock: Clock = realClock) {
    this.#stage = stage
    this.#seconds = seconds
    this.#timer = new Countdown(clock)
  }

  start(place: Place | null): void {
    void this.#go(place)
  }

  next(): void {
    this.#step(false)
  }

  previous(): void {
    this.#step(true)
  }

  pause(): void {
    if (this.#view.paused || this.#view.phase === 'ended') return
    this.#set({ paused: true })
    this.#stage.pause()
  }

  /** Call it in the handler of a click or a key, because the browser may ask for one. */
  resume(): void {
    const { phase, paused } = this.#view
    // The browser can refuse a video before it is ready.
    if (phase === 'blocked') this.#set({ phase: this.#ready ? 'showing' : 'loading', paused: false })
    else if (paused) this.#set({ paused: false })
    else return
    if (phase === 'retrying' || phase === 'finding') return
    this.#stage.play()
    if (phase === 'blocked' && this.#ready) this.#watch()
  }

  /** The time for each photo. The photo on the screen keeps the time that it already had. */
  setSeconds(seconds: number): void {
    if (this.#photoTimer) this.#timer.add((seconds - this.#seconds) * 1000)
    this.#seconds = seconds
  }

  /** The page is in the background. A photo that nobody sees does not pass. */
  hide(hidden: boolean): void {
    this.#hidden = hidden
    this.#tick()
  }

  stop(): void {
    this.#turn += 1
    this.#timer.clear()
    this.#release()
  }

  #set(change: Partial<View<Item>>): void {
    this.#view = { ...this.#view, ...change }
    this.#tick()
    this.#stage.changed(this.#view)
  }

  #tick(): void {
    if (this.#view.paused || this.#hidden || this.#converting) this.#timer.hold()
    else this.#timer.go()
  }

  #release(): void {
    if (this.#ahead) this.#stage.release(this.#ahead.media)
    this.#ahead = null
  }

  #step(back: boolean): void {
    const { shown, phase } = this.#view
    if (!shown || phase === 'finding') return // the next place is not known yet
    const place = back ? shown.previous : shown.next
    if (back && !place) return
    this.#set({ notice: '' })
    this.#move(place, back)
  }

  #move(place: Place | null, back: boolean): void {
    this.#back = back
    if (place) return void this.#go(place)
    this.#turn += 1
    this.#timer.clear()
    this.#release()
    this.#stage.pause()
    this.#set({ phase: 'ended', paused: false, waiting: '' })
  }

  async #go(place: Place | null): Promise<void> {
    const turn = (this.#turn += 1)
    this.#timer.clear()
    this.#converting = false
    this.#photoTimer = false
    this.#ready = false
    this.#busy = 0
    const ahead = this.#ahead
    if (ahead && place && ahead.found.position === place.position) {
      this.#ahead = null
      return this.#show(ahead.found, ahead.media)
    }
    this.#release()
    this.#set({ phase: 'finding', waiting: '' })
    try {
      const found = await this.#stage.find(place)
      if (turn !== this.#turn) return
      if (found) this.#show(found, null)
      else this.#set({ phase: 'empty' })
    } catch (error) {
      if (turn !== this.#turn) return
      this.#timer.set(RETRY_MS, () => void this.#go(place))
      this.#set({ waiting: error instanceof Error ? error.message : String(error) })
    }
  }

  #show(found: Found<Item>, media: Media | null): void {
    const { item } = found
    const turn = this.#turn
    const now = (run: () => void) => () => void (turn === this.#turn && run())
    if (item.media_type === 'photo') this.#timer.set(PHOTO_LOAD_MS, () => this.#skip('It did not load in time.'))
    this.#set({ phase: 'loading', shown: found, waiting: '' })
    this.#stage.show(item, media, this.#view.paused, {
      loading: now(() => {
        if (!this.#ready) return
        this.#ready = false
        this.#converting = false
        this.#timer.clear()
        if (this.#view.phase === 'showing') this.#set({ phase: 'loading' })
      }),
      ready: now(() => this.#loaded()),
      moved: now(() => {
        this.#busy = 0
        if (this.#view.phase === 'showing') this.#watch()
      }),
      converting: (active) =>
        now(() => {
          this.#converting = active && this.#view.phase === 'showing'
          this.#tick()
        })(),
      ended: now(() => this.next()),
      failed: (failure) => now(() => this.#failed(failure))(),
      blocked: now(() => {
        this.#timer.clear()
        this.#set({ phase: 'blocked' })
      }),
      paused: (paused) => now(() => paused !== this.#view.paused && this.#set({ paused }))(),
    })
  }

  /** Skips a video that should play and does not move. */
  #watch(): void {
    this.#timer.set(STUCK_MS, () => this.#skip('It stopped playing.'))
    this.#tick()
  }

  #loaded(): void {
    const shown = this.#view.shown!
    this.#ready = true
    if (this.#view.phase === 'blocked') return
    if (shown.item.media_type === 'photo') {
      this.#photoTimer = true
      this.#timer.set(this.#seconds * 1000, () => this.next())
    } else this.#watch()
    this.#set({ phase: 'showing', waiting: '' })
    void this.#prepare(shown.next)
  }

  /** The item on the stage is ready, so the next one does not slow it down. */
  async #prepare(place: Place | null): Promise<void> {
    const turn = this.#turn
    if (!place || this.#preparedFor === turn) return
    this.#preparedFor = turn
    try {
      const found = await this.#stage.find(place)
      // `place.position` finds this again, also if the item has moved since.
      if (found && turn === this.#turn) {
        this.#ahead = { found: { ...found, position: place.position ?? found.position }, media: this.#stage.prepare(found.item) }
      }
    } catch {
      // It is tried again when the item becomes the current one.
    }
  }

  #failed({ code, message }: Failure): void {
    const offline = code === 'offline'
    if (!offline && !(BUSY.includes(code) && this.#busy < BUSY_RETRIES)) return this.#skip(message)
    if (!offline) this.#busy += 1
    this.#converting = false
    this.#ready = false
    this.#timer.set(RETRY_MS, () => {
      this.#set({ phase: 'loading' })
      this.#stage.retry()
    })
    this.#set({ phase: 'retrying', waiting: message })
  }

  #skip(reason: string): void {
    const { item, previous, next } = this.#view.shown!
    const notice = `Skipped ${item.name}. ${reason}`
    this.#set({ notice, skipped: [...this.#view.skipped, item.name] })
    // Back over a broken item must not lead to the same item again.
    if (this.#back && previous) this.#move(previous, true)
    else this.#move(next, false)
  }
}
