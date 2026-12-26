import { expect, type APIRequestContext, type Page } from '@playwright/test'
import en from '../src/i18n/en'

export { en }
/** A song with a few tracks, made without the interface. */
export async function newSong(request: APIRequestContext, title: string) {
  const song = await (await request.post('/api/projects', { data: { title, bpm: 120 } })).json()
  for (const track_type of ['drums', 'keys']) {
    const r = await request.post(`/api/projects/${song.id}/tracks/quick-add`, { data: { track_type } })
    expect(r.ok(), await r.text()).toBeTruthy()
  }
  return song.id as string
}
export const stored = async (request: APIRequestContext, id: string) =>
  (await request.get(`/api/projects/${id}`)).json()

export async function openSong(page: Page, id: string, extra = '') {
  await page.goto(`/?lang=en&project=${id}${extra}`)
  await expect(page.locator('.track-label').first()).toBeVisible()
}
