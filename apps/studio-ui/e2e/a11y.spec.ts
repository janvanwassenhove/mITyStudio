import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'
import { newSong, openSong } from './helpers'

async function check(page: Page) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze()
  expect(violations.map((v) => `${v.id}: ${v.nodes.length}x ${v.nodes.slice(0, 3)
    .map((n) => n.target + ' ' + (n.any[0]?.message ?? '')).join(' | ')}`)).toEqual([])
}

for (const theme of ['dark', 'light']) {
  test.describe(theme, () => {
    test.beforeEach(({ page }) => page.addInitScript((x) => localStorage.setItem('mity-theme', x), theme))
    for (const path of ['/', '/assets', '/voices', '/settings']) {
      test(`screen ${path}`, async ({ page }) => {
        await page.goto(path + '?lang=en')
        await page.waitForLoadState('networkidle')
        await check(page)
      })
    }
    test('studio with every tool', async ({ page, request }) => {
      await openSong(page, await newSong(request, 'A11y ' + theme))
      await check(page)
      for (let i = 0; i < 5; i++) {
        await page.locator('.tools [role=tab]').nth(i).click()
        await page.waitForTimeout(400)
        await check(page)
      }
    })
  })
}

for (const lang of ['en', 'nl', 'fr', 'de']) {
  test(`${lang} fits a small window`, async ({ page, request }) => {
    await page.setViewportSize({ width: 1024, height: 700 })
    const id = await newSong(request, 'Fit ' + lang)
    for (const path of [`/?project=${id}&`, '/?', '/assets?', '/voices?', '/settings?']) {
      await page.goto(`${path}lang=${lang}`)
      await page.waitForLoadState('networkidle')
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), path).toBeLessThanOrEqual(0)
    }
  })
}
