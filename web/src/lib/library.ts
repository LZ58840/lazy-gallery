// The tags and the albums of the whole library. A component that uses one of them always has the present list.
import { get, readable } from 'svelte/store'
import { getAlbums, getTags } from '../api'
import { status } from './status'

/** Null until the first answer. It loads while a component uses it, and again after a change of the library. */
function live<T>(load: () => Promise<T>) {
  let shown: number | undefined
  let loading = false
  return readable<T | null>(null, (set) => {
    async function update() {
      if (loading) return
      loading = true
      try {
        for (let change = get(status)?.change; change !== shown; change = get(status)?.change) {
          set(await load())
          shown = change
        }
      } catch {
        // The next status tries again. The page already says that the server does not answer.
      } finally {
        loading = false
      }
    }
    return status.subscribe(() => void update())
  })
}

export const tags = live(getTags)
export const albums = live(getAlbums)
