// First-run environment bootstrap: bundled Python runtime → per-machine venv
// → core dependencies → audio tools (FluidSynth/ffmpeg) → seeded workspace.
// The heavy neural voice stack installs later, on demand (setup-voice), with
// a torch build matching the detected device (CUDA > MPS > CPU).
const { spawn, execFileSync } = require('child_process')
const path = require('path')
const fs = require('fs')
const https = require('https')
const crypto = require('crypto')

const WIN = process.platform === 'win32'

function run(cmd, args, opts = {}, onLine) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { ...opts, windowsHide: true })
    let tail = ''
    const eat = (buf) => {
      const s = buf.toString()
      tail = (tail + s).slice(-2000)
      s.split(/\r?\n/).forEach((l) => l.trim() && onLine && onLine(l.trim()))
    }
    child.stdout?.on('data', eat)
    child.stderr?.on('data', eat)
    child.on('error', reject)
    child.on('exit', (code) =>
      code === 0 ? resolve() : reject(new Error(`${cmd} exited ${code}\n${tail}`)),
    )
  })
}

function download(url, dest, onStatus) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { 'User-Agent': 'mITyStudio' } }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        return download(res.headers.location, dest, onStatus).then(resolve, reject)
      }
      if (res.statusCode !== 200) {
        return reject(new Error(`download failed ${res.statusCode}: ${url}`))
      }
      const total = Number(res.headers['content-length'] || 0)
      let got = 0
      const out = fs.createWriteStream(dest)
      res.on('data', (c) => {
        got += c.length
        if (total && onStatus) {
          onStatus(`Downloading ${path.basename(dest)} — ${Math.round((got / total) * 100)}%`)
        }
      })
      res.pipe(out)
      out.on('finish', () => out.close(resolve))
      out.on('error', reject)
    })
    req.on('error', reject)
  })
}

function detectDevice() {
  if (WIN || process.platform === 'linux') {
    try {
      execFileSync('nvidia-smi', ['-L'], { stdio: 'pipe', windowsHide: true })
      return 'cuda'
    } catch {
      /* no NVIDIA GPU */
    }
  }
  if (process.platform === 'darwin' && process.arch === 'arm64') return 'mps'
  return 'cpu'
}

function pythonExe(env) {
  return WIN
    ? path.join(env.venvDir, 'Scripts', 'python.exe')
    : path.join(env.venvDir, 'bin', 'python')
}

/**
 * A venv records an ABSOLUTE path to the Python it was built from. Moving the
 * app therefore breaks it permanently — and the installer moves it the moment
 * it switches between per-user (%LOCALAPPDATA%\Programs) and per-machine
 * (C:\Program Files). The venv itself looks perfectly healthy; the only
 * symptom is the launcher printing "No Python at ..." and the backend exiting
 * before it serves anything.
 *
 * So never trust the "already set up" marker on its own: check that the base
 * interpreter is still where pyvenv.cfg says. If it moved but the bundled
 * runtime is the same major.minor, rewrite the paths — that keeps the several
 * GB of installed packages. Only a genuine version change justifies rebuilding.
 *
 * Returns 'ok' | 'repaired' | 'rebuild'.
 */
function repairMovedVenv(env, onStatus) {
  const cfgPath = path.join(env.venvDir, 'pyvenv.cfg')
  if (!fs.existsSync(cfgPath)) return 'ok'        // nothing built yet
  let cfg
  try {
    cfg = fs.readFileSync(cfgPath, 'utf8')
  } catch {
    return 'rebuild'
  }
  const home = (cfg.match(/^home\s*=\s*(.+)$/m) || [])[1]
  if (!home) return 'rebuild'
  const exeName = WIN ? 'python.exe' : 'python3'
  if (fs.existsSync(path.join(home.trim(), exeName))) return 'ok'   // still there

  const bundledPython = WIN
    ? path.join(env.resourcesPath, 'python', 'python.exe')
    : path.join(env.resourcesPath, 'python', 'bin', 'python3')
  if (!fs.existsSync(bundledPython)) return 'rebuild'

  // site-packages are only portable within the same major.minor
  const want = (cfg.match(/^version\s*=\s*(\d+)\.(\d+)/m) || [])
  let have = ''
  try {
    have = require('child_process').execFileSync(bundledPython,
      ['-c', 'import sys;print("%d.%d" % sys.version_info[:2])'],
      { encoding: 'utf8', timeout: 20000 }).trim()
  } catch {
    return 'rebuild'
  }
  if (!want[1] || `${want[1]}.${want[2]}` !== have) return 'rebuild'

  const newHome = path.dirname(bundledPython)
  const rewritten = cfg
    .replace(/^home\s*=.*$/m, `home = ${newHome}`)
    .replace(/^executable\s*=.*$/m, `executable = ${bundledPython}`)
    .replace(/^command\s*=.*$/m,
      `command = ${bundledPython} -m venv ${env.venvDir}`)
  try {
    fs.writeFileSync(cfgPath, rewritten)
  } catch {
    return 'rebuild'
  }
  onStatus('Repairing the Python environment after the app moved…')
  return 'repaired'
}

