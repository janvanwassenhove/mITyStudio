import { expect, test } from '@playwright/test'
import { en, newSong, openSong, stored } from './helpers'

// a request may still be on its way when a test is done: that is no failure
test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }))

test('from an idea to a song', async ({ page }) => {
  test.setTimeout(180_000)
  await page.goto('/?lang=en')
  await page.locator('#wish').fill('calm jazz with piano')
  await page.locator('button.big').click()
  // tracks appear while it is being made, and cannot be edited yet
  await expect(page.locator('.gen.running')).toBeVisible()
  await expect(page.locator('.track-label').first()).toBeVisible({ timeout: 60_000 })
  if (await page.locator('.gen.running').isVisible()) {
    await expect(page.locator('.timeline')).toHaveAttribute('inert')
    await page.reload()          // a reloaded page follows the same job
  }
  await expect(page.locator('[inert]')).toHaveCount(0, { timeout: 150_000 })
})

test('chat says which AI answers and changes the song', async ({ page, request }) => {
  const id = await newSong(request, 'Chat')
  await openSong(page, id)
  await expect(page.locator('.rightbar')).toContainText(en.ai.none)
  await page.locator('.rightbar textarea').fill('set tempo to 135 bpm')
  await page.locator('.rightbar').getByRole('button', { name: en.chat.send, exact: true }).click()
  await expect(page.locator('.bpm-num')).toHaveText('135')
  expect((await stored(request, id)).bpm).toBe(135)
  await page.getByRole('button', { name: en.transport.undo }).click()
  await expect(page.locator('.bpm-num')).toHaveText('120')
})

test('a photo of a score becomes a song and says what is in doubt', async ({ page, request }) => {
  const id = await newSong(request, 'Paper Boats')
  let done = false
  await page.route('**/api/settings/ai-status', (r) => r.fulfill({ json: {
    chat: { name: '', billing: 'none', ready: true, problem: '' },
    photo: { name: 'ChatGPT', billing: 'plan', ready: true, problem: '' } } }))
  await page.route('**/api/scores/*/progress', (r) => r.fulfill({ json: { stage: 'reading', page: 1, pages: 2, value: 0.3 } }))
  await page.route('**/api/scores/*/import', async (r) => {
    while (!done) await new Promise((ok) => setTimeout(ok, 50))
    await r.fulfill({ json: { project_id: id, warnings: ['check these bars against the paper: 4'] } })
  })
  await page.goto('/?lang=en')
  await expect(page.getByText(en.score.via.plan.replace('{name}', 'ChatGPT'))).toBeVisible()
  await page.locator('input[accept*=".pdf"]').setInputFiles(
    { name: 'sheet.png', mimeType: 'image/png', buffer: Buffer.from('not a real picture') })
  await expect(page.getByRole('status').filter({ hasText: 'ChatGPT is reading page 1 of 2' })).toBeVisible()
  const bar = page.getByRole('progressbar', { name: en.score.progress.replace('{name}', 'sheet') })
  await expect(bar).toHaveJSProperty('value', 30)
  // it goes on, and stays in sight, on another screen
  await page.locator('.topnav a[href="/voices"]').click()
  await expect(page.getByRole('heading', { name: en.voices.profiles, level: 1 })).toBeVisible()
  await expect(bar).toBeVisible()
  done = true
  await page.getByRole('button', { name: en.assets.openInStudio }).click()
  await expect(page.getByText('check these bars against the paper: 4')).toBeVisible()
})

test('dragging the tempo is saved', async ({ page, request }) => {
  const id = await newSong(request, 'Drag')
  await openSong(page, id)
  const box = (await page.locator('.bpm-val').boundingBox())!
  await page.mouse.move(box.x + 10, box.y + 10)
  await page.mouse.down()
  await page.mouse.move(box.x + 50, box.y + 10, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => (await stored(request, id)).bpm).toBe(130)
})

test('leaving right after a change keeps the change', async ({ page, request }) => {
  const id = await newSong(request, 'Leave')
  await openSong(page, id)
  await page.route(`**/api/projects/${id}`, async (r) => {
    if (r.request().method() === 'PUT') await new Promise((f) => setTimeout(f, 800))
    await r.continue()
  })
  await page.getByRole('button', { name: en.transport.bpmUp }).click()
  await page.locator('.back').click()
  await expect(page.locator('#wish')).toBeVisible()
  await page.waitForTimeout(1500)
  await expect(page.locator('#wish')).toBeVisible()      // not thrown back in
  expect((await stored(request, id)).bpm).toBe(121)
})

