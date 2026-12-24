// Plays one item in a <video>. It chooses the mode, keeps the session on the server alive, and continues
// at the same position after an error or an expired session. The page draws the state that it reports.
import type Hls from 'hls.js'
import type { ErrorData } from 'hls.js'
import {
  activatePlayback,
  ApiError,
  beatPlayback,
  closePlayback,
  errorText,
  getPlayback,
  openPlayback,
  originalUrl,
  type ItemDetails,
} from '../api'

export type Mode = 'direct' | 'remux' | 'hls'

export interface Failure {
  code: string
  message: string
}

export interface PlaybackState {
  mode: Mode
  /** `idle`: nothing is loaded, and play() starts it. */
  phase: 'idle' | 'loading' | 'ready' | 'failed'
  /** It should play: the user has started it and has not paused it. */
  playing: boolean
  /** The part of a repackaged file that is done, from 0 to 1. */
  progress: number | null
  /** The player waits for the server, which still converts. */
  converting: boolean
  failure: Failure | null
}

export interface Listener {
  changed: (state: PlaybackState) => void
  /** The picture moves. */
  moved?: () => void
  ended?: () => void
  /** The browser wants a tap before it plays with sound. */
  blocked?: () => void
}

const HEARTBEAT_MS = 15_000
const POLL_MS = 500
const POLL_MISSES = 10
const RECOVER_AGAIN_MS = 10_000
const HLS_TYPE = 'application/vnd.apple.mpegurl'

/** Debug setting for the check on the iPad: ?native=1 plays HLS without hls.js. */
export const nativeForced = () => new URLSearchParams(location.search).get('native') === '1'

/** The modes to try, in this order. */
export function modesFor(item: Pick<ItemDetails, 'playback'>, canPlayType: (type: string) => string): Mode[] {
  // Not read yet. The browser will say if it cannot play the file.
  if (!item.playback) return ['direct', 'hls']
  const { original_type, remux_type } = item.playback
  const modes: Mode[] = []
  if (original_type && canPlayType(original_type)) modes.push('direct')
  if (remux_type && canPlayType(remux_type)) modes.push('remux')
  return [...modes, 'hls']
}

const isGone = (error: unknown) => error instanceof ApiError && error.status === 404

const toFailure = (error: unknown): Failure => ({
  code: error instanceof ApiError ? error.code : 'offline',
  message: errorText(error),
})

/** One viewer on the server. It lives until close(), or until 5 minutes without a heartbeat. */
export class Session {
  onended = () => {}
  #listeners = new AbortController()

