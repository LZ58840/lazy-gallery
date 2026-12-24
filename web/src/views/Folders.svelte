<script lang="ts">
  import { get } from 'svelte/store'
  import * as api from '../api'
  import type { SourceFolder } from '../api'
  import FolderBrowser from '../components/FolderBrowser.svelte'
  import Icon from '../components/Icon.svelte'
  import Modal from '../components/Modal.svelte'
  import { formatTime, plural } from '../lib/format'
  import { refreshStatus, status } from '../lib/status'
  import { toQuery } from '../filter'
  import { remember, route } from '../router'

  type Dialog = { kind: 'add' } | { kind: 'rename' | 'path' | 'remove'; folder: SourceFolder }

  let folders = $state.raw<SourceFolder[] | null>(null)
  let error = $state('')
  let dialog = $state.raw<Dialog | null>(null)
  let path = $state<string | null>(null)
  let ownName = $state<string | null>(null) // null until the user types a name
  let hidden = $state<number | null>(null)
  let problem = $state('')
  let busy = $state(false)

  // The name comes from the folder until the user changes it.
  const name = $derived(ownName ?? path?.split('/').findLast(Boolean) ?? '')

  async function load() {
    try {
      folders = await api.getFolders()
      error = ''
    } catch (reason) {
      error = api.errorText(reason)
    }
  }
  $effect(() => {
    void [$status?.change, $status?.folders, $status?.scan === null]
    void load()
  })

  function open(next: Dialog) {
    path = next.kind === 'path' ? next.folder.path : null
    ownName = next.kind === 'rename' ? next.folder.name : null
    hidden = null
    problem = ''
    dialog = next
    if (next.kind === 'remove') {
      api.countHiddenByRemoval(next.folder.id).then(
        (count) => dialog === next && (hidden = count),
        (reason) => dialog === next && (problem = api.errorText(reason)),
      )
    }
  }
  if (get(route).state.add) {
    remember({ add: false })
    open({ kind: 'add' })
  }

  async function apply(event: SubmitEvent, change: () => Promise<unknown>) {
    event.preventDefault()
    if (busy) return
    busy = true
    problem = ''
    try {
      await change()
      dialog = null
      await Promise.all([load(), refreshStatus()])
    } catch (reason) {
      problem = api.errorText(reason)
    } finally {
      busy = false
    }
  }
</script>

<svelte:head><title>Folders – Lazy Gallery</title></svelte:head>

