# Run backend tests, frontend type check and the browser tests (needs Chrome)
$root = $PSScriptRoot
& "$root\apps\studio-api\.venv\Scripts\python" -m pytest "$root\apps\studio-api\tests" -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Push-Location "$root\apps\studio-ui"
npm run typecheck
if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
$env:PYTHON = "$root\apps\studio-api\.venv\Scripts\python"
npm test
Pop-Location
