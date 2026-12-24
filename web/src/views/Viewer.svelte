<script lang="ts">
  import { onDestroy, tick, untrack } from 'svelte'
  import { get } from 'svelte/store'
  import { ApiError, errorText, getItem, getNeighbors, originalUrl, thumbUrl } from '../api'
  import type { ItemDetails, Neighbor, Neighbors } from '../api'
  import Icon from '../components/Icon.svelte'
  import MediaImage from '../components/MediaImage.svelte'
  import TagEditor from '../components/TagEditor.svelte'
  import VideoPlayer from '../components/VideoPlayer.svelte'
  import { formatBytes, formatDuration, formatNumber, formatTime, plural } from '../lib/format'
  import { status } from '../lib/status'
  import { itemHref, navigate, remember, route, startShow } from '../router'

  let { id, search }: { id: number; search: string } = $props()

  let item = $state.raw<ItemDetails | null>(null)
  let around = $state.raw<Neighbors | null>(null)
  let error = $state('')
  let details = $state(false)
  let ready = $state('') // the address of the photo that is loaded
  let failed = $state('') // the address of the media that cannot be shown
  let waiting = $state({ source: '', message: '' }) // a photo that waits for room on the server

  /** Items next to this one, loaded early. */
  let near = new Map<number, Promise<ItemDetails>>()
  let task = new AbortController()
  /** Rises with other content. A merge into another item keeps the content, so a video plays on. */
  let content = $state(0)

  const primary = $derived(item?.files.find((file) => file.present) ?? item?.files[0])
  const video = $derived(item?.media_type === 'video')
  const source = $derived(item?.display_url ?? '')
  const copies = $derived(item?.files.filter((file) => file.present).length ?? 0)
  /** `item` and `around` are still those of the item before. */
  const loading = $derived(item !== null && item.id !== id)

  async function open() {
    task.abort()
    const { signal } = (task = new AbortController())
    if (item?.id !== id) drag = 0
    const { position } = get(route).state
    try {
      const [found, neighbors] = await Promise.all([
        near.get(id)?.catch(() => getItem(id, signal)) ?? getItem(id, signal),
        getNeighbors(id, search, position, signal),
      ])
      if (signal.aborted) return
      const merged = found.id !== id && item?.id === id
      if (!merged && (item?.id !== found.id || item.revision !== found.revision)) content += 1
      item = found
      around = neighbors
      error = ''
      remember({ position: neighbors.position })
      if (found.id !== id) {
        // The item was merged into another one. Show the address of that one.
        navigate(itemHref(found.id, search), history.state, { replace: true })
        return
      }
      preload([neighbors.next, neighbors.previous])
      await tick()
      // The button that had the focus is gone at the first and the last item.
      if (document.activeElement === document.body) viewer?.focus({ preventScroll: true })
    } catch (reason) {
      if (signal.aborted) return
      const gone = reason instanceof ApiError && reason.status === 404
      if (!gone) shown = undefined // the next status tries again
      if (!gone && item?.id === id) return // the item on the screen stays, with its video and the typed text
      item = around = null
      error = gone ? 'This item does not exist.' : errorText(reason)
    }
  }

  function preload(neighbors: (Neighbor | null)[]) {
    const kept = new Map<number, Promise<ItemDetails>>()
    for (const neighbor of neighbors) {
      if (!neighbor) continue
      const loading = near.get(neighbor.id) ?? getItem(neighbor.id)
      kept.set(neighbor.id, loading)
      loading.then(
        (next) => (new Image().src = next.media_type === 'photo' ? next.display_url : thumbUrl(next)),
        () => {},
      )
    }
    near = kept
  }

  $effect(() => {
    void [id, search]
    untrack(() => void open())
  })
  onDestroy(() => task.abort())
  // Tags, copies or neighbors can change while the item is open.
  let shown = get(status)?.change
  $effect(() => {
    const change = $status?.change
    if (change === undefined || change === shown) return
    shown = change
    near.clear()
    untrack(() => void open())
  })

  function go(target: Neighbor | null | undefined) {
    if (!target || loading) return
    const { fromGrid } = get(route).state
    navigate(itemHref(target.id, search), { fromGrid, position: target.position }, { replace: true })
  }

  /** The slideshow starts at this item, and takes its place in the history. */
  function play() {
    startShow(search, { at: id, state: get(route).state, replace: true })
  }

  let closing = false
  function close() {
    if (closing) return // a double click must not go back twice
    closing = true
    if (get(route).state.fromGrid) history.back()
    else navigate(`/${search}`, { around: item?.id ?? id, offset: 0 }, { replace: true })
  }

  let viewer: HTMLElement
  let editor = $state<TagEditor>()
  async function editTags() {
    details = true
    await tick()
    editor?.focus()
  }

  function onkeydown(event: KeyboardEvent) {
    if (document.querySelector('dialog[open]')) return // a dialog over the viewer
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return
    if (event.key === 'Escape' && !document.fullscreenElement) close()
    else if (event.key === 'ArrowLeft') go(around?.previous)
    else if (event.key === 'ArrowRight') go(around?.next)
    else if (event.key === 'i') details = !details
    else if (event.key === 't') void editTags()
    else return
    event.preventDefault()
  }

  // Swipe. The browser keeps pinch to zoom, and a zoomed page moves instead of the item.
  const SWIPE_PX = 60
  let drag = $state(0)
  let startX = 0
  let pointer: number | null = null

  function down(event: PointerEvent) {
    if (!event.isPrimary) {
      pointer = null // a second finger
      drag = 0
      return
    }
    const target = event.target as Element
    if (event.pointerType === 'mouse' || (visualViewport?.scale ?? 1) > 1.01) return
    if (target.closest('button, a, .controls')) return
    pointer = event.pointerId
    startX = event.clientX
  }
  function move(event: PointerEvent) {
    if (event.pointerId !== pointer) return
    const distance = event.clientX - startX
    // There is nothing more on that side, so it moves only a little.
    drag = (distance > 0 ? around?.previous : around?.next) ? distance : distance / 4
  }
  function up(event: PointerEvent) {
    if (event.pointerId !== pointer) return
    pointer = null
    const distance = drag
    drag = 0
    if (event.type === 'pointerup' && Math.abs(distance) > SWIPE_PX) {
      go(distance > 0 ? around?.previous : around?.next)
    }
  }

  function takeFocus(node: HTMLElement) {
    node.focus({ preventScroll: true })
    document.documentElement.classList.add('locked')
    return () => document.documentElement.classList.remove('locked')
  }
