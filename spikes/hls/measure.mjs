// Measures every row of the pass table in plan step 0.4. Prints JSON lines, then a table.
// NODE_DIR=<folder with node_modules> CHROMIUM=<path> FIXTURES=<dir> CACHE=<dir> node measure.mjs [row...]
import {execFileSync, spawn} from 'node:child_process'
import {createRequire} from 'node:module'
import {readFileSync, writeFileSync} from 'node:fs'
import {dirname, basename, join} from 'node:path'
import {fileURLToPath} from 'node:url'
const {NODE_DIR, CHROMIUM, FIXTURES, CACHE, PRESET = 'veryfast', HEIGHT = '1080', PORT = '8131'} = process.env
const {chromium} = createRequire(NODE_DIR + '/')('playwright-core')
const here = dirname(fileURLToPath(import.meta.url)), base = `http://127.0.0.1:${PORT}`
const files = [`${FIXTURES}/mpeg2_long/mpeg2_1080p_10min.mpg`, `${FIXTURES}/hevc_4k/hevc_4k.mkv`,
  ...['film_rate.mpg', 'vfr.mkv', 'long_audio.mkv', 'silent.avi'].map(f => `${FIXTURES}/edge_timing/${f}`),
  `${FIXTURES}/edge_frame/odd_size.avi`, `${FIXTURES}/edge_frame/rotated.mov`]
const want = process.argv.slice(2), rows = []
const load = () => readFileSync('/proc/loadavg', 'utf8').split(' ')[0]
const sleep = ms => new Promise(r => setTimeout(r, ms))
let seed = 7; const rnd = () => (seed = seed * 16807 % 2147483647) / 2147483647
const post = async p => (await fetch(base + p, {method: 'POST'})).json()
const list = async () => (await fetch(base + '/api/videos')).json()
const row = (name, ok, detail) => { rows.push([ok ? 'PASS' : ok === null ? 'INFO' : 'FAIL', name]); console.log(JSON.stringify({name, ok, load: load(), ...detail})) }
// hls.js reports a non-fatal "aborted" when a seek cancels a download. That is not a failure.
const bad = e => e[1] !== 'aborted' || e[2]
const on = n => !want.length || want.includes(n)

const server = spawn('python3', [`${here}/server.py`, '--port', PORT, '--cache', CACHE, '--preset', PRESET, '--height', HEIGHT,
  '--hlsjs', `${NODE_DIR}/node_modules/hls.js/dist/hls.min.js`, ...files], {stdio: ['ignore', 'pipe', 'inherit']})
await new Promise((ok, no) => { server.stdout.once('data', ok); server.once('exit', no) })
const browser = await chromium.launch({executablePath: CHROMIUM, chromiumSandbox: false})
const videos = await list(), [long, hevc, ...edge] = videos

async function open(v, t = 0) {
  const page = await browser.newPage()
  await page.goto(`${base}/?v=${v.id}&t=${t}`)
  await page.waitForFunction(() => document.querySelector('#info').textContent)
  return page
}
// Milliseconds from the click to the first frame that is later than the frame before it.
const started = page => page.waitForFunction(() => {
  const f = spike.frames.filter(x => x[0] > spike.clicked), i = f.findIndex((x, i) => i && x[1] > f[i - 1][1])
  return spike.clicked && i > 0 && {ms: f[i][0] - spike.clicked, at: f[i][1]}
}, null, {timeout: 60000}).then(h => h.jsonValue())
const seek = (page, target) => page.evaluate(target => new Promise((ok, no) => {
  const from = performance.now(); let done = 0
  v.addEventListener('seeked', () => { done = performance.now() }, {once: true})
  v.currentTime = target
  const t = setInterval(() => {
    const f = done ? spike.frames.filter(x => x[0] >= done) : [], i = f.findIndex((x, i) => i && x[1] > f[i - 1][1])
    if (i > 0) { clearInterval(t); ok({ms: Math.round(f[i][0] - from), error: +(f[i][1] - target).toFixed(3)}) }
    else if (performance.now() - from > 60000) { clearInterval(t); no(new Error('seek timed out')) }
  }, 10)
}), target)
// Largest time between two frames while playing, errors, and holes in the buffer.
const health = (page, from = 0) => page.evaluate(from => {
  let gap = 0, at = 0, jump = 0
  const f = spike.frames.filter(x => x[1] >= from)
  f.forEach((x, i) => { if (i) { if (x[0] - f[i - 1][0] > gap) { gap = x[0] - f[i - 1][0]; at = x[1] } jump = Math.max(jump, x[1] - f[i - 1][1]) } })
  return {frames: f.length, last: f.at(-1)?.[1], longestGapMs: Math.round(gap), gapAt: at, largestMediaJump: +jump.toFixed(3),
    errors: spike.errors.map(e => e.slice(1)), bufferedRanges: v.buffered.length, size: `${v.videoWidth}x${v.videoHeight}`}
}, from)
const starts = file => ['v', 'a'].map(k => {
  const out = execFileSync('ffprobe', ['-v', 'error', '-select_streams', k, '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', file], {encoding: 'utf8'})
  const t = out.split('\n').map(parseFloat).filter(x => !isNaN(x)); return t.length ? Math.min(...t) : null
})
// A new session on an empty cache starts ffmpeg at segment n.
async function fresh(v, n) {
  await post('/api/clear')
  const {token} = await post('/api/session/' + v.id), r = await fetch(`${base}/s/${token}/${n}.ts`)
  if (!r.ok) throw new Error(await r.text())
  const file = `${CACHE}/check-${n}.ts`; writeFileSync(file, Buffer.from(await r.arrayBuffer())); return {file, token}
}