<div class="page">
  {#if folders?.length === 0}
    <div class="first">
      <h1>No source folders yet</h1>
      <p class="muted">Choose a folder with photos and videos. Lazy Gallery shows them and never changes them.</p>
      <button class="button primary" type="button" onclick={() => open({ kind: 'add' })}><Icon name="plus" />Add a folder</button>
    </div>
  {:else}
    <header>
      <div>
        <h1>Source folders</h1>
        <p class="muted">Photos and videos in these folders appear in the library. The files are never changed.</p>
      </div>
      <button class="button primary" type="button" onclick={() => open({ kind: 'add' })}><Icon name="plus" />Add a folder</button>
    </header>
    {#if error}<p class="error" role="alert">{error}</p>{/if}
    <ul aria-label="Source folders">
      {#each folders ?? [] as folder (folder.id)}
        <li>
          <div>
            <h2 class="name"><a href="/{toQuery([['folder', folder.name]])}">{folder.name}</a></h2>
            <p class="name muted">{folder.path}</p>
            <p class="muted">
              {plural(folder.count, 'item')}, {folder.last_scan_at ? `last scan ${formatTime(folder.last_scan_at)}` : 'not scanned yet'}
            </p>
            {#if folder.state === 'unavailable'}
              <p class="error state"><Icon name="warning" size={18} /><span class="name">Not available. {folder.state_detail ?? ''}</span></p>
            {/if}
            {#if folder.looks_empty}
              <p class="error state"><Icon name="warning" size={18} /><span>The folder is empty now. <a href="/status">Check it</a></span></p>
            {/if}
          </div>
          <div class="actions">
            <button class="button" type="button" aria-label="Rename {folder.name}" onclick={() => open({ kind: 'rename', folder })}>Rename</button>
            <button class="button" type="button" aria-label="Change path of {folder.name}" onclick={() => open({ kind: 'path', folder })}>Change path</button>
            <button class="button danger" type="button" aria-label="Remove {folder.name}" onclick={() => open({ kind: 'remove', folder })}>Remove</button>
          </div>
        </li>
      {/each}
    </ul>
  {/if}
</div>

{#snippet end(label: string, enabled: boolean)}
  {#if problem}<p class="error name" role="alert">{problem}</p>{/if}
  <div class="end">
    <button class="button" type="button" onclick={() => (dialog = null)}>Cancel</button>
    <button class="button primary" type="submit" disabled={!enabled || busy}>{label}</button>
  </div>
{/snippet}

{#if dialog?.kind === 'add'}
  <Modal title="Add a folder" onclose={() => (dialog = null)}>
    <form onsubmit={(event) => apply(event, () => api.addFolder(path!, name.trim()))}>
      <FolderBrowser load={api.getServerFolders} bind:path top="Folders on the server" />
      <label>Name<input class="field" value={name} maxlength="200" oninput={(event) => (ownName = event.currentTarget.value)} /></label>
      {@render end('Add this folder', path !== null && name.trim() !== '')}
    </form>
  </Modal>
{:else if dialog?.kind === 'path'}
  {const folder = $derived(dialog.folder)}
  <Modal title="Change the path of {folder.name}" onclose={() => (dialog = null)}>
    <form onsubmit={(event) => apply(event, () => api.changeFolder(folder.id, { path: path! }))}>
      <p class="muted">For a disk that is now at another place, or for a wider folder. Items keep their tags and albums.</p>
      <FolderBrowser load={api.getServerFolders} bind:path top="Folders on the server" />
      {@render end('Use this folder', path !== null && path !== folder.path)}
    </form>
  </Modal>
{:else if dialog?.kind === 'rename'}
  {const folder = $derived(dialog.folder)}
  <Modal title="Rename {folder.name}" onclose={() => (dialog = null)}>
    <form onsubmit={(event) => apply(event, () => api.changeFolder(folder.id, { name: name.trim() }))}>
      <label>Name<input class="field" value={name} maxlength="200" oninput={(event) => (ownName = event.currentTarget.value)} /></label>
      <p class="muted">Only the name in Lazy Gallery changes. Copied links with the old name stop working.</p>
      {@render end('Rename', name.trim() !== '')}
    </form>
  </Modal>
{:else if dialog?.kind === 'remove'}
  {const folder = $derived(dialog.folder)}
  <Modal title="Remove {folder.name}?" onclose={() => (dialog = null)}>
    <form onsubmit={(event) => apply(event, () => api.removeFolder(folder.id))}>
      <p aria-live="polite">
        {#if hidden === null}{problem ? '' : 'Counting items'}{:else}<strong>{plural(hidden, 'item')} will be hidden.</strong>{/if}
        Tags, albums and the files on the disk are kept. Items with a copy in another source folder stay visible.
      </p>
      {@render end('Remove', hidden !== null)}
    </form>
  </Modal>
{/if}

<style>
  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    margin-bottom: 20px;
  }
  header div {
    flex: 1 1 300px;
  }
  .first {
    display: grid;
    justify-items: center;
    gap: 14px;
    padding: 18vh 8px 0;
    text-align: center;
  }
  .page li {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px 24px;
    padding: 18px 0;
    border-top: 1px solid var(--line);
  }
  li > div:first-child {
    flex: 1 1 320px;
  }
  h2 a {
    color: inherit;
    text-decoration-color: var(--control-line);
    text-underline-offset: 3px;
  }
  .state {
    display: flex;
    gap: 6px;
    margin-top: 6px;
  }
  .actions,
  .end {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .end {
    justify-content: flex-end;
  }
  form {
    display: grid;
    gap: 16px;
  }
  label {
    display: grid;
    gap: 6px;
  }
</style>
