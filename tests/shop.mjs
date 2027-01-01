// Interoperability and client negotiation test with throwaway RSA keys,
// synthetic library, and optional wire-format cross-check against pinned ownfoil-rs.
import { strict as assert } from 'node:assert'
import { generateKeyPairSync, privateDecrypt, createDecipheriv } from 'node:crypto'
import { zstdDecompressSync } from 'node:zlib'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { once } from 'node:events'
import { createServer } from 'node:net'
import { get } from 'node:http'
import { setTimeout as delay } from 'node:timers/promises'

const defaultBinary = fileURLToPath(new URL('../ownfoil', import.meta.url))
const binary = process.argv[2] ? resolve(process.argv[2]) : defaultBinary
const rustBinary = fileURLToPath(new URL('../.local/ownfoil-rs/target/debug/ownfoil-rs', import.meta.url))

const TINFOIL = Object.fromEntries(
  'Theme Uid Version Revision Language Hauth Uauth'.split(' ').map(k => [k, '1']),
)
const CYBERFOIL = { ...TINFOIL, 'User-Agent': 'cyberfoil' }
const SPHAIRA = { 'User-Agent': 'sphaira/1.0.8' }
const BROWSER_HTML = { 'User-Agent': 'Mozilla/5.0', Accept: 'text/html' }

async function pickPort() {
  const listener = createServer().listen(0, '127.0.0.1')
  await once(listener, 'listening')
  const { port } = listener.address()
  await new Promise(resolve => listener.close(resolve))
  return port
}

function request(port, path, headers = {}) {
  return new Promise((resolve, reject) => {
    get({ hostname: '127.0.0.1', port, path, headers, timeout: 4000 }, res => {
      const blocks = []
      res.on('data', chunk => blocks.push(chunk))
      res.on('end', () => resolve({
        status: res.statusCode,
        headers: res.headers,
        body: Buffer.concat(blocks),
      }))
      res.on('error', reject)
    }).on('error', reject)
  })
}

function decryptTinfoil(wire, privateKey) {
  assert.equal(wire.subarray(0, 8).toString('hex'), '54494e464f494cfd')
  const key = privateDecrypt({ key: privateKey, oaepHash: 'sha256' }, wire.subarray(8, 264))
  const len = Number(wire.readBigUInt64LE(264))
  const cipher = wire.subarray(272)
  assert.equal(cipher.length % 16, 0)
  const aes = createDecipheriv('aes-128-ecb', key, null).setAutoPadding(false)
  const padded = Buffer.concat([aes.update(cipher), aes.final()])
  assert.ok(padded.length > len && padded.subarray(len).every(byte => byte === 0))
  return zstdDecompressSync(padded.subarray(0, len))
}

async function withServer(binPath, extraEnv, fn, extraArgs = []) {
  const port = await pickPort()
  const cwd = mkdtempSync(join(tmpdir(), 'ownfoil-shop-test-'))
  const lib = join(cwd, 'library')
  mkdirSync(lib)
  writeFileSync(join(lib, 'Alpha [0100000000010000][v0].nsp'), 'base-fixture')
  writeFileSync(join(lib, 'Alpha [0100000000010800][v65536].nsp'), 'upd-fixture')
  writeFileSync(join(lib, 'Beta [0100000000020000][v0].nsp'), 'beta-fixture')
  const env = {
    PATH: process.env.PATH,
    OWNFOIL_DISCOVERY: 'false',
    OWNFOIL_PUBLIC: 'true',
    RUST_LOG: 'error',
    ...extraEnv,
  }
  const child = spawn(binPath, ['--bind', `127.0.0.1:${port}`, '-l', lib, ...extraArgs], {
    cwd,
    env,
    stdio: 'ignore',
  })
  try {
    let ready = false
    for (let i = 0; i < 160; i++) {
      if (child.exitCode !== null) throw new Error(`Server exited early (${child.exitCode})`)
      try {
        const res = await request(port, '/health')
        if (res.status === 200) { ready = true; break }
      } catch {}
      await delay(25)
    }
    assert.ok(ready, `Server ${binPath} did not become ready`)
    return await fn(port, cwd)
  } finally {
    if (child.exitCode === null) {
      child.kill()
      await once(child, 'exit')
    }
    rmSync(cwd, { recursive: true, force: true })
  }
}