try {
  if (on('codec')) {
    const page = await browser.newPage()
    await page.route('**/direct.mp4', r => r.fulfill({path: `${FIXTURES}/direct/h264_aac.mp4`, contentType: 'video/mp4'}))
    await page.goto(base)
    const got = await page.evaluate(async () => {
      v.muted = true; v.src = '/direct.mp4'; await v.play(); await new Promise(r => setTimeout(r, 2000))
      return {mse: MediaSource.isTypeSupported('video/mp4; codecs="avc1.64001f, mp4a.40.2"'), time: v.currentTime, width: v.videoWidth, audioBytes: v.webkitAudioDecodedByteCount}
    })
    row('codec: browser plays H.264/AAC', got.mse && got.time > 1 && got.audioBytes > 0, {browser: browser.version(), ...got}); await page.close()
  }
  if (on('start')) {
    const ms = [], loads = []
    for (let i = 0; i < 10; i++) {
      await post('/api/clear'); const page = await open(long)
      loads.push(load()); await page.click('#play'); ms.push(Math.round((await started(page)).ms)); await page.close()
    }
    row('start: at most 5 s in all 10', ms.every(x => x <= 5000), {ms, loads})
  }
  if (on('seek')) {
    await post('/api/clear'); const page = await open(long, 300), tries = []
    await page.click('#play'); await started(page)
    for (let i = 0; i < 10; i++) {
      const {have} = (await list())[0], runs = await (await fetch(base + '/api/runs')).json(), now = await page.evaluate('v.currentTime')
      let target   // forward, backward, forward... and always a position that needs a new run
      for (let k = 0; ; k++) {
        if (k > 10000) throw new Error('no position left')
        target = +(rnd() * (long.duration - 12)).toFixed(3); const n = Math.floor(target / 4)
        if ((i % 2 ? target < now : target > now) && !have.includes(n) && !runs.some(r => r.next <= n && n <= r.next + 4)) break
      }
      tries.push({from: +now.toFixed(1), target, load: load(), ...await seek(page, target)}); await sleep(500)
    }
    const h = await health(page)
    row('seek: 5 s and 0.5 s in all 10', tries.every(t => t.ms <= 5000 && Math.abs(t.error) <= 0.5) && !h.errors.some(bad), {tries, errors: h.errors}); await page.close()
  }
  if (on('timestamps')) {
    const out = []
    for (const v of [long, ...edge]) {
      const all = v.id === long.id ? Array.from({length: 10}, () => 1 + Math.floor(rnd() * (v.count - 1))) : Array.from({length: v.count}, (_, i) => i)
      const [a, b = 1] = v.rate.split('/')
      for (const n of all) {
        const [vs, as] = starts((await fresh(v, n)).file)
        out.push({file: v.name, n, video: vs, offMs: +((vs - 4 * n) * 1000).toFixed(1), frameMs: +(1000 * b / a).toFixed(1), avMs: as === null ? null : +((as - vs) * 1000).toFixed(1)})
      }
    }
    row('timestamps: first video within one frame of 4N', out.every(x => x.video !== null && Math.abs(x.offMs) <= x.frameMs + 0.1), {out})
    row('audio start: within 80 ms of video', out.every(x => x.avMs === null || Math.abs(x.avMs) <= 80), {worst: Math.max(...out.map(x => Math.abs(x.avMs ?? 0)))})
  }
  if (on('content')) {
    // A restarted segment must show the same pictures as the same segment of an unbroken run.
    const out = []
    for (const [v, n] of [[long, 3], [long, 8], ...edge.map(v => [v, v.count - 1]), ...edge.map(v => [v, 1])]) {
      const {file} = await fresh(v, n), {token} = (await fresh(v, 0))
      for (let k = 1; k <= n; k++) await (await fetch(`${base}/s/${token}/${k}.ts`)).arrayBuffer()
      const psnr = spawn('ffmpeg', ['-i', file, '-i', `${CACHE}/video-${v.id}/${n}.ts`, '-lavfi', '[0:v][1:v]psnr', '-f', 'null', '-'])
      let err = ''; psnr.stderr.on('data', d => { err += d }); await new Promise(r => psnr.on('close', r))
      out.push({file: v.name, n, psnrMin: parseFloat(err.match(/ min:(\S+)/)[1].replace('inf', '999')), average: err.match(/average:(\S+)/)[1]})
    }
    row('content: restart shows the same pictures', out.every(x => x.psnrMin > 25), {out})
  }
  if (on('join')) {
    const out = []
    for (let i = 0; i < 3; i++) {
      const {token} = await fresh(long, 10); await (await fetch(`${base}/s/${token}/20.ts`)).arrayBuffer()   // moves the run away
      await sleep(300); await post('/api/heartbeat/' + token)
      const have = (await list())[0].have, k = have.findIndex((x, i) => have[i + 1] !== x + 1), end = have[k]   // cached: 10..end
      const page = await open(long, 30); await page.click('#play'); await started(page)
      await page.waitForFunction(t => v.currentTime > t, 4 * (end + 2), {timeout: 90000})
      out.push({joinsAt: [40, 4 * (end + 1)], load: load(), ...await health(page, 32)}); await page.close()
    }
    for (const v of edge) {
      await fresh(v, 1); while ((await (await fetch(base + '/api/runs')).json()).length) await sleep(50)
      const page = await open(v); await page.click('#play'); await started(page)
      await page.waitForFunction(() => v.currentTime > 6, null, {timeout: 60000})
      out.push({file: v.name, joinsAt: [4], load: load(), ...await health(page)}); await page.close()
    }
    row('join: no stall over 0.5 s, no error', out.every(x => x.longestGapMs <= 500 && !x.errors.length && x.bufferedRanges === 1), {out})
  }
  if (on('edge')) {
    const out = []
    for (const v of edge) {
      await post('/api/clear'); const page = await open(v); await page.click('#play'); const s = await started(page)
      await page.waitForFunction(() => spike.ended, null, {timeout: 60000}).catch(() => {})
      out.push({file: v.name, startMs: Math.round(s.ms), ended: await page.evaluate(() => !!spike.ended), duration: v.duration,
        time: await page.evaluate('v.currentTime'), ...await health(page)}); await page.close()
    }
    row('edge files: all play to the end', out.every(x => x.ended && !x.errors.length && x.time > x.duration - 0.1), {out})
  }
  if (on('storm')) {
    await post('/api/clear'); const page = await open(long); await page.click('#play'); await started(page)
    const from = Date.now(); let last
    for (let i = 0; i < 20; i++) {
      last = rnd() * (long.duration - 12); await page.evaluate(t => { v.currentTime = t }, last)
      await sleep(Math.max(0, from + (i + 1) * 250 - Date.now()))
    }
    const took = Date.now() - from; await sleep(2000)
    let ps = ''; try { ps = execFileSync('ps', ['--ppid', server.pid, '-o', 'pid=,comm='], {encoding: 'utf8'}) } catch {}
    const left = ps.split('\n').filter(l => l.includes('ffmpeg')).length
    await page.waitForFunction(t => !v.seeking && v.currentTime > t + 1, last, {timeout: 30000})
    const recovered = Date.now() - from - took
    row('storm: at most 1 ffmpeg after 2 s', left <= 1, {left, took, playsAgainWithinMs: recovered, errors: (await health(page)).errors}); await page.close()
  }
  if (on('two')) {
    // Two viewers of one video at different positions must not stop each other.
    const {token: a} = await fresh(long, 5), {token: b} = await post('/api/session/' + long.id)
    const codes = await Promise.all([a, b].flatMap((t, i) => [6, 7].map(async k => (await fetch(`${base}/s/${t}/${k + i * 60 % (long.count - 9)}.ts`)).status)))
    row('two sessions do not stop each other', codes.every(c => c === 200), {codes})
  }
  if (on('abandoned')) {
    // A request whose page is gone must not start a run or move one.
    const {token} = await fresh(long, 5), quit = new AbortController()
    const old = fetch(`${base}/s/${token}/9.ts`, {signal: quit.signal}).catch(() => 'aborted'); await sleep(50); quit.abort(); await old
    const r = await fetch(`${base}/s/${token}/100.ts`); await sleep(2500)
    const runs = await (await fetch(base + '/api/runs')).json()
    row('abandoned request starts nothing', r.ok && runs.length === 1 && runs[0].first === 100, {runs})
  }
  if (on('hevc')) {
    for (const v of [hevc, long]) {
      const ms = []
      for (let i = 0; i < 3; i++) { await post('/api/clear'); const page = await open(v); await page.click('#play'); ms.push(Math.round((await started(page)).ms)); await page.close() }
      const from = Date.now(); const {token} = await fresh(v, 0); let done
      while ((done = (await (await fetch(base + '/api/runs')).json())[0]) && Date.now() - from < 60000) { await post('/api/heartbeat/' + token); await sleep(100) }
      const seconds = done ? done.next * 4 : v.duration
      row(`speed: ${v.name} ${PRESET} ${HEIGHT}p`, null, {startMs: ms, encodeSpeed: +(seconds / ((Date.now() - from) / 1000)).toFixed(2), duration: v.duration})
    }
  }
} catch (e) { row('script error', false, {error: String(e)}) } finally {
  await browser.close(); server.kill()
}
console.log('\n' + rows.map(r => r.join('  ')).join('\n'))
process.exitCode = rows.some(r => r[0] === 'FAIL') ? 1 : 0
