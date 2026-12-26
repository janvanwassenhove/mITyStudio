<script setup lang="ts">
/** Install the singing voice: what it takes, how far it is, what went wrong. */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Download } from 'lucide-vue-next'
import { useSinger } from '../composables/singer'

const { t } = useI18n()
const { status, install } = useSinger()
const error = ref('')
async function start() {
  error.value = ''
  try { await install() } catch (e) { error.value = String(e) }
}
</script>

<template>
  <section v-if="status && !status.installed" class="panel singer">
    <h2>{{ t('singer.title') }}</h2>
    <p v-if="!status.supported" class="note">
      {{ t('singer.noCard', { card: status.card.name || t('singer.noCardFound') }) }}</p>
    <template v-else-if="status.installing">
      <p class="note" role="status">{{ t(`singer.step.${status.step || 'models'}`) }}</p>
      <progress :value="status.progress" max="1" :aria-label="t('singer.title')" />
      <p class="note">{{ t('singer.keepWorking') }}</p>
    </template>
    <template v-else>
      <p class="note">{{ t('singer.what', { gb: Math.ceil(status.needed_gb) }) }}</p>
      <p v-if="status.error || error" class="err-box" role="alert">
        {{ t('singer.failed', { error: status.error || error }) }}</p>
      <button class="primary" @click="start">
        <Download class="icon" :size="15" aria-hidden="true" />
        {{ t(status.error ? 'singer.again' : 'singer.install') }}</button>
    </template>
  </section>
</template>

<style scoped>
.singer { padding: 16px 18px; display: flex; flex-direction: column; gap: 10px; align-items: flex-start; }
h2 { margin: 0; font-size: var(--font-lg); }
p { margin: 0; }
progress { width: 100%; height: 10px; accent-color: var(--accent); }
</style>
