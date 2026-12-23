<script lang="ts">
  import { tags } from '../lib/library'
  import { recent, suggest, tagKey } from '../lib/tags'
  import { formatNumber } from '../lib/format'
  import Icon from './Icon.svelte'

  interface Props {
    label: string
    /** Tags that cannot be chosen again. */
    exclude: string[]
    /** The user can also choose a tag that does not exist yet. */
    allowNew?: boolean
    text?: string
    /** The field is the first control of a dialog. */
    first?: boolean
    onpick: (name: string) => void
    /** Escape in the empty field. Without it, Escape does what it does for the dialog around the field. */
    onleave?: () => void
  }
  let { label, exclude, allowNew = false, text = $bindable(''), first = false, onpick, onleave }: Props = $props()
  const id = $props.id()

  let input: HTMLInputElement
  let chosen = $state(-1)
  const options = $derived(suggest($tags ?? [], $recent, text, exclude, allowNew))
  // With text, the first one is chosen, so that a few letters and Enter are enough.
  const active = $derived(options.length ? Math.min(chosen, options.length - 1) : -1)

  export const focus = () => input.focus({ preventScroll: true })
  /** Picks the tag that has exactly the typed name. */
  export function take() {
    const typed = options.find(({ name }) => tagKey(name) === tagKey(text))
    if (typed) pick(typed.name)
  }

  function pick(name: string) {
    text = ''
    chosen = -1
    onpick(name)
  }

  function onkeydown(event: KeyboardEvent) {
    // An input method uses these keys itself, and the page must not take them.
    // Safari ends the composition before the key that ends it, and marks this key only with the code 229.
    if (event.isComposing || event.keyCode === 229) return event.stopPropagation()
    const { key } = event
    // In the empty field, the arrow keys to the sides belong to the page: the viewer goes to the next item.
    if (!text && (key === 'ArrowLeft' || key === 'ArrowRight')) return
    if (key === 'Escape' && !text && !onleave) return
    event.stopPropagation()
    if (key === 'Escape') {
      if (text) text = ''
      else onleave?.()
      chosen = -1
    } else if (key === 'ArrowDown') chosen = (active + 1) % Math.max(1, options.length)
    else if (key === 'ArrowUp') chosen = active <= 0 ? options.length - 1 : active - 1
    else if (key === 'Enter' && (options[active] || text)) {
      if (options[active]) pick(options[active].name)
    } else return
    event.preventDefault()
  }
</script>

<div class="tags">
  <!-- svelte-ignore a11y_autofocus: only in a dialog. On touch, the keyboard would hide the suggestions. -->
  <input
    class="field"
    type="text"
    role="combobox"
    aria-label={label}
    aria-autocomplete="list"
    aria-expanded={options.length > 0}
    aria-controls="{id}-list"
    aria-activedescendant={active >= 0 ? `${id}-${active}` : undefined}
    placeholder={label}
    maxlength="100"
    autocomplete="off"
    autocapitalize="off"
    spellcheck="false"
    enterkeyhint="done"
    autofocus={first && matchMedia('(hover: hover)').matches}
    bind:this={input}
    bind:value={text}
    oninput={() => (chosen = text.trim() ? 0 : -1)}
    {onkeydown}
  />
  {#if text.trim() && !options.length && $tags}
    <p class="muted" role="status">
      {exclude.some((name) => name.toLowerCase() === text.trim().toLowerCase()) ? 'This tag is already there.' : 'No tag has this name.'}
    </p>
  {/if}
  <!-- The keyboard uses the list from the field, as the pattern for a combobox says. -->
  <ul id="{id}-list" role="listbox" aria-label="Suggested tags">
    {#each options as { name, count }, i (name)}
      <!-- svelte-ignore a11y_click_events_have_key_events -->
      <li
        id="{id}-{i}"
        role="option"
        tabindex="-1"
        aria-selected={i === active}
        onmousedown={(event) => event.preventDefault() /* the focus stays where it is */}
        onclick={() => pick(name)}
      >
        {#if count === null}<Icon name="plus" size={14} /><span class="muted">New tag</span>{/if}
        <span class="name">{name}</span>
        {#if count !== null}<span class="muted">{formatNumber(count)}</span>{/if}
      </li>
    {/each}
  </ul>
</div>

<style>
  .tags {
    display: grid;
    gap: 8px;
  }
  .field {
    width: 100%;
    /* Below 16 px, iOS enlarges the whole page when the field gets the focus. */
    font-size: 16px;
  }
  ul {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  li {
    display: flex;
    align-items: center;
    gap: 6px;
    min-height: 44px;
    max-width: 100%;
    padding: 4px 12px;
    border: 1px solid var(--line);
    border-radius: var(--radius);
    cursor: pointer;
  }
  li:hover {
    border-color: var(--control-line);
  }
  li[aria-selected='true'] {
    border-color: var(--accent);
    box-shadow: inset 0 0 0 1px var(--accent);
  }
</style>
