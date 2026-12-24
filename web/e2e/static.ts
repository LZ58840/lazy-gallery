import { createReadStream, statSync } from 'node:fs'
import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { extname, join, normalize } from 'node:path'
import { test as base } from '@playwright/test'

const TYPES: Record<string, string> = {
  '.css': 'text/css',
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.mp4': 'video/mp4',
}

/** Adds `site`: the address of a server for the built page, with the fixtures at /fixtures/. */
export const test = base.extend<{ site: string }>({
  site: async ({}, use) => {
    const server = createServer((request, response) => {
      const path = normalize(new URL(request.url!, 'http://site').pathname)
      const file = path.startsWith('/fixtures/')
        ? join(process.env.LG_FIXTURES!, path.slice('/fixtures/'.length))
        : join(process.env.LG_DIST!, path === '/' ? 'index.html' : path)
      const size = statSync(file, { throwIfNoEntry: false })?.size
      if (size === undefined) {
        response.writeHead(404).end()
        return
      }
      const range = /^bytes=(\d+)-(\d*)$/.exec(request.headers.range ?? '')
      const start = Number(range?.[1] ?? 0)
      const end = Math.min(Number(range?.[2] || size - 1), size - 1)
      response.writeHead(range ? 206 : 200, {
        'Accept-Ranges': 'bytes',
        'Content-Length': end - start + 1,
        'Content-Type': TYPES[extname(file)] ?? 'application/octet-stream',
        ...(range && { 'Content-Range': `bytes ${start}-${end}/${size}` }),
      })
      createReadStream(file, { start, end }).pipe(response)
    })
    await new Promise<void>((listening) => server.listen(0, '127.0.0.1', listening))
    await use(`http://127.0.0.1:${(server.address() as AddressInfo).port}`)
    server.closeAllConnections()
    server.close()
  },
})