/**
 * Install the core packages on first run, and again whenever an update ships a
 * different requirements-core.txt. The marker holds that file's hash; markers
 * from before this check hold a date, so those installs catch up once.
 * An update that cannot reach the internet still starts: the new features
 * report what is missing, and the next start tries again.
 */
async function ensureCorePackages(env, onStatus, runner = run) {
  const marker = path.join(env.venvDir, '.mity-core-ok')
  const requirements = path.join(env.backendDir, 'requirements-core.txt')
  const wanted = crypto.createHash('sha256')
    .update(fs.readFileSync(requirements, 'utf8').replace(/\r\n/g, '\n')).digest('hex')
  const firstRun = !fs.existsSync(marker)
  if (!firstRun && fs.readFileSync(marker, 'utf8').trim() === wanted) return 'ok'
  onStatus(firstRun
    ? 'Installing the audio engine (a few minutes, first run only)…'
    : 'Installing new components for this update…')
  try {
    await runner(env.python, ['-m', 'pip', 'install', '--no-input', '-r', requirements],
      {}, (l) => {
        if (/Collecting|Installing|Downloading/.test(l)) onStatus(l.slice(0, 70))
      })
  } catch (e) {
    if (firstRun) throw e
    console.log('[boot] could not update packages:', e.message)
    return 'failed'
  }
  fs.writeFileSync(marker, wanted)
  return 'installed'
}

async function ensureTools(env, onStatus) {
  const binDir = path.join(env.userData, 'bin')
  fs.mkdirSync(binDir, { recursive: true })
  const tools = {}

  // ffmpeg
  const ffName = WIN ? 'ffmpeg.exe' : 'ffmpeg'
  let ff = path.join(binDir, ffName)
  if (!fs.existsSync(ff)) {
    try {
      execFileSync(WIN ? 'where' : 'which', ['ffmpeg'], { stdio: 'pipe', windowsHide: true })
      ff = 'ffmpeg' // already on PATH
    } catch {
      if (WIN) {
        onStatus('Downloading ffmpeg…')
        const zip = path.join(binDir, 'ffmpeg.zip')
        await download(
          'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip',
          zip, onStatus)
        await run('powershell', ['-NoProfile', '-Command',
          `Expand-Archive -Force '${zip}' '${binDir}\\ffmpeg-x'; ` +
          `Copy-Item (Get-ChildItem '${binDir}\\ffmpeg-x' -Recurse -Filter ffmpeg.exe | Select-Object -First 1).FullName '${ff}'; ` +
          `Remove-Item -Recurse -Force '${binDir}\\ffmpeg-x','${zip}'`])
      } else {
        onStatus('⚠ ffmpeg not found — install it (brew install ffmpeg) for MP3 export')
        ff = null
      }
    }
  }
  if (ff && ff !== 'ffmpeg') tools.MITY_FFMPEG_PATH = ff

  // FluidSynth
  const fsName = WIN ? 'fluidsynth.exe' : 'fluidsynth'
  let fsyn = path.join(binDir, 'fluidsynth', 'bin', fsName)
  if (!fs.existsSync(fsyn)) {
    try {
      execFileSync(WIN ? 'where' : 'which', ['fluidsynth'], { stdio: 'pipe', windowsHide: true })
      fsyn = 'fluidsynth'
    } catch {
      if (WIN) {
        onStatus('Downloading FluidSynth…')
        const zip = path.join(binDir, 'fluidsynth.zip')
        await download(
          'https://github.com/FluidSynth/fluidsynth/releases/download/v2.4.3/fluidsynth-2.4.3-win10-x64.zip',
          zip, onStatus)
        await run('powershell', ['-NoProfile', '-Command',
          `Expand-Archive -Force '${zip}' '${binDir}\\fluidsynth'; Remove-Item -Force '${zip}'`])
      } else {
        onStatus('⚠ FluidSynth not found — install it (brew install fluidsynth) for instrument rendering')
        fsyn = null
      }
    }
  }
  if (fsyn && fsyn !== 'fluidsynth') tools.MITY_FLUIDSYNTH_PATH = fsyn
  return tools
}

