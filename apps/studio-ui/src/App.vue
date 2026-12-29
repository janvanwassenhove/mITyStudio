<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { AudioLines, Library, MessageSquare, Mic, Settings } from 'lucide-vue-next'
import { getHealth, type HealthResponse } from './api/client'
import { LOCALES, setLocale, type LocaleCode } from './i18n'
import { useStudioStore } from './stores/studio'
import { isDesktop, showChat } from './composables/uiPrefs'
import { canSelfUpdate, dismissUpdate, initUpdateWatcher, installUpdate,
         openReleasePage, startUpdate, updateError, updatePercent,
         updatePhase, updateVersion } from './composables/updates'
import CountdownOverlay from './components/CountdownOverlay.vue'
import ConfirmHost from './components/ConfirmHost.vue'
import ScoreBar from './components/ScoreBar.vue'
import SingerBar from './components/SingerBar.vue'

const health = ref<HealthResponse | null>(null)
const healthError = ref('')
// deep-link support: ?lang=nl forces a locale
const urlParams = new URLSearchParams(window.location.search)
const urlLang = urlParams.get('lang')
if (urlLang && LOCALES.some((l) => l.code === urlLang)) {
  setLocale(urlLang as LocaleCode)
}
const studio = useStudioStore()

const LINKS = [
  { to: '/', name: 'nav.studio', icon: AudioLines },
  { to: '/assets', name: 'nav.assets', icon: Library },
  { to: '/voices', name: 'nav.voices', icon: Mic },
  { to: '/settings', name: 'nav.settings', icon: Settings },
]

// --- reconnect flow: poll health, banner while offline, refresh on return --
const POLL_MS = 8000
const reconnected = ref(false)
const checking = ref(false)
let pollTimer: ReturnType<typeof setInterval> | null = null

async function checkHealth() {
  if (checking.value) return
  checking.value = true
  const wasOffline = !!healthError.value
  try {
    health.value = await getHealth()
    healthError.value = ''
    if (wasOffline) {
      // backend came back: reload everything the views depend on
      reconnected.value = true
      await studio.refreshProjects()
      // a change that could not be saved goes first: reloading would drop it
      if (studio.saveError) await studio.saveProject().catch(() => {})
      else if (studio.project) await studio.reloadCurrent()
      setTimeout(() => { reconnected.value = false }, 4000)
    }
  } catch (e) {
    health.value = null
    healthError.value = String(e)
  } finally {
    checking.value = false
  }
}

onMounted(() => {
  void checkHealth()
  pollTimer = setInterval(checkHealth, POLL_MS)
  initUpdateWatcher()
})
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })
</script>

<template>
  <div class="app-shell" :class="{ desktop: isDesktop }">
    <a class="skip" href="#main">{{ $t('nav.skip') }}</a>
    <nav class="topnav" :aria-label="$t('nav.main')">
      <span class="brand">mITy<span style="color: var(--accent)">Studio</span></span>
      <!-- icons, not labels: four Dutch/German labels overflowed the
           fixed-height title bar. Tooltips and aria-labels name them. -->
      <RouterLink v-for="l in LINKS" :key="l.to" :to="l.to" class="navlink"
                  :title="$t(l.name)" :aria-label="$t(l.name)">
        <component :is="l.icon" :size="18" aria-hidden="true" /></RouterLink>
      <span class="spacer" />
      <button v-if="$route.name === 'studio' && studio.project" class="icon-btn chat-toggle"
              :aria-pressed="showChat" :title="$t('nav.toggleChat')" :aria-label="$t('nav.toggleChat')"
              @click="showChat = !showChat"><MessageSquare :size="17" aria-hidden="true" /></button>
    </nav>
    <div v-if="healthError" class="offline-banner" role="alert">
      {{ $t('nav.offlineBanner') }}
      <button class="retry" :disabled="checking" @click="checkHealth">
        {{ checking ? '…' : $t('nav.retryNow') }}
      </button>
    </div>
    <div v-else-if="reconnected" class="reconnected-banner" role="status">
      ✓ {{ $t('nav.reconnected') }}
    </div>
    <div v-if="updatePhase !== 'idle'" class="update-banner" role="status">
      <template v-if="updatePhase === 'available'">
        <span>{{ $t('nav.updateAvailable', { v: updateVersion }) }}</span>
        <button class="up-btn" @click="startUpdate">
          {{ canSelfUpdate() ? $t('nav.updateInstall') : $t('nav.updateView') }}
        </button>
        <button class="up-btn ghost" @click="dismissUpdate">{{ $t('nav.updateLater') }}</button>
      </template>
      <template v-else-if="updatePhase === 'downloading'">
        <span>{{ $t('nav.updateDownloading', { p: updatePercent }) }}</span>
      </template>
      <template v-else-if="updatePhase === 'downloaded'">
        <span>{{ $t('nav.updateReady', { v: updateVersion }) }}</span>
        <button class="up-btn" @click="installUpdate">{{ $t('nav.updateRestart') }}</button>
        <button class="up-btn ghost" @click="dismissUpdate">{{ $t('nav.updateLater') }}</button>
      </template>
      <template v-else-if="updatePhase === 'error'">
        <!-- show the real reason: hiding it in a tooltip once cost an hour
             of guesswork over a 404 on a mis-named installer asset -->
        <span>{{ $t('nav.updateFailed') }}</span>
        <code v-if="updateError" class="up-err">{{ updateError }}</code>
        <button class="up-btn" @click="openReleasePage">{{ $t('nav.updateView') }}</button>
        <button class="up-btn ghost" @click="dismissUpdate">{{ $t('common.close') }}</button>
      </template>
    </div>
    <ScoreBar />
    <SingerBar />
    <main id="main" class="main" tabindex="-1">
      <RouterView />
    </main>
    <ConfirmHost />
    <CountdownOverlay />
  </div>
