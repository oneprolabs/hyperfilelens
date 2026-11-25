import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue(), {
    name: 'personal-subscription-entry',
    enforce: 'pre',
    resolveId(source, importer) {
      if (!importer?.split('?')[0]?.endsWith('/pages/Dashboard.vue')) return
      if (source === '../lib/dashboardApi') return '\0subscription-dashboard-api'
      if (source === '../composables/useAuth') return '\0subscription-dashboard-auth'
    },
    load(id) {
      if (id === '\0subscription-dashboard-api') return 'export function loadDashboardOverview() { throw new Error("Dashboard preview requires a local snapshot") }'
      if (id === '\0subscription-dashboard-auth') return 'export const currentUser = { value: null }; export const getEffectiveOrgKey = () => null'
    },
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        if (request.url?.split('?')[0] !== '/') return next()
        response.writeHead(302, { Location: `/personal-subscription.html${request.url.slice(1)}` })
        response.end()
      })
    },
  }],
  define: { __HFL_EXTENSIONS_FRONTEND__: false },
  base: './',
  publicDir: false,
  server: { strictPort: true },
  optimizeDeps: { esbuildOptions: { target: 'es2022' } },
  build: {
    target: 'es2022',
    outDir: 'dist/personal-subscription',
    rollupOptions: { input: fileURLToPath(new URL('./personal-subscription.html', import.meta.url)) },
  },
})
