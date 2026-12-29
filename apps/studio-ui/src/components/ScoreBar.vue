<script setup lang="ts">
/** How far the reading of a score is. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { FileMusic, X } from 'lucide-vue-next'
import { useScoreImportStore } from '../stores/scoreImport'
import TaskBar from './TaskBar.vue'

const { t } = useI18n()
const router = useRouter()
const scores = useScoreImportStore()
const job = computed(() => scores.current)
async function open() {
  await scores.open(job.value!)
  void router.push('/')
}
</script>

<template>
  <TaskBar v-if="job" :name="job.name" :text="job.text" :status="job.status" :share="job.value"
           :seconds="job.seconds" :label="t('score.progress', { name: job.name })">
    <template #icon><FileMusic :size="18" /></template>
    <template v-if="job.status !== 'running'">
      <button v-if="job.songId" class="primary" @click="open">{{ t('assets.openInStudio') }}</button>
      <button class="icon-btn" :aria-label="t('common.close')" @click="scores.dismiss()"><X :size="16" aria-hidden="true" /></button>
    </template>
  </TaskBar>
</template>
