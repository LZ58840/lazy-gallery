import { afterEach, expect, test, vi } from 'vitest'
import { addFolder, errorText, getFolderTree, getItems, itemsQuery, probeImage, removeFolder } from './api'

afterEach(() => vi.unstubAllGlobals())

function answer(status: number, body: string | null) {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response(body, { status }))
  vi.stubGlobal('fetch', fetch)
  return fetch
}

test('the address of the page cannot choose a page of the results', () => {
  expect(itemsQuery('?type=cat&cursor=x&limit=1&around=5&position=y', { limit: 200, cursor: undefined })).toBe(
    '?type=cat&limit=200',
  )
})

test('every write has both headers', async () => {
  const fetch = answer(204, null)
  await removeFolder(3)
  expect(fetch).toHaveBeenCalledWith('/api/folders/3', expect.objectContaining({
    method: 'DELETE',
    headers: { 'X-Lazy-Gallery': '1', 'Content-Type': 'application/json' },
  }))
})

test('errors carry the sentence of the server', async () => {
  answer(409, '{"error": {"code": "nested", "message": "This folder is inside Photos."}}')
  await expect(addFolder('/a', 'a')).rejects.toMatchObject({ status: 409, message: 'This folder is inside Photos.' })
  answer(403, '{"error": {"code": "forbidden", "message": "Not in the home network."}}')
  await expect(getItems('', { limit: 1 })).rejects.toThrow('Not in the home network.')
  answer(502, '<html>')
  await expect(getItems('', { limit: 1 })).rejects.toThrow('The server answered 502.')
  expect(errorText(new TypeError('fetch failed'))).toMatch(/does not answer/)
})

test('the folder tree knows the way up', async () => {
  answer(200, '{"folders": []}')
  expect((await getFolderTree(null)).parent).toBeNull()
  expect((await getFolderTree('Photos')).parent).toBeNull()
  const fetch = answer(200, '{"folders": []}')
  expect((await getFolderTree('Photos/2024/a b')).parent).toBe('Photos/2024')
  expect(fetch.mock.calls[0]![0]).toBe('/api/folders/tree?folder=Photos/2024/a%20b')
})

test('an image can be ready, come later or have failed', async () => {
  answer(200, 'x')
  expect(await probeImage('/x')).toBe('ready')
  answer(503, '')
  expect(await probeImage('/x')).toBe('later')
  answer(503, '{"error": {"code": "not_ready", "message": "The picture is not ready yet."}}')
  expect(await probeImage('/x')).toBe('later')
  answer(503, '{"error": {"code": "no_room", "message": "The disk is full."}}')
  expect(await probeImage('/x')).toEqual({ noRoom: 'The disk is full.' })
  answer(404, '')
  expect(await probeImage('/x')).toBe('failed')
})

test('an answer that breaks off is a failure', async () => {
  answer(200, '{"items": [')
  await expect(getItems('', { limit: 1 })).rejects.toThrow()
})
