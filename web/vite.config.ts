/// <reference types="vitest/config" />
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import path from 'node:path';

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { '@': path.resolve(__dirname, './src') } },
  server: { port: 5173 },
  test: {
    // jsdom rather than node, because the hook tests render components. The pure-logic
    // suites do not need it and do not notice it.
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
    // No globals: tests import `describe`/`it`/`expect` explicitly, which keeps the app's
    // tsconfig free of an ambient types entry that exists only for the test run.
    globals: false,
  },
});
