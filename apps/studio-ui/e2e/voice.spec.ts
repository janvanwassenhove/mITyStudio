import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { en, newSong, openSong, stored } from './helpers'

/** Four seconds of something voice-like for Chrome's stand-in microphone. */
function voiceFile() {
  const rate = 48000, n = rate * 4
  const wav = Buffer.alloc(44 + n * 2)
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + n * 2, 4); wav.write('WAVEfmt ', 8)
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22)
  wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate * 2, 28)
  wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34)
  wav.write('data', 36); wav.writeUInt32LE(n * 2, 40)
  for (let i = 0; i < n; i++) {
    const t = i / rate
    const v = [1, 0.6, 0.4, 0.2].reduce((s, a, k) => s + a * Math.sin(2 * Math.PI * 180 * (k + 1) * t), 0)
    wav.writeInt16LE(Math.round(v * 6000), 44 + i * 2)
  }
  const path = join(mkdtempSync(join(tmpdir(), 'mity-voice-')), 'voice.wav')
  writeFileSync(path, wav)
  return path
}
test.use({
  permissions: ['microphone'],
  launchOptions: { args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream',
    `--use-file-for-fake-audio-capture=${voiceFile()}`] },
})

const working = (page: Page, now: object) => page.route('**/api/voice/singer/progress', (r) => r.fulfill({ json: {
  active: true, value: 0.4, kind: 'sing', name: 'My song', share: 0.4, elapsed: 65, left: 190, ...now } }))
const singer = (page: Page, more: object) => page.route('**/api/voice/singer/status*', (r) => r.fulfill({ json: {
  installed: false, supported: true, installing: false, step: '', progress: 0, error: '', needed_gb: 25.5,
  min_vram_gb: 7.5, card: { name: 'Test card', vram_gb: 8 }, rendering: { active: false, stage: '', value: 0 }, ...more } }))

// a request may still be on its way when a test is done: that is no failure
test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }))

test('a voice is made by reading one text, only with consent', async ({ page, request }) => {
  await singer(page, {})
  await page.goto('/voices?lang=en')
  await page.getByRole('button', { name: en.voices.newVoice }).click()
  const dialog = page.locator('dialog')
  const next = dialog.getByRole('button', { name: en.common.continue })
  await dialog.locator('input').first().fill('Test singer')
  await expect(next).toBeDisabled()
  await dialog.getByRole('checkbox').check()
  await next.click()
  const make = dialog.getByRole('button', { name: en.wizard.createProfile })
  await expect(make).toBeDisabled()
  await dialog.getByRole('button', { name: en.wizard.record }).click()
  await page.waitForTimeout(3000)
  await dialog.getByRole('button', { name: new RegExp(en.common.stop) }).click()
  // three seconds: usable, with the advice to read everything
  await expect(dialog.getByText(en.wizard.qa.too_short)).toBeVisible()
  await make.click()
  await expect(dialog.getByRole('heading', { name: /Test singer/ })).toBeVisible()
  await expect(dialog.getByRole('button', { name: en.singer.install })).toBeVisible()
  const profiles = await (await request.get('/api/voice/profiles')).json()
  const made = profiles.find((p: { name: string }) => p.name === 'Test singer')
  expect(made.consent_confirmed).toBe(true)
  expect(made.consent_notes).toContain('Test singer')
  expect(made.source_recording_ids).toHaveLength(1)
})

test('a recording that cannot be read asks for a new one', async ({ page }) => {
  await singer(page, {})
  await page.route('**/api/voice/recordings/*/qa', (r) => r.fulfill({ json: {
    verdict: 'fail', issues: [], tips: [], issue_codes: ['unreadable'] } }))
  await page.goto('/voices?lang=en')
  await page.getByRole('button', { name: en.voices.newVoice }).click()
  const dialog = page.locator('dialog')
  await dialog.locator('input').first().fill('Unreadable')
  await dialog.getByRole('checkbox').check()
  await dialog.getByRole('button', { name: en.common.continue }).click()
  await dialog.getByRole('button', { name: en.wizard.record }).click()
  await page.waitForTimeout(1000)
  await dialog.getByRole('button', { name: new RegExp(en.common.stop) }).click()
  await expect(dialog.getByText(en.wizard.qa.unreadable)).toBeVisible()
  await expect(dialog.getByText(en.wizard.qa.too_short)).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: en.wizard.createProfile })).toBeDisabled()
})

