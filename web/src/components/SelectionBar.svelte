<script lang="ts">
  import { changeAlbumItems, changeTags, createAlbum, errorText } from '../api'
  import { readControls } from '../filter'
  import { formatNumber, plural } from '../lib/format'
  import { albums } from '../lib/library'
  import { allIds, inGroups } from '../lib/selection'
  import { refreshStatus } from '../lib/status'
  import { tagKey, used } from '../lib/tags'
  import AlbumPicker from './AlbumPicker.svelte'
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

  /** One change of many items. After a failure, it can continue where it stopped. */
  interface Job {
    ids: number[]
    send: (group: number[]) => Promise<unknown>
    /** What to say when all items are changed. */
    result: string
    clear: boolean
  }
  let job = $state.raw<Job | null>(null)
  let done = $state(0)
  let failure = $state('')
  let dialog = $state<'tags' | 'album' | null>(null)
  let said = $state('') // the last result, or why something failed
  let found = $state<number | null>(null) // while all items of the view are collected
  let collecting: AbortController | undefined

  let remove = $state(false)
  let names = $state<string[]>([])
  let text = $state('')
  let input = $state<TagInput>()
  let naming = $state(false)
  let problem = $state('')

  const album = $derived(readControls(search).album)
  const items = $derived(plural(selected.size, 'item'))
  const busy = $derived(job !== null || found !== null)

  $effect(() => {
    void search
    return () => collecting?.abort()
  })
  $effect(() => {
    if (!said) return
    const timer = setTimeout(() => (said = ''), 6000)
    return () => clearTimeout(timer)
  })

  function start(send: Job['send'], result: string, clear = false) {
    dialog = null
    said = ''
    done = 0
    job = { ids: [...selected], send, result, clear }
    void run()
  }

  async function run() {
    const { ids, send, result, clear } = job!
    const before = done
    failure = ''
    try {
      await inGroups(ids.slice(before), send, (count) => (done = before + count))
      said = result
      job = null
      if (clear) selected = new Set()
    } catch (reason) {
      failure = errorText(reason)
    }
    void refreshStatus()
  }

  /** Only the items that are not changed yet stay selected. */
  function stop() {
    selected = new Set(job!.ids.slice(done))
    job = null
  }

  async function selectAll() {
    const { signal } = (collecting = new AbortController())
    said = ''
    found = 0
    try {
      selected = new Set(await allIds(search, (count) => (found = count), signal))
    } catch (reason) {
      if (!signal.aborted) said = errorText(reason)
    } finally {
      if (collecting.signal === signal) found = null
    }
  }

  function openTags() {
    remove = false
    names = []
    text = ''
    dialog = 'tags'
  }

  function applyTags(event: SubmitEvent) {
    event.preventDefault()
    input?.take()
    if (!names.length) return
    const chosen = $state.snapshot(names)
    const quoted = chosen.map((name) => `“${name}”`).join(', ')
    if (!remove) chosen.toReversed().forEach(used)
    start(
      (ids) => changeTags(ids, { [remove ? 'remove' : 'add']: chosen }),
      remove ? `Removed ${quoted} from ${items}.` : `Added ${quoted} to ${items}.`,
    )
  }

  const addTo = (target: { id: number; name: string }) =>
    start((add) => changeAlbumItems(target.id, { add }), `Added ${items} to “${target.name}”.`)

  async function addToNew(name: string) {
    naming = true
    problem = ''
    try {
      addTo(await createAlbum(name))
    } catch (reason) {
      problem = errorText(reason)
    } finally {
      naming = false
    }
  }

  function clear() {
    collecting?.abort()
    selected = new Set()
    said = ''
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

{#if selected.size || busy || said}
  <section class="selection" aria-label="Selection">
    {#if job}
      <div class="work">
        <p role="status"><strong>{formatNumber(done)} of {formatNumber(job.ids.length)} done</strong></p>
        {#if failure}
          <p class="error name" role="alert">{failure}</p>
          <div class="actions">
            <button class="button primary" type="button" onclick={run}
              ><Icon name="refresh" />Try the other {formatNumber(job.ids.length - done)}</button
            >
            <button class="button" type="button" onclick={stop}>Stop here</button>
          </div>
        {:else}
          <progress max={job.ids.length} value={done} aria-label="Progress"></progress>
        {/if}
      </div>
    {:else}
      {#if selected.size || found !== null}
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
          {#if album && $albums?.some(({ id, kind }) => id === Number(album) && kind === 'manual')}
            <button
              class="button"
              type="button"
              disabled={busy}
              onclick={() => start((remove) => changeAlbumItems(Number(album), { remove }), `Removed ${items} from this album.`, true)}
              ><Icon name="close" /><span>Remove<span class="wide">&nbsp;from this album</span></span></button
            >
          {/if}
        </div>
      {/if}
      {#if said}<p class="said name" role="status">{said}</p>{/if}
    {/if}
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
    <AlbumPicker busy={naming} onpick={addTo} onnew={addToNew} />
    {#if problem}<p class="error name" role="alert">{problem}</p>{/if}
  </Modal>
{/if}

<style>
  .selection {
    position: fixed;
    inset: auto 0 calc(16px + env(safe-area-inset-bottom));
    z-index: 4;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: 6px 12px;
    width: fit-content;
    max-width: calc(100vw - 32px);
    margin: 0 auto;
    padding: 6px;
    border: 1px solid var(--line);
    border-radius: 14px;
    background: var(--surface);
    box-shadow: var(--shadow);
  }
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
  .said {
    padding: 8px 12px;
  }
  .work {
    display: grid;
    gap: 8px;
    min-width: min(320px, 100%);
    padding: 8px;
    font-variant-numeric: tabular-nums;
  }
  progress {
    width: 100%;
    accent-color: var(--accent);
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
  /* On a phone, it covers the main links at the lower edge. */
  @media (max-width: 599px) {
    .selection {
      bottom: 0;
      width: 100%;
      max-width: none;
      padding-bottom: calc(6px + env(safe-area-inset-bottom));
      border-width: 1px 0 0;
      border-radius: 0;
    }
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
