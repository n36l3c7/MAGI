/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react';
import { availableParallelism } from 'node:os';
import { defineConfig } from 'vite';

const API_TARGET = 'http://127.0.0.1:8000';

export default defineConfig({
  plugins: [react()],
  build: {
    // The CSP allows `font-src 'self'` and `img-src 'self' data:` only: never inline fonts.
    assetsInlineLimit: 0,
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: API_TARGET, changeOrigin: false },
      '/health': { target: API_TARGET, changeOrigin: false },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: { modules: { classNameStrategy: 'non-scoped' } },
    restoreMocks: true,
    // Every worker renders whole pages in its own jsdom: one per core starves them of memory
    // on a machine with many, and their queries give up.
    maxWorkers: Math.min(8, Math.max(1, availableParallelism() - 1)),
    // Generous limits: the suite renders whole pages and must stay stable on a busy machine.
    testTimeout: 20000,
    hookTimeout: 20000,
  },
});
