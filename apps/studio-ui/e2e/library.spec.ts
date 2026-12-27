import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { en, newSong, openSong, stored } from './helpers'

/** Clicks on every beat: enough for the studio to call it a loop. */
function wav(seconds: number, pitch: number) {
  const rate = 22050, n = Math.round(rate * seconds)
  const out = Buffer.alloc(44 + n * 2)
  out.write('RIFF', 0); out.writeUInt32LE(36 + n * 2, 4); out.write('WAVEfmt ', 8)
  out.writeUInt32LE(16, 16); out.writeUInt16LE(1, 20); out.writeUInt16LE(1, 22)
  out.writeUInt32LE(rate, 24); out.writeUInt32LE(rate * 2, 28)
  out.writeUInt16LE(2, 32); out.writeUInt16LE(16, 34); out.write('data', 36); out.writeUInt32LE(n * 2, 40)
  for (let i = 0; i < n; i++) {
    const beat = (i / rate) % 0.5
    out.writeInt16LE(Math.round(20000 * Math.exp(-beat * 20) * Math.sin(2 * Math.PI * pitch * beat)), 44 + i * 2)
  }
  return out
}
const file = (name: string, seconds: number, pitch: number) =>
  ({ name, mimeType: 'audio/wav', buffer: wav(seconds, pitch) })
const row = (page: Page, name: string) => page.locator('.samples li').filter({ hasText: name })
const known = async (request: APIRequestContext, filename: string) =>
  ((await (await request.get('/api/assets/samples/browse')).json()) as { id: string; filename: string; bpm: number | null }[])
    .find((s) => s.filename === filename)
const toLibrary = (page: Page) => page.locator('.topnav a[href="/assets"]').click()

// a request may still be on its way when a test is done: that is no failure
test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }))

test('your own files are added, named, heard, and put in the song at its tempo', async ({ page, request }) => {
  const id = await newSong(request, 'With samples')
  await openSong(page, id)
  await toLibrary(page)
  await page.locator('input[type=file]').setInputFiles([
    file('Testpack_Quiet Drum Loop 126bpm.wav', 4 * 60 / 126 * 2, 90), file('Testpack_Fast Drum Loop 170bpm.wav', 4 * 60 / 170 * 2, 110),
    { name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('hello') }])
  await expect(page.getByRole('alert')).toContainText('notes.txt')
  await expect.poll(async () => (await known(request, 'Testpack_Quiet Drum Loop 126bpm.wav'))?.bpm).toBe(126)

  const good = row(page, 'Quiet Drum Loop'), fast = row(page, 'Fast Drum Loop')
  await expect(good).toContainText('126 BPM')
  await good.getByRole('button', { name: /^Play/ }).click()
  await expect(good.getByRole('button', { name: /^Stop/ })).toBeVisible()

  // only what fits the 120 BPM of the song
  await page.getByRole('button', { name: /Suits my song/ }).click()
  await expect(fast).toHaveCount(0)
  await good.getByRole('button', { name: /^Add/ }).click()
  await expect(page.getByText(/repeats through the whole song/)).toBeVisible()
  const song = await stored(request, id)
  const track = song.tracks.find((t: { track_type: string }) => t.track_type === 'sample')
  expect(track.clips[0]).toMatchObject({ loop: true, source_bpm: 126, start_beat: 0 })

  // on its track, the sample in use is there and another can take its place
  await page.getByRole('button', { name: /Back to With samples/ }).click()
  await page.locator('.track-label').last().getByRole('button', { name: en.timeline.instrumentFx }).click()
  await expect(row(page, 'Quiet Drum Loop')).toContainText(en.samples.inUse)
  await page.getByRole('button', { name: /Suits my song/ }).click()
  await row(page, 'Fast Drum Loop').getByRole('button', { name: /^Use/ }).click()
  const other = await known(request, 'Testpack_Fast Drum Loop 170bpm.wav')
  await expect.poll(async () => (await stored(request, id)).tracks.at(-1).clips[0].source_asset_id).toBe(other!.id)
})

test('an instrument is heard and starts a new track', async ({ page, request }) => {
  const id = await newSong(request, 'With an instrument')
  await openSong(page, id)
  await toLibrary(page)
  await page.getByRole('tab', { name: en.assets.tab.instrument }).click()
  await expect(page).toHaveURL(/tab=instrument/)
  await page.getByRole('searchbox').fill('synth brass')
  const brass = page.locator('.instruments li').first()
  await brass.getByRole('button', { name: /^Play/ }).click()
  await expect(brass.getByRole('button', { name: /^Stop/ })).toBeVisible()
  await brass.getByRole('button', { name: /^Add/ }).click()
  await expect(page.getByText(/New track Synth Brass/)).toBeVisible()
  const made = (await stored(request, id)).tracks.at(-1)
  expect(made).toMatchObject({ name: 'Synth Brass', track_type: 'brass' })
  expect(made.instrument_config.synth_patch).toBeTruthy()
  expect(made.clips.length).toBeGreaterThan(0)
})

