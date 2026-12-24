<script lang="ts">
  import { onMount, tick, untrack } from 'svelte'
  import { get } from 'svelte/store'
  import { ApiError, countItems, errorText, getFolders, getItems, getItemsAround, getItemsAt } from '../api'
  import type { ItemPage, PageAround, SourceFolder } from '../api'
  import FilterBar from '../components/FilterBar.svelte'
  import Icon from '../components/Icon.svelte'
  import Notice from '../components/Notice.svelte'
  import SelectionBar from '../components/SelectionBar.svelte'
  import Tile from '../components/Tile.svelte'
  import { countActive, readControls } from '../filter'
  import { formatLongMonth } from '../lib/format'
  import { idsBetween } from '../lib/selection'
  import { status } from '../lib/status'
  import * as virtual from '../lib/virtual'
  import { leaving, navigate, remember, route, type EntryState } from '../router'

  /** `covered`: the viewer lies over the grid. The grid then stays as it is. */
  let { search, covered }: { search: string; covered: boolean } = $props()

  const PAGE = 200
  const LARGE_PAGE = 500
  const SETTLED_MS = 200
  /** Room for the selection bar, which lies over the lower edge of the grid. */
  const SELECTION_BAR = 170

  /** The first visible item, and how many pixels of its row are above the edge. */
  interface Anchor {
    around: number
    offset: number
  }

  let grid: HTMLElement
  let bar: HTMLElement
  let width = $state(0)
  let height = $state(innerHeight)
  let top = $state(0)
  let loaded = $state.raw<virtual.Loaded | null>(null)
  let count = $state<number | null>(null)
  let lines = $state.raw<string[]>([])
  let error = $state('')
  let unavailable = $state.raw<SourceFolder[]>([])
  let focused = $state(0)
  let selected = $state.raw<ReadonlySet<number>>(new Set())
  let lastSelected: number | null = null // where a range begins

  /** Requests for one view. A new view or a refresh stops them. */
  let task = new AbortController()
  let filling: AbortController | null = null
  let shown: number | null = null // `change` of the library that the grid shows
  let settled = true
  let placed = false // false between a new view and the scroll to its place

  const layout = $derived(virtual.layoutFor(width || 1))
  const total = $derived(loaded?.total ?? 0)
  const cells = $derived(virtual.cellsIn(layout, top, height, total))
  const firstVisible = $derived(
    Math.min(Math.max(0, Math.floor(top / layout.row) * layout.columns), Math.max(0, total - 1)),
  )
  const itemAt = (index: number) => loaded?.items[index - loaded.start]
  const place = $derived.by(() => {
    const item = loaded?.sort === 'date' && itemAt(firstVisible)
    return item ? formatLongMonth(item.taken_at) : ''
  })
  const visible = $derived.by(() => {
    const list = []
    for (let index = cells.first; index < cells.end; index++) {
      const item = itemAt(index)
      const before = itemAt(index - 1)
      const newMonth =
        loaded?.sort === 'date' && item && item.taken_at.slice(0, 7) !== before?.taken_at.slice(0, 7)
      // Without the item before it, only the very first item is sure to begin a month.
      list.push({ index, item, month: Boolean(newMonth && (before || index === 0)) })
    }
    return list
  })
  // One cell takes part in the Tab order. The arrow keys move between cells.
  const tabStop = $derived(
    visible.some(({ item }) => item?.id === focused) ? focused : itemAt(firstVisible)?.id,
  )

  function readTop() {
    top = bar.getBoundingClientRect().bottom - grid.getBoundingClientRect().top
  }

  function anchor(): Anchor | null {
    const item = itemAt(firstVisible)
    if (!item) return null
    return { around: item.id, offset: top - Math.floor(firstVisible / layout.columns) * layout.row }
  }

  /** Puts the row of an item at the same height as before. */
  function scrollToIndex(index: number, offset: number) {
    // The bar sticks to the upper edge of the window after the scroll, if not already before.
    const gridTop = grid.getBoundingClientRect().top + scrollY - bar.offsetHeight
    const target = gridTop + Math.floor(index / layout.columns) * layout.row + offset
    if (Math.abs(target - scrollY) >= 1) scrollTo({ top: target, behavior: 'instant' })
    readTop()
  }

  /** The start of the view is on the screen. New items may then appear there. */
  const atStart = () => top <= 0

  async function open(from: Anchor | null, refresh = false) {
    task.abort()
    const own = (task = new AbortController())
    const { signal } = own
    error = ''
    placed = false
    const before = shown
    const change = get(status)?.change ?? null
    const counting = countItems(search, signal).then((answer) => answer.count)
    counting.catch(() => {}) // handled below
    try {
      let page: ItemPage | PageAround
      let index = 0
      try {
        if (from) page = await getItemsAround(search, from.around, PAGE, signal)
        else page = await getItems(search, { limit: PAGE }, signal)
      } catch (reason) {
        if (!from || !(reason instanceof ApiError && reason.status === 404)) throw reason
        from = null
        page = await getItems(search, { limit: PAGE }, signal)
      }
      if (from && 'first_position' in page) index = page.position ?? page.first_position
      const start = 'first_position' in page ? page.first_position : 0
      // The user can scroll while a refresh is on its way.
      const now = refresh ? anchor() : null
      if (refresh && now && from && now.around !== from.around && page.items.some(({ id }) => id === now.around)) {
        index = start + page.items.findIndex(({ id }) => id === now.around)
        from = now
      } else if (now) from &&= { ...from, offset: now.around === from.around ? now.offset : from.offset }
      loaded = virtual.loadedFrom(page, start, refresh ? total : 0)
      shown = change ?? shown
      if (!refresh) {
        lines = [
          ...page.ignored.map(({ key, value }) => `Ignored in the address: ${key}=${value}`),
          ...page.notices.map(({ message }) => message),
        ]
      }
      await tick()
      if (signal.aborted) return
      if (from) scrollToIndex(index, from.offset)
      else if (!refresh) scrollTo({ top: 0, behavior: 'instant' })
      readTop()
      placed = true
      void fill()
      count = await counting
      if (signal.aborted) return
      loaded = virtual.withTotal(loaded, count)
      if (from && !refresh) {
        // Until now the page could be too short to put the item at its place.
        await tick()
        if (settled) scrollToIndex(index, from.offset)
      }
      if (count === 0) {
        const folders = await getFolders()
        if (!signal.aborted) unavailable = folders.filter((folder) => folder.state === 'unavailable')
      }
    } catch (reason) {
      if (signal.aborted) return
      if (refresh) {
        // The grid stays usable without the refresh. The next status tries again.
        placed = true
        shown = before
      } else {
        // The items of the view before this one would look like the result.
        loaded = null
        error = errorText(reason)
      }
    }
  }

  /** Loads pages until all cells near the window have their item. */
  async function fill() {
    const own = task
    const { signal } = own
    if (filling === own || error || !placed) return
    filling = own
    try {
      for (;;) {
        if (!loaded || covered) return
        const spare = Math.min(100, cells.end - cells.first)
        const wanted = { first: Math.max(0, cells.first - spare), end: Math.min(total, cells.end + spare) }
        const step = virtual.nextStep(loaded, wanted)
        if (!step) {
          // After a jump, the item at the edge is known only now.
          if (settled) save()
          return
        }
        if (step === 'jump') {
          // The wanted cells are near the middle, so that a small scroll needs no other page.
          const first = Math.max(0, wanted.first - Math.floor((LARGE_PAGE - (wanted.end - wanted.first)) / 2))
          const page = await getItemsAt(search, first, LARGE_PAGE, signal)
          loaded = virtual.loadedFrom(page, page.first_position, total)
        } else {
          const cursor = (step === 'next' ? loaded.next : loaded.prev)!
          const page = await getItems(search, { cursor, limit: PAGE }, signal)
          if (step === 'next') loaded = virtual.append(loaded, page)
          else await addBefore(page)
        }
      }
    } catch (reason) {
      if (!signal.aborted) error = errorText(reason)
    } finally {
      if (filling === own) filling = null
    }
  }

  async function addBefore(page: ItemPage) {
    const { loaded: next, shift } = virtual.prepend(loaded!, page)
    const from = anchor()
    const index = firstVisible + shift
    loaded = next
    if (shift && from) {
      await tick()
      scrollToIndex(index, from.offset)
    }
  }

  /** Opens the view of the address, at the place that its history entry remembers. */
  function openView() {
    const { around, offset = 0 } = get(route).state as EntryState
    void open(get(route).view === 'grid' && around ? { around, offset } : null)
  }

  function refreshIfChanged() {
    const change = $status?.change
    if (change === undefined) return
    shown ??= change // the first status, which arrives together with the first page
    if (change === shown || covered || !settled || !loaded || error) return
    const from = anchor()
    // Without an item at the edge, the grid is still loading that part. A later status tries again.
    if (from || !total) void open(atStart() ? null : from, true)
  }

  function save() {
    if (covered || !placed) return
    // At the start there is no item to return to, so that newer items appear.
    const from = atStart() ? { around: undefined, offset: undefined } : anchor()
    if (from) remember(from)
  }

  let settling: ReturnType<typeof setTimeout>
  function onscroll() {
    if (covered) return
    readTop()
    settled = false
    clearTimeout(settling)
    settling = setTimeout(() => {
      settled = true
      save()
      refreshIfChanged()
    }, SETTLED_MS)
  }

  /** After a new width, other columns: keep the same item at the upper edge. */
  async function resize() {
    if (covered || !grid) return
    height = innerHeight
    if (grid.clientWidth === width) return
    const from = loaded && !atStart() ? anchor() : null
    const index = firstVisible
    width = grid.clientWidth
    await tick()
    if (from) scrollToIndex(index, Math.min(from.offset, layout.row - 1))
    else readTop()
  }

  onMount(() => {
    // Not inside the callback: a change of the layout there makes the browser report an error.
    const observer = new ResizeObserver(() => requestAnimationFrame(() => void resize()))
    observer.observe(grid)
    leaving.add(save)
    return () => {
      observer.disconnect()
      leaving.delete(save)
      clearTimeout(settling)
      task.abort()
    }
  })

  $effect(() => {
    void search
    untrack(() => {
      count = null
      selected = new Set()
      lastSelected = null
      openView()
    })
  })
  $effect(() => {
    void [cells, loaded, covered]
    untrack(() => void fill())
  })
  $effect(() => {
    void $status
    untrack(refreshIfChanged)
  })
  $effect(() => {
    if (covered) return
    untrack(async () => {
      await tick()
      await resize()
      if (focused && document.activeElement === document.body) focusItem(focused)
      refreshIfChanged() // tags can have changed in the viewer
    })
  })

  /** `range`: everything from the last selected item to this one. */
  async function select(id: number, range: boolean) {
    const view = search
    if (!selected.size) lastSelected = null
    if (range && loaded && lastSelected !== null) {
      try {
        const ids = await idsBetween(search, loaded, lastSelected, id)
        if (search !== view) return
        selected = new Set([...selected, ...ids])
      } catch (reason) {
        if (search === view) lines = [`The range was not selected. ${errorText(reason)}`]
        return
      }
    } else {
      const next = new Set(selected)
      if (!next.delete(id)) next.add(id)
      selected = next
    }
    lastSelected = id
  }

  const focusItem = (id: number) =>
    grid.querySelector<HTMLElement>(`[data-id="${id}"]`)?.focus({ preventScroll: true })

  async function onkeydown(event: KeyboardEvent) {
    if (event.key === ' ' && focused && !event.ctrlKey && (event.target as Element).matches('[data-id]')) {
      event.preventDefault()
      void select(focused, event.shiftKey)
      return
    }
    const steps: Record<string, number> = {
      ArrowLeft: -1,
      ArrowRight: 1,
      ArrowUp: -layout.columns,
      ArrowDown: layout.columns,
    }
    const step = steps[event.key]
    if (!step || event.altKey || event.ctrlKey || event.metaKey || !loaded) return
    event.preventDefault()
    const now = loaded.start + loaded.items.findIndex((item) => item.id === focused)
    const index = Math.min(total - 1, now + step)
    const item = index >= 0 ? itemAt(index) : undefined
    if (!item) return
    focused = item.id
    const rowTop = Math.floor(index / layout.columns) * layout.row
    const free = height - bar.getBoundingClientRect().bottom - (selected.size ? SELECTION_BAR : 0)
    if (rowTop < top) scrollBy({ top: rowTop - top, behavior: 'instant' })
    else if (rowTop + layout.row > top + free) {
      scrollBy({ top: rowTop + layout.row - top - free, behavior: 'instant' })
    }
    readTop()
    await tick()
    focusItem(item.id)
  }

  const controls = $derived(readControls(search))
  const filtered = $derived(countActive(controls) > 0)
