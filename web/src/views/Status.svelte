<script lang="ts">
  import { confirmEmpty, errorText, getFolders, type SourceFolder } from '../api'
  import Icon from '../components/Icon.svelte'
  import { formatBytes, formatNumber, formatTime, plural } from '../lib/format'
  import { refreshStatus, scanNow, status } from '../lib/status'

  const JOBS: Record<string, string> = {
    scan: 'Scan of the folders',
    hash: 'Search for identical files',
    probe: 'Dates and sizes',
    thumb: 'Previews',
    display: 'Large previews',
    remux: 'Repackaged videos',
    hls: 'Converted videos',
    backup: 'Backup of the database',
  }

  let folders = $state.raw<SourceFolder[]>([])
  let error = $state('')
  let busy = $state(false)

  const attention = $derived(folders.filter((folder) => folder.state !== 'ok' || folder.looks_empty))
  const work = $derived(
    Object.entries($status?.jobs ?? {}).filter(([kind, job]) => kind !== 'scan' && job.queued + job.running > 0),
  )

  $effect(() => {
    void $status
    getFolders().then(
      (answer) => (folders = answer),
      () => {}, // the page shows that the server does not answer
    )
  })

  async function run(action: () => Promise<unknown>) {
    busy = true
    error = ''
    try {
      await action()
    } catch (reason) {
      error = errorText(reason)
    } finally {
      busy = false
    }
  }
</script>

<svelte:head><title>Status – Lazy Gallery</title></svelte:head>

<div class="page">
  <h1>Status</h1>
  {#if $status}
    <section aria-label="Scan">
      <div class="line">
        <p class="grow" aria-live="polite">
          {#if $status.scan?.state === 'running'}Scanning the folders
          {:else if $status.scan}The scan starts soon
          {:else}{plural($status.items, 'item')} in {plural($status.folders, 'source folder')}{/if}
        </p>
        <button class="button primary" type="button" disabled={busy || $status.scan !== null} onclick={() => run(scanNow)}>
          <Icon name="refresh" />Scan now
        </button>
      </div>
      {#if $status.scan}<progress aria-label="Scan" value={$status.scan.progress ?? undefined}></progress>{/if}
      {#if error}<p class="error" role="alert">{error}</p>{/if}
      {#if $status.missing}<a class="button start" href="/?missing=1">{plural($status.missing, 'missing item')}</a>{/if}
    </section>

    {#each attention as folder (folder.id)}
      <section class="attention" aria-label="Folder {folder.name}">
        <h2 class="name"><Icon name="warning" />{folder.name}</h2>
        {#if folder.looks_empty}
          <p>
            This folder is empty now, but it held {plural(folder.count, 'item')}. If its disk is not connected, connect it and
            scan again. If you removed the files, confirm it: the items are then hidden, and their tags and albums are kept.
          </p>
          <button
            class="button"
            type="button"
            disabled={busy}
            onclick={() => run(async () => {
              await confirmEmpty(folder.id)
              await refreshStatus()
            })}>The folder is really empty</button
          >
        {:else}
          <p class="name">Not available. {folder.state_detail ?? ''} Its items, tags and albums are kept.</p>
        {/if}
      </section>
    {/each}

    {#if work.length}
      <section>
        <h2>Work in progress</h2>
        <ul>
          {#each work as [kind, job] (kind)}
            <li class="line"><span class="grow">{JOBS[kind] ?? kind}</span><span class="muted number">{formatNumber(job.queued + job.running)} left</span></li>
          {/each}
        </ul>
      </section>
    {/if}

    {#if $status.issues.length || !$status.failed_jobs.length}
      <section>
        <h2>Files with problems</h2>
        {#if $status.issue_count > $status.issues.length}
          <p class="muted">The newest {formatNumber($status.issues.length)} of {formatNumber($status.issue_count)}.</p>
        {/if}
        <ul aria-label="Files with problems">
          {#each $status.issues as issue, i (i)}
            <li>
              <p class="name"><strong>{issue.folder ?? ''}</strong>{issue.rel_path ? ` / ${issue.rel_path}` : ''}</p>
              <p class="name">{issue.detail ?? issue.kind}</p>
              <p class="muted">Seen {formatTime(issue.last_seen_at)}</p>
              {#if issue.item_id !== null}<a class="button show" href="/item/{issue.item_id}">Show the item</a>{/if}
            </li>
          {:else}
            <li class="muted">None</li>
          {/each}
        </ul>
      </section>
    {/if}

    {#if $status.failed_jobs.length}
      <section>
        <h2>Failed work</h2>
        <ul aria-label="Failed work">
          {#each $status.failed_jobs as job, i (i)}
            <li>
              <p class="name">
                <strong>{JOBS[job.kind] ?? job.kind}</strong>
                {#if job.item_id !== null}<a href="/item/{job.item_id}">{job.name ?? `Item ${job.item_id}`}</a>{/if}
              </p>
              <p class="name">{job.error ?? 'Unknown error'}</p>
              <p class="muted">{formatTime(job.finished_at)}</p>
            </li>
          {/each}
        </ul>
      </section>
    {/if}

    <section>
      <h2>Converted videos and photos</h2>
      <p>{formatBytes($status.cache.bytes)} of {formatBytes($status.cache.limit_bytes)} used</p>
    </section>
  {:else}
    <p class="muted">Loading</p>
  {/if}
</div>

<style>
  section {
    display: grid;
    gap: 8px;
    margin-top: 28px;
  }
  .line {
    display: flex;
    align-items: center;
    gap: 16px;
  }
  .start {
    justify-self: start;
  }
  .show {
    margin-top: 8px;
  }
  .grow {
    flex: 1;
  }
  .number {
    font-variant-numeric: tabular-nums;
  }
  li {
    padding: 12px 0;
    border-top: 1px solid var(--line);
  }
  progress {
    width: 100%;
    height: 6px;
    accent-color: var(--accent);
  }
  .attention {
    justify-items: start;
    padding: 16px;
    border: 1px solid var(--danger);
    border-radius: var(--radius);
    background: var(--surface);
  }
  .attention h2 {
    display: flex;
    gap: 8px;
  }
</style>