test('installing shows what it takes, how far it is and what went wrong', async ({ page }) => {
  await singer(page, {})
  await page.goto('/voices?lang=en')
  await expect(page.getByText('26 GB')).toBeVisible()
  await singer(page, { installing: true, step: 'packages', progress: 0.7 })
  await page.reload()
  await expect(page.getByText(en.singer.step.packages)).toBeVisible()
  await expect(page.getByRole('progressbar')).toBeVisible()
  await singer(page, { error: 'not enough disk space' })
  await page.reload()
  await expect(page.getByText(/not enough disk space/)).toBeVisible()
  await singer(page, { supported: false, card: { name: '', vram_gb: 0 } })
  await page.reload()
  await expect(page.getByText(new RegExp(en.singer.noCardFound))).toBeVisible()
  await expect(page.getByRole('button', { name: en.singer.install })).toHaveCount(0)
})

test('a demo voice can be chosen for a song', async ({ page, request }) => {
  const id = await newSong(request, 'Demo voice')
  await request.post(`/api/projects/${id}/tracks/quick-add`, { data: { track_type: 'lead_vocal', lyrics: ['sing a little song'] } })
  await singer(page, { installed: true })
  await openSong(page, id)
  await page.locator('.track-label').last().getByRole('button', { name: en.timeline.instrumentFx }).click()
  await page.getByRole('combobox', { name: en.inspector.singingVoice }).selectOption('demo:male')
  await expect.poll(async () => (await stored(request, id)).tracks.at(-1).demo_voice).toBe('male')
})

test('the band plays while the voice is still being sung', async ({ page, request }) => {
  const id = await newSong(request, 'Singing along')
  await singer(page, { installed: true })
  await working(page, { stage: 'sing' })
  const idle = { changed: false, vocals_pending: false, warnings: [], errors: [] }
  await page.route('**/render/auto?vocals=false', (r) => r.fulfill({ json: { ...idle, vocals_pending: true } }))
  let sung: (() => void) | undefined
  await page.route('**/render/auto?vocals=true', async (r) => {
    await new Promise<void>((ok) => { sung = ok })
    await r.fulfill({ json: { ...idle, warnings: ['Lead: words missing in: ik zing een lied'] } })
  })
  await openSong(page, id)
  await page.locator('.transport .play').click()
  const bar = page.getByRole('progressbar', { name: en.singer.progress })
  await expect(bar).toHaveJSProperty('value', 40)
  await expect(page.getByText(en.singer.stage.sing)).toBeVisible()
  await expect(page.getByText('40% · about 3 min to go')).toBeVisible()
  await expect(page.getByRole('button', { name: en.transport.pause })).toBeEnabled()
  await expect.poll(() => !!sung).toBe(true)              // the song asked for it
  sung!()
  await expect(page.getByRole('status').filter({ hasText: en.transport.wordsMissing.replace('{lines}', 'ik zing een lied') })).toBeVisible()
})

test('singing can be stopped, and starts again only when asked', async ({ page, request }) => {
  const id = await newSong(request, 'Enough for now')
  await singer(page, { installed: true })
  await working(page, { stage: 'sing' })
  const idle = { changed: false, vocals_pending: true, stopped: false, warnings: [], errors: [] }
  await page.route('**/render/auto?vocals=false', (r) => r.fulfill({ json: idle }))
  let asked = 0
  let end = () => {}
  await page.route('**/render/auto?vocals=true', async (r) => {
    asked++
    await new Promise<void>((ok) => { end = ok })
    await r.fulfill({ json: { ...idle, stopped: true } })
  })
  await page.route('**/voice/singer/stop', async (r) => { end(); await r.fulfill({ json: { stopped: true } }) })
  await openSong(page, id)
  await page.locator('.transport .play').click()
  await page.getByRole('button', { name: en.transport.stopSinging }).click()
  const now = page.getByRole('button', { name: en.transport.singNow })
  await expect(now).toBeVisible()
  await page.locator('.transport .play').click()                     // pause
  await page.locator('.transport .play').click()
  await expect(page.getByRole('button', { name: en.transport.pause })).toBeEnabled()
  await page.waitForTimeout(500)
  expect(asked).toBe(1)
  await now.click()
  await expect.poll(() => asked).toBe(2)
  await expect(page.getByRole('button', { name: en.transport.stopSinging })).toBeVisible()
  end()
})

