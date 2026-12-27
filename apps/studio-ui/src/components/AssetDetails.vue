<script setup lang="ts">
/** What a file is and where it comes from, and your own notes about it. */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api/client'
import type { Asset } from '../api/types'
import BaseDialog from './BaseDialog.vue'

const props = defineProps<{ id: string }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const { t } = useI18n()
const asset = ref<Asset | null>(null)
const font = ref<Record<string, string>>({})
const tags = ref('')
const error = ref('')
const FACTS = ['author', 'copyright', 'date', 'comments'] as const
const size = computed(() => {
  const b = asset.value?.file_size ?? 0
  return b > 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB'
})

onMounted(async () => {
  try {
    const a = await api.get<Asset>(`/assets/${props.id}`)
    tags.value = a.tags.join(', ')
    asset.value = a
    if (a.asset_type === 'soundfont') {
      font.value = (await api.get<{ info?: Record<string, string> }>(`/assets/${a.id}/soundfont-presets`)).info ?? {}
    }
  } catch (e) { error.value = String(e) }
})

async function save() {
  const a = asset.value
  if (!a) return
  try {
    await api.patch(`/assets/${a.id}/metadata`, {
      tags: tags.value.split(',').map((x) => x.trim()).filter(Boolean),
      user_description: a.user_description, license_notes: a.license_notes })
    emit('saved')
    emit('close')
  } catch (e) { error.value = String(e) }
}
</script>

<template>
  <BaseDialog :title="asset?.filename ?? ''" :width="520" @close="emit('close')">
    <form v-if="asset" class="body" @submit.prevent="save">
      <p class="note">{{ size }} · {{ asset.relative_path }}</p>
      <dl v-if="FACTS.some((f) => font[f])">
        <template v-for="f in FACTS" :key="f"><template v-if="font[f]">
          <dt>{{ t(`assets.font.${f}`) }}</dt><dd>{{ font[f] }}</dd></template></template>
      </dl>
      <label class="field">{{ t('assets.tags') }} <input v-model="tags" /></label>
      <label class="field">{{ t('assets.description') }} <textarea v-model="asset.user_description" rows="2" /></label>
      <label class="field">{{ t('assets.license') }} <input v-model="asset.license_notes" /></label>
      <div class="end"><button type="submit" class="primary">{{ t('common.save') }}</button></div>
    </form>
    <p v-if="error" class="err-box" role="alert">{{ error }}</p>
  </BaseDialog>
</template>

<style scoped>
.body { display: flex; flex-direction: column; gap: 12px; }
.note { overflow-wrap: anywhere; }
dl { margin: 0; display: grid; grid-template-columns: auto 1fr; gap: 4px 14px; font-size: var(--font-sm); }
dt { color: var(--text-dim); }
dd { margin: 0; white-space: pre-line; max-height: 110px; overflow-y: auto; overflow-wrap: anywhere; }
.end { display: flex; justify-content: flex-end; }
</style>
