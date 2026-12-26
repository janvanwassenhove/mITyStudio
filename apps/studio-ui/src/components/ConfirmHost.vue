<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { answerConfirm, confirmRequest } from '../composables/confirm'
import BaseDialog from './BaseDialog.vue'

const { t } = useI18n()
</script>

<template>
  <BaseDialog v-if="confirmRequest" :title="confirmRequest.title" :width="420"
              @close="answerConfirm(false)">
    <p v-if="confirmRequest.body" class="note">{{ confirmRequest.body }}</p>
    <div class="btns">
      <button autofocus @click="answerConfirm(false)">{{ t('common.cancel') }}</button>
      <button class="danger" @click="answerConfirm(true)">{{ confirmRequest.action }}</button>
    </div>
  </BaseDialog>
</template>

<style scoped>
.btns { display: flex; justify-content: flex-end; gap: 8px; }
</style>
