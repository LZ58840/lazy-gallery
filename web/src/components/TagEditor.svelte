<script lang="ts">
  import { SvelteSet } from 'svelte/reactivity'
  import { changeAlbumItems, changeTags, createAlbum, errorText, type ItemDetails } from '../api'
  import { refreshStatus } from '../lib/status'
  import { tagKey, used } from '../lib/tags'
  import AlbumPicker from './AlbumPicker.svelte'
  import Icon from './Icon.svelte'
  import Modal from './Modal.svelte'
  import TagInput from './TagInput.svelte'

  /**
   * `id` is the item in the address. While it loads, `item` is still the one before it. Its tags and albums are
   * then hidden, so all changes belong to `item`, except a new tag: a fast user types it for the next item.
   */
  let { id, item, onleave }: { id: number; item: ItemDetails; onleave: () => void } = $props()

  // A change shows at once. The next answer of the server replaces these.
  let tags = $derived(item.tags)
  let albums = $derived(item.albums)
  let problem = $state('')
  let said = $derived.by(() => (void id, ''))
  let choosing = $state(false)
  /** The items whose albums change now. The user can go on to the next item in the meantime. */
  const changing = new SvelteSet<number>()
  const busy = $derived(changing.has(item.id))
  let input: TagInput
  const loading = $derived(item.id !== id)
  // An error can come when the user is already at another item. It then still names its own one.
  const names = new Map<number, string>()
  $effect(() => void names.set(item.id, item.name))

  export const focus = () => input.focus()

  async function setTag(name: string, on: boolean) {
    const target = on ? id : item.id
    const show = (on: boolean) => {
      if (item.id !== target) return
      tags = tags.filter((tag) => tagKey(tag) !== tagKey(name))
      // In the order of the server, so that they do not move later.
      if (on) tags = [...tags, name].sort((a, b) => (tagKey(a) < tagKey(b) ? -1 : 1))
    }
    problem = ''
    show(on)
    if (on) used(name)
    try {
      await changeTags([target], { [on ? 'add' : 'remove']: [name] })
      if (id === target) said = `${on ? 'Added' : 'Removed'} ${name}${loading ? ' to the next item' : ''}`
      void refreshStatus()
    } catch (reason) {
      show(!on)
      const label = names.get(target) ?? (id === target ? 'the next item' : 'another item')
      problem = `“${name}” was not ${on ? 'added to' : 'removed from'} ${label}. ${errorText(reason)}`
    }
  }

  async function changeAlbum(change: () => Promise<{ id: number; name: string } | number>) {
    const target = item.id
    problem = ''
    changing.add(target)
    try {
      const result = await change()
      if (item.id === target) {
        albums =
          typeof result === 'number'
            ? albums.filter((album) => album.id !== result)
            : [...albums.filter((album) => album.id !== result.id), result]
        choosing = false
      }
      void refreshStatus()
    } catch (reason) {
      problem = `The albums of ${names.get(target)} were not changed. ${errorText(reason)}`
    } finally {
      changing.delete(target)
    }
  }
  const addTo = (album: { id: number; name: string }) =>
    changeAlbum(async () => {
      await changeAlbumItems(album.id, { add: [item.id] })
      return album
    })
  /** A new album whose item was refused still exists. Then it is in the list, and the user can choose it. */
  const addToNew = (name: string) =>
    changeAlbum(async () => {
      const target = item.id
      const album = await createAlbum(name)
      await changeAlbumItems(album.id, { add: [target] })
      return album
    })
  const removeFrom = (album: { id: number }) =>
    changeAlbum(async () => {
      await changeAlbumItems(album.id, { remove: [item.id] })
      return album.id
    })
</script>

<section aria-label="Tags and albums">
  <TagInput label="Add a tag" exclude={loading ? [] : tags} allowNew bind:this={input} onpick={(name) => setTag(name, true)} {onleave} />
  <p class={{ 'visually-hidden': !loading }} role="status">{said}</p>
  {#if tags.length}
    <ul class={["chips", { loading }]} aria-label="Tags">
      {#each tags as name (name)}
        <li>
          <Icon name="tag" size={14} /><span class="name">{name}</span>
          <button
            type="button"
            aria-label="Remove tag {name}"
            onclick={(event) => {
              void setTag(name, false)
              // The button is gone. After a tap, the keyboard of the device must not open.
              if (event.detail === 0) input.focus()
            }}><Icon name="close" size={14} /></button
          >
        </li>
      {/each}
    </ul>
  {/if}
  {#if problem && !choosing}<p class="error name" role="alert">{problem}</p>{/if}
  {#if albums.length}
    <ul class={["chips", { loading }]} aria-label="Albums">
      {#each albums as album (album.id)}
        <li>
          <Icon name="album" size={14} /><span class="name">{album.name}</span>
          <button type="button" aria-label="Remove from album {album.name}" disabled={busy} onclick={() => removeFrom(album)}
            ><Icon name="close" size={14} /></button
          >
        </li>
      {/each}
    </ul>
  {/if}
  <button
    class="button album"
    type="button"
    aria-disabled={loading}
    onclick={() => {
      if (loading) return
      problem = ''
      choosing = true
    }}><Icon name="album" size={18} />Add to album</button
  >
</section>

{#if choosing}
  <Modal title="Add to album" onclose={() => (choosing = false)}>
    <AlbumPicker exclude={albums.map((album) => album.id)} {busy} onpick={addTo} onnew={addToNew} />
    {#if problem}<p class="error name" role="alert">{problem}</p>{/if}
  </Modal>
{/if}

<style>
  section {
    display: grid;
    gap: 12px;
  }
  .album {
    justify-self: start;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .chips.loading {
    visibility: hidden;
  }
  .chips li {
    display: flex;
    align-items: center;
    gap: 6px;
    max-width: 100%;
    padding-left: 12px;
    border-radius: 22px;
    background: var(--raised);
  }
  .chips li button {
    display: grid;
    flex: none;
    place-items: center;
    width: 44px;
    height: 44px;
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: none;
    color: var(--muted);
    cursor: pointer;
  }
  .chips button:hover {
    color: var(--text);
  }
</style>
