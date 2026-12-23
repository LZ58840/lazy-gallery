<script lang="ts">
  import { createAlbum, deleteAlbum, errorText, renameAlbum, thumbUrl, type Album } from '../api'
  import Icon from '../components/Icon.svelte'
  import MediaImage from '../components/MediaImage.svelte'
  import Modal from '../components/Modal.svelte'
  import { readControls } from '../filter'
  import { plural } from '../lib/format'
  import { albums } from '../lib/library'
  import { refreshStatus } from '../lib/status'

  type Dialog = { kind: 'add' } | { kind: 'rename' | 'delete'; album: Album }

  let dialog = $state.raw<Dialog | null>(null)
  let name = $state('')
  let problem = $state('')
  let busy = $state(false)
  let failed = $state<Record<string, boolean>>({}) // covers that cannot be shown

  const close = () => (dialog = null)
  function open(next: Dialog) {
    name = next.kind === 'rename' ? next.album.name : ''
    problem = ''
    dialog = next
  }

  async function apply(event: SubmitEvent, change: () => Promise<unknown>) {
    event.preventDefault()
    if (busy) return
    busy = true
    problem = ''
    try {
      await change()
      close()
      await refreshStatus() // the list follows the library
    } catch (reason) {
      problem = errorText(reason)
    } finally {
      busy = false
    }
  }

  /** Saved queries that use an album in their filter. Without it they match nothing. */
  const usersOf = (album: Album) =>
    ($albums ?? []).filter(({ query }) => query !== null && Number(readControls(`?${query}`).album) === album.id)
</script>

<svelte:head><title>Albums – Lazy Gallery</title></svelte:head>

<div class="albums">
  {#if $albums?.length === 0}
    <div class="first">
      <h1>No albums yet</h1>
      <p class="muted">
        Make an album and add items to it, or filter the library and save the view. A saved view always shows what matches.
      </p>
      <button class="button primary" type="button" onclick={() => open({ kind: 'add' })}><Icon name="plus" />New album</button>
    </div>
  {:else}
    <header>
      <h1>Albums</h1>
      <button class="button primary" type="button" onclick={() => open({ kind: 'add' })}><Icon name="plus" />New album</button>
    </header>
    <ul aria-label="Albums">
      {#each $albums ?? [] as album (album.id)}
        {const cover = $derived(album.cover && thumbUrl(album.cover))}
        <li>
          <a href="/?album={album.id}">
            <span class={["cover", album.kind]}>
              {#if cover && !failed[cover]}
                {#key cover}<MediaImage src={cover} alt="" onfailed={() => (failed[cover] = true)} />{/key}
              {:else}
                <Icon name={album.kind === 'manual' ? 'album' : 'query'} size={32} />
              {/if}
            </span>
            <strong class="name">{album.name}</strong>
          </a>
          <p class="kind muted">
            <Icon name={album.kind === 'manual' ? 'album' : 'query'} size={14} />{album.kind === 'manual' ? 'Album' : 'Saved query'}
          </p>
          <div class="facts">
            <p class="muted">{plural(album.count, 'item')}</p>
            <button class="button quiet icon" type="button" aria-label="Rename {album.name}" title="Rename" onclick={() => open({ kind: 'rename', album })}
              ><Icon name="edit" size={18} /></button
            >
            <button class="button quiet icon" type="button" aria-label="Delete {album.name}" title="Delete" onclick={() => open({ kind: 'delete', album })}
              ><Icon name="trash" size={18} /></button
            >
          </div>
        </li>
      {/each}
    </ul>
  {/if}
</div>

{#snippet field()}
  <!-- svelte-ignore a11y_autofocus: the name is all that the dialog asks for -->
  <label>Name<input class="field" bind:value={name} maxlength="100" autocomplete="off" autofocus /></label>
{/snippet}
{#snippet end(label: string, enabled: boolean)}
  {#if problem}<p class="error name" role="alert">{problem}</p>{/if}
  <div class="end">
    <button class="button" type="button" onclick={close}>Cancel</button>
    <button class={["button", label === 'Delete' ? 'danger' : 'primary']} type="submit" disabled={!enabled || busy}>{label}</button>
  </div>
{/snippet}

{#if dialog?.kind === 'add'}
  <Modal title="New album" onclose={close}>
    <form onsubmit={(event) => apply(event, () => createAlbum(name.trim()))}>
      {@render field()}
      <p class="muted">To fill it, select items in the library and add them to the album.</p>
      {@render end('Create', name.trim() !== '')}
    </form>
  </Modal>
{:else if dialog?.kind === 'rename'}
  {const album = $derived(dialog.album)}
  <Modal title="Rename {album.name}" onclose={close}>
    <form onsubmit={(event) => apply(event, () => renameAlbum(album.id, name.trim()))}>
      {@render field()}
      {@render end('Rename', name.trim() !== '')}
    </form>
  </Modal>
{:else if dialog?.kind === 'delete'}
  {const album = $derived(dialog.album)}
  {const users = $derived(usersOf(album))}
  <Modal title="Delete {album.name}?" onclose={close}>
    <form onsubmit={(event) => apply(event, () => deleteAlbum(album.id))}>
      <p>
        {#if album.kind === 'manual'}
          <strong>Its {plural(album.count, 'item')} {album.count === 1 ? 'stays' : 'stay'} in the library.</strong> Tags and files
          are kept too. Only the album itself is deleted.
        {:else}
          <strong>All items stay in the library.</strong> Only the saved filter is deleted.
        {/if}
      </p>
      {#if users.length}
        <p class="error name">
          {users.length === 1 ? 'This saved query uses it and' : 'These saved queries use it and'} will show nothing:
          {users.map((user) => user.name).join(', ')}
        </p>
      {/if}
      {@render end('Delete', true)}
    </form>
  </Modal>
{/if}

<style>
  .albums {
    max-width: 1400px;
    margin: 0 auto;
    padding: 20px 16px 64px;
  }
  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 20px;
  }
  .first {
    display: grid;
    justify-items: center;
    gap: 14px;
    max-width: 460px;
    margin: 0 auto;
    padding: 18vh 8px 0;
    text-align: center;
  }
  .albums ul {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
    gap: 20px 12px;
  }
  @media (min-width: 900px) {
    .albums ul {
      grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
    }
  }
  li {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  li a {
    display: grid;
    gap: 8px;
    border-radius: var(--radius);
    color: inherit;
    text-decoration: none;
  }
  li a:hover .name {
    text-decoration: underline;
    text-underline-offset: 3px;
  }
  .cover {
    display: grid;
    place-items: center;
    aspect-ratio: 1;
    overflow: hidden;
    object-fit: cover;
    border-radius: var(--radius);
    background: var(--tile);
    color: var(--muted);
  }
  .facts {
    display: flex;
    align-items: center;
    margin: -8px -8px 0 0;
  }
  .facts p {
    flex: 1;
  }
  .kind {
    display: flex;
    align-items: center;
    gap: 5px;
    margin-top: 2px;
  }
  form {
    display: grid;
    gap: 16px;
  }
  label {
    display: grid;
    gap: 6px;
  }
  .end {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
  }
</style>
