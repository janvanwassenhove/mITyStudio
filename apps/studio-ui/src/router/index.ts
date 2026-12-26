import { createRouter, createWebHistory } from 'vue-router'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'studio', component: () => import('../views/StudioView.vue') },
    { path: '/assets', name: 'assets', component: () => import('../views/AssetLibraryView.vue') },
    { path: '/voices', name: 'voices', component: () => import('../views/VoiceLibraryView.vue') },
    { path: '/settings', name: 'settings', component: () => import('../views/SettingsView.vue') },
  ],
})

// A screen that cannot be loaded usually means the app was updated while this
// page was open or cached: load the new version instead of doing nothing.
router.onError((error, to) => {
  if (!/dynamically imported module|module script|preload CSS/i.test(String(error))) return
  const last = Number(sessionStorage.getItem('mity-reload-at') ?? 0)
  if (Date.now() - last < 10000) return            // never loop
  sessionStorage.setItem('mity-reload-at', String(Date.now()))
  window.location.assign(to.fullPath)
})

export default router
