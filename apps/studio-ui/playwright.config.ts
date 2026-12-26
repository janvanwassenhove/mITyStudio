import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { defineConfig } from '@playwright/test'

// The real interface on the real backend, in an empty workspace of its own:
// never your songs, voices or API keys. Uses the installed Chrome.
const API = 8765, UI = 5273
process.env.MITY_E2E_ROOT ??= mkdtempSync(join(tmpdir(), 'mity-e2e-'))
const root = process.env.MITY_E2E_ROOT
const noKeys = Object.fromEntries(['OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'CLAUDE_API_KEY',
  'GEMINI_API_KEY', 'OPENROUTER_API_KEY', 'MITY_LLM_API_KEY'].map((k) => [k, '']))

export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  expect: { timeout: 15_000 },
  workers: 3,
  fullyParallel: true,
  retries: process.env.CI ? 1 : 0,
  reporter: 'list',
  use: {
    baseURL: `http://127.0.0.1:${UI}`, channel: 'chrome',
    viewport: { width: 1440, height: 900 }, screenshot: 'only-on-failure',
  },
  webServer: [{
    command: `${process.env.PYTHON ?? 'python'} -m uvicorn app.main:app --port ${API}`,
    cwd: '../studio-api', url: `http://127.0.0.1:${API}/api/health`, timeout: 90_000,
    env: { ...noKeys, MITY_ROOT: root, MITY_AUTH_DIR: join(root, 'auth') },
  }, {
    command: `npx vite --host 127.0.0.1 --port ${UI} --strictPort`,
    url: `http://127.0.0.1:${UI}`, env: { MITY_API_PORT: String(API) },
  }],
})
