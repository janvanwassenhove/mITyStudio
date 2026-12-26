<script setup lang="ts">
/** How to install Claude Code, for people who never opened a terminal. */
import { useI18n } from 'vue-i18n'

defineProps<{ next: string }>()
const { t } = useI18n()
const LINE = 'irm https://claude.ai/install.ps1 | iex'
</script>

<template>
  <ol>
    <li>{{ t('settings.installOpen') }}</li>
    <li>{{ t('settings.installPaste') }} <code>{{ LINE }}</code></li>
    <li>{{ t('settings.installSignIn') }}</li>
    <li>{{ next }}</li>
  </ol>
  <p class="note">{{ t('settings.installClaudeOther') }}</p>
  <a href="https://code.claude.com/docs/en/setup" target="_blank" rel="noopener">{{ t('settings.installPage', { name: 'Claude Code' }) }}</a>
</template>
