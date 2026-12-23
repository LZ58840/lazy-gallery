<script lang="ts">
  import type { Album } from '../api'
  import { formatNumber } from '../lib/format'
  import { albums } from '../lib/library'
  import Icon from './Icon.svelte'

  interface Props {
    /** Albums to leave out. */
    exclude?: number[]
    onpick: (album: Album) => void
    /** The user can choose the name of a new album. Then saved queries are left out: they take no items. */
    onnew?: (name: string) => void
    busy?: boolean
  }
  let { exclude = [], onpick, onnew, busy = false }: Props = $props()

  let text = $state('')
  const name = $derived(text.trim())
  const same = (album: Album) => album.name.toLowerCase() === name.toLowerCase()
  const usable = $derived(($albums ?? []).filter((album) => !onnew || album.kind === 'manual'))
  const found = $derived(
    usable
      .filter((album) => !exclude.includes(album.id) && album.name.toLowerCase().includes(name.toLowerCase()))
      .sort((a, b) => Number(same(b)) - Number(same(a))),
  )
  const canCreate = $derived(onnew && name && !usable.some(same))
  /** What Enter takes. It is marked in the list. A new name is never replaced by an album with a similar name. */
  const first = $derived(name ? (found.find(same) ?? (onnew ? undefined : found[0])) : undefined)

  function submit(event: SubmitEvent) {
    event.preventDefault()
    if (busy || !name) return
    if (first) onpick(first)
    else if (canCreate) onnew?.(name)
  }
</script>

<form onsubmit={submit}>
  <!-- svelte-ignore a11y_autofocus: it is the first control of the dialog. On touch, the keyboard would hide the list. -->
  <input
    class="field"
    type="text"
    aria-label={onnew ? 'Find an album, or name a new one' : 'Find an album'}
    placeholder={onnew ? 'Find an album, or name a new one' : 'Find an album'}
    maxlength="100"
    autocomplete="off"
    autofocus={matchMedia('(hover: hover)').matches}
    bind:value={text}
  />
  <ul aria-label="Albums">
    {#if canCreate}
      <li>
        <button type="button" aria-current="true" disabled={busy} onclick={() => onnew?.(name)}>
          <Icon name="plus" /><span class="name"><span class="muted">New album</span> {name}</span>
        </button>
      </li>
    {/if}
    {#each found as album (album.id)}
      <li>
        <button type="button" aria-current={album === first ? 'true' : undefined} disabled={busy} onclick={() => onpick(album)}>
          <Icon name={album.kind === 'manual' ? 'album' : 'query'} />
          <span class="name">{album.name}</span>
          <span class="muted">{album.kind === 'query' ? 'Saved query, ' : ''}{formatNumber(album.count)}</span>
        </button>
      </li>
    {/each}
    {#if !canCreate && !found.length}
      <li class="muted note">
        {#if !$albums}Loading{:else if name && usable.some(same)}The item is already in this album.{:else if onnew}Type a name to make an album.{:else}No albums{/if}
      </li>
    {/if}
  </ul>
</form>

<style>
  form {
    display: grid;
    gap: 12px;
  }
  .field {
    width: 100%;
    font-size: 16px;
  }
  ul {
    height: 264px;
    overflow-y: auto;
    overscroll-behavior: contain;
    border: 1px solid var(--line);
    border-radius: var(--radius);
  }
  button {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    min-height: 44px;
    padding: 6px 12px;
    border: 0;
    background: none;
    text-align: left;
    cursor: pointer;
  }
  button:hover:enabled {
    background: var(--raised);
  }
  button[aria-current] {
    box-shadow: inset 0 0 0 1px var(--accent);
  }
  button:focus-visible {
    outline-offset: -2px;
  }
  .name {
    flex: 1;
  }
  .note {
    padding: 12px;
  }
</style>
