<script setup lang="ts">
/** What the studio did to the sound, in plain words. */
import { useI18n } from 'vue-i18n'
import type { SoundStep } from '../stores/fuller'

defineProps<{ steps: SoundStep[] }>()
const { t } = useI18n()
</script>

<template>
  <ul>
    <li v-for="(s, i) in steps" :key="i">{{ t('fuller.did.' + s.what, { ...s }) }}</li>
  </ul>
</template>

<style scoped>
ul { margin: 4px 0 0; padding-left: 18px; columns: 2 280px; column-gap: 28px; font-size: var(--font-sm); max-height: 24vh; overflow-y: auto; }
li { break-inside: avoid; margin-bottom: 2px; }
</style>
