// An update may need Python packages an existing install does not have.
const test = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { ensureCorePackages } = require('../electron/bootstrap.js')

function setup(marker) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mity-pk-'))
  const env = { venvDir: dir, backendDir: dir, python: 'python' }
  fs.writeFileSync(path.join(dir, 'requirements-core.txt'), 'a\n')
  if (marker) fs.writeFileSync(path.join(dir, '.mity-core-ok'), marker)
  return env
}
const quiet = () => {}

test('an older install catches up once, then again when requirements change', async () => {
  const env = setup('2026-07-12T10:00:00.000Z')
  let runs = 0
  const pip = async () => { runs++ }
  assert.equal(await ensureCorePackages(env, quiet, pip), 'installed')
  assert.equal(await ensureCorePackages(env, quiet, pip), 'ok')
  fs.writeFileSync(path.join(env.backendDir, 'requirements-core.txt'), 'a\r\n')
  assert.equal(await ensureCorePackages(env, quiet, pip), 'ok')
  fs.writeFileSync(path.join(env.backendDir, 'requirements-core.txt'), 'a\nb\n')
  assert.equal(await ensureCorePackages(env, quiet, pip), 'installed')
  assert.equal(runs, 2)
})

test('offline: an update still starts and retries, a first run reports it', async () => {
  const pip = async () => { throw new Error('offline') }
  const env = setup('old')
  assert.equal(await ensureCorePackages(env, quiet, pip), 'failed')
  assert.equal(fs.readFileSync(path.join(env.venvDir, '.mity-core-ok'), 'utf8'), 'old')
  await assert.rejects(ensureCorePackages(setup(''), quiet, pip), /offline/)
})
