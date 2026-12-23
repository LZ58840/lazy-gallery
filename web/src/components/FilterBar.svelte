<script lang="ts">
  import { MediaQuery } from 'svelte/reactivity'
  import { errorText, getFolderTree, saveView, type Order, type SortKey } from '../api'
  import { countActive, readControls, withoutTag, withSort, withValues } from '../filter'
  import { plural } from '../lib/format'
  import { navigate, startShow } from '../router'
  import { refreshStatus } from '../lib/status'
  import AlbumName from './AlbumName.svelte'
  import AlbumPicker from './AlbumPicker.svelte'
  import FolderBrowser from './FolderBrowser.svelte'
  import Icon from './Icon.svelte'
  import Modal from './Modal.svelte'
  import TagFilter from './TagFilter.svelte'

  interface Props {
    search: string
    count: number | null
    /** The month at the top of the grid. */
    place: string
    /** The order that the server used. An album can have its own. */
    sorted: { sort: SortKey; order: Order } | null
  }
  let { search, count, place, sorted }: Props = $props()

  const controls = $derived(readControls(search))
  const active = $derived(countActive(controls))
  const sort = $derived(
    `${sorted?.sort ?? controls.sort ?? 'date'} ${sorted?.order ?? controls.order ?? 'desc'}`,
  )
  const small = new MediaQuery('max-width: 1279px')

  let sheet = $state(false)
  let choosing = $state<'folder' | 'album' | 'tags' | 'save' | null>(null)
  let folder = $state<string | null>(null)
  const id = $props.id()

  const TYPES = [
    [null, 'All'],
    ['photo', 'Photos'],
    ['video', 'Videos'],
  ] as const
  const SORTS = [
    ['date desc', 'Newest first'],
    ['date asc', 'Oldest first'],
    ['name asc', 'Name, A to Z'],
    ['name desc', 'Name, Z to A'],
  ]
  const LABELS = { tag: 'Tag', any: 'Any of', not: 'Without' }

  const show = (next: string, replace = false) => next !== search && navigate(`/${next}`, {}, { replace })

  // While the user types a date, each digit can give a new date. All of them make one history entry.
  let typing = false
  function setDay(key: 'from' | 'to', input: HTMLInputElement) {
    if (!input.validity.valid) return
    show(withValues(search, { [key]: input.value || null }), typing)
    typing = true
  }

  function setSort(value: string) {
    const [key, order] = value.split(' ') as [SortKey, Order]
    show(withSort(search, key, order))
  }

  function choose(values: { folder: string | null } | { album: string | null }) {
    choosing = null
    show(withValues(search, values))
  }

  let name = $state('')
  let problem = $state('')
  let saving = $state(false)
  async function save(event: SubmitEvent) {
    event.preventDefault()
    if (saving) return
    saving = true
    problem = ''
    try {
      const album = await saveView(name.trim(), search)
      choosing = null
      sheet = false
      void refreshStatus()
      show(`?album=${album.id}`)
    } catch (reason) {
      problem = errorText(reason)
    } finally {
      saving = false
    }
  }
</script>

