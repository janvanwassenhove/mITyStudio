// Guards the venv self-repair in electron/bootstrap.js.
//
// The bug this pins: a venv stores an ABSOLUTE path to the Python it was built
// from, so the moment the installer switches between per-user
// (%LOCALAPPDATA%\Programs) and per-machine (C:\Program Files), the base
// interpreter disappears. Nothing looks wrong — the venv is still there and
// the marker file still says "set up" — but the launcher prints
// "No Python at ..." and the backend exits before serving anything, which the
// app can only report as "backend exited early".
//
// Run with: npm test   (node's built-in runner, no dependencies)
const test = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { execFileSync } = require('node:child_process')

const { repairMovedVenv } = require('../electron/bootstrap.js')

const WIN = process.platform === 'win32'
const EXE = WIN ? 'python.exe' : 'python3'

/**
 * Build a throwaway resources/ dir whose `python/` really runs, by linking to
 * a Python already on this machine. A bare copy of python.exe would not run on
 * Windows (it needs its DLLs), so link the whole directory.
 *
 * Every candidate is EXECUTED before being accepted: on Windows `where python3`
 * cheerfully returns the Microsoft Store alias stub under WindowsApps, which is
 * not an interpreter — believing it is what made this suite silently skip.
 * Returns null when nothing usable is found, so the suite skips honestly rather
 * than failing for an unrelated reason.
 */
function fakeResources(tmp) {
  const names = WIN ? ['python', 'python3', 'py'] : ['python3', 'python']
  const candidates = []
  for (const n of names) {
    try {
      const out = execFileSync(WIN ? 'where' : 'which', [n], { encoding: 'utf8' })
      for (const line of out.trim().split(/\r?\n/)) {
        const c = line.trim()
        if (c && !/WindowsApps/i.test(c)) candidates.push(c)
      }
    } catch { /* not on PATH */ }
  }
  for (const real of candidates) {
    if (!fs.existsSync(real)) continue
    try {
      execFileSync(real, ['-c', 'print(1)'], { encoding: 'utf8', timeout: 20000 })
    } catch { continue }                       // not a working interpreter
    const resources = path.join(tmp, 'res-' + path.basename(path.dirname(real)))
    try {
      fs.mkdirSync(resources, { recursive: true })
      const target = WIN ? path.dirname(real)
        : path.dirname(path.dirname(real))     // bin/python3 -> prefix
      fs.symlinkSync(target, path.join(resources, 'python'), 'junction')
    } catch { continue }                       // already tried / cannot link
    const linked = WIN ? path.join(resources, 'python', EXE)
      : path.join(resources, 'python', 'bin', EXE)
    if (fs.existsSync(linked)) return resources
  }
  return null
}

function pyMinor(resources) {
  const exe = WIN ? path.join(resources, 'python', EXE)
    : path.join(resources, 'python', 'bin', EXE)
  return execFileSync(exe,
    ['-c', 'import sys;print("%d.%d" % sys.version_info[:2])'],
    { encoding: 'utf8' }).trim()
}

function setup() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'mity-venv-'))
  const resources = fakeResources(tmp)
  if (!resources) {
    fs.rmSync(tmp, { recursive: true, force: true })
    return null
  }
  const venvDir = path.join(tmp, 'venv')
  fs.mkdirSync(venvDir, { recursive: true })
  return {
    tmp, venvDir, resources,
    env: { venvDir, resourcesPath: resources },
    cfg: path.join(venvDir, 'pyvenv.cfg'),
  }
}

function writeCfg(ctx, home, version) {
  fs.writeFileSync(ctx.cfg, [
    'home = ' + home,
    'include-system-site-packages = false',
    'version = ' + version,
    'executable = ' + path.join(home, EXE),
    'command = ' + path.join(home, EXE) + ' -m venv ' + ctx.venvDir,
    '',
  ].join('\n'))
}

const GONE = WIN
  ? String.raw`C:\Users\someone\AppData\Local\Programs\mITyStudio\resources\python`
  : '/opt/gone/mITyStudio/resources/python'

test('venv self-repair', async (t) => {
  const ctx = setup()
  if (!ctx) {
    t.skip('no usable Python on this machine to link against')
    return
  }
  t.after(() => fs.rmSync(ctx.tmp, { recursive: true, force: true }))
  const good = pyMinor(ctx.resources) + '.0'
  const livePython = WIN ? path.join(ctx.resources, 'python')
    : path.join(ctx.resources, 'python', 'bin')

  await t.test('repairs a venv whose base Python moved away', () => {
    writeCfg(ctx, GONE, good)
    assert.equal(repairMovedVenv(ctx.env, () => {}), 'repaired')
    const after = fs.readFileSync(ctx.cfg, 'utf8')
    const home = (after.match(/^home\s*=\s*(.+)$/m) || [])[1].trim()
    assert.ok(fs.existsSync(path.join(home, EXE)),
      'rewritten home must contain a real interpreter, got ' + home)
    assert.match(after, /^executable\s*=/m)
  })

  await t.test('is idempotent', () => {
    assert.equal(repairMovedVenv(ctx.env, () => {}), 'ok')
  })

  await t.test('tells the user what is happening', () => {
    writeCfg(ctx, GONE, good)
    const msgs = []
    repairMovedVenv(ctx.env, (m) => msgs.push(m))
    assert.equal(msgs.length, 1)
    assert.match(msgs[0], /repair/i)
  })

  await t.test('demands a rebuild on an incompatible Python version', () => {
    // site-packages are only portable within the same major.minor — silently
    // repointing would hand the user a venv full of unimportable packages
    writeCfg(ctx, GONE, '2.7.0')
    assert.equal(repairMovedVenv(ctx.env, () => {}), 'rebuild')
  })

  await t.test('leaves a healthy venv completely untouched', () => {
    writeCfg(ctx, livePython, good)
    const before = fs.readFileSync(ctx.cfg, 'utf8')
    assert.equal(repairMovedVenv(ctx.env, () => {}), 'ok')
    assert.equal(fs.readFileSync(ctx.cfg, 'utf8'), before)
  })

  await t.test('does nothing before the first run', () => {
    fs.rmSync(ctx.cfg)
    assert.equal(repairMovedVenv(ctx.env, () => {}), 'ok')
  })

  await t.test('asks for a rebuild on a corrupt config instead of throwing', () => {
    fs.writeFileSync(ctx.cfg, 'garbage with no home key\n')
    assert.equal(repairMovedVenv(ctx.env, () => {}), 'rebuild')
  })
})
