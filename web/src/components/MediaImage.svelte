<script lang="ts">
  import { probeImage } from '../api'

  interface Props {
    src: string
    alt: string
    onready?: () => void
    /** The server cannot make this image. */
    onfailed?: () => void
  }
  let { src, alt, onready, onfailed }: Props = $props()

  const RETRY_MS = 2000
  let attempt = $state(0)
  let ready = $state(false)
  let retry: AbortController | undefined

  // While the server still makes the image, it answers 503. Ask again as long as the image is on the page.
  async function askAgain() {
    retry?.abort()
    const { signal } = (retry = new AbortController())
    for (;;) {
      const state = document.hidden ? 'later' : await probeImage(src, signal)
      if (signal.aborted) return
      if (state === 'failed') return onfailed?.()
      if (state === 'ready') {
        // An image that still cannot be shown after it was loaded is broken.
        if (attempt > 2) return onfailed?.()
        attempt += 1
        return
      }
      await new Promise((done) => setTimeout(done, RETRY_MS))
      if (signal.aborted) return
    }
  }

  function track(image: HTMLImageElement) {
    return () => {
      retry?.abort()
      image.removeAttribute('src') // stops the download of an image that is no longer needed
    }
  }
</script>

{#key attempt}
  <img
    {@attach track}
    {src}
    {alt}
    class={{ ready }}
    decoding="async"
    draggable="false"
    onload={() => {
      ready = true
      onready?.()
    }}
    onerror={askAgain}
  />
{/key}

<style>
  img {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: inherit;
    opacity: 0;
    transition: opacity 0.15s;
  }
  img.ready {
    opacity: 1;
  }
</style>