test('a voice is made from a file, renamed, and given the song', async ({ page, request }) => {
  const name = `Robin ${Date.now() % 1e6}`, second = name.replace('Robin', 'Sam')
  const id = await newSong(request, 'Who sings')
  expect((await request.post(`/api/projects/${id}/tracks/quick-add`, {
    data: { track_type: 'lead_vocal', lyrics: ['la la la'], demo_voice: 'male' } })).ok()).toBeTruthy()
  await openSong(page, id)
  await page.locator('.topnav a[href="/voices"]').click()
  await expect(page.locator('.card').filter({ hasText: en.voices.demo.male })).toContainText(en.voices.singsHere)

  await page.getByRole('button', { name: en.voices.newVoice }).click()
  const dialog = page.locator('dialog')
  await dialog.locator('input').first().fill(name)
  await dialog.getByRole('checkbox').check()
  await dialog.getByRole('button', { name: en.common.continue }).click()
  await dialog.getByRole('tab', { name: en.wizard.way.file }).click()
  await dialog.locator('input[type=file]').setInputFiles(file('spoken words.wav', 13, 200))
  await dialog.getByRole('button', { name: en.wizard.createProfile }).click()
  await expect(dialog.getByRole('heading', { name: new RegExp(name) })).toBeVisible()
  await page.keyboard.press('Escape')

  await page.getByRole('button', { name: `More for ${name}` }).click()
  await page.getByRole('menuitem', { name: en.ctx.rename }).click()
  await page.getByRole('textbox', { name: en.voices.profileName }).fill(second)
  await page.keyboard.press('Enter')
  const card = page.locator('.card').filter({ hasText: second })
  await card.getByRole('button', { name: en.voices.giveSong }).click()
  await expect(card).toContainText(en.voices.singsHere)
  const voices = await (await request.get('/api/voice/profiles')).json()
  const robin = voices.find((v: { name: string }) => v.name === second)
  await expect.poll(async () => (await stored(request, id)).tracks.at(-1).voice_profile_id).toBe(robin.id)
})

test('a recording without a voice can be removed, after a question', async ({ page, request }) => {
  const f = file('left over.wav', 2, 200)
  expect((await request.post('/api/voice/recordings/upload', { multipart: { file: f } })).ok()).toBeTruthy()
  await page.goto('/voices?lang=en')
  await page.locator('.loose summary').click()
  await page.getByRole('button', { name: /Delete the recording left over/ }).click()
  await page.locator('dialog').getByRole('button', { name: en.common.delete }).click()
  await expect(page.locator('.loose li').filter({ hasText: 'left over' })).toHaveCount(0)
})

test('settings show one subject at a time, with how things stand beside it', async ({ page }) => {
  await page.goto('/settings?lang=en#checks')
  const menu = page.getByRole('navigation', { name: en.nav.settings, exact: true })
  await expect(page.getByRole('heading', { name: en.checks.title })).toBeVisible()
  await expect(page.locator('main section')).not.toHaveCount(0)
  await expect(page.getByRole('radio')).toHaveCount(0)
  await menu.getByRole('link', { name: new RegExp(en.settings.nav.ai) }).click()
  await expect(page).toHaveURL(/#ai$/)
  await expect(page.getByRole('radio').first()).toBeVisible()
  await menu.getByRole('link', { name: new RegExp(en.settings.nav.display) }).click()
  await page.getByRole('combobox', { name: en.nav.language }).selectOption('nl')
  await expect(page.getByRole('link', { name: /Taal en kleuren/ })).toContainText('Nederlands')
})

test('an AI that works hides the others until you ask', async ({ page }) => {
  await page.route('**/api/settings/llm', async (r) => {
    const response = await r.fetch()
    await r.fulfill({ response, json: { ...await response.json(), provider: 'openai', model: 'some-model' } })
  })
  await page.route('**/api/settings/ai-status', (r) => r.fulfill({ json: {
    chat: { provider: 'openai', name: 'OpenAI', model: 'some-model', billing: 'api', ready: true, problem: '' },
    photo: { name: 'OpenAI', billing: 'api', ready: true, problem: '' } } }))
  await page.goto('/settings?lang=en')
  await expect(page.locator('.setup')).toBeVisible()
  await expect(page.getByRole('radio')).toHaveCount(0)
  await page.getByRole('button', { name: en.settings.chooseOther }).click()
  await expect(page.getByRole('radio')).not.toHaveCount(0)
})
