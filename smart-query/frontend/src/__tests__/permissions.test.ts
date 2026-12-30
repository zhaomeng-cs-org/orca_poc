/**
 * The UI may only reference permission codes the backend actually defines.
 *
 * Source of truth: backend/app/core/permissions.py -> generated
 * src/api/generated/permissions.ts (written by `npm run gen:api`).
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'

import { describe, expect, it } from 'vitest'

const frontend = resolve(process.cwd())
const backendPermissions = readFileSync(
  join(frontend, '..', 'backend', 'app', 'core', 'permissions.py'),
  'utf8',
)
const generated = readFileSync(join(frontend, 'src', 'api', 'generated', 'permissions.ts'), 'utf8')

function backendCodes(): string[] {
  return [...backendPermissions.matchAll(/_perm\("([a-z]+:[a-z:]+)"/g)].map((match) => match[1]!)
}

function generatedCodes(): string[] {
  const match = generated.match(/PERMISSION_CODES = (\[[^\]]*\])/)
  if (!match?.[1]) throw new Error('PERMISSION_CODES not found in generated file')
  const parsed: unknown = JSON.parse(match[1])
  if (!Array.isArray(parsed)) throw new Error('PERMISSION_CODES is not an array')
  return parsed.map(String)
}

function sourceFiles(dir: string): string[] {
  const out: string[] = []
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry)
    if (statSync(path).isDirectory()) {
      if (entry === 'generated') continue
      out.push(...sourceFiles(path))
    } else if (/\.(ts|vue)$/.test(entry)) {
      out.push(path)
    }
  }
  return out
}

describe('permission catalogue', () => {
  it('generated codes equal the backend catalogue (26 codes)', () => {
    expect(generatedCodes()).toEqual(backendCodes())
    expect(generatedCodes()).toHaveLength(26)
  })

  it('every permission-like literal in the UI is a known code', () => {
    const known = new Set(generatedCodes())
    const pattern =
      /['"`]((?:semantic|metric|datasource|agent|release|query|session|audit|quota|user|role):[a-z:]+)['"`]/g
    const found: string[] = []
    for (const file of sourceFiles(join(frontend, 'src'))) {
      const text = readFileSync(file, 'utf8')
      for (const match of text.matchAll(pattern)) {
        found.push(match[1]!)
        expect(known.has(match[1]!), `${file} references unknown permission ${match[1]}`).toBe(true)
      }
    }
    // The query page must actually gate on these two.
    expect(found).toContain('query:run')
    expect(found).toContain('session:read:self')
  })
})
