<script lang="ts">
  import { onDestroy } from 'svelte'
  import { changeAlbumItems, changeTags, createAlbum, errorText } from '../api'
  import { readControls } from '../filter'
  import { say, said, start as startWork, work } from '../lib/bulk'
  import { formatNumber, plural } from '../lib/format'
  import { albums } from '../lib/library'
  import { allIds } from '../lib/selection'
  import { tagKey, used } from '../lib/tags'
  import AlbumPicker from './AlbumPicker.svelte'
  import BulkStatus from './BulkStatus.svelte'
  import Icon from './Icon.svelte'
  import Modal from './Modal.svelte'
  import TagInput from './TagInput.svelte'

  interface Props {
    selected: ReadonlySet<number>
    search: string
    /** The number of items in the view. */
    count: number | null
    /** Another view lies over the grid. */
    covered: boolean
  }
  let { selected = $bindable(), search, count, covered }: Props = $props()

  let dialog = $state<'tags' | 'album' | null>(null)
  let found = $state<number | null>(null) // while all items of the view are collected
  let collecting: AbortController | undefined

  let remove = $state(false)
  let names = $state<string[]>([])
  let text = $state('')
  let input = $state<TagInput>()
  let naming = $state(false)
  let problem = $state('')

  /** The album of the view, if items can be removed from it. */
  const album = $derived.by(() => {
    const shown = readControls(search).album
    return $albums?.find(({ id, kind }) => id === Number(shown) && kind === 'manual')
  })
  const items = $derived(plural(selected.size, 'item'))
  const busy = $derived($work !== null || found !== null || naming)

  $effect(() => {
    void search
    return () => collecting?.abort()
  })

  async function start(send: (group: number[]) => Promise<unknown>, result: string, clear = false, ids = selected) {
    dialog = null
    const left = await startWork({ ids: [...ids], send, result })
    if (selected !== ids) return // the user has selected something else, or has opened another view
    // Only the items that are not changed yet stay selected.
    if (left.length || clear) selected = new Set(left)
  }

  async function selectAll() {
    const { signal } = (collecting = new AbortController())
    say('')
    found = 0
    try {
      selected = new Set(await allIds(search, (count) => (found = count), signal))
    } catch (reason) {
      if (!signal.aborted) say(errorText(reason))
    } finally {
      if (collecting.signal === signal) found = null
    }
  }

  function openTags() {
    remove = false
    names = []
    text = ''
    problem = ''
    dialog = 'tags'
  }

  function applyTags(event: SubmitEvent) {
    event.preventDefault()
    input?.take()
    if (text.trim() && !names.some((name) => tagKey(name) === tagKey(text))) {
      problem = `No tag is named “${text.trim()}”. Choose one from the list.`
      return
    }
    if (!names.length) return
    const chosen = $state.snapshot(names)
    const quoted = chosen.map((name) => `“${name}”`).join(', ')
    if (!remove) chosen.toReversed().forEach(used)
    const change = { [remove ? 'remove' : 'add']: chosen }
    void start(
      (ids) => changeTags(ids, change),
      remove ? `Removed ${quoted} from ${items}.` : `Added ${quoted} to ${items}.`,
    )
  }

  const addTo = (target: { id: number; name: string }, ids = selected) =>
    start(
      (add) => changeAlbumItems(target.id, { add }),
      `Added ${plural(ids.size, 'item')} to “${target.name}”.`,
      false,
      ids,
    )

  // An answer can come after the user has left the grid with an open dialog.
  onDestroy(() => (dialog = null))

  async function addToNew(name: string) {
    const ids = selected
    naming = true
    problem = ''
    try {
      void addTo(await createAlbum(name), ids)
    } catch (reason) {
      if (dialog) problem = errorText(reason)
      else say(`The album “${name}” was not made. ${errorText(reason)}`)
    } finally {
      naming = false
    }
  }

  function removeFrom({ id, name }: { id: number; name: string }) {
    void start((remove) => changeAlbumItems(id, { remove }), `Removed ${items} from “${name}”.`, true)
  }

  function clear() {
    collecting?.abort()
    selected = new Set()
    say('')
  }

  function onkeydown(event: KeyboardEvent) {
    if (covered || busy || !selected.size || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return
    // Inside a dialog and in a field, the keys have their own meaning.
    if (document.querySelector('dialog[open]') || (event.target as Element).matches('input, select')) return
    if (event.key === 'Escape') clear()
    else if (event.key === 't') openTags()
    else return
    event.preventDefault()
  }
</script>

<svelte:window {onkeydown} />

{#if !covered && (selected.size || $work || found !== null || $said)}
  <section class="bottom-bar" aria-label="Selection">
    {#if !$work && (selected.size || found !== null)}
      <div class="actions">
        <button class="button quiet icon" type="button" aria-label="Clear the selection" title="Clear the selection (Esc)" onclick={clear}
          ><Icon name="close" /></button
        >
        <p class="count" aria-live="polite">
          <strong>{found === null ? `${formatNumber(selected.size)} selected` : `Selecting, ${formatNumber(found)}`}</strong>
        </p>
        <button class="button quiet all" type="button" disabled={busy || (count !== null && selected.size >= count)} onclick={selectAll}>
          Select all{count === null ? '' : ` ${formatNumber(count)}`}<span class="visually-hidden"> in this view</span>
        </button>
      </div>
      <div class="actions">
        <button class="button" type="button" title="Change tags (T)" aria-keyshortcuts="t" disabled={busy} onclick={openTags}
          ><Icon name="tag" />Tags</button
        >
        <button
          class="button"
          type="button"
          disabled={busy}
          onclick={() => {
            problem = ''
            dialog = 'album'
          }}><Icon name="album" />Add to album</button
        >
        {#if album}
          <button class="button" type="button" disabled={busy} onclick={() => removeFrom(album)}
            ><Icon name="close" /><span>Remove<span class="wide">&nbsp;from this album</span></span></button
          >
        {/if}
      </div>
    {/if}
    <BulkStatus />
  </section>
{/if}

{#if dialog === 'tags'}
  <Modal title="Tags of {items}" onclose={() => (dialog = null)}>
    <form onsubmit={applyTags}>
      <fieldset>
        <legend class="visually-hidden">Change</legend>
        {#each [[false, 'Add tags'], [true, 'Remove tags']] as const as [value, label] (label)}
          <label>
            <input
              class="visually-hidden"
              type="radio"
              name="change"
              checked={remove === value}
              onchange={() => {
                remove = value
                names = []
              }}
            /><span>{label}</span>
          </label>
        {/each}
      </fieldset>
      {#if names.length}
        <ul aria-label="Chosen tags">
          {#each names as name (name)}
            <li>
              <button
                type="button"
                aria-label="Leave out {name}"
                onclick={() => (names = names.filter((other) => other !== name))}
                ><Icon name="tag" size={14} /><span class="name">{name}</span><Icon name="close" size={14} /></button
              >
            </li>
          {/each}
        </ul>
      {/if}
      <TagInput
        label={remove ? 'Find a tag to remove' : 'Add a tag'}
        exclude={names}
        allowNew={!remove}
        first
        bind:text
        bind:this={input}
        onpick={(name) => {
          if (!names.some((other) => tagKey(other) === tagKey(name))) names.push(name)
        }}
      />
      {#if problem}<p class="error name" role="alert">{problem}</p>{/if}
      <div class="end">
        <button class="button" type="button" onclick={() => (dialog = null)}>Cancel</button>
        <button class="button primary" type="submit" disabled={!names.length && !text.trim()}>
          {remove ? 'Remove from' : 'Add to'}
          {items}
        </button>
      </div>
    </form>
  </Modal>
{:else if dialog === 'album'}
  <Modal title="Add {items} to album" onclose={() => (dialog = null)}>
    <AlbumPicker busy={naming} onpick={(album) => addTo(album)} onnew={addToNew} />
    {#if problem}<p class="error name" role="alert">{problem}</p>{/if}
  </Modal>
{/if}

<style>
  .actions,
  .end {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }
  .end {
    justify-content: flex-end;
  }
  .count {
    padding-right: 6px;
    font-variant-numeric: tabular-nums;
  }
  .all {
    color: var(--accent);
  }
  form {
    display: grid;
    gap: 16px;
  }
  fieldset {
    display: flex;
    padding: 3px;
    border-radius: var(--radius);
    background: var(--raised);
  }
  fieldset label {
    position: relative;
    flex: 1;
  }
  fieldset label > span {
    display: grid;
    place-items: center;
    height: 38px;
    border-radius: 6px;
    color: var(--muted);
    cursor: pointer;
  }
  fieldset input:checked + span {
    background: var(--surface);
    color: var(--text);
    font-weight: 600;
  }
  fieldset input:focus-visible + span {
    outline: 2px solid var(--accent);
  }
  ul {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  li {
    max-width: 100%;
  }
  li button {
    display: flex;
    align-items: center;
    gap: 6px;
    max-width: 100%;
    min-height: 44px;
    padding: 0 12px;
    border: 0;
    border-radius: 22px;
    background: var(--raised);
    cursor: pointer;
  }
  @media (max-width: 599px) {
    .actions {
      flex: 1 1 100%;
    }
    .actions .count {
      flex: 1;
    }
    .actions .button:not(.icon, .quiet) {
      flex: 1;
      padding: 0 10px;
    }
    .wide {
      display: none;
    }
  }
</style>