</script>

<svelte:window {onkeydown} />
<svelte:head><title>{item ? `${item.name} – Lazy Gallery` : 'Lazy Gallery'}</title></svelte:head>

<div class={["viewer", { details, loading }]} role="dialog" aria-modal="true" aria-label={item && !loading ? item.name : 'Item'} tabindex="-1" bind:this={viewer} {@attach takeFocus}>
  <header>
    <button class="button quiet icon" type="button" aria-label="Back to the grid" onclick={close}><Icon name="close" /></button>
    <p class="place" aria-live="polite">
      {#if around && !loading && around.index !== null}{formatNumber(around.index + 1)} of {formatNumber(around.count)}{/if}
    </p>
    {#if item}
      <button class="button quiet icon" type="button" aria-label="Start slideshow" onclick={play}><Icon name="slideshow" /></button>
      {#if copies}
        <a class="button quiet icon" href={originalUrl(item.id, primary?.id)} download={item.name} aria-label="Download original">
          <Icon name="download" />
        </a>
      {/if}
      <button class="button quiet icon" type="button" aria-label="Tags" title="Tags (T)" aria-keyshortcuts="t" onclick={editTags}
        ><Icon name="tag" /></button
      >
      <button
        class="button quiet icon"
        type="button"
        aria-label="Details"
        aria-expanded={details}
        onclick={() => (details = !details)}><Icon name="info" /></button
      >
    {/if}
  </header>

  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="stage" onpointerdown={down} onpointermove={move} onpointerup={up} onpointercancel={up}>
    {#if item}
      {#key video ? content : source}
        <div class={["media", { dragged: drag !== 0 }]} style:transform="translateX({drag}px)">
          {#if video}
            <VideoPlayer {item} />
          {:else if failed === source}
            <div class="message">
              <Icon name="broken" size={32} />
              <p>This photo cannot be shown. The file may be damaged or not available now.</p>
              {#if item.error}<p class="muted name">{item.error}</p>{/if}
              {#if copies}
                <a class="button" href={originalUrl(item.id, primary?.id)} download={item.name}>Download original</a>
              {/if}
            </div>
          {:else}
            {#if ready !== source}<div class="layer soft"><MediaImage src={thumbUrl(item)} alt="" /></div>{/if}
            <div class="layer">
              <MediaImage
                src={source}
                alt={item.name}
                onready={() => (ready = source)}
                onfailed={() => (failed = source)}
                onwait={(message) => (waiting = { source, message })}
              />
            </div>
            {#if ready !== source && waiting.source === source && waiting.message}
              <p class="message dim" role="status">{waiting.message}</p>
            {/if}
          {/if}
        </div>
      {/key}
    {:else if error}
      <div class="message" role="alert">
        <p>{error}</p>
        <button class="button" type="button" onclick={() => {
          error = ''
          void open()
        }}><Icon name="refresh" />Try again</button>
      </div>
    {/if}
    {#if loading}<p class="message late" role="status">Loading the next item</p>{/if}
    {#if around?.previous}
      <button class="step previous" type="button" aria-label="Previous" aria-disabled={loading} onclick={() => go(around?.previous)}><span><Icon name="left" size={24} /></span></button>
    {/if}
    {#if around?.next}
      <button class="step next" type="button" aria-label="Next" aria-disabled={loading} onclick={() => go(around?.next)}><span><Icon name="right" size={24} /></span></button>
    {/if}
  </div>

  {#if item && details}
    <aside aria-label="Details">
      <TagEditor {id} {item} bind:this={editor} onleave={() => viewer.focus({ preventScroll: true })} />
      <h2 class="name">{item.name}</h2>
      <dl>
        <dt>Date</dt>
        <dd>{formatTime(item.taken_at)}{item.taken_from === 'mtime' ? ' (time of the file)' : ''}</dd>
        {#if item.width && item.height}
          <dt>Size</dt>
          <dd>{item.width} × {item.height}{primary ? `, ${formatBytes(primary.size)}` : ''}</dd>
        {/if}
        {#if item.duration_ms !== null && video}
          <dt>Length</dt>
          <dd>{formatDuration(item.duration_ms)}</dd>
        {/if}
      </dl>
      {#if item.missing}<p class="error">All files of this item are missing. These are their last places.</p>{/if}
      {#if item.error}<p class="error name">{item.error}</p>{/if}
      <h3>{item.files.length === 1 ? 'File' : plural(item.files.length, 'identical file')}</h3>
      <ul class="files">
        {#each item.files as file (file.id)}
          <li>
            <strong class="name">{file.folder}</strong>
            <span class="name">{file.rel_path}</span>
            <span class="muted">{formatTime(file.mtime)}{file.present ? '' : ', missing'}</span>
          </li>
        {/each}
      </ul>
    </aside>
  {:else if item && primary}
    <button class="path" type="button" onclick={() => (details = true)}>
      <span class="name"><strong>{primary.folder}</strong> / {primary.rel_path}</span>
      {#if copies > 1}<span class="more"><Icon name="copies" size={14} />{copies}<span class="visually-hidden">copies</span></span>{/if}
      <span class="date">{formatTime(item.taken_at)}</span>
    </button>
  {/if}
</div>

<style>
  /* Photos look best on black, also in the light theme. */
  .viewer {
    color-scheme: dark;
    --surface: #17191b;
    --raised: #2a2e31;
    --line: #33383d;
    --text: #f1f2f3;
    --muted: #a8afb4;
    --accent: #5fc0ad;
    --danger: #ff9b8f;
    position: fixed;
    inset: 0;
    z-index: 10;
    display: grid;
    grid-template: auto minmax(0, 1fr) auto / minmax(0, 1fr);
    background: #000;
    color: var(--text);
    outline: none;
    padding: env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);
  }
  :global(html.locked) {
    overflow: hidden;
  }
  header {
    display: flex;
    align-items: center;
    padding: 4px;
  }
  .place {
    flex: 1;
    padding-left: 8px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .stage {
    position: relative;
    overflow: hidden;
    touch-action: pinch-zoom;
    user-select: none;
    -webkit-user-select: none;
  }
  .media,
  .layer {
    position: absolute;
    inset: 0;
    object-fit: contain;
  }
  .media:not(.dragged) {
    transition: transform 0.18s ease-out;
  }
  /* An item that loads fast changes nothing before it is there. */
  .loading .media,
  .loading aside > :not(section) {
    opacity: 0.25;
    transition: opacity 0.15s 0.2s;
  }
  .late {
    animation: appear 0.15s 0.2s both;
    pointer-events: none;
  }
  @keyframes appear {
    from {
      opacity: 0;
    }
  }
  .soft {
    filter: blur(6px);
  }
  .dim {
    background: rgb(0 0 0 / 0.65);
  }
  /* The arrows are at both sides. */
  .message {
    position: absolute;
    inset: 0;
    display: grid;
    place-content: center;
    justify-items: center;
    gap: 12px;
    padding: 24px 60px;
    text-align: center;
  }
  .step {
    position: absolute;
    top: 50%;
    display: grid;
    place-items: center;
    width: 64px;
    height: 96px;
    margin-top: -48px;
    padding: 0;
    border: 0;
    background: none;
    cursor: pointer;
  }
  .step span {
    display: grid;
    place-items: center;
    width: 44px;
    height: 44px;
    border-radius: 50%;
    background: rgb(20 22 24 / 0.6);
  }
  .step:hover span {
    background: var(--raised);
  }
  .previous {
    left: 0;
  }
  .next {
    right: 0;
  }
  .path {
    display: flex;
    align-items: center;
    gap: 14px;
    width: 100%;
    min-height: 48px;
    padding: 6px 16px;
    border: 0;
    background: none;
    text-align: left;
    cursor: pointer;
  }
  .path > .name {
    flex: 1;
  }
  .path:focus-visible {
    outline-offset: -2px;
  }
  .more {
    display: flex;
    align-items: center;
    gap: 4px;
  }
  .date {
    color: var(--muted);
    white-space: nowrap;
  }
  aside {
    display: grid;
    align-content: start;
    gap: 14px;
    max-height: 46dvh;
    padding: 18px 20px 24px;
    overflow-y: auto;
    overscroll-behavior: contain;
    border-top: 1px solid var(--line);
    background: var(--surface);
  }
  /* The keyboard of a phone covers the lower part, so the field needs the rest. */
  @media (max-width: 899px) {
    aside:has(:global(input:focus)) {
      max-height: 75dvh;
    }
  }
  dl {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 4px 16px;
    margin: 0;
  }
  dt {
    color: var(--muted);
  }
  dd {
    margin: 0;
  }
  h3 {
    font-size: 0.95rem;
  }
  .files {
    display: grid;
    gap: 12px;
  }
  .files li {
    display: grid;
  }
  @media (min-width: 900px) {
    .viewer.details {
      grid-template: auto minmax(0, 1fr) / minmax(0, 1fr) 340px;
    }
    header {
      grid-column: 1 / -1;
    }
    aside {
      max-height: none;
      border: 0;
      border-left: 1px solid var(--line);
    }
  }
  @media (max-width: 599px) {
    .date {
      display: none;
    }
    .step {
      width: 52px;
    }
  }
</style>
