import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue()],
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