test('a line can be sung again, and undo brings the earlier one back', async ({ page, request }) => {
  const id = await newSong(request, 'Once more')
  await request.post(`/api/projects/${id}/tracks/quick-add`, { data: { track_type: 'lead_vocal', lyrics: ['sing a little song', 'and another one'] } })
  const [first, second] = (await stored(request, id)).lyrics.lines
  await singer(page, { installed: true })
  let sung = 0
  await page.route('**/render/auto?vocals=true', async (r) => {
    sung++
    await r.fulfill({ json: { changed: false, vocals_pending: false, stopped: false, warnings: [], errors: [] } })
  })
  await page.route('**/playback-manifest', async (r) => {
    const response = await r.fetch()
    const m = await response.json()
    m.lyrics_alignment = [{ line_id: second.id, text: second.text, start_time: 1, end_time: 3, words: [] }]
    await r.fulfill({ response, json: m })
  })
  await openSong(page, id)
  await page.getByRole('tab', { name: en.studio.lyrics }).click()
  // only a line that was sung can be sung again
  await expect(page.locator('.sheet-row .again')).toHaveCount(1)
  await page.getByRole('button', { name: en.lyrics.again.replace('{line}', second.text) }).click()
  await expect(page.getByText(en.lyrics.againBusy)).toBeVisible()
  await expect.poll(() => sung).toBe(1)
  const takes = async () => (await stored(request, id)).lyrics.lines.map((l: { take: number }) => l.take)
  expect(await takes()).toEqual([0, 1])
  expect(first.take).toBe(0)
  await page.getByRole('button', { name: en.transport.undo }).click()
  await expect.poll(takes).toEqual([0, 0])
})

test('another version of a line can be heard and chosen', async ({ page, request }) => {
  const id = await newSong(request, 'Which one')
  await request.post(`/api/projects/${id}/tracks/quick-add`, { data: { track_type: 'lead_vocal', lyrics: ['sing a little song'] } })
  const [line] = (await stored(request, id)).lyrics.lines
  await singer(page, { installed: true })
  await page.route('**/render/auto?vocals=true', (r) => r.fulfill({
    json: { changed: false, vocals_pending: false, stopped: false, warnings: [], errors: [] } }))
  await page.route('**/playback-manifest', async (r) => {
    const response = await r.fetch()
    const m = await response.json()
    m.lyrics_alignment = [{ line_id: line.id, text: line.text, start_time: 1, end_time: 3, words: [] }]
    await r.fulfill({ response, json: m })
  })
  await page.route(`**/lines/${line.id}/versions`, (r) => r.fulfill({ json: [
    { take: 0, pick: 0, current: true }, { take: 0, pick: 1, current: false }] }))
  let heard = ''
  await page.route('**/versions/*/*/audio', (r) => { heard = r.request().url(); return r.fulfill({ status: 404 }) })
  let chosen: unknown
  await page.route(`**/lines/${line.id}/version`, (r) => { chosen = r.request().postDataJSON(); return r.fulfill({ json: { ok: true } }) })
  await openSong(page, id)
  await page.getByRole('tab', { name: en.studio.lyrics }).click()
  await page.getByRole('button', { name: en.lyrics.versions.replace('{line}', line.text) }).click()
  await page.getByRole('button', { name: en.lyrics.hearVersion.replace('{n}', '2') }).click()
  await expect.poll(() => heard).toContain('/versions/0/1/audio')
  await page.getByRole('button', { name: en.lyrics.useVersion.replace('{n}', '2') }).click()
  await expect(page.getByText(en.lyrics.versionChosen)).toBeVisible()
  expect(chosen).toEqual({ take: 0, pick: 1 })
  await expect(page.locator('.version').nth(1)).toContainText(en.lyrics.versionNow)
})

test('style, sound and autotune of a voice are stored', async ({ page, request }) => {
  const id = await newSong(request, 'Punk it up')
  await request.post(`/api/projects/${id}/tracks/quick-add`, { data: { track_type: 'lead_vocal', lyrics: ['sing a little song'] } })
  await singer(page, { installed: true })
  await openSong(page, id)
  const voice = async () => (await stored(request, id)).tracks
    .find((x: { track_type: string }) => x.track_type === 'lead_vocal')
  await page.locator('.track-label').last().getByRole('button', { name: en.timeline.instrumentFx }).click()
  await page.getByLabel(en.inspector.vocalStyle).selectOption('punk')
  await expect.poll(async () => (await voice()).vocal_genre).toBe('punk')
  await page.getByLabel(en.vocal.sound).selectOption('hall')
  await expect.poll(async () => (await voice()).effects.effects.map((e: { effect_type: string }) => e.effect_type))
    .toEqual(['eq', 'deesser', 'compressor', 'reverb'])
  await page.getByLabel(en.vocal.autotune).first().fill('0.5')
  await expect.poll(async () => (await voice()).vocal_tune).toBe(0.5)
  await expect(page.getByText(en.vocal.tune.natural)).toBeVisible()
  // the effect turns the hard tuning on, and off again when it goes
  await page.getByLabel(en.vocal.sound).selectOption('autotune')
  await expect.poll(async () => (await voice()).vocal_tune).toBe(1)
  await page.getByLabel(en.vocal.sound).selectOption('')
  await expect.poll(async () => (await voice()).vocal_tune).toBe(0)
})