function seedWorkspace(env, onStatus) {
  const dirs = ['scores', 'soundfonts', 'samples', 'voices/recordings',
    'voices/profiles', 'projects', 'stems', 'midi', 'exports', 'analysis-cache']
  for (const d of dirs) fs.mkdirSync(path.join(env.workspace, d), { recursive: true })
  // seed a General MIDI soundfont so every instrument has a sound on day one
  const seedDir = path.join(env.resourcesPath || '', 'seed')
  if (fs.existsSync(seedDir)) {
    for (const f of fs.readdirSync(path.join(seedDir, 'soundfonts'))) {
      const dest = path.join(env.workspace, 'soundfonts', f)
      if (!fs.existsSync(dest)) {
        onStatus(`Adding starter soundfont ${f}…`)
        fs.copyFileSync(path.join(seedDir, 'soundfonts', f), dest)
      }
    }
  }
}

async function ensureEnvironment(opts) {
  const env = {
    dev: opts.dev,
    repoRoot: opts.repoRoot,
    resourcesPath: opts.resourcesPath,
    userData: opts.userData,
    workspace: opts.workspace,
    device: detectDevice(),
  }
  const onStatus = opts.onStatus

  onStatus(env.device === 'cuda'
    ? 'GPU found — fast voice training available'
    : env.device === 'mps'
      ? 'Apple Silicon detected — voice features use MPS (unverified) / CPU'
      : 'No dedicated GPU detected — voice training will be slow (CPU); everything else is unaffected')

  if (env.dev) {
    // dev shell: reuse the repo's venv, tools from PATH, UI from studio-ui/dist
    env.venvDir = path.join(env.repoRoot, 'apps', 'studio-api', '.venv')
    env.backendDir = path.join(env.repoRoot, 'apps', 'studio-api')
    env.uiDist = path.join(env.repoRoot, 'apps', 'studio-ui', 'dist')
    env.tools = {}
    env.python = pythonExe(env)
    return env
  }

  env.backendDir = path.join(env.resourcesPath, 'backend')
  env.uiDist = path.join(env.resourcesPath, 'ui')
  env.venvDir = path.join(env.userData, 'venv')
  env.python = pythonExe(env)

  // the app may have been installed somewhere else since the venv was built
  if (repairMovedVenv(env, onStatus) === 'rebuild'
      && fs.existsSync(env.venvDir)) {
    onStatus('Python environment is unusable — rebuilding it…')
    fs.rmSync(env.venvDir, { recursive: true, force: true })
  }

  const marker = path.join(env.venvDir, '.mity-core-ok')
  if (!fs.existsSync(marker)) {
    const bundledPython = WIN
      ? path.join(env.resourcesPath, 'python', 'python.exe')
      : path.join(env.resourcesPath, 'python', 'bin', 'python3')
    if (!fs.existsSync(bundledPython)) {
      throw new Error(`bundled Python runtime missing at ${bundledPython}`)
    }
    onStatus('First run: creating the Python environment…')
    await run(bundledPython, ['-m', 'venv', env.venvDir], {}, onStatus)
  }
  await ensureCorePackages(env, onStatus)

  env.tools = await ensureTools(env, onStatus)
  seedWorkspace(env, onStatus)
  return env
}

module.exports = { ensureEnvironment, detectDevice, run, download, pythonExe,
                   repairMovedVenv, ensureCorePackages }
