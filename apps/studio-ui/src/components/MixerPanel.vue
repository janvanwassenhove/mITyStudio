<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Track } from '../api/types'
import { useFullerStore } from '../stores/fuller'
import { useStudioStore } from '../stores/studio'

const studio = useStudioStore()
const fuller = useFullerStore()
const { t: i18n } = useI18n()
const tracks = computed(() => studio.project?.tracks ?? [])

const fxCount = (t: Track) => (t.effects?.effects ?? []).filter((e) => e.enabled).length

// what a screen reader says instead of a bare number
const percent = (v: number) => `${Math.round(v * 100)}%`
const side = (v: number) => {
  const n = Math.round(Math.abs(v) * 100)
  return n ? i18n(v < 0 ? 'mixer.left' : 'mixer.right', { n }) : i18n('mixer.middle')
}

const queueSave = () => studio.queueSave()
</script>

<template>
  <div class="mixer">
    <div v-if="!tracks.length" class="dim empty">
      {{ $t('mixer.empty') }}
    </div>
    <div v-for="t in tracks" :key="t.id" class="strip">
      <div class="strip-name" :title="t.name">{{ t.name }}</div>
      <input
        class="fader" type="range" min="0" max="1.5" step="0.01"
        :value="t.volume" :aria-label="$t('mixer.volumeOf', { name: t.name })" :aria-valuetext="percent(t.volume)"
        @input="t.volume = Number(($event.target as HTMLInputElement).value); queueSave()"
      />
      <div class="dim tiny">{{ (20 * Math.log10(t.volume || 0.001)).toFixed(1) }} dB</div>
      <input
        class="pan" type="range" min="-1" max="1" step="0.05"
        :value="t.pan"
        @input="t.pan = Number(($event.target as HTMLInputElement).value); queueSave()"
        :title="$t('mixer.pan')" :aria-label="$t('mixer.panOf', { name: t.name })" :aria-valuetext="side(t.pan)"
      />
      <div class="btns">
        <button :class="{ on: t.mute }" :title="$t('mixer.mute')" :aria-pressed="t.mute" :aria-label="$t('mixer.muteOf', { name: t.name })" @click="t.mute = !t.mute; queueSave()">M</button>
        <button :class="{ on: t.solo, solo: t.solo }" :title="$t('mixer.solo')" :aria-pressed="t.solo" :aria-label="$t('mixer.soloOf', { name: t.name })" @click="t.solo = !t.solo; queueSave()">S</button>
      </div>
      <div class="dim tiny">{{ $t('mixer.effects', { n: fxCount(t) }, fxCount(t)) }}</div>
    </div>
    <div v-if="studio.project" class="strip master">
      <div class="level">
      <div class="strip-name">{{ $t('mixer.master') }}</div>
      <input
        class="fader" type="range" min="0" max="1.5" step="0.01"
        :value="studio.project.mix_settings.master_volume" :aria-label="$t('mixer.volumeOf', { name: $t('mixer.master') })"
        :aria-valuetext="percent(studio.project.mix_settings.master_volume)"
        @input="studio.project!.mix_settings.master_volume = Number(($event.target as HTMLInputElement).value); queueSave()"
      />
      <div class="dim tiny">{{ (20 * Math.log10(studio.project.mix_settings.master_volume || 0.001)).toFixed(1) }} dB</div>
      </div>
      <div class="whole">
      <label class="tiny opt"><input type="checkbox" v-model="studio.project.mix_settings.normalize" @change="queueSave()" /> {{ $t('mixer.normalize') }}</label>
      <label class="tiny opt"><input type="checkbox" v-model="studio.project.mix_settings.limiter" @change="queueSave()" /> {{ $t('mixer.limiter') }}</label>
      <label class="tiny opt" :title="$t('mixer.glueTip')"><input type="checkbox" v-model="studio.project.mix_settings.glue" @change="queueSave()" /> {{ $t('mixer.glue') }}</label>
      <label class="tiny feel" :title="$t('mixer.feelTip')">{{ $t('mixer.feel') }}
        <select v-model="studio.project.mix_settings.feel" @change="queueSave()">
          <option value="">{{ $t('mixer.feels.written') }}</option>
          <option v-for="f in ['tight', 'natural', 'loose']" :key="f" :value="f">{{ $t('mixer.feels.' + f) }}</option>
        </select>
      </label>
      <button class="small" :disabled="!!fuller.busy" :title="$t('fuller.offerNote')" @click="fuller.make()">{{ $t('fuller.make') }}</button>
      </div>
    </div>
    <div v-if="studio.savePending" class="dim tiny saving">{{ $t('common.saving') }}</div>
  </div>
</template>

<style scoped>
.mixer { display: flex; gap: 8px; padding: 10px; overflow-x: auto; height: 100%; align-items: stretch; }
.empty { align-self: center; margin: auto; }
.strip { display: flex; flex-direction: column; align-items: center; gap: 6px; width: 96px; flex: none; background: var(--bg-elevated); border-radius: 6px; padding: 8px 4px; }
.strip-name { flex: none; line-height: 1.4; font-size: var(--font-xs); font-weight: 600; max-width: 88px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fader { writing-mode: vertical-lr; direction: rtl; flex: 1; width: 22px; min-height: 60px; }
.pan { width: 64px; }
.btns { display: flex; gap: 4px; }
.btns button { min-height: 26px; padding: 2px 10px; font-size: var(--font-xs); }
.btns button.on { background: var(--warn); color: #000; border-color: var(--warn); }
.btns button.on.solo { background: var(--ok); border-color: var(--ok); }
.tiny { font-size: var(--font-xs); }
.master { border: 1px solid var(--accent-2); margin-left: auto; width: 260px; flex-direction: row; align-items: stretch; gap: 10px; padding: 8px; }
.level { display: flex; flex-direction: column; align-items: center; gap: 6px; width: 64px; flex: none; }
.whole { display: flex; flex-direction: column; gap: 7px; flex: 1; min-width: 0; overflow-y: auto; }
.opt { display: flex; gap: 3px; align-items: center; color: var(--text-dim); }
.feel { display: flex; flex-direction: column; gap: 2px; color: var(--text-dim); }
.saving { position: absolute; right: 12px; bottom: 6px; }
</style>
