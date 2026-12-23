// Asks for the status while the page is visible: often during work, slowly otherwise.
import { get, writable } from 'svelte/store'
import { getStatus, startScan, type Status } from '../api'

export const status = writable<Status | null>(null)
/** True after a request that got no answer. */
export const offline = writable(false)

const BUSY_MS = 2_000
const IDLE_MS = 10_000

let timer: ReturnType<typeof setTimeout> | undefined
let request = 0

export async function refreshStatus(): Promise<void> {
  clearTimeout(timer)
  const own = ++request
  try {
    const answer = await getStatus()
    if (own !== request) return
    status.set(answer)
    offline.set(false)
  } catch {
    if (own !== request) return
    offline.set(true)
  }
  if (!document.hidden) timer = setTimeout(refreshStatus, get(status)?.scan ? BUSY_MS : IDLE_MS)
}

export function startStatus(): void {
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(timer)
    else void refreshStatus()
  })
  void refreshStatus()
}

export async function scanNow(): Promise<void> {
  await startScan()
  await refreshStatus()
}
