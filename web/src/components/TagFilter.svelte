<script lang="ts">
  import { readControls, withTag, type TagRule } from '../filter'
  import Icon from './Icon.svelte'
  import TagInput from './TagInput.svelte'

  let { search, onchange }: { search: string; onchange: (search: string) => void } = $props()
  const id = $props.id()

  const chosen = $derived(readControls(search).tags)
  const RULES: [TagRule, string][] = [
    ['tag', 'All of'],
    ['any', 'Any of'],
    ['not', 'None of'],
  ]
  const PHRASES: [TagRule, string, string][] = [
    ['tag', 'have', ' and '],
    ['any', 'have at least one of', ' or '],
    ['not', 'do not have', ' or '],
  ]
  /** The whole filter as one sentence, because three rules at once are hard to read from the switches. */
  const sentence = $derived(
    PHRASES.flatMap(([rule, verb, joint]) => {
      const names = chosen.filter(({ key }) => key === rule).map(({ value }) => `“${value}”`)
      if (!names.length) return []
      return [`${rule === 'any' && names.length === 1 ? 'have' : verb} ${names.join(joint)}`]
    }).join(', and '),
  )
</script>

<TagInput
  label="Find a tag"
  first
  exclude={chosen.map(({ value }) => value)}
  onpick={(name) => onchange(withTag(search, name, null, 'tag'))}
/>
{#if chosen.length}
  <ul aria-label="Chosen tags">
    {#each chosen as { key, value }, i (key + value)}
      <li>
        <span class="name">{value}</span>
        <fieldset>
          <legend class="visually-hidden">Rule for {value}</legend>
          {#each RULES as [rule, label] (rule)}
            <label class={rule}>
              <input
                class="visually-hidden"
                type="radio"
                name="{id}-{i}"
                checked={rule === key}
                onchange={() => onchange(withTag(search, value, key, rule))}
              /><span>{label}</span>
            </label>
          {/each}
        </fieldset>
        <button
          class="button quiet icon"
          type="button"
          aria-label="Remove {value}"
          onclick={() => onchange(withTag(search, value, key, null))}><Icon name="close" size={16} /></button
        >
      </li>
    {/each}
  </ul>
  <p class="name" role="status">Items that {sentence}.</p>
{/if}

<style>
  ul {
    border-top: 1px solid var(--line);
  }
  li {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    align-items: center;
    gap: 4px 8px;
    padding: 6px 0;
    border-bottom: 1px solid var(--line);
  }
  li > .name {
    font-weight: 600;
  }
  fieldset {
    display: flex;
    padding: 3px;
    border-radius: var(--radius);
    background: var(--raised);
  }
  label {
    position: relative;
  }
  label span {
    display: grid;
    place-items: center;
    height: 38px;
    padding: 0 11px;
    border-radius: 6px;
    color: var(--muted);
    white-space: nowrap;
    cursor: pointer;
  }
  input:checked + span {
    background: var(--surface);
    color: var(--accent);
    font-weight: 600;
  }
  .not input:checked + span {
    color: var(--danger);
  }
  input:focus-visible + span {
    outline: 2px solid var(--accent);
  }
  @media (max-width: 599px) {
    li {
      grid-template-columns: minmax(0, 1fr) auto;
    }
    fieldset {
      grid-row: 2;
      grid-column: 1 / -1;
    }
    label {
      flex: 1;
    }
  }
</style>