{#snippet fields()}
  <fieldset class="types">
    <legend class="visually-hidden">Media type</legend>
    {#each TYPES as [value, label] (value)}
      <label>
        <input
          class="visually-hidden"
          type="radio"
          name="{id}-type"
          checked={controls.type === value}
          onchange={() => show(withValues(search, { type: value }))}
        /><span>{label}</span>
      </label>
    {/each}
  </fieldset>
  <button
    class={["field folder", { on: controls.folder }]}
    type="button"
    aria-label="Folder: {controls.folder ?? 'all folders'}"
    onclick={() => {
      folder = controls.folder
      choosing = 'folder'
    }}><Icon name="folder" size={18} /><span>{controls.folder ?? 'All folders'}</span></button
  >
  <button class={["field folder", { on: controls.album }]} type="button" onclick={() => (choosing = 'album')}
    ><Icon name="album" size={18} /><span
      ><span class="visually-hidden">{'Album: '}</span>{#if controls.album}<AlbumName album={controls.album} />{:else}All albums{/if}</span
    ></button
  >
  <button class={["field folder tags", { on: controls.tags.length }]} type="button" onclick={() => (choosing = 'tags')}
    ><Icon name="tag" size={18} /><span>{controls.tags.length ? plural(controls.tags.length, 'tag') : 'Tags'}</span></button
  >
  <div class="days">
    {#each [['from', 'From'], ['to', 'To']] as const as [key, label] (key)}
      <label>
        <span class="muted">{label}</span>
        <input
          class={["field", { on: controls[key] }]}
          type="date"
          min="1000-01-01"
          max="9999-12-31"
          value={controls[key] ?? ''}
          onfocus={() => (typing = false)}
          onchange={(event) => setDay(key, event.currentTarget)}
        />
      </label>
    {/each}
  </div>
  <label class="sort">
    <span class="visually-hidden">Sort</span>
    <select class="field" value={sort} onchange={(event) => setSort(event.currentTarget.value)}>
      {#each SORTS as [value, label] (value)}<option {value}>{label}</option>{/each}
    </select>
  </label>
{/snippet}

{#snippet saveButton(label: string)}
  <button
    class={["button", { "quiet icon": !label }]}
    type="button"
    aria-label={label ? undefined : 'Save this view'}
    title={label ? undefined : 'Save this view'}
    onclick={() => {
      name = problem = ''
      choosing = 'save'
    }}><Icon name="save" />{label}</button
  >
{/snippet}

{#snippet slideshow()}
  <button
    class="button quiet icon"
    type="button"
    aria-label="Start slideshow"
    disabled={count === 0}
    onclick={() => startShow(search, { state: { fromGrid: true } })}><Icon name="slideshow" /></button
  >
{/snippet}

<section class="bar" aria-label="Filters">
  {#if small.current}
    <div class="row">
      <p class="count" aria-live="polite">
        <strong>{place}</strong>
        <span class="muted">{count === null ? '' : plural(count, 'item')}</span>
      </p>
      {@render slideshow()}
      <button class="button quiet" type="button" onclick={() => (sheet = true)}>
        <Icon name="filter" />Filters{#if active}<span class="badge">{active}</span>{/if}
      </button>
    </div>
  {:else}
    <div class="row">
      {@render fields()}
      <p class="count" aria-live="polite">
        <strong>{place}</strong>
        <span class="muted">{count === null ? '' : plural(count, 'item')}</span>
      </p>
      {#if active}{@render saveButton('')}{/if}
      {@render slideshow()}
    </div>
  {/if}
  {#if controls.tags.length || controls.missing}
    <ul class="labels" aria-label="More filters">
      {#each controls.tags as { key, value } (key + value)}
        <li>
          <button type="button" onclick={() => show(withoutTag(search, key, value))}>
            <span class="visually-hidden">Remove filter</span><span class="muted">{LABELS[key]}</span>
            <span class="name">{value}</span><Icon name="close" size={14} />
          </button>
        </li>
      {/each}
      {#if controls.missing}
        <li>
          <button type="button" onclick={() => show(withValues(search, { missing: null }))}>
            <span class="visually-hidden">Remove filter</span>Missing items<Icon name="close" size={14} />
          </button>
        </li>
      {/if}
    </ul>
  {/if}
</section>

{#if sheet && small.current}
  <Modal title="Filters" onclose={() => (sheet = false)}>
    <div class="sheet">{@render fields()}</div>
    <div class="actions">
      {#if active}
        <button class="button" type="button" onclick={() => show('')}>Clear all</button>
        {@render saveButton('Save view')}
      {/if}
      <button class="button primary" type="button" onclick={() => (sheet = false)}>
        {count === null ? 'Show items' : `Show ${plural(count, 'item')}`}
      </button>
    </div>
  </Modal>
{/if}

{#if choosing === 'album'}
  <Modal title="Show one album" onclose={() => (choosing = null)}>
    <AlbumPicker onpick={(album) => choose({ album: String(album.id) })} />
    <div class="actions">
      <button class="button" type="button" onclick={() => choose({ album: null })}>All albums</button>
    </div>
  </Modal>
{:else if choosing === 'tags'}
  <Modal title="Filter by tags" onclose={() => (choosing = null)}>
    <TagFilter {search} onchange={show} />
    <div class="actions">
      <button class="button primary" type="button" onclick={() => (choosing = null)}>
        {count === null ? 'Show items' : `Show ${plural(count, 'item')}`}
      </button>
    </div>
  </Modal>
{:else if choosing === 'save'}
  <Modal title="Save this view" onclose={() => (choosing = null)}>
    <form onsubmit={save}>
      <p class="muted">
        A saved query keeps the filters, not the items. It is in the list of albums, and always shows what matches at that
        moment.
      </p>
      <!-- svelte-ignore a11y_autofocus: the name is all that the dialog asks for -->
      <label>Name<input class="field" bind:value={name} maxlength="100" autocomplete="off" autofocus /></label>
      {#if problem}<p class="error name" role="alert">{problem}</p>{/if}
      <div class="actions">
        <button class="button" type="button" onclick={() => (choosing = null)}>Cancel</button>
        <button class="button primary" type="submit" disabled={!name.trim() || saving}>Save</button>
      </div>
    </form>
  </Modal>
{:else if choosing === 'folder'}
  <Modal title="Show one folder" onclose={() => (choosing = null)}>
    <FolderBrowser load={getFolderTree} bind:path={folder} top="All folders" />
    <div class="actions">
      {#if controls.folder}
        <button class="button" type="button" onclick={() => choose({ folder: null })}>All folders</button>
      {/if}
      <button class="button primary" type="button" onclick={() => choose({ folder })}>
        {folder === null ? 'Show all folders' : 'Show this folder'}
      </button>
    </div>
  </Modal>
{/if}

<style>
  .bar {
    padding: 0 12px;
  }
  .row {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 56px;
  }
  .count {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    justify-content: flex-end;
    column-gap: 10px;
    padding-left: 8px;
    font-variant-numeric: tabular-nums;
    line-height: 1.3;
    white-space: nowrap;
  }
  .types {
    display: flex;
    flex: none;
    padding: 3px;
    border-radius: var(--radius);
    background: var(--raised);
  }
  .types label {
    flex: 1;
    position: relative;
  }
  .types label > span {
    display: grid;
    place-items: center;
    min-width: 56px;
    height: 38px;
    padding: 0 8px;
    border-radius: 6px;
    color: var(--muted);
    cursor: pointer;
  }
  .types input:checked + span {
    background: var(--surface);
    color: var(--text);
    font-weight: 600;
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.25);
  }
  .types input:focus-visible + span {
    outline: 2px solid var(--accent);
  }
  .folder {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 72px;
    max-width: 180px;
    cursor: pointer;
  }
  .folder span {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tags {
    flex: none;
  }
  form,
  form label {
    display: grid;
    gap: 16px;
  }
  form label {
    gap: 6px;
  }
  .days {
    display: flex;
    gap: 8px;
  }
  .days label {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .days input {
    width: 142px;
    padding: 0 8px;
  }
  .on {
    border-color: var(--accent);
    box-shadow: inset 0 0 0 1px var(--accent);
  }
  .badge {
    min-width: 20px;
    padding: 0 6px;
    border-radius: 10px;
    background: var(--accent);
    color: var(--on-accent);
    font-size: 0.8rem;
    line-height: 20px;
    text-align: center;
  }
  .labels {
    display: flex;
    gap: 8px;
    margin: 0 -12px;
    padding: 0 12px 8px;
    overflow-x: auto;
  }
  .labels li {
    flex: none;
  }
  .labels .name {
    max-width: 240px;
    overflow: hidden;
    overflow-wrap: normal;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .labels button {
    display: flex;
    align-items: center;
    gap: 6px;
    min-height: 44px;
    padding: 0 12px;
    border: 1px solid var(--line);
    border-radius: 22px;
    background: var(--surface);
    white-space: nowrap;
    cursor: pointer;
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 8px;
  }
  .sheet {
    display: grid;
    gap: 16px;
  }
  .sheet .folder {
    max-width: none;
  }
  .sheet .days label {
    display: grid;
    flex: 1;
    gap: 4px;
  }
  .sheet .days input,
  .sheet select {
    width: 100%;
  }
  @media (max-width: 1279px) {
    .count {
      justify-content: flex-start;
      padding-left: 4px;
    }
    .row {
      min-height: 48px;
    }
  }
</style>
