import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// The build lands inside the Python package so that a wheel ships the panel.
export default defineConfig({
  plugins: [vue()],
  build: { outDir: '../src/mrouteagent/static', emptyOutDir: true },
  // ws: the web terminal is a WebSocket under /api (ADR 0062)
  server: { proxy: { '/api': { target: 'http://127.0.0.1:8730', ws: true } } },
})
