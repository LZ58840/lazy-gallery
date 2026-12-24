<script lang="ts">
  import BulkStatus from './components/BulkStatus.svelte'
  import Icon, { type IconName } from './components/Icon.svelte'
  import { said, work } from './lib/bulk'
  import { offline, status } from './lib/status'
  import { withValues } from './filter'
  import { navigate, route, type View } from './router'
  import Albums from './views/Albums.svelte'
  import Folders from './views/Folders.svelte'
  import Grid from './views/Grid.svelte'
  import Play from './views/Play.svelte'
  import Status from './views/Status.svelte'
  import Viewer from './views/Viewer.svelte'

  const LINKS: { href: string; view: View; icon: IconName; label: string }[] = [
    { href: '/', view: 'grid', icon: 'library', label: 'Library' },
    { href: '/albums', view: 'albums', icon: 'album', label: 'Albums' },
    { href: '/folders', view: 'folders', icon: 'folder', label: 'Folders' },
    { href: '/status', view: 'status', icon: 'status', label: 'Status' },
  ]

  // Every navigation sets a new route object. These change only with their value, and the views load again only then.
  const id = $derived($route.id)
  // The slideshow has two keys of its own, which are not a part of the view.
  const search = $derived($route.view === 'play' ? withValues($route.search, { at: null, seconds: null }) : $route.search)
  const covered = $derived($route.view === 'viewer' || $route.view === 'play')

  // The grid stays below the viewer and the slideshow, so that Back shows it at the same place at once.
  let hasGrid = false
  const grid = $derived((hasGrid = $route.view === 'grid' || (covered && hasGrid)))
</script>

<div class="app" inert={covered}>
  <nav aria-label="Main">
    {#each LINKS as { href, view, icon, label } (href)}
      <a {href} aria-current={$route.view === view ? 'page' : undefined}>
        <Icon name={icon} />{label}{#if view === 'status' && $status?.scan}<span class="dot"><span class="visually-hidden">, a scan is running</span></span>{/if}
      </a>
    {/each}
  </nav>
  <main>
    {#if $offline}<p class="offline" role="status">The server does not answer. Trying again.</p>{/if}
    {#if $status?.folders === 0 && $route.view !== 'folders'}
      <div class="first">
        <h1>No source folders yet</h1>
        <button class="button primary" type="button" onclick={() => navigate('/folders', { add: true })}><Icon name="plus" />Add a folder</button>
      </div>
    {:else if grid}
      <Grid {search} {covered} />
    {:else if $route.view === 'albums'}
      <Albums />
    {:else if $route.view === 'folders'}
      <Folders />
    {:else if $route.view === 'status'}
      <Status />
    {:else if $route.view === 'unknown'}
      <div class="first">
        <h1>This page does not exist</h1>
        <a class="button" href="/">Open the library</a>
      </div>
    {/if}
  </main>
</div>
{#if $route.view === 'viewer'}
  <Viewer {id} {search} />
{:else if $route.view === 'play'}
  {#key search}<Play {search} />{/key}
{/if}
<!-- The grid has its own bar for the selection, and shows it there. -->
{#if $route.view !== 'grid' && ($work || $said)}
  <section class="bottom-bar elsewhere" aria-label="Selection"><BulkStatus /></section>
{/if}

<style>
  nav {
    display: flex;
    gap: 4px;
    padding: 4px 8px 0;
  }
  nav a {
    position: relative;
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 12px;
    border-radius: var(--radius);
    color: var(--muted);
    font-weight: 550;
    text-decoration: none;
  }
  nav a:hover {
    color: var(--text);
  }
  nav a[aria-current] {
    color: var(--accent);
  }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--accent);
    animation: pulse 1.4s ease-in-out infinite alternate;
  }
  @keyframes pulse {
    to {
      opacity: 0.3;
    }
  }
  .offline {
    padding: 8px 20px;
    color: var(--danger);
  }
  /* Above the main links of a phone, and above the controls of the viewer and the slideshow. */
  .elsewhere {
    bottom: calc(84px + env(safe-area-inset-bottom));
    z-index: 11;
  }
  .first {
    display: grid;
    justify-items: center;
    gap: 18px;
    padding: 28vh 24px 0;
    text-align: center;
  }
  /* On a phone, the main links are at the lower edge, near the thumb. */
  @media (max-width: 599px) {
    .app {
      padding-bottom: calc(56px + env(safe-area-inset-bottom));
    }
    nav {
      position: fixed;
      inset: auto 0 0;
      z-index: 3;
      padding: 0 0 env(safe-area-inset-bottom);
      border-top: 1px solid var(--line);
      background: var(--surface);
    }
    nav a {
      flex: 1;
      flex-direction: column;
      justify-content: center;
      gap: 2px;
      min-height: 56px;
      padding: 0;
      font-size: 0.75rem;
    }
    .dot {
      position: absolute;
      top: 8px;
      left: calc(50% + 12px);
    }
  }
</style>