  private constructor(
    readonly token: string,
    readonly url: string,
  ) {
    const { signal } = this.#listeners
    const timer = setInterval(this.#beat, HEARTBEAT_MS)
    signal.addEventListener('abort', () => clearInterval(timer))
    // A locked phone stops the timer. Ask at once if the session is still there.
    document.addEventListener('visibilitychange', () => document.hidden || this.#beat(), { signal })
    addEventListener('pageshow', this.#beat, { signal })
    // The browser can keep the page and show it again. The heartbeat then finds that the session has ended.
    addEventListener('pagehide', () => closePlayback(token).catch(() => {}), { signal })
  }

  static async open(id: number, mode: 'remux' | 'hls', at: number, prepare: boolean): Promise<Session> {
    const { token, url } = await openPlayback(id, mode, at, prepare)
    return new Session(token, url)
  }

  #beat = () => {
    beatPlayback(this.token).catch((error) => {
      if (isGone(error) && !this.#listeners.signal.aborted) this.onended()
    })
  }

  close(): void {
    if (this.#listeners.signal.aborted) return
    this.#listeners.abort()
    closePlayback(this.token).catch(() => {})
  }
}

export class Playback {
  readonly #video: HTMLVideoElement
  readonly #item: ItemDetails
  readonly #listener: Listener
  readonly #modes: Mode[]
  readonly #file: number | undefined
  #state: PlaybackState
  #native = nativeForced()
  #at = 0
  #prepared: Session | null
  #session: Session | null = null
  #hls: Hls | null = null
  #task = new AbortController()
  #events = new AbortController()
  #reopened = false
  #recoveredAt = -Infinity

  /** `prepared` is a session for the first mode of the item. */
  constructor(video: HTMLVideoElement, item: ItemDetails, listener: Listener, prepared: Session | null = null) {
    this.#video = video
    this.#item = item
    this.#listener = listener
    this.#prepared = prepared
    this.#modes = modesFor(item, (type) => video.canPlayType(type))
    // One file for the whole playback, although the item can have several.
    this.#file = item.files.find((file) => file.present)?.id
    this.#state = {
      mode: this.#modes[0]!,
      phase: 'idle',
      playing: false,
      progress: null,
      converting: false,
      failure: null,
    }
    const on = (types: string, handler: () => void) => {
      for (const type of types.split(' ')) video.addEventListener(type, handler, { signal: this.#events.signal })
    }
    on('loadedmetadata', () => !this.#hls && this.#loaded())
    // hls.js goes to the start position after the metadata.
    on('loadeddata', () => this.#hls && this.#loaded())
    on('error', () => void this.#mediaError())
    on('timeupdate seeking', () => {
      if (this.#state.phase !== 'ready' || video.error) return
      if (video.currentTime !== this.#at && !video.seeking) this.#listener.moved?.()
      this.#at = video.currentTime
    })
    on('playing', () => {
      this.#reopened = false
      if (this.#state.converting && !this.#hls) this.#set({ converting: false })
    })
    // The browser's own HLS player does not tell which segment it waits for.
    on('waiting', () => {
      if (this.#state.phase === 'ready' && this.#state.mode === 'hls' && !this.#hls) this.#set({ converting: true })
    })
    // The keys of a headset, the lock screen and the system also start and pause it.
    on('play pause', () => {
      if (this.#state.phase === 'ready' && !video.error && !video.ended) this.#set({ playing: !video.paused })
    })
    on('ended', () => {
      if (this.#state.phase !== 'ready' || !video.ended) return
      this.#set({ playing: false })
      this.#listener.ended?.()
    })
    // A conversion starts only when the user wants to play. A file that needs none shows its length at once.
    if (this.#state.mode === 'direct') void this.#open()
  }

  get state(): PlaybackState {
    return this.#state
  }

  /** In seconds. It stays while the player loads the video again. */
  get position(): number {
    return this.#at
  }

  /** Call it in the handler of a click or a key. WebKit then lets this element play later too. */
  play(): void {
    this.#set({ playing: true })
    this.#start()
    if (this.#state.phase === 'idle') void this.#open()
  }

  pause(): void {
    this.#set({ playing: false })
    this.#video.pause()
  }

  seek(seconds: number): void {
    if (this.#state.phase !== 'ready') return
    this.#video.currentTime = this.#at = Math.min(Math.max(0, seconds), this.#video.duration)
  }

  /** After a failure: the same mode at the same position. */
  retry(): void {
    this.#reopened = false
    this.#set({ phase: 'idle', failure: null })
    this.play()
  }

  destroy(): void {
    this.#events.abort()
    this.#detach()
    this.#prepared?.close()
  }

  #set(change: Partial<PlaybackState>): void {
    this.#state = { ...this.#state, ...change }
    this.#listener.changed(this.#state)
  }

  #start(): void {
    this.#video.play().catch((error: unknown) => {
      // The other errors come from a new source, or arrive as an error event too.
      if (!(error instanceof DOMException && error.name === 'NotAllowedError')) return
      // Without a source it says nothing about the video, which can be silent. hls.js can use a <source> element.
      if (this.#events.signal.aborted || !this.#state.playing) return
      if (!this.#hls && !this.#video.hasAttribute('src')) return
      this.#set({ playing: false })
      this.#listener.blocked?.()
    })
  }

  #detach(): void {
    this.#task.abort()
    this.#hls?.destroy()
    this.#hls = null
    this.#session?.close()
    this.#session = null
    if (!this.#video.hasAttribute('src')) return
    this.#video.removeAttribute('src')
    this.#video.load()
  }

  /** Loads the video in the current mode at the current position. */
  async #open(): Promise<void> {
    this.#detach()
    const { signal } = (this.#task = new AbortController())
    const { mode } = this.#state
    this.#set({ phase: 'loading', progress: null, converting: mode !== 'direct', failure: null })
    try {
      if (mode === 'direct') return this.#attach(originalUrl(this.#item.id, this.#file))
      const session = await this.#openSession(mode, signal)
      if (mode === 'remux') await this.#waitForFile(session, signal)
      if (mode === 'remux' || this.#native) return this.#attach(session.url)
      await this.#attachHls(session.url, signal)
    } catch (error) {
      if (!signal.aborted) this.#failed(error)
    }
  }

  async #openSession(mode: 'remux' | 'hls', signal: AbortSignal): Promise<Session> {
    let session = this.#prepared
    this.#prepared = null
    if (session) {
      try {
        await activatePlayback(session.token)
      } catch (error) {
        session.close()
        if (!isGone(error)) throw error
        session = null
      }
    }
    if (!signal.aborted) session ??= await Session.open(this.#item.id, mode, this.#at, false)
    if (signal.aborted) session?.close()
    signal.throwIfAborted()
    session!.onended = () => this.#reopen(true)
    return (this.#session = session!)
  }

  async #waitForFile(session: Session, signal: AbortSignal): Promise<void> {
    for (let misses = 0; ; ) {
      try {
        const { state, progress, error } = await getPlayback(session.token, signal)
        if (error) throw new ApiError(500, error.code, error.message)
        if (state === 'ready') return
        misses = 0
        this.#set({ progress })
      } catch (error) {
        // A short break of the connection does not matter.
        if (signal.aborted || error instanceof ApiError || ++misses > POLL_MISSES) throw error
      }
      await new Promise((done) => setTimeout(done, POLL_MS))
      signal.throwIfAborted()
    }
  }

  #attach(url: string): void {
    this.#video.src = url
    if (this.#state.playing) this.#start()
  }

  async #attachHls(url: string, signal: AbortSignal): Promise<void> {
    const module = await import('hls.js').catch(() => null)
    signal.throwIfAborted()
    if (!module?.default.isSupported()) return this.#useNative()
    const { default: Hls } = module
    const { Events, ErrorTypes } = Hls
    const hls = (this.#hls = new Hls({
      startPosition: this.#at,
      fragLoadPolicy: {
        default: {
          // The server holds the request for a segment while ffmpeg works on it.
          maxTimeToFirstByteMs: 60_000,
          maxLoadTimeMs: 120_000,
          timeoutRetry: { maxNumRetry: 2, retryDelayMs: 0, maxRetryDelayMs: 0 },
          errorRetry: {
            maxNumRetry: 3,
            retryDelayMs: 500,
            maxRetryDelayMs: 2000,
            // A conversion that failed, and a full cache or disk, give the same answer again.
            shouldRetry: (_config, _count, _timeout, answer, retry) => retry && ![500, 507].includes(answer?.code ?? 0),
          },
        },
      },
    }))
    hls.on(Events.FRAG_LOADING, () => this.#set({ converting: true }))
    hls.on(Events.FRAG_LOADED, () => this.#set({ converting: false }))
    hls.on(Events.ERROR, (_, data) => {
      // After a seek, hls.js reports its own stopped request. That is not fatal.
      if (!data.fatal || this.#hls !== hls) return
      if (data.type === ErrorTypes.NETWORK_ERROR) this.#failed(answerOf(data))
      else this.#hlsFailed()
    })
    hls.loadSource(url)
    hls.attachMedia(this.#video)
    if (this.#state.playing) this.#start()
  }

  /** The video has its length and its picture. */
  #loaded(): void {
    if (this.#state.phase !== 'loading') return
    const converted = this.#state.mode === 'hls'
    // The browser plays the sound of this file, but not its picture.
    if (!converted && !this.#video.videoWidth) return this.#nextMode()
    if (!this.#hls && this.#at) this.#video.currentTime = this.#at
    // hls.js can already wait for the next segment.
    this.#set({ phase: 'ready', converting: this.#hls ? this.#state.converting : false })
  }

  async #mediaError(): Promise<void> {
    const { error } = this.#video
    const { phase } = this.#state
    if (!error || phase === 'idle' || phase === 'failed') return
    if (this.#hls) return this.#hlsFailed()
    const { signal } = this.#task
    // Ask the server first, because the browser does not tell the reason.
    try {
      if (this.#session) {
        const status = await getPlayback(this.#session.token, signal)
        if (status.error) throw new ApiError(500, status.error.code, status.error.message)
      } else {
        const answer = await fetch(this.#video.src, { method: 'HEAD', signal })
        if (!answer.ok) throw new ApiError(answer.status, 'not_found', 'The file of this video cannot be read.')
      }
    } catch (reason) {
      if (!signal.aborted) this.#failed(reason)
      return
    }
    if (signal.aborted) return
    if (error.code === MediaError.MEDIA_ERR_NETWORK) this.#reopen()
    else this.#nextMode()
  }

  #hlsFailed(): void {
    const now = performance.now()
    if (now - this.#recoveredAt < RECOVER_AGAIN_MS) return this.#useNative()
    this.#recoveredAt = now
    this.#set({ phase: 'loading' })
    this.#hls?.recoverMediaError()
    if (this.#state.playing) this.#start()
  }

  /** The HLS player of the browser, once. */
  #useNative(): void {
    if (this.#native || !this.#video.canPlayType(HLS_TYPE)) return this.#nextMode()
    this.#native = true
    void this.#open()
  }

  /**
   * The session has ended, or the connection was interrupted. This is not a failure of the mode.
   * `expired`: the heartbeat found no session. A paused video can live through that any number of times.
   */
  #reopen(expired = false): void {
    if (this.#state.phase === 'idle' || this.#state.phase === 'failed') return
    if (expired) return void this.#open()
    if (this.#reopened) return this.#fail({ code: 'interrupted', message: 'The playback was interrupted.' })
    this.#reopened = true
    void this.#open()
  }

  #failed(error: unknown): void {
    if (this.#session && isGone(error)) return this.#reopen()
    const failure = toFailure(error)
    const cannotCopy = failure.code === 'conversion_failed' || failure.code === 'unsupported'
    if (this.#state.mode === 'remux' && cannotCopy) this.#nextMode()
    else this.#fail(failure)
  }

  #nextMode(): void {
    const mode = this.#modes[this.#modes.indexOf(this.#state.mode) + 1]
    if (!mode) return this.#fail({ code: 'unsupported', message: 'This browser cannot play this video.' })
    this.#detach()
    this.#set({ mode, phase: 'idle' })
    if (this.#state.playing) void this.#open()
  }

  #fail(failure: Failure): void {
    this.#detach()
    this.#set({ phase: 'failed', playing: false, converting: false, failure })
  }
}

/** The answer of the server to a request of hls.js. Without an answer, the server is not there. */
function answerOf({ networkDetails: request }: ErrorData): ApiError | null {
  if (!(request instanceof XMLHttpRequest) || !request.status) return null
  try {
    const text = request.responseType === 'arraybuffer' ? new TextDecoder().decode(request.response) : request.responseText
    const { error } = JSON.parse(text)
    return new ApiError(request.status, error.code, error.message)
  } catch {
    return new ApiError(request.status, 'unknown', `The server answered ${request.status}.`)
  }
}