test('a change that could not be saved survives until the backend is back', async ({ page, request }) => {
  const id = await newSong(request, 'Offline')
  await openSong(page, id)
  let down = true
  await page.route('**/api/**', (r) => (down ? r.abort() : r.continue()))
  await page.getByRole('button', { name: en.transport.bpmUp }).click()
  await expect(page.locator('.save-err')).toContainText(en.studio.saveFailed)
  await page.locator('.back').click()                     // may not lose it
  await expect(page.locator('.save-err')).toBeVisible()
  await page.waitForTimeout(8500)                         // health check notices
  down = false
  await expect(page.locator('.save-err')).toHaveCount(0, { timeout: 20_000 })
  await expect(page.locator('.bpm-num')).toHaveText('121')
  expect((await stored(request, id)).bpm).toBe(121)
})

test('clips move with the arrow keys, also when held', async ({ page, request }) => {
  const id = await newSong(request, 'Keys')
  await openSong(page, id)
  const first = async () => (await stored(request, id)).tracks[0].clips[0].start_beat
  const start = await first()
  await page.locator('.clip').first().focus()
  for (let i = 0; i < 12; i++) await page.keyboard.press('ArrowRight')
  await expect.poll(first).toBe(start + 12)
  await page.waitForTimeout(800)
  expect(await first()).toBe(start + 12)
  await page.keyboard.press('Control+z')                  // one step back, not twelve
  await expect.poll(first).toBe(start)
})

test('tools open and close with the keyboard', async ({ page, request }) => {
  await openSong(page, await newSong(request, 'Tabs'))
  const tabs = page.locator('.tools [role=tab]')
  await tabs.first().focus()
  await page.keyboard.press('ArrowRight')
  await expect(tabs.nth(1)).toHaveAttribute('aria-selected', 'true')
  await expect(tabs.nth(1)).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(tabs.nth(1)).toHaveAttribute('aria-selected', 'false')
})

test('effects can be added and set', async ({ page, request }) => {
  const id = await newSong(request, 'Effects')
  await openSong(page, id)
  await page.locator('.track-label').first().getByRole('button', { name: en.timeline.instrumentFx }).click()
  await page.getByRole('button', { name: '+ ' + en.common.add }).click()
  await page.locator('.param input[type=range]').first().press('End')
  await expect.poll(async () => (await stored(request, id)).tracks[0].effects.effects[0]?.params.gain_db
    ?? (await stored(request, id)).tracks[0].effects.effects[0]?.params.mix).toBeGreaterThanOrEqual(1)
})

test('export gives a file', async ({ page, request }) => {
  test.setTimeout(150_000)
  await openSong(page, await newSong(request, 'Export'))
  await page.locator('.transport .primary').last().click()
  await page.locator('dialog input[value=wav]').check()
  const file = page.waitForEvent('download', { timeout: 120_000 })
  await page.locator('dialog .main').click()
  expect((await file).suggestedFilename()).toMatch(/\.wav$/)
})

test('rename and delete a song', async ({ page, request }) => {
  await newSong(request, 'Old name')
  await page.goto('/?lang=en')
  const card = (name: string) => page.locator('.songs li', { hasText: name })
  await card('Old name').locator('.icon-btn').click()
  await page.getByRole('menuitem').first().click()
  await page.keyboard.press('Control+a')
  await page.keyboard.type('New name')
  await page.keyboard.press('Enter')
  await expect(card('New name')).toBeVisible()
  await card('New name').locator('.icon-btn').click()
  await page.getByRole('menuitem').last().click()
  await page.locator('dialog').getByRole('button', { name: en.common.delete, exact: true }).click()
  await expect(card('New name')).toHaveCount(0)
})

test('Escape does not throw away the voice wizard', async ({ page }) => {
  await page.goto('/voices?lang=en')
  await page.locator('main button.primary').first().click()
  await expect(page.locator('dialog')).toBeVisible()
  for (let i = 0; i < 3; i++) await page.keyboard.press('Escape')
  await expect(page.locator('dialog')).toBeVisible()
  await page.locator('dialog header .icon-btn').click()
  await expect(page.locator('dialog')).toHaveCount(0)
})

