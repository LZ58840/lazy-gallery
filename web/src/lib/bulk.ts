// One change of many items. It goes on while the user opens other views, and the page shows it everywhere.
import { get, writable } from 'svelte/store'
import { errorText } from '../api'
import { inGroups } from './selection'
import { refreshStatus } from './status'

/** All that the change needs, so that another view or selection has no effect on it. */
export interface Job {
  ids: number[]
  send: (group: number[]) => Promise<unknown>
  /** What to say when all items are changed. */
  result: string
}

/** Null: no change is running. After a failure, it can continue where it stopped. */
export const work = writable<(Job & { done: number; failure: string }) | null>(null)
/** The last result, or why something failed. */
export const said = writable('')

let last: Promise<unknown> = Promise.resolve()
let left: (ids: number[]) => void
let timer: ReturnType<typeof setTimeout> | undefined

export function say(text: string): void {
  clearTimeout(timer)
  said.set(text)
  if (text) timer = setTimeout(() => said.set(''), 6000)
}

/**
 * Returns the ids that are not changed when the user stops it after a failure.
 * It waits for the change before it, also while the user decides about a failure of that one.
 */
export function start(job: Job): Promise<number[]> {
  const result = last.then(() => {
    say('')
    work.set({ ...job, done: 0, failure: '' })
    void run()
    return new Promise<number[]>((done) => (left = done))
  })
  last = result
  return result
}

export async function run(): Promise<void> {
  const job = get(work)!
  work.set({ ...job, failure: '' })
  let done = job.done
  try {
    await inGroups(job.ids.slice(job.done), job.send, (count) => {
      done = job.done + count
      work.set({ ...job, done, failure: '' })
    })
    work.set(null)
    say(job.result)
    left([])
  } catch (reason) {
    work.set({ ...job, done, failure: errorText(reason) })
  }
  void refreshStatus()
}

export function stop(): void {
  const { ids, done } = get(work)!
  work.set(null)
  left(ids.slice(done))
}
