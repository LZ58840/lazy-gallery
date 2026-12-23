<script lang="ts">
  import { albums } from '../lib/library'

  // Its own component, so that the list of albums loads only for a view with an album.
  let { album }: { album: string } = $props()
</script>

{#if $albums}{$albums.find(({ id }) => id === Number(album))?.name ?? 'Unknown album'}{:else}Album{/if}