test('drums and notes can be written with the keyboard', async ({ page, request }) => {
  const id = await newSong(request, 'Keyboard notes')
  await openSong(page, id)
  const notes = async (track: number) => (await stored(request, id)).tracks[track].clips[0].note_events
  await page.locator('.clip').first().focus()
  await page.keyboard.press('Enter')
  const drums = (await notes(0)).length
  await page.locator('.grid-scroll').focus()
  await page.keyboard.press('ArrowDown')      // to the ride, which the starter beat leaves free
  await page.keyboard.press('Enter')
  await expect.poll(async () => (await notes(0)).length).toBe(drums + 1)
  await expect(page.locator('.grid-scroll [role=status]')).toContainText('Ride')

  const clipId = (await stored(request, id)).tracks[1].clips[0].id
  const before = (await notes(1)).length
  await page.locator('.clip:not(.x)').nth((await stored(request, id)).tracks[0].clips.length).focus()
  await page.keyboard.press('Enter')
  await page.locator('.proll').waitFor()
  await page.locator('.grid-scroll').focus()
  await page.keyboard.press('ArrowRight')     // first note
  await page.keyboard.press('Enter')
  await expect.poll(async () => (await notes(1)).length).toBe(before + 1)
  await page.keyboard.press('Delete')         // the note, not the clip
  await expect.poll(async () => (await notes(1)).length).toBe(before)
  expect((await stored(request, id)).tracks[1].clips[0].id).toBe(clipId)
})

test('a changed effect is heard while the song plays', async ({ page, request }) => {
  const id = await newSong(request, 'Hear the room')
  const track = (await stored(request, id)).tracks[0]
  const asked: string[] = []
  page.on('request', (r) => { if (r.url().includes(`/stems/${track.id}/file`)) asked.push(r.url()) })
  await openSong(page, id)
  await page.locator('.transport .play').click()
  await expect.poll(() => asked.length, { timeout: 20_000 }).toBeGreaterThan(0)
  expect(asked.every((u) => u.endsWith('effects=true'))).toBe(true)
  const before = asked.length
  await page.locator('.track-label').first().getByRole('button', { name: en.timeline.instrumentFx }).click()
  await page.getByRole('combobox', { name: en.inspector.effects }).selectOption('delay')
  await page.getByRole('combobox', { name: en.inspector.effects }).locator('xpath=..').getByRole('button').click()
  await expect.poll(() => asked.length).toBeGreaterThan(before)
  await expect(page.getByRole('button', { name: en.transport.pause })).toBeEnabled()
})

test('a missing Claude Code comes with instructions, and is found once it is there', async ({ page }) => {
  let there = false
  await page.route('**/api/settings/llm', async (r) => {
    const response = await r.fetch()
    const s = await response.json()
    await r.fulfill({ response, json: { ...s, provider: 'claude_code', model: 'sonnet', providers: [...s.providers, 'claude_code'] } })
  })
  await page.route('**/api/settings/ai-status', (r) => r.fulfill({ json: {
    chat: { provider: 'claude_code', name: 'Claude', model: 'sonnet', billing: 'plan', ready: there, problem: there ? '' : 'missing_program' },
    photo: { name: '', billing: 'none', ready: false, problem: 'no_key' } } }))
  await page.goto('/settings?lang=en')
  const setup = page.locator('.setup')
  await expect(setup.getByText('install.ps1')).toBeVisible()
  await expect(setup.getByText(en.settings.installClaudeOther)).toBeVisible()
  await expect(setup.getByRole('button', { name: en.settings.testConnection })).toBeEnabled()
  there = true
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(setup.getByText('install.ps1')).toBeHidden()
})

