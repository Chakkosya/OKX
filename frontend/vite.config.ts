import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitest/config'

const proxy = {
  '/api': { target: 'http://127.0.0.1:8000' },
  '/ws': { target: 'http://127.0.0.1:8000', ws: true },
}

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      input: {
        console: fileURLToPath(new URL('./index.html', import.meta.url)),
        intel: fileURLToPath(new URL('./intel.html', import.meta.url)),
      },
    },
  },
  server: { host: '127.0.0.1', proxy },
  preview: { host: '127.0.0.1', proxy },
  test: { environment: 'jsdom' },
})
