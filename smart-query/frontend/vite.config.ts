import { execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig, type Plugin } from 'vite'

// `src/api/generated/` is gitignored and produced by `npm run gen:api`. The npm
// predev/prebuild/pretypecheck/prelint/pretest hooks generate it, but launching
// Vite directly (IDE run button, `npx vite`) skips those hooks, which used to
// fail with an unhelpful "Failed to resolve import @/api/generated/sse".
const frontendDir = fileURLToPath(new URL('.', import.meta.url))
const generatedDir = resolve(frontendDir, 'src/api/generated')
const REQUIRED_CONTRACTS = ['sse.ts', 'permissions.ts', 'admin.ts', 'query.ts'] as const
const GENERATE_COMMAND = 'npm run gen:api'

function missingContracts(): string[] {
  return REQUIRED_CONTRACTS.filter((file) => !existsSync(resolve(generatedDir, file)))
}

function ensureGeneratedContracts(): Plugin {
  return {
    name: 'ensure-generated-contracts',
    // `config` runs while Vite resolves this config, before it resolves any
    // import, so the files exist by the time `@/api/generated/*` is requested.
    config() {
      const missing = missingContracts()
      // Fill gaps only: all four files present means nothing to do, so a normal
      // dev start does not re-run openapi-typescript every time.
      if (missing.length === 0) return

      try {
        // `shell: true` lets Windows resolve `npm` to npm.cmd; the command is a
        // constant, so there is nothing to interpolate.
        execFileSync(GENERATE_COMMAND, {
          cwd: frontendDir,
          stdio: 'inherit',
          shell: true,
        })
      } catch (error) {
        const reason = error instanceof Error ? error.message : String(error)
        throw new Error(
          `缺少前端契约类型（${missing.join(', ')}），自动执行 \`${GENERATE_COMMAND}\` 失败` +
            `（工作目录：${frontendDir}）。常见原因是 frontend/node_modules 不完整或未安装：` +
            '请先在 frontend/ 下执行 `npm ci`（或 `npm install`）再重试；' +
            `也可以手动执行 \`${GENERATE_COMMAND}\` 排查。原始错误：${reason}`,
          { cause: error },
        )
      }

      const stillMissing = missingContracts()
      if (stillMissing.length > 0) {
        throw new Error(
          `已执行 \`${GENERATE_COMMAND}\`，但以下契约文件仍未生成：${stillMissing.join(', ')}。` +
            '请检查 docs/openapi/*.json 与 backend/app/core/permissions.py 是否存在。',
        )
      }
      console.log('已自动生成契约类型')
    },
  }
}

export default defineConfig({
  plugins: [ensureGeneratedContracts(), vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    proxy: {
      // Admin (control plane) and query (data plane) are separate services.
      '/api/v1/admin': {
        target: process.env.VITE_ADMIN_PROXY ?? 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
      '/api/v1/query': {
        target: process.env.VITE_QUERY_PROXY ?? 'http://127.0.0.1:8002',
        changeOrigin: true,
      },
    },
  },
})