</template>

<style scoped>
.app-shell { display: flex; flex-direction: column; height: 100%; }
.topnav {
  display: flex; align-items: center; gap: 8px;
  padding: 6px 16px; border-bottom: 1px solid var(--border);
  background: var(--bg-panel); flex: none;
}
/* desktop shell: the nav IS the window title bar — draggable, with room for
   the native window-control overlay on the right */
.desktop .topnav {
  -webkit-app-region: drag;
  height: 38px; padding-top: 0; padding-bottom: 0;
  padding-right: calc(100vw - env(titlebar-area-width, 100vw) + 8px);
}
.desktop .topnav a, .desktop .topnav button {
  -webkit-app-region: no-drag;
}
.chat-toggle[aria-pressed='false'] { opacity: 0.55; }
.chat-toggle[aria-pressed='true'] { color: var(--text); }
.skip { position: absolute; left: 8px; top: -60px; z-index: 100; padding: 8px 14px; background: var(--bg-elevated); border-radius: var(--radius-md); }
.skip:focus { top: 4px; }
.main:focus { outline: none; }
.brand { font-weight: 700; font-size: 15px; margin-right: 8px; }
.topnav a { color: var(--text-dim); text-decoration: none; font-size: var(--font-sm); }
.navlink {
  display: flex; align-items: center; padding: 6px 9px; flex: none;
  border-radius: var(--radius-sm);
}
.navlink:hover { color: var(--text); background: var(--bg-elevated); }
.topnav a.router-link-active { color: var(--accent); background: var(--bg-elevated); }
.chat-toggle, .brand { flex: none; }
.spacer { flex: 1; }
.main { flex: 1; min-height: 0; overflow: auto; }
.offline-banner {
  flex: none; display: flex; align-items: center; justify-content: center; gap: 12px;
  background: rgba(242, 85, 90, 0.14); border-bottom: 1px solid var(--err);
  color: var(--err); font-size: var(--font-sm); padding: 6px 12px;
}
.offline-banner .retry { padding: 2px 12px; font-size: var(--font-xs); border-color: var(--err); color: var(--err); }
.reconnected-banner {
  flex: none; text-align: center; background: rgba(62, 207, 142, 0.12);
  border-bottom: 1px solid var(--ok); color: var(--ok); font-size: var(--font-xs); padding: 4px;
}
.update-banner {
  flex: none; display: flex; align-items: center; justify-content: center;
  gap: 12px; font-size: var(--font-sm); padding: 6px 12px;
  background: var(--bg-elevated); border-bottom: 1px solid var(--accent);
  color: var(--text);
}
.update-banner .up-btn {
  padding: 2px 12px; font-size: var(--font-xs); border: 1px solid var(--accent);
  color: var(--accent); background: transparent; border-radius: 6px;
}
.update-banner .up-btn:hover { background: var(--accent); color: var(--bg); }
.update-banner .up-btn.ghost { border-color: var(--border); color: var(--text-dim); }
.update-banner .up-btn.ghost:hover { background: var(--bg); color: var(--text); }
.update-banner .up-err {
  font-size: var(--font-xs); color: var(--err); max-width: 46ch; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap;
}
</style>
