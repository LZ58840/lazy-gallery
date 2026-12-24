<script lang="ts">
  import { tick, untrack } from 'svelte'
  import { errorText, type FolderListing } from '../api'
  import Icon from './Icon.svelte'

  interface Props {
    load: (path: string | null) => Promise<FolderListing>
    /** The open folder. Null is the start list. */
    path: string | null
    /** Describes the start list. */
    top: string
  }
  let { load, path = $bindable(), top }: Props = $props()

  let listing = $state.raw<FolderListing | null>(null)
  let error = $state('')
  let current: HTMLElement
  let request = 0

  async function open(target: string | null, focus = true) {
    const own = ++request
    error = ''
    try {
      const answer = await load(target)
      if (own !== request) return
      listing = answer
      path = answer.path
      if (focus) {
        // The pressed button is gone now.
        await tick()
        current.focus()
      }
    } catch (reason) {
      if (own === request) error = errorText(reason)
    }
  }
  $effect(() => untrack(() => void open(path, false)))
</script>

<div class="browser">
  <div class="head">
    <button
      class="button quiet icon"
      type="button"
      aria-label="Up one folder"
      disabled={listing !== null && listing.path === null}
      onclick={() => open(listing?.parent ?? null)}><Icon name="up" /></button
    >
    <strong class="name" tabindex="-1" bind:this={current}>{listing?.path ?? top}</strong>
  </div>
  {#if error}<p class="error note" role="alert">{error}</p>{/if}
  <ul aria-label="Folders">
    {#each listing?.folders ?? [] as folder (folder.path)}
      <li>
        <button type="button" onclick={() => open(folder.path)}>
          <Icon name="folder" /><span class="name">{folder.name}</span><Icon name="right" size={16} />
        </button>
      </li>
    {:else}
      <li class="muted note">{listing ? 'No folders inside' : error ? '' : 'Loading'}</li>
    {/each}
    {#if listing?.truncated}<li class="muted note">There are more folders. Only the first ones are shown.</li>{/if}
  </ul>
</div>

<style>
  .browser {
    border: 1px solid var(--line);
    border-radius: var(--radius);
    overflow: hidden;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 2px 12px 2px 2px;
    border-bottom: 1px solid var(--line);
    background: var(--raised);
  }
  .head strong {
    outline: none;
  }
  ul {
    height: 264px;
    overflow-y: auto;
    overscroll-behavior: contain;
  }
  li button {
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
  li button:hover {
    background: var(--raised);
  }
  li button:focus-visible {
    outline-offset: -2px;
  }
  li span {
    flex: 1;
  }
  .note {
    padding: 12px;
  }
</style>
