<script module lang="ts">
  // The next video starts with the same volume.
  const sound = { volume: 1, muted: false }
</script>

<script lang="ts">
  import { untrack } from 'svelte'
  import { originalUrl, thumbUrl, type ItemDetails } from '../api'
  import { formatDuration } from '../lib/format'
  import { Playback, type PlaybackState } from '../lib/playback'
  import Icon from './Icon.svelte'

  /** Shows the item that it gets first. Another item needs another player. */
  let { item: first }: { item: ItemDetails } = $props()
  const item = untrack(() => first)

  const STEP_SECONDS = 5
  const IDLE_MS = 3000

  let root: HTMLElement
  let video: HTMLVideoElement
  let playback: Playback
  let view = $state.raw<PlaybackState | null>(null)
  let started = $state(false)
  let time = $state(0)
  let dragged = $state<number | null>(null) // the seek bar while it moves
  let length = $state((item.duration_ms ?? 0) / 1000)
  let buffered = $state.raw<{ start: number; end: number }[]>([])
  let stopped = $state(false) // the picture waits for data
  let ended = $state(false)
  let volume = $state(sound.volume)
  let muted = $state(sound.muted)
  let hasVolume = $state(true)
  let full = $state(false)
  let active = $state(true)
  let idle: ReturnType<typeof setTimeout> | undefined
  let pointer = ''

  const phase = $derived(view?.phase)
  const playing = $derived(Boolean(view?.playing))
  const hidden = $derived(phase === 'ready' && playing && !active && dragged === null)
  const clock = (seconds: number) => formatDuration(Math.floor(seconds) * 1000)

  function attach(node: HTMLVideoElement) {
    video = node
    // On an iPhone and an iPad only the buttons of the device change the volume.
    node.volume = 0.5
    hasVolume = node.volume === 0.5
    node.volume = sound.volume
    node.muted = sound.muted
    playback = new Playback(node, item, { changed: (next) => (view = next) })
    document.addEventListener('webkitfullscreenchange', readFullscreen) // older versions of iPadOS
    return () => {
      document.removeEventListener('webkitfullscreenchange', readFullscreen)
      clearTimeout(idle)
      playback.destroy()
    }
  }

  function update() {
    if (phase !== 'ready') return
    time = video.currentTime
    ended = video.ended
    if (Number.isFinite(video.duration)) length = video.duration
    const ranges = video.buffered
    buffered = Array.from({ length: ranges.length }, (_, i) => ({ start: ranges.start(i), end: ranges.end(i) }))
  }

  function wake() {
    active = true
    clearTimeout(idle)
    idle = setTimeout(() => (active = false), IDLE_MS)
  }

  function toggle() {
    started = true
    wake()
    if (phase === 'failed') playback.retry()
    else if (playing) playback.pause()
    else playback.play()
  }

  function seek(seconds: number) {
    wake()
    playback.seek(seconds)
    time = playback.position
  }

  function setMuted(value: boolean) {
    wake()
    video.muted = value
  }

  async function toggleFullscreen() {
    // An iPhone can enlarge only the video itself. Older versions of iPadOS need the prefix.
    const old = root as HTMLElement & { webkitRequestFullscreen?: () => void }
    const page = document as Document & { webkitExitFullscreen?: () => void }
    const player = video as HTMLVideoElement & { webkitEnterFullscreen?: () => void }
    try {
      if (full) await (page.exitFullscreen ? page.exitFullscreen() : page.webkitExitFullscreen?.())
      else if (root.requestFullscreen) await root.requestFullscreen()
      else if (old.webkitRequestFullscreen) old.webkitRequestFullscreen()
      else player.webkitEnterFullscreen?.()
    } catch {
      // The browser refuses it. The video stays as it is.
    }
  }

  function readFullscreen() {
    const page = document as Document & { webkitFullscreenElement?: Element | null }
    full = (page.fullscreenElement ?? page.webkitFullscreenElement) === root
  }

  // The arrow keys belong to the player while one of its controls has the focus.
  // Everywhere else they open the next or the previous item.
  function onarrow(event: KeyboardEvent) {
    wake()
    if (event.altKey || event.ctrlKey || event.metaKey || phase !== 'ready') return
    if (event.target instanceof HTMLInputElement && event.target.name === 'volume') {
      // The volume bar moves itself. The viewer must not take the key.
      if (event.key.startsWith('Arrow')) event.stopPropagation()
      return
    }
    if (event.key === 'ArrowLeft') seek(playback.position - STEP_SECONDS)
    else if (event.key === 'ArrowRight') seek(playback.position + STEP_SECONDS)
    else return
    event.preventDefault()
  }

  function onkeydown(event: KeyboardEvent) {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.repeat) return
    // In a dialog and in a text field, the keys have their own meaning.
    if (document.querySelector('dialog[open]') || (event.target as Element).matches?.('input:not([type=range])')) return
    if (event.key === ' ') {
      // Space presses the button that has the focus.
      if (event.target instanceof Element && event.target.closest('button, a')) return
      toggle()
    } else if (event.key === 'm') setMuted(!video.muted)
    else if (event.key === 'f') void toggleFullscreen()
    else return
    event.preventDefault()
  }

  function onclick() {
    if (!started || phase !== 'ready') return
    if (pointer === 'mouse') toggle()
    else if (active) active = false
    else wake()
  }
