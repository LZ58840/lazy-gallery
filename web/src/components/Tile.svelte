<script lang="ts">
  import { thumbUrl, type ItemCard } from '../api'
  import { formatDuration, formatMonth, formatTime } from '../lib/format'
  import { itemHref } from '../router'
  import Icon from './Icon.svelte'
  import MediaImage from './MediaImage.svelte'

  interface Props {
    item: ItemCard
    search: string
    /** The first item of its month. */
    month: boolean
    tabStop: boolean
    onfocus: () => void
    selected: boolean
    /** At least one item is selected. A plain click then selects too. */
    selecting: boolean
    /** `range`: everything from the last selected item to this one. */
    onselect: (range: boolean) => void
  }
  let { item, search, month, tabStop, onfocus, selected, selecting, onselect }: Props = $props()

  // A long press with a finger or a pen selects. A scroll or a second finger ends it.
  const LONG_PRESS_MS = 450
  const MOVED_PX = 10
  let press: ReturnType<typeof setTimeout> | undefined
  let touching = false
  let selectedByPress = false
  let at = [0, 0]
  const release = () => clearTimeout(press)

  function down(event: PointerEvent) {
    release()
    touching = event.pointerType === 'touch' || event.pointerType === 'pen'
    selectedByPress = false
    if (!touching || !event.isPrimary) return
    at = [event.clientX, event.clientY]
    press = setTimeout(() => {
      selectedByPress = true
      onselect(false)
    }, LONG_PRESS_MS)
  }
  function move(event: PointerEvent) {
    if (Math.hypot(event.clientX - at[0]!, event.clientY - at[1]!) > MOVED_PX) release()
  }
  function click(event: MouseEvent) {
    const range = event.shiftKey
    const select = range || event.ctrlKey || event.metaKey || selecting
    if (!select && !selectedByPress) return
    event.preventDefault() // the link does not open
    if (!selectedByPress) onselect(range)
    selectedByPress = false
  }

  const src = $derived(thumbUrl(item))
  let failed = $state('') // the address that failed. A new revision tries again.
  const label = $derived(
    [
      item.name,
      item.media_type === 'video' ? 'video' : 'photo',
      item.duration_ms !== null && item.media_type === 'video' ? formatDuration(item.duration_ms) : '',
      formatTime(item.taken_at),
      item.copies > 1 ? `${item.copies} copies` : '',
      failed === src ? 'no preview' : '',
      selected ? 'selected' : '',
    ]
      .filter(Boolean)
      .join(', '),
  )
</script>

<div class={["tile", { selected, selecting }]}>
<a
  href={itemHref(item.id, search)}
  data-id={item.id}
  aria-label={label}
  tabindex={tabStop ? 0 : -1}
  draggable="false"
  {onfocus}
  onclick={click}
  onpointerdown={down}
  onpointermove={move}
  onpointerup={release}
  onpointercancel={release}
  oncontextmenu={(event) => touching && event.preventDefault()}
  {@attach () => release}
>
  {#if failed === src}
    <span class="failed"><Icon name="broken" /><span class="file">{item.name}</span></span>
  {:else}
    {#key src}<MediaImage {src} alt="" onfailed={() => (failed = src)} />{/key}
  {/if}
  {#if month}<span class="tag month">{formatMonth(item.taken_at)}</span>{/if}
  {#if item.media_type === 'video'}
    <span class="tag video">{item.duration_ms === null ? '' : formatDuration(item.duration_ms)}<Icon name="play" size={12} /></span>
  {/if}
  {#if item.copies > 1}<span class="tag copies"><Icon name="copies" size={12} />{item.copies}</span>{/if}
</a>
<!-- The keyboard has Space for this, so the button is not one more stop for each item. -->
<button
  type="button"
  tabindex="-1"
  aria-label="Select {item.name}"
  aria-pressed={selected}
  onclick={(event) => onselect(event.shiftKey)}><span><Icon name="check" size={16} /></span></button
>
</div>

<style>
  .tile {
    position: relative;
    min-width: 0;
    background: var(--tile);
  }
  .selected {
    background: var(--accent);
  }
  .selected a {
    inset: 7px;
    border-radius: 6px;
  }
  button {
    position: absolute;
    top: 0;
    right: 0;
    z-index: 2;
    display: grid;
    place-items: center;
    width: 44px;
    height: 44px;
    padding: 0;
    border: 0;
    background: none;
    cursor: pointer;
  }
  button span {
    display: grid;
    place-items: center;
    width: 24px;
    height: 24px;
    border: 2px solid #fff;
    border-radius: 50%;
    background: rgb(12 14 15 / 0.45);
    color: #fff;
  }
  .tile:not(.selected) button :global(svg) {
    opacity: 0;
  }
  button:hover :global(svg) {
    opacity: 0.8;
  }
  .selected button span {
    border-color: var(--on-accent);
    background: var(--accent);
    color: var(--on-accent);
  }
  /* A finger or a pen has the long press first. Otherwise a tap near the corner would select by accident. */
  .tile:not(.selecting) button {
    display: none;
  }
  @media (hover: hover) {
    .tile:not(.selecting) button {
      display: grid;
      opacity: 0;
    }
    .tile:hover button,
    .tile:focus-within button {
      opacity: 1;
    }
  }
  a {
    position: absolute;
    inset: 0;
    display: block;
    overflow: hidden;
    object-fit: cover;
    background: var(--tile);
    color: var(--text);
    text-decoration: none;
    user-select: none;
    -webkit-user-select: none;
    -webkit-touch-callout: none;
  }
  a:focus-visible {
    outline: 3px solid var(--accent);
    outline-offset: -3px;
    box-shadow: inset 0 0 0 5px var(--bg);
  }
  a:focus-visible::after {
    content: '';
    position: absolute;
    inset: 0;
    border: 3px solid var(--accent);
    box-shadow: inset 0 0 0 2px var(--bg);
  }
  @media (hover: hover) {
    a::before {
      content: '';
      position: absolute;
      inset: 0;
      z-index: 1;
      background: rgb(255 255 255 / 0.1);
      opacity: 0;
      transition: opacity 0.12s;
    }
    a:hover::before {
      opacity: 1;
    }
  }
  .tag {
    position: absolute;
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 1px 6px;
    border-radius: 5px;
    background: rgb(12 14 15 / 0.72);
    color: #fff;
    font-size: 0.75rem;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    line-height: 18px;
  }
  .month {
    top: 6px;
    left: 6px;
  }
  .video {
    right: 6px;
    bottom: 6px;
  }
  .copies {
    left: 6px;
    bottom: 6px;
  }
  .failed {
    display: grid;
    place-content: center;
    justify-items: center;
    gap: 6px;
    height: 100%;
    padding: 28px 8px;
    color: var(--muted);
    font-size: 0.75rem;
    text-align: center;
  }
  .file {
    display: -webkit-box;
    max-width: 100%;
    overflow: hidden;
    overflow-wrap: anywhere;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
  }
</style>