test('a score that cannot be read says so', async ({ page }) => {
  await page.route('**/api/scores/*/import', (r) => r.fulfill({ status: 422,
    json: { detail: { message: 'score could not be imported', warnings: ['no music could be read from this file'] } } }))
  await page.goto('/?lang=en')
  await page.locator('input[accept*=".pdf"]').setInputFiles(
    { name: 'cat.png', mimeType: 'image/png', buffer: Buffer.from('not a real picture') })
  await expect(page.getByRole('alert')).toHaveText('no music could be read from this file')
  await page.getByRole('button', { name: en.common.close }).click()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('the chat tells the AI what was said before', async ({ page, request }) => {
  const id = await newSong(request, 'Again')
  await openSong(page, id)
  const sent: { history: { role: string; text: string }[] }[] = []
  page.on('request', (r) => { if (r.url().endsWith('/chat')) sent.push(r.postDataJSON()) })
  const say = async (text: string) => {
    await page.locator('.rightbar textarea').fill(text)
    await page.locator('.rightbar').getByRole('button', { name: en.chat.send, exact: true }).click()
  }
  await say('set tempo to 135 bpm')
  await expect(page.locator('.bpm-num')).toHaveText('135')
  await say('set tempo to 140 bpm')
  await expect(page.locator('.bpm-num')).toHaveText('140')
  expect(sent[0].history).toEqual([])
  expect(sent[1].history.map((h) => h.role)).toEqual(['user', 'assistant'])
  expect(sent[1].history[0].text).toBe('set tempo to 135 bpm')
})

test('a song that has ended plays again from the start', async ({ page, request }) => {
  const id = await newSong(request, 'Encore')
  await request.post(`/api/projects/${id}/render/auto?vocals=false`)
  await openSong(page, id)
  const play = page.getByRole('button', { name: en.transport.play, exact: true })
  const pause = page.getByRole('button', { name: en.transport.pause, exact: true })
  const at = () => page.evaluate(() => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const s = (document.querySelector('#app') as any).__vue_app__.config.globalProperties.$pinia._s.get('playback')
    return { now: s.playhead as number, end: s.duration as number }
  })
  await play.click()
  await expect(pause).toBeVisible()
  await page.evaluate(() => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const s = (document.querySelector('#app') as any).__vue_app__.config.globalProperties.$pinia._s.get('playback')
    s.seek(s.duration - 0.3)
  })
  await expect(play).toBeEnabled()
  expect((await at()).now).toBe((await at()).end)
  await play.click()
  await expect(pause).toBeVisible()
  await expect.poll(async () => (await at()).now).toBeGreaterThan(0.2)
  expect((await at()).now).toBeLessThan((await at()).end / 2)
})

test('one slow track does not keep the others silent', async ({ page, request }) => {
  const id = await newSong(request, 'Patience')
  await request.post(`/api/projects/${id}/render/auto?vocals=false`)
  const slow = (await stored(request, id)).tracks.at(-1).id
  let release = () => {}
  const held = new Promise<void>((ok) => { release = ok })
  await page.route(`**/stems/${slow}/file*`, async (r) => { await held; await r.continue() })
  await openSong(page, id)
  await page.getByRole('button', { name: en.transport.play, exact: true }).click()
  await expect(page.locator('.preparing')).toHaveText(en.transport.preparing)     // it says it is busy
  await expect(page.getByRole('button', { name: en.transport.pause, exact: true })).toBeVisible()
  const loaded = () => page.evaluate(() =>
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (document.querySelector('#app') as any).__vue_app__.config.globalProperties.$pinia._s.get('playback').stemsLoaded as number)
  expect(await loaded()).toBe(1)
  release()
  await expect.poll(loaded).toBe(2)
})

test('an older song is made fuller in one step, told in words, and taken back', async ({ page, request }) => {
  const id = await newSong(request, 'Paper Boats')
  await openSong(page, id)
  await page.getByRole('button', { name: en.fuller.make, exact: true }).click()
  await expect(page.getByText(en.fuller.done)).toBeVisible({ timeout: 40_000 })
  await expect(page.getByText(en.fuller.did.mix)).toBeVisible()
  expect((await stored(request, id)).mix_settings).toMatchObject({ leveled: true, glue: true })

  await page.getByRole('button', { name: en.fuller.takeBack, exact: true }).click()
  await expect.poll(async () => (await stored(request, id)).mix_settings.leveled).toBe(false)
  await expect(page.getByText(en.fuller.offer)).toBeHidden()          // not asked again
  // whoever changes their mind finds it in the mixer
  await page.getByRole('tab', { name: en.studio.mixer }).click()
  await expect(page.getByRole('button', { name: en.fuller.make, exact: true })).toBeVisible()
  await page.getByLabel(en.mixer.feel).selectOption('loose')
  await expect.poll(async () => (await stored(request, id)).mix_settings.feel).toBe('loose')
})

test('"not now" is remembered for that song', async ({ page, request }) => {
  const id = await newSong(request, 'Quiet Please')
  await openSong(page, id)
  await page.getByRole('button', { name: en.fuller.no, exact: true }).click()
  await expect(page.getByText(en.fuller.offer)).toBeHidden()
  await page.reload()
  await expect(page.locator('.track-label').first()).toBeVisible()
  await expect(page.getByText(en.fuller.offer)).toBeHidden()
})
