#!/usr/bin/env node
// Compare the integrity hashes of two package-lock.json snapshots.
//
// CI rewrites the internal-mirror `resolved` URLs to the public registry in the
// runner workspace. That rewrite must be a pure URL substitution: every
// package must keep the same version and the same integrity hash, which is what
// proves the two sources serve identical tarballs. If anything differs, print
// the offending packages and exit non-zero.
//
// Usage: node ci-lock-integrity.mjs <before.json> <after.json>

import fs from 'node:fs'

const [beforePath, afterPath] = process.argv.slice(2)
if (!beforePath || !afterPath) {
  console.error('usage: ci-lock-integrity.mjs <before.json> <after.json>')
  process.exit(2)
}

function index(lockPath) {
  const lock = JSON.parse(fs.readFileSync(lockPath, 'utf8'))
  const entries = new Map()
  for (const [key, entry] of Object.entries(lock.packages || {})) {
    if (!entry || typeof entry !== 'object') continue
    if (typeof entry.integrity !== 'string') continue
    const name = entry.name || key.replace(/^.*node_modules\//, '')
    entries.set(key, { name, version: entry.version || '', integrity: entry.integrity })
  }
  return entries
}

let before
let after
try {
  before = index(beforePath)
  after = index(afterPath)
} catch (error) {
  console.error(`integrity 比对无法进行：${error.message}`)
  process.exit(2)
}

const differences = []
for (const [key, original] of before) {
  const rewritten = after.get(key)
  if (!rewritten) {
    differences.push({ ...original, after: '(missing)' })
    continue
  }
  if (original.version !== rewritten.version) {
    differences.push({
      name: original.name,
      version: `${original.version || '(none)'} -> ${rewritten.version || '(none)'}`,
      before: original.integrity,
      after: rewritten.integrity,
    })
    continue
  }
  if (original.integrity !== rewritten.integrity) {
    differences.push({
      name: original.name,
      version: original.version,
      before: original.integrity,
      after: rewritten.integrity,
    })
  }
}
for (const [key, extra] of after) {
  if (!before.has(key)) {
    differences.push({ ...extra, before: '(missing)' })
  }
}

if (differences.length) {
  console.error(`integrity 比对失败：${differences.length} 个包不一致`)
  for (const item of differences) {
    console.error(
      `package=${item.name} version=${item.version} ` +
        `before=${item.before ?? '-'} after=${item.after ?? item.integrity ?? '-'}`,
    )
  }
  process.exit(1)
}

console.log(`integrity 比对 ${before.size} 包，全部一致`)
