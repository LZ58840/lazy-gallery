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
  }
  let { item, search, month, tabStop, onfocus }: Props = $props()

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
    ]
      .filter(Boolean)
      .join(', '),
  )
</script>

<a href={itemHref(item.id, search)} data-id={item.id} aria-label={label} tabindex={tabStop ? 0 : -1} {onfocus}>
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

<style>
  a {
    position: relative;
    display: block;
    min-width: 0;
    overflow: hidden;
    object-fit: cover;
    background: var(--tile);
    color: var(--text);
    text-decoration: none;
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