const { publicKey, privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 })
const publicPem = publicKey.export({ format: 'pem', type: 'spki' })

// 1. Default encrypted shop round-trips + client negotiation on Blood binary.
const bloodDecrypted = await withServer(binary, {
  OWNFOIL_SHOP_PUBLIC_KEY: publicPem,
  OWNFOIL_SHOP_ENCRYPT: 'true',
  OWNFOIL_SHOP_MOTD: 'Interop',
}, async port => {
  const out = {}
  for (const path of ['/', '/base', '/base/', '/update', '/dlc', '/multi', '/api/shop/sections']) {
    const tf = await request(port, path, TINFOIL)
    assert.equal(tf.status, 200, path)
    assert.equal(tf.headers['content-type'], 'application/octet-stream', path)
    const decrypted = decryptTinfoil(tf.body, privateKey)
    const plain = await request(port, path, {})
    assert.equal(plain.status, 200, path)
    assert.deepEqual(decrypted, plain.body, path)
    out[path] = JSON.parse(decrypted.toString('utf8'))
  }

  // CyberFoil gets plaintext JSON even when encryption is enabled, and bypasses sections limit=1.
  const cfRoot = await request(port, '/', CYBERFOIL)
  assert.equal(cfRoot.status, 200)
  assert.ok(cfRoot.headers['content-type'].startsWith('application/json'))
  assert.equal(JSON.parse(cfRoot.body.toString('utf8')).files.length, 3)

  const cfSec = await request(port, '/api/shop/sections?limit=1', CYBERFOIL)
  assert.equal(cfSec.status, 200)
  assert.ok(cfSec.headers['content-type'].startsWith('application/json'))
  const cfNew = JSON.parse(cfSec.body.toString('utf8')).sections.find(s => s.id === 'new')
  assert.equal(cfNew.items.length, 2)

  const browserSec = await request(port, '/api/shop/sections?limit=1', {})
  const browserNew = JSON.parse(browserSec.body.toString('utf8')).sections.find(s => s.id === 'new')
  assert.equal(browserNew.items.length, 1)

  // Sphaira gets HTML directory listing even when encryption is enabled.
  const sph = await request(port, '/', SPHAIRA)
  assert.equal(sph.status, 200)
  assert.ok(sph.headers['content-type'].startsWith('text/html'))
  assert.ok(sph.body.toString('utf8').includes('Alpha [0100000000010000][v0].nsp'))

  // Browser HTML gets admin/library page on / and redirect on /base.
  const htmlRoot = await request(port, '/', BROWSER_HTML)
  assert.equal(htmlRoot.status, 200)
  assert.ok(htmlRoot.headers['content-type'].startsWith('text/html'))
  const htmlBase = await request(port, '/base', BROWSER_HTML)
  assert.equal(htmlBase.status, 303)
  assert.equal(htmlBase.headers.location, '/')

  return out
})

// 2. tinfoil_only_mode forces encryption even when OWNFOIL_SHOP_ENCRYPT=false and blocks non-Tinfoil.
await withServer(binary, {
  OWNFOIL_SHOP_PUBLIC_KEY: publicPem,
  OWNFOIL_SHOP_ENCRYPT: 'false',
  OWNFOIL_TINFOIL_ONLY_MODE: 'true',
  OWNFOIL_SHOP_MOTD: 'Locked',
}, async port => {
  for (const hdrs of [{}, BROWSER_HTML, CYBERFOIL, SPHAIRA]) {
    const denied = await request(port, '/', hdrs)
    assert.equal(denied.status, 403)
  }
  const tf = await request(port, '/', TINFOIL)
  assert.equal(tf.status, 200)
  assert.equal(tf.headers['content-type'], 'application/octet-stream')
  const payload = JSON.parse(decryptTinfoil(tf.body, privateKey).toString('utf8'))
  assert.equal(payload.success, 'Locked')
  assert.equal(payload.files.length, 3)

  const tfSec = await request(port, '/api/shop/sections', TINFOIL)
  assert.equal(tfSec.status, 200)
  assert.equal(tfSec.headers['content-type'], 'application/octet-stream')
  const secPayload = JSON.parse(decryptTinfoil(tfSec.body, privateKey).toString('utf8'))
  assert.equal(secPayload.sections.length, 5)
})