</script>

<svelte:window {onkeydown} />
<svelte:document onfullscreenchange={readFullscreen} />

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<div
  class={["player", { hidden }]}
  role="group"
  aria-label="Video player"
  bind:this={root}
  onkeydown={onarrow}
  onpointermove={(event) => event.pointerType === 'mouse' && wake() /* a tap has its own rule */}
  onfocusin={wake}
>
  <!-- svelte-ignore a11y_media_has_caption, a11y_click_events_have_key_events -->
  <video
    {@attach attach}
    poster={thumbUrl(item)}
    playsinline
    preload="metadata"
    aria-label={item.name}
    ontimeupdate={update}
    onloadedmetadata={update}
    ondurationchange={update}
    onprogress={update}
    onseeking={update}
    onended={update}
    onwaiting={() => (stopped = true)}
    onplaying={() => {
      stopped = false
      started = true
      update()
    }}
    onseeked={() => (stopped = false)}
    oncanplay={() => (stopped = false)}
    onvolumechange={() => {
      volume = sound.volume = video.volume
      muted = sound.muted = video.muted
    }}
    onpointerdown={(event) => (pointer = event.pointerType)}
    {onclick}
  ></video>

  {#if phase === 'failed'}
    <div class="center panel" role="alert">
      <Icon name="broken" size={32} />
      <p>{view?.failure?.message}</p>
      <div class="actions">
        <button class="button primary" type="button" onclick={toggle}><Icon name="refresh" />Try again</button>
        {#if item.files.some((file) => file.present)}
          <a class="button" href={originalUrl(item.id)} download={item.name}>Download original</a>
        {/if}
      </div>
    </div>
  {:else if !started}
    <button class="center start" type="button" aria-label="Play" onclick={toggle}>
      <span><Icon name="play" size={36} /></span>
    </button>
  {:else if phase === 'loading'}
    <div class="center panel" role="status">
      {#if view?.mode === 'remux'}
        <p>Preparing the video</p>
        <progress value={view.progress ?? undefined} aria-label="Preparing the video"></progress>
      {:else}
        <span class="ring"></span>
        <p>{view?.mode === 'hls' ? 'Converting the video' : 'Loading the video'}</p>
      {/if}
    </div>
  {:else if stopped && playing}
    <div class="center late" role="status">
      <span class="ring"></span><span class="visually-hidden">Loading</span>
    </div>
  {/if}

  {#if started && phase !== 'failed'}
    <div class="controls">
      <div class="seek">
        <div class="track">
          {#each buffered as { start, end } (start)}
            <span class="buffered" style:left="{(start / length) * 100}%" style:width="{((end - start) / length) * 100}%"></span>
          {/each}
          <span class="played" style:width="{length ? ((dragged ?? time) / length) * 100 : 0}%"></span>
        </div>
        <input
          type="range"
          name="seek"
          aria-label="Seek"
          aria-valuetext="{clock(dragged ?? time)} of {clock(length)}"
          min="0"
          max={length || 1}
          step="any"
          disabled={phase !== 'ready'}
          value={dragged ?? time}
          oninput={(event) => {
            wake()
            dragged = event.currentTarget.valueAsNumber
          }}
          onchange={(event) => {
            seek(event.currentTarget.valueAsNumber)
            dragged = null
          }}
        />
      </div>
      <div class="row">
        <button class="button quiet icon" type="button" aria-label={playing ? 'Pause' : 'Play'} onclick={toggle}>
          <Icon name={playing ? 'pause' : ended ? 'refresh' : 'play'} />
        </button>
        <span class="time">{clock(dragged ?? time)} / {clock(length)}</span>
        <button class="button quiet icon" type="button" aria-label="Mute" aria-pressed={muted} onclick={() => setMuted(!video.muted)}>
          <Icon name={muted || volume === 0 ? 'muted' : 'sound'} />
        </button>
        {#if hasVolume}
          <input
            class="volume"
            type="range"
            name="volume"
            aria-label="Volume"
            min="0"
            max="1"
            step="0.05"
            value={muted ? 0 : volume}
            oninput={(event) => {
              setMuted(false)
              video.volume = event.currentTarget.valueAsNumber
            }}
          />
        {/if}
        <button
          class="button quiet icon"
          type="button"
          aria-label={full ? 'Leave full screen' : 'Full screen'}
          onclick={toggleFullscreen}><Icon name={full ? 'reduce' : 'enlarge'} /></button
        >
      </div>
    </div>
  {/if}
</div>

<style>
  .player {
    position: absolute;
    inset: 0;
    background: #000;
  }
  video {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  .hidden,
  .hidden video {
    cursor: none;
  }
  .center {
    position: absolute;
    inset: 0;
    display: grid;
    place-content: center;
    justify-items: center;
    gap: 14px;
    padding: 24px;
    text-align: center;
  }
  /* The buttons of the viewer are at both sides. */
  .panel {
    padding: 24px 60px;
    background: rgb(0 0 0 / 0.7);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 8px;
  }
  .start {
    inset: 50% auto auto 50%;
    width: 88px;
    height: 88px;
    margin: -44px 0 0 -44px;
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: var(--accent);
    color: var(--on-accent);
    cursor: pointer;
  }
  .start span {
    display: grid;
    padding-left: 4px;
  }
  .late {
    pointer-events: none;
    animation: appear 0.2s 0.4s both;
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
  @keyframes appear {
    from {
      opacity: 0;
    }
  }
  progress {
    width: min(280px, 60vw);
    accent-color: var(--accent);
  }
  .controls {
    position: absolute;
    inset: auto 0 0;
    padding: 28px 12px 4px;
    background: linear-gradient(transparent, rgb(0 0 0 / 0.75));
    transition: opacity 0.2s;
  }
  /* Tab still reaches the controls and shows them. */
  .hidden .controls:not(:has(:focus-visible)) {
    opacity: 0;
    pointer-events: none;
  }
  .row {
    display: flex;
    align-items: center;
  }
  .time {
    flex: 1;
    padding-left: 6px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .seek {
    position: relative;
    height: 32px;
    margin: 0 8px;
  }
  .track {
    position: absolute;
    inset: 14px 0 auto;
    height: 4px;
    overflow: hidden;
    border-radius: 2px;
    background: rgb(255 255 255 / 0.22);
  }
  .buffered,
  .played {
    position: absolute;
    inset-block: 0;
    background: rgb(255 255 255 / 0.4);
  }
  .played {
    left: 0;
    background: var(--accent);
  }
  .seek input {
    position: absolute;
    inset: 0 -8px;
    width: calc(100% + 16px);
    height: 100%;
    margin: 0;
    appearance: none;
    -webkit-appearance: none;
    background: none;
    cursor: pointer;
  }
  .seek input::-webkit-slider-runnable-track {
    background: none;
  }
  .seek input::-moz-range-track {
    background: none;
  }
  .seek input::-webkit-slider-thumb {
    -webkit-appearance: none;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: var(--accent);
  }
  .seek input::-moz-range-thumb {
    width: 16px;
    height: 16px;
    border: 0;
    border-radius: 50%;
    background: var(--accent);
  }
  .seek input:disabled {
    opacity: 0;
  }
  .volume {
    width: 88px;
    height: 44px;
    margin: 0 8px 0 0;
    accent-color: var(--accent);
    cursor: pointer;
  }
</style>
