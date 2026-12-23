<script module lang="ts">
  // Lines on a grid of 24 x 24.
  const PATHS = {
    library: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
    folder: 'M3 6h6l2 3h10v10H3z',
    status: 'M3 12h4l3-7 4 14 3-7h4',
    filter: 'M4 7h10M18 7h2M4 17h2M10 17h10M16 5v4M8 15v4',
    close: 'M6 6l12 12M18 6L6 18',
    left: 'M15 5l-7 7 7 7',
    right: 'M9 5l7 7-7 7',
    up: 'M12 19V5M6 11l6-6 6 6',
    info: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v6M12 7v.01',
    download: 'M12 4v11M7 10l5 5 5-5M5 20h14',
    play: 'M8 5l11 7-11 7z',
    slideshow: 'M3 4h18v12H3zM8 20h8M10.5 7.5l4 2.5-4 2.5z',
    pause: 'M8 5v14M16 5v14',
    sound: 'M4 10h3l5-4v12l-5-4H4zM15 9a4 4 0 0 1 0 6M17.5 6.5a8 8 0 0 1 0 11',
    muted: 'M4 10h3l5-4v12l-5-4H4zM16 10l5 5M21 10l-5 5',
    enlarge: 'M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5',
    reduce: 'M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5',
    copies: 'M8 8h12v12H8zM4 16V4h12',
    broken: 'M4 5h16v14H4zM4 16l5-5 3 3M15 10v.01M4 4l16 16',
    refresh: 'M20 11a8 8 0 1 0-2 6M20 4v7h-7',
    warning: 'M12 4l9 16H3zM12 10v4M12 17v.01',
    plus: 'M12 5v14M5 12h14',
    check: 'M5 12.5l4.5 4.5L19 7.5',
    tag: 'M4 4h8l8 8-8 8-8-8zM8 8v.01',
    album: 'M4 9h16v11H4zM6 6h12M8 3h8',
    query: 'M4 5h16M7 11h10M10 17h4',
    save: 'M7 4h10v16l-5-4-5 4z',
    edit: 'M4 20l1-5L16 4l4 4L9 19zM14 6l4 4',
    trash: 'M5 7h14M9 7V4h6v3M7 7l1 13h8l1-13',
  }
  export type IconName = keyof typeof PATHS
</script>

<script lang="ts">
  let { name, size = 20 }: { name: IconName; size?: number } = $props()
</script>

<svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true"><path d={PATHS[name]} /></svg>

<style>
  svg {
    flex: none;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
</style>
