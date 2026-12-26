<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Download } from 'lucide-vue-next'
import { api } from '../api/client'
import type { ExportJob } from '../api/types'
import { useStudioStore } from '../stores/studio'
import BaseDialog from './BaseDialog.vue'

const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const studio = useStudioStore()
const format = ref<'mp3' | 'wav'>('mp3')
const busy = ref('')
const jobs = ref<ExportJob[]>([])
const error = ref('')
const notes = ref<string[]>([])

const pid = computed(() => studio.project?.id)
const fileUrl = (f: string, id = pid.value) =>
  `/api/projects/${id}/exports/download?path=${encodeURIComponent(f)}`
const files = computed(() => jobs.value.flatMap((j) => j.output_files))

async function refreshJobs() {
  if (pid.value) jobs.value = await api.get<ExportJob[]>(`/projects/${pid.value}/exports`)
}

function download(url: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = ''
  a.click()
}

async function run(kind: 'mix' | 'package') {
  const id = pid.value      // you may open another song while this runs
  if (!id || busy.value) return
  busy.value = kind
  error.value = ''
  notes.value = []
  try {
    if (kind === 'package') await api.post(`/projects/${id}/midi/export`)
    const job = await api.post<ExportJob>(`/projects/${id}/export/${kind}`,
      kind === 'mix' ? { formats: [format.value] } : undefined)
    notes.value = job.warnings
    if (job.errors.length) error.value = job.errors.join('; ')
    for (const f of job.output_files) download(fileUrl(f, id))
    if (studio.project?.id !== id) return
    await refreshJobs()
    await studio.reloadCurrent()
  } catch (e) {
    error.value = String(e)
  } finally { busy.value = '' }
}

void refreshJobs()
</script>

<template>
  <BaseDialog :title="t('export.title')" :width="480" @close="emit('close')">
    <fieldset>
      <legend class="sr-only">{{ t('export.format') }}</legend>
      <label v-for="f in (['mp3', 'wav'] as const)" :key="f" class="fmt" :class="{ on: format === f }">
        <input v-model="format" type="radio" name="fmt" :value="f" />
        <span><strong>{{ f.toUpperCase() }}</strong><span class="note">{{ t('export.' + f) }}</span></span>
      </label>
    </fieldset>
    <button class="primary main" :disabled="!!busy" @click="run('mix')">
      <Download class="icon" :size="16" aria-hidden="true" />
      {{ busy === 'mix' ? t('export.exporting') : t('export.go') }}</button>
    <p v-if="busy" class="note" role="status">{{ t('export.busyNote') }}</p>
    <div v-if="error" class="err-box" role="alert">{{ error }}</div>
    <div v-for="n in notes" :key="n" class="warn-box">{{ n }}</div>

    <details>
      <summary>{{ t('export.more') }}</summary>
      <div class="extra">
        <button :disabled="!!busy" @click="run('package')">{{ t('export.package') }}</button>
        <p class="note">{{ t('export.packageNote') }}</p>
        <button @click="download(`/api/projects/${pid}/export/bundle`)">{{ t('export.bundle') }}</button>
        <p class="note">{{ t('export.bundleHint') }}</p>
      </div>
    </details>
    <details v-if="files.length">
      <summary>{{ t('export.earlier', { n: files.length }) }}</summary>
      <ul><li v-for="f in files" :key="f"><a :href="fileUrl(f)" download>{{ f.split('/').pop() }}</a></li></ul>
    </details>
  </BaseDialog>
</template>

<style scoped>
fieldset { border: 0; margin: 0; padding: 0; display: flex; gap: 10px; }
.fmt { flex: 1; display: flex; gap: 10px; align-items: flex-start; padding: 12px; border: 1px solid var(--field-border); border-radius: var(--radius-lg); cursor: pointer; }
.fmt.on { border-color: var(--accent); background: var(--bg-elevated); }
.fmt span { display: flex; flex-direction: column; gap: 2px; }
.main { padding: 10px; font-weight: 600; }
.extra { display: flex; flex-direction: column; gap: 8px; align-items: flex-start; }
ul { margin: 0; padding-left: 20px; font-size: var(--font-sm); }
</style>
