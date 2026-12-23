<script lang="ts">
  import Icon from './Icon.svelte'

  let { lines, onclose }: { lines: string[]; onclose: () => void } = $props()
</script>

<div class="notice" role="status">
  <Icon name="info" />
  <ul>
    {#each lines as line, i (i)}<li class="name">{line}</li>{/each}
  </ul>
  <button class="button quiet icon" type="button" aria-label="Dismiss" onclick={onclose}><Icon name="close" /></button>
</div>

<style>
  .notice {
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 0 12px 8px;
    padding: 2px 2px 2px 14px;
    border: 1px solid var(--line);
    border-radius: var(--radius);
    background: var(--surface);
  }
  ul {
    flex: 1;
    max-height: 7.5em;
    padding: 6px 0;
    overflow-y: auto;
  }
</style>