// 3. Encryption disabled serves plaintext JSON to Tinfoil.
await withServer(binary, {
  OWNFOIL_SHOP_ENCRYPT: 'false',
  OWNFOIL_TINFOIL_ONLY_MODE: 'false',
}, async port => {
  const tf = await request(port, '/', TINFOIL)
  assert.equal(tf.status, 200)
  assert.ok(tf.headers['content-type'].startsWith('application/json'))
  assert.equal(JSON.parse(tf.body.toString('utf8')).files.length, 3)
})

// 4. The configuration parser rejects malformed PEM before opening a listener.
await assert.rejects(withServer(binary, {
  OWNFOIL_SHOP_ENCRYPT: 'true',
  OWNFOIL_SHOP_PUBLIC_KEY: '-----BEGIN PUBLIC KEY-----\ninvalid\n-----END PUBLIC KEY-----',
}, async () => assert.fail('Invalid shop key accepted')), /Server exited early \(1\)/)

function normalizeFreshIds(value) {
  if (Array.isArray(value)) return value.map(normalizeFreshIds)
  if (value && typeof value === 'object') {
    const out = {}
    for (const [k, v] of Object.entries(value)) {
      if (k === 'file_id') out[k] = 0
      else if (k === 'url' && typeof v === 'string') out[k] = v.replace(/^\/api\/get_game\/\d+#/, '/api/get_game/ID#')
      else out[k] = normalizeFreshIds(v)
    }
    if (Array.isArray(out.items)) {
      out.items = [...out.items].sort((a, b) => (a.filename || '').localeCompare(b.filename || ''))
    }
    return out
  }
  return value
}

// 5. Cross-check wire format and decrypted payloads against pinned ownfoil-rs when available.
let comparedUpstream = false
if (existsSync(rustBinary)) {
  const rustCfgDir = mkdtempSync(join(tmpdir(), 'ownfoil-rust-cfg-'))
  try {
    const appToml = join(rustCfgDir, 'app.toml')
    writeFileSync(appToml, '[titledb]\nenabled=false\nregion="US"\nlanguage="en"\n')
    await withServer(rustBinary, {
      OWNFOIL_SHOP_PUBLIC_KEY: publicPem,
      OWNFOIL_SHOP_ENCRYPT: 'true',
      OWNFOIL_SHOP_MOTD: 'Interop',
    }, async port => {
      for (const path of ['/', '/base', '/update', '/dlc', '/multi', '/api/shop/sections']) {
        const tf = await request(port, path, TINFOIL)
        assert.equal(tf.status, 200, `rust ${path}`)
        assert.equal(tf.headers['content-type'], 'application/octet-stream', `rust ${path}`)
        const decrypted = decryptTinfoil(tf.body, privateKey)
        const plain = await request(port, path, {})
        assert.deepEqual(decrypted, plain.body, `rust plaintext mismatch on ${path}`)
        const rustPayload = JSON.parse(decrypted.toString('utf8'))
        assert.deepEqual(
          normalizeFreshIds(bloodDecrypted[path]),
          normalizeFreshIds(rustPayload),
          `Blood vs Rust decrypted mismatch on ${path}`,
        )
      }
      // Verify CyberFoil and Sphaira negotiation parity on Rust too.
      const cf = await request(port, '/api/shop/sections?limit=1', CYBERFOIL)
      assert.ok(cf.headers['content-type'].startsWith('application/json'))
      assert.equal(JSON.parse(cf.body.toString('utf8')).sections.find(s => s.id === 'new').items.length, 2)
      const sph = await request(port, '/', SPHAIRA)
      assert.ok(sph.headers['content-type'].startsWith('text/html'))
    }, ['-c', appToml])
    comparedUpstream = true
  } finally {
    rmSync(rustCfgDir, { recursive: true, force: true })
  }
}

console.log(
  comparedUpstream
    ? 'Encrypted shop round trips, client negotiation, and pinned upstream parity passed'
    : 'Encrypted shop round trips and client negotiation passed',
)
