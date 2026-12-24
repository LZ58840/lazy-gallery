<script lang="ts">
  import { onDestroy, untrack } from 'svelte'
  import { get } from 'svelte/store'
  import { ApiError, getItem, getItems, getNeighbors, thumbUrl, type ItemDetails } from '../api'
  import Icon from '../components/Icon.svelte'
  import MediaImage from '../components/MediaImage.svelte'
  import { withValues } from '../filter'
  import { formatNumber, plural } from '../lib/format'
  import { modesFor, Playback, Session, type PlaybackState } from '../lib/playback'
  import { Slideshow, type Found, type Place, type Reports, type View } from '../lib/slideshow'
  import { status } from '../lib/status'
  import { itemHref, navigate, route } from '../router'

  /** `search` holds only the view. The keys of the slideshow itself are in the address. */
  let { search }: { search: string } = $props()

  const DEFAULT_SECONDS = 5
  const MAX_SECONDS = 3600
  const IDLE_MS = 3000

  /** The session of a prepared video. Null: it needs none, or the server had no room. */
  type Media = Promise<Session | null>
  interface Photo {
    key: number
    item: ItemDetails
    reports: Reports
  }

  let video: HTMLVideoElement
  let playback: Playback | null = null
  let show: Slideshow<ItemDetails, Media>
  let slide = 0 // rises with each item on the stage
  let wanted = false // the video on the stage should play
  let view = $state.raw<View<ItemDetails>>({
    phase: 'finding',
    paused: false,
    shown: null,
    waiting: '',
    notice: '',
    skipped: [],
  })
  let photos = $state.raw<Photo[]>([]) // the last one is current. The one before stays until it is ready.
  let film = $state.raw<ItemDetails | null>(null)
  let playing = $state.raw<PlaybackState | null>(null)
  let active = $state(true)
  let idle: ReturnType<typeof setTimeout> | undefined
  let pointer = ''
  let wasActive = false // the controls were visible when the pointer came down

  const seconds = $derived.by(() => {
    const chosen = readNumber($route.search, 'seconds')
    return chosen && chosen <= MAX_SECONDS ? chosen : ($status?.slideshow_seconds ?? DEFAULT_SECONDS)
  })
  const shown = $derived(view.shown)
  const quiet = $derived(!active && !view.paused && (view.phase === 'showing' || view.phase === 'loading'))
  const over = $derived(view.phase === 'ended' || view.phase === 'empty')

  function readNumber(query: string, key: string): number | null {
    const text = new URLSearchParams(query).get(key) ?? ''
    return /^[1-9]\d{0,14}$/.test(text) ? Number(text) : null
  }

  async function find(place: Place | null): Promise<Found<ItemDetails> | null> {
    const id = place?.id ?? (await getItems(search, { limit: 1 })).items[0]?.id
    if (id === undefined) return null
    try {
      const [item, { position, previous, next, index, count }] = await Promise.all([
        getItem(id),
        getNeighbors(id, search, place?.position),
      ])
      return { item, position, previous, next, index, count }
    } catch (error) {
      // Only an address can name an item that never existed. The show then begins at the start.
      if (place && error instanceof ApiError && error.status === 404) return find(null)
      throw error
    }
  }

  function prepare(item: ItemDetails): Media {
    if (item.media_type === 'photo') {
      new Image().src = item.display_url
      return Promise.resolve(null)
    }
    const mode = modesFor(item, (type) => video.canPlayType(type))[0]!
    if (mode === 'direct') return Promise.resolve(null)
    if (mode === 'hls') void import('hls.js').catch(() => {})
    return Session.open(item.id, mode, 0, true).catch(() => null)
  }

  const release = (media: Media) => void media.then((session) => session?.close())

  function clear() {
    slide += 1
    playback?.destroy()
    playback = null
    playing = null
  }

  async function present(item: ItemDetails, media: Media | null, paused: boolean, reports: Reports) {
    clear()
    const own = slide
    wanted = !paused
    if (item.media_type === 'photo') {
      if (media) release(media)
      photos = [...photos.slice(0, 1), { key: own, item, reports }]
      return
    }
    photos = []
    film = item
    const session = await media
    if (own !== slide) return session?.close()
    let last: PlaybackState | null = null
    playback = new Playback(
      video,
      item,
      {
        changed(state) {
          const before = last
          last = playing = state
          if (state.phase !== before?.phase) {
            if (state.phase === 'loading') reports.loading()
            else if (state.phase === 'ready') reports.ready()
            else if (state.phase === 'failed') reports.failed(state.failure!)
          } else if (state.phase === 'ready' && state.playing !== before.playing) {
            // At its end a video stops too. In the background, the system can pause it.
            if (!video.ended && !document.hidden) reports.paused(!state.playing)
          }
          if (state.phase === 'ready') reports.converting(state.converting)
        },
        moved: reports.moved,
        ended: reports.ended,
        blocked: reports.blocked,
      },
      session,
    )
    if (wanted) playback.play()
  }

  function attach(node: HTMLVideoElement) {
    video = node
    // The page opens inside the click on the start button. This lets WebKit play this element with sound later.
    node.play().catch(() => {})
    node.pause()
    show = new Slideshow<ItemDetails, Media>(
      {
        find,
        prepare,
        release,
        show: (...slide) => void present(...slide),
        retry: () => playback?.retry(),
        play() {
          wanted = true
          playback?.play()
        },
        pause() {
          wanted = false
          playback?.pause()
        },
        changed: (next) => (view = next),
      },
      untrack(() => seconds),
    )
    const { search: address, state } = get(route)
    const at = readNumber(address, 'at')
    show.start(at ? { id: at, position: state.position } : null)
    wake()
  }
  onDestroy(() => {
    clearTimeout(idle)
    show.stop()
    clear()
  })

  $effect(() => show.setSeconds(seconds))

  function onvisibilitychange() {
    show.hide(document.hidden)
    if (!document.hidden && view.phase === 'showing' && !view.paused && playing && !playing.playing) playback?.play()
  }

  // Keeps the screen on. Browsers offer this only over https and on localhost.
  const awake = $derived(!view.paused && !over)
  $effect(() => {
    if (!awake || !('wakeLock' in navigator)) return
    let lock: WakeLockSentinel | undefined
    let done = false
    const request = async () => {
      if (document.hidden) return
      const next = await navigator.wakeLock.request('screen').catch(() => undefined)
      if (done) void next?.release()
      else lock = next
    }
    void request()
    document.addEventListener('visibilitychange', request)
    return () => {
      done = true
      document.removeEventListener('visibilitychange', request)
      void lock?.release()
    }
  })

  function wake() {
    active = true
    clearTimeout(idle)
    idle = setTimeout(() => (active = false), IDLE_MS)
  }

  function toggle() {
    wake()
    if (view.paused || view.phase === 'blocked') show.resume()
    else show.pause()
  }

  /** Opens the item that is on the screen. */
  function leave() {
    const { fromGrid } = get(route).state
    if (shown) navigate(itemHref(shown.item.id, search), { fromGrid, position: shown.position }, { replace: true })
    else navigate(`/${search}`, {}, { replace: true })
  }

  function setSeconds(input: HTMLInputElement) {
    if (!input.validity.valid || !input.value) {
      input.value = String(seconds)
      return
    }
    navigate(`/play${withValues($route.search, { seconds: input.value })}`, history.state, { replace: true })
  }

  function onkeydown(event: KeyboardEvent) {
    if (event.altKey || event.ctrlKey || event.metaKey) return
    wake()
    const target = event.target as Element
    if (event.key === 'Escape') leave()
    else if (target instanceof HTMLInputElement) return
    else if (event.key === 'ArrowLeft') show.previous()
    else if (event.key === 'ArrowRight') show.next()
    else if (event.key === ' ' && !target.closest('button')) toggle()
    else return
    event.preventDefault()
  }

  function onclick() {
    // Not `active`: a tap can also move the focus, and this shows the controls before the click.
    if (pointer !== 'mouse' && wasActive) active = false
    else wake()
  }

  function takeFocus(node: HTMLElement) {
    node.focus({ preventScroll: true })
    document.documentElement.classList.add('locked')
    return () => document.documentElement.classList.remove('locked')
  }
