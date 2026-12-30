#!/usr/bin/env node
// Self-test for ci-lock-integrity.mjs: identical locks pass, and a difference
// in either version or integrity fails (the rewrite must be URL-only).
//
// Run: node --test scripts/ci-lock-integrity.test.mjs

import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const script = path.join(path.dirname(fileURLToPath(import.meta.url)), 'ci-lock-integrity.mjs')

function lockWith(packages) {
  return JSON.stringify({ lockfileVersion: 3, packages }, null, 2)
}

const resolved = 'https://registry.npmjs.org/foo/-/foo-1.0.0.tgz'

function run(before, after) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'smq-lock-integrity-'))
  try {
    const beforePath = path.join(dir, 'before.json')
    const afterPath = path.join(dir, 'after.json')
    fs.writeFileSync(beforePath, before)
    fs.writeFileSync(afterPath, after)
    return spawnSync(process.execPath, [script, beforePath, afterPath], { encoding: 'utf8' })
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

const base = {
  'node_modules/foo': {
    name: 'foo',
    version: '1.0.0',
    resolved,
    integrity: 'sha512-AAA',
  },
}

test('identical locks pass with the summary line', () => {
  const result = run(lockWith(base), lockWith(base))
  assert.equal(result.status, 0, result.stderr)
  assert.match(result.stdout, /integrity 比对 1 包，全部一致/)
})

test('a URL-only rewrite still passes', () => {
  const after = structuredClone(base)
  after['node_modules/foo'].resolved = 'https://mirrors.example/npm/foo/-/foo-1.0.0.tgz'
  const result = run(lockWith(base), lockWith(after))
  assert.equal(result.status, 0, result.stderr)
})

test('an integrity difference exits 1 and names the package', () => {
  const after = structuredClone(base)
  after['node_modules/foo'].integrity = 'sha512-ZZZ'
  const result = run(lockWith(base), lockWith(after))
  assert.equal(result.status, 1)
  assert.match(result.stderr, /package=foo version=1\.0\.0/)
  assert.match(result.stderr, /before=sha512-AAA after=sha512-ZZZ/)
})

test('a version-only difference exits 1', () => {
  const after = structuredClone(base)
  after['node_modules/foo'].version = '1.0.1'
  const result = run(lockWith(base), lockWith(after))
  assert.equal(result.status, 1)
  assert.match(result.stderr, /package=foo version=1\.0\.0 -> 1\.0\.1/)
})

test('a package present only before the rewrite exits 1 and is marked (missing)', () => {
  const after = structuredClone(base)
  delete after['node_modules/foo']
  const result = run(lockWith(base), lockWith(after))
  assert.equal(result.status, 1)
  assert.match(result.stderr, /package=foo version=1\.0\.0 before=- after=\(missing\)/)
})

test('a package present only after the rewrite exits 1 and is marked (missing)', () => {
  const before = structuredClone(base)
  delete before['node_modules/foo']
  const result = run(lockWith(before), lockWith(base))
  assert.equal(result.status, 1)
  assert.match(result.stderr, /package=foo version=1\.0\.0 before=\(missing\) after=sha512-AAA/)
})
