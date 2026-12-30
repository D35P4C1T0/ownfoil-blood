// Interoperability test with a throwaway recipient key and synthetic library.
import { strict as assert } from 'node:assert'
import { generateKeyPairSync, privateDecrypt, createDecipheriv } from 'node:crypto'
import { zstdDecompressSync } from 'node:zlib'
import { spawn } from 'node:child_process'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { once } from 'node:events'
import { createServer } from 'node:net'
import { get } from 'node:http'
import { setTimeout as delay } from 'node:timers/promises'

const listener = createServer().listen(0, '127.0.0.1')
await once(listener, 'listening')
const {port} = listener.address()
await new Promise(resolve => listener.close(resolve))
const cwd = mkdtempSync(join(tmpdir(), 'ownfoil-test-'))
const {publicKey, privateKey} = generateKeyPairSync('rsa', {modulusLength: 2048})
const env = {PATH: process.env.PATH, OWNFOIL_DISCOVERY:'false', OWNFOIL_PUBLIC:'true',
  OWNFOIL_SHOP_PUBLIC_KEY:publicKey.export({format:'pem', type:'spki'})}
writeFileSync(join(cwd, 'Example.nsp'), 'fixture')
const child = spawn(fileURLToPath(new URL('../ownfoil', import.meta.url)),
  ['--bind', '127.0.0.1:'+port, '-l', cwd], {cwd, env, stdio:'inherit'})
const headers = Object.fromEntries('Theme Uid Version Revision Language Hauth Uauth'.split(' ').map(k=>[k,'1']))
function request(path, headers) {
  return new Promise((resolve,reject) => {
    get({hostname:'127.0.0.1', port, path, headers, timeout:3000}, res => {
      const blocks = []
      res.on('data', chunk => blocks.push(chunk))
      res.on('end', () => resolve(Buffer.concat(blocks)))
      res.on('error', reject)
    }).on('error',reject)
  })
}
try {
  for (let i=0; i<100; i++) {
    try { await request('/health', {}); break } catch { await delay(25) }
  }
  for(const path of ['/', '/api/shop/sections']){
    const wire = await request(path, headers)
    assert.equal(wire.subarray(0,8).toString('hex'), '54494e464f494cfd')
    const key = privateDecrypt({key:privateKey, oaepHash:'sha256'}, wire.subarray(8,264))
    const len = Number(wire.readBigUInt64LE(264))
    const aes = createDecipheriv('aes-128-ecb', key, null).setAutoPadding(false)
    const padded = Buffer.concat([aes.update(wire.subarray(272)), aes.final()])
    assert.ok(padded.length > len && padded.subarray(len).every(byte=>byte===0))
    assert.deepEqual(zstdDecompressSync(padded.subarray(0,len)), await request(path, {}))
  }
  console.log('Encrypted shop round trips passed')
} finally {
  if (child.exitCode === null) { child.kill(); await once(child, 'exit') }
  rmSync(cwd, {recursive:true, force:true})
}