</script>

<svelte:window {onkeydown} />
<svelte:document {onvisibilitychange} />
<svelte:head><title>Slideshow – Lazy Gallery</title></svelte:head>

<div
  class={["show", { quiet }]}
  role="dialog"
  aria-modal="true"
  aria-label="Slideshow"
  tabindex="-1"
  onpointermove={(event) => event.pointerType === 'mouse' && wake() /* a tap has its own rule */}
  onfocusin={wake}
  {@attach takeFocus}
>
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div
    class="stage"
    onpointerdown={(event) => {
      pointer = event.pointerType
      wasActive = active
    }}
    {onclick}
  >
    <!-- One element for the whole show, so that it keeps the permission to play with sound. -->
    <!-- svelte-ignore a11y_media_has_caption -->
    <video
      {@attach attach}
      class={["layer", { off: photos.length || !film }]}
      poster={film ? thumbUrl(film) : undefined}
      playsinline
      aria-label={film?.name}
    ></video>
    {#each photos as { key, item, reports } (key)}
      <div class="layer">
        <MediaImage
          src={item.display_url}
          alt={item.name}
          onready={() => {
            photos = photos.filter((photo) => photo.key >= key)
            reports.ready()
          }}
          onfailed={() => reports.failed({ code: 'unsupported', message: 'This photo cannot be shown.' })}
        />
      </div>
    {/each}
  </div>

  {#if view.phase === 'blocked'}
    <div class="center">
      <button class="button primary" type="button" onclick={toggle}><Icon name="sound" />Tap to continue with sound</button>
    </div>
  {:else if over}
    <div class="center dim" role="status">
      <h1>{view.phase === 'empty' ? 'Nothing to show' : 'End of the slideshow'}</h1>
      {#if view.phase === 'empty'}
        <p class="muted">No photo or video matches this view.</p>
      {:else if view.skipped.length}
        <p class="muted name">{plural(view.skipped.length, 'item was', 'items were')} skipped: {view.skipped.join(', ')}</p>
      {/if}
      <button class="button primary" type="button" onclick={leave}>Close</button>
    </div>
  {:else if view.waiting}
    <div class="center dim" role="status">
      <span class="ring"></span>
      <p>{view.waiting}</p>
      <p class="muted">Trying again every 5 seconds.</p>
    </div>
  {:else if view.phase === 'loading' && !view.paused && playing?.phase === 'loading' && playing.mode !== 'direct'}
    <div class="center dim" role="status">
      {#if playing.mode === 'remux'}
        <p>Preparing the video</p>
        <progress value={playing.progress ?? undefined} aria-label="Preparing the video"></progress>
      {:else}
        <span class="ring"></span>
        <p>Converting the video</p>
      {/if}
    </div>
  {/if}

  {#key view.notice}
    {#if view.notice && !over}<p class="notice name" role="status">{view.notice}</p>{/if}
  {/key}

  <header>
    <button class="button quiet icon" type="button" aria-label="Leave the slideshow" onclick={leave}><Icon name="close" /></button>
    <p class="place">
      {#if shown && shown.index !== null}{formatNumber(shown.index + 1)} of {formatNumber(shown.count)}{/if}
    </p>
    <label>
      <span>Seconds per photo</span>
      <input
        class="field"
        type="number"
        inputmode="numeric"
        min="1"
        max={MAX_SECONDS}
        step="1"
        value={seconds}
        onchange={(event) => setSeconds(event.currentTarget)}
      />
    </label>
  </header>
  <footer>
    <button class="button quiet icon" type="button" aria-label="Previous" disabled={!shown?.previous} onclick={() => show.previous()}
      ><Icon name="left" size={26} /></button
    >
    {#if !over}
      <button class="button icon main" type="button" aria-label={view.paused ? 'Continue' : 'Pause'} onclick={toggle}>
        <Icon name={view.paused ? 'play' : 'pause'} size={26} />
      </button>
      <button class="button quiet icon" type="button" aria-label="Next" onclick={() => show.next()}><Icon name="right" size={26} /></button>
    {/if}
  </footer>
</div>

<style>
  /* Like the viewer: black, also in the light theme. */
  .show {
    color-scheme: dark;
    --surface: #17191b;
    --raised: #2a2e31;
    --line: #33383d;
    --text: #f1f2f3;
    --muted: #a8afb4;
    --accent: #5fc0ad;
    --on-accent: #07211c;
    position: fixed;
    inset: 0;
    z-index: 10;
    overflow: hidden;
    background: #000;
    color: var(--text);
    outline: none;
    user-select: none;
    -webkit-user-select: none;
  }
  .quiet {
    cursor: none;
  }
  .stage,
  .layer {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  .off {
    visibility: hidden;
  }
  header,
  footer {
    position: absolute;
    inset-inline: 0;
    display: flex;
    align-items: center;
    transition: opacity 0.25s;
  }
  header {
    top: 0;
    padding: calc(4px + env(safe-area-inset-top)) calc(12px + env(safe-area-inset-right)) 20px
      calc(4px + env(safe-area-inset-left));
    background: linear-gradient(rgb(0 0 0 / 0.7), transparent);
  }
  footer {
    bottom: 0;
    justify-content: center;
    gap: 20px;
    padding: 28px 12px calc(16px + env(safe-area-inset-bottom));
    background: linear-gradient(transparent, rgb(0 0 0 / 0.7));
  }
  footer .button {
    width: 56px;
    min-height: 56px;
    border-radius: 50%;
  }
  /* Tab still reaches the controls and shows them. */
  .quiet:not(:has(:is(header, footer) :focus-visible)) :is(header, footer) {
    opacity: 0;
    pointer-events: none;
  }
  .place {
    flex: 1;
    padding-left: 8px;
    font-variant-numeric: tabular-nums;
  }
  label {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .field {
    width: 76px;
  }
  .center {
    position: absolute;
    inset: 0;
    display: grid;
    place-content: center;
    justify-items: center;
    gap: 14px;
    padding: 80px 24px;
    text-align: center;
    pointer-events: none;
  }
  .center .button {
    pointer-events: auto;
  }
  .center .name {
    max-width: 60ch;
    max-height: 30vh;
    overflow: hidden;
  }
  .dim {
    background: rgb(0 0 0 / 0.65);
  }
  .ring {
    width: 36px;
    height: 36px;
    border: 3px solid rgb(255 255 255 / 0.25);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: turn 0.9s linear infinite;
  }
  @keyframes turn {
    to {
      transform: rotate(1turn);
    }
  }
  progress {
    width: min(280px, 60vw);
    accent-color: var(--accent);
  }
  .notice {
    position: absolute;
    top: calc(64px + env(safe-area-inset-top));
    left: 50%;
    width: max-content;
    max-width: min(520px, calc(100vw - 32px));
    padding: 10px 16px;
    border: 1px solid var(--line);
    border-radius: var(--radius);
    background: var(--surface);
    transform: translateX(-50%);
    pointer-events: none;
    /* A video after it can be long. */
    animation: vanish 0.4s 10s forwards;
  }
  @keyframes vanish {
    to {
      visibility: hidden;
      opacity: 0;
    }
  }
</style>
