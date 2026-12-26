import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import de from '../src/i18n/de'
import en from '../src/i18n/en'
import fr from '../src/i18n/fr'
import nl from '../src/i18n/nl'

type Tree = { [k: string]: string | Tree }
const flat = (o: Tree, pre = ''): Record<string, string> => Object.entries(o).reduce(
  (all, [k, v]) => typeof v === 'string' ? { ...all, [pre + k]: v } : { ...all, ...flat(v, pre + k + '.') }, {})
const base = flat(en as Tree)
const holes = (s: string) => [...new Set(s.match(/\{\w+\}/g) ?? [])].sort().join()

for (const [name, tree] of Object.entries({ nl, fr, de })) {
  test(`${name} has every text, with the same placeholders`, () => {
    const texts = flat(tree as Tree)
    expect(Object.keys(texts).sort()).toEqual(Object.keys(base).sort())
    expect(Object.keys(base).filter((k) => holes(base[k]) !== holes(texts[k]))).toEqual([])
  })
}

test('every text the code asks for exists', () => {
  const files = readdirSync('src', { recursive: true }).map(String).filter((f) => /\.(vue|ts)$/.test(f))
  const missing = files.flatMap((f) => [...readFileSync(join('src', f), 'utf8')
    .matchAll(/(?<![\w.])\$?t\('([\w-]+(?:\.[\w-]+)+)'\s*[,)]/g)].map((m) => m[1]))
    .filter((k) => !(k in base))
  expect(missing).toEqual([])
})
