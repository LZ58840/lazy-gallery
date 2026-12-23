<script lang="ts">
  import { run, said, stop, work } from '../lib/bulk'
  import { formatNumber } from '../lib/format'
  import Icon from './Icon.svelte'
</script>

{#if $work}
  <div class="work">
    <p role="status"><strong>{formatNumber($work.done)} of {formatNumber($work.ids.length)} done</strong></p>
    {#if $work.failure}
      <p class="error name" role="alert">{$work.failure}</p>
      <div class="actions">
        <button class="button primary" type="button" onclick={run}
          ><Icon name="refresh" />Try the other {formatNumber($work.ids.length - $work.done)}</button
        >
        <button class="button" type="button" onclick={stop}>Stop here</button>
      </div>
    {:else}
      <progress max={$work.ids.length} value={$work.done} aria-label="Progress"></progress>
    {/if}
  </div>
{/if}
<!-- Also next to a change: a new album can fail while another change runs. -->
{#if $said}
  <p class="said name" role="status">{$said}</p>
{/if}

<style>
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
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  progress {
    width: 100%;
    accent-color: var(--accent);
  }
</style>