</script>

<svelte:window {onscroll} onresize={() => void resize()} onpagehide={save} />
<svelte:head>{#if !covered}<title>Lazy Gallery</title>{/if}</svelte:head>
<h1 class="visually-hidden">Lazy Gallery</h1>

<div class="top" bind:this={bar}>
  <FilterBar {search} {count} {place} sorted={loaded} />
  {#if lines.length}<Notice {lines} onclose={() => (lines = [])} />{/if}
</div>

{#if controls.missing}
  <p class="muted about">A missing item has no file in the source folders now, but it keeps its tags and albums and returns with its file.</p>
{/if}

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<section
  class="grid"
  aria-label="Photos and videos"
  aria-busy={!loaded}
  bind:this={grid}
  style:height="{Math.ceil(total / layout.columns) * layout.row}px"
  {onkeydown}
>
  <div
    class="cells"
    style:top="{(cells.first / layout.columns) * layout.row}px"
    style:grid-template-columns="repeat({layout.columns}, 1fr)"
    style:grid-auto-rows="{layout.size}px"
    style:gap="{virtual.GAP}px"
  >
    {#each visible as { index, item, month } (item?.id ?? -index - 1)}
      {#if item}
        <Tile
          {item}
          {search}
          {month}
          tabStop={item.id === tabStop}
          onfocus={() => (focused = item.id)}
          selected={selected.has(item.id)}
          selecting={selected.size > 0}
          onselect={(range) => select(item.id, range)}
        />
      {:else}
        <div class="plain"></div>
      {/if}
    {/each}
  </div>
</section>
{#if selected.size}<div style:height="{SELECTION_BAR}px"></div>{/if}
<SelectionBar bind:selected {search} {count} {covered} />

{#if error}
  <div class={["message", { floating: loaded }]} role="alert">
    <p>{error}</p>
    <button
      class="button"
      type="button"
      onclick={() => {
        error = ''
        if (loaded) void fill()
        else openView()
      }}><Icon name="refresh" />Try again</button
    >
  </div>
{:else if count === 0}
  <div class="message">
    {#if filtered}
      <h2>Nothing matches these filters</h2>
    {:else if $status?.scan}
      <h2>Looking for photos and videos</h2>
      <p class="muted">They appear here as soon as the scan finds them.</p>
    {:else}
      <h2>No photos or videos yet</h2>
      <p class="muted">The source folders hold no files that Lazy Gallery can show.</p>
    {/if}
    {#each unavailable as folder (folder.id)}
      <p class="name">The folder “{folder.name}” is not available now. {folder.state_detail ?? ''}</p>
    {/each}
    {#if filtered}
      <button class="button" type="button" onclick={() => navigate('/')}>Clear all filters</button>
    {:else}
      <a class="button" href={$status?.scan ? '/status' : '/folders'}>{$status?.scan ? 'Show progress' : 'Source folders'}</a>
    {/if}
  </div>
{/if}

<style>
  .top {
    position: sticky;
    top: 0;
    z-index: 2;
    background: color-mix(in srgb, var(--bg) 92%, transparent);
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    padding-top: env(safe-area-inset-top);
  }
  .about {
    padding: 0 12px 12px;
  }
  .grid {
    position: relative;
  }
  .cells {
    position: absolute;
    inset-inline: 0;
    display: grid;
  }
  .plain {
    background: var(--tile);
  }
  .message {
    display: grid;
    justify-items: center;
    gap: 12px;
    max-width: 460px;
    margin: 0 auto;
    padding: 18vh 24px 48px;
    text-align: center;
  }
  /* Some of the grid is there. The message must not be at the end of a long page. */
  .floating {
    position: fixed;
    inset: auto 16px calc(72px + env(safe-area-inset-bottom));
    z-index: 3;
    padding: 16px;
    border: 1px solid var(--line);
    border-radius: var(--radius);
    background: var(--surface);
    box-shadow: var(--shadow);
  }
</style>