test('a new melody keeps the words', async ({ page, request }) => {
  const id = await newSong(request, 'Another tune')
  await request.post(`/api/projects/${id}/tracks/quick-add`, { data: { track_type: 'lead_vocal', lyrics: ['sing a little song for me tonight'] } })
  await singer(page, { installed: true })
  const tune = async () => {
    const s = await stored(request, id)
    return JSON.stringify([s.lyrics.lines.map((l: { text: string }) => l.text), s.tracks
      .find((x: { track_type: string }) => x.track_type === 'lead_vocal').clips
      .flatMap((c: { note_events: { midi_note: number, syllable: string }[] }) => c.note_events.map((n) => [n.syllable, n.midi_note]))])
  }
  const before = await tune()
  await openSong(page, id)
  await page.getByRole('tab', { name: en.studio.lyrics }).click()
  await page.getByRole('button', { name: en.lyrics.newTune }).click()
  await expect(page.getByText(en.lyrics.newTuneDone)).toBeVisible()
  expect(await tune()).not.toBe(before)
  expect(JSON.parse(await tune())[0]).toEqual(JSON.parse(before)[0])
})

test('a band takes the place of the separate instruments', async ({ page, request }) => {
  const id = await newSong(request, 'With a band')
  const song = await stored(request, id)
  const [drums] = song.tracks
  song.tracks.unshift({ ...drums, id: 'theband', name: 'Band', track_type: 'band', clips: [] })
  expect((await request.put(`/api/projects/${id}`, { data: song })).ok()).toBe(true)
  await singer(page, { installed: true })
  await working(page, { stage: 'band', kind: 'band' })
  const idle = { changed: false, vocals_pending: false, warnings: [], errors: [] }
  await page.route('**/render/auto?vocals=false', (r) => r.fulfill({ json: { ...idle, vocals_pending: true } }))
  let ready = false
  let finish: (() => void) | undefined
  await page.route('**/render/auto?vocals=true', async (r) => {
    await new Promise<void>((ok) => { finish = ok })
    ready = true
    await r.fulfill({ json: { ...idle, changed: true } })
  })
  await page.route('**/playback-manifest', async (r) => {
    const m = await (await r.fetch()).json()
    if (ready) m.stems.push({ track_id: 'theband', stem_type: 'band', path: 'x', asset_id: null, rendered_at: 'now' })
    await r.fulfill({ json: m })
  })
  await openSong(page, id)
  const parts = page.locator('.track-row.played')
  await expect(page.getByText(en.band.notYet)).toBeVisible()
  await page.locator('.transport .play').click()
  await expect(page.getByText(en.singer.stage.band)).toBeVisible()
  await expect(parts).toHaveCount(0)                       // the instruments sound until then
  await expect.poll(() => !!finish).toBe(true)
  finish!()
  await expect(parts).toHaveCount(2)
  await page.getByRole('button', { name: 'Mute Band' }).click()
  await expect(parts).toHaveCount(0)
  await page.getByRole('button', { name: 'Mute Band' }).click()
  await expect(parts).toHaveCount(2)

  await page.locator('.track-label').first().getByRole('button', { name: en.timeline.instrumentFx }).click()
  const words = page.getByRole('textbox', { name: en.band.words })
  await words.fill('small and warm')
  await words.blur()
  await expect.poll(async () => (await stored(request, id)).tracks[0].band_words).toBe('small and warm')
  await page.getByRole('button', { name: en.band.again, exact: true }).click()
  await expect.poll(async () => (await stored(request, id)).tracks[0].band_take).toBe(1)
  // one band is enough
  await page.getByRole('button', { name: en.timeline.addTrack }).click()
  await expect(page.getByText(en.addTrack.inst.drums.blurb)).toBeVisible()
  await expect(page.getByText(en.addTrack.inst.band.blurb)).toHaveCount(0)
})
