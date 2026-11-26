import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { defineConfig, loadEnv, normalizePath } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { stripeSandboxMiddleware } from './src/prototypes/personal-subscription/stripeSandbox.server'

const productRouterDirectory = normalizePath(fileURLToPath(new URL('./src/router', import.meta.url)))
const previewRouter = fileURLToPath(new URL('./src/prototypes/personal-subscription/previewRouter.ts', import.meta.url))

export default defineConfig(({ mode }) => ({
  plugins: [vue(), tailwindcss(), {
    name: 'personal-subscription-entry',
    enforce: 'pre',
    resolveId(source, importer) {
      if (importer?.split('?')[0]?.endsWith('/pages/Dashboard.vue')) {
        if (source === '../lib/dashboardApi') return '\0subscription-dashboard-api'
        if (source === '../composables/useAuth') return '\0subscription-dashboard-auth'
      }
      if (importer && source.startsWith('.') && source.endsWith('/router')
        && normalizePath(resolve(dirname(importer), source)) === productRouterDirectory) return previewRouter
    },
    load(id) {
      if (id === '\0subscription-dashboard-api') return 'export function loadDashboardOverview() { throw new Error("Dashboard preview requires a local snapshot") }'
      if (id === '\0subscription-dashboard-auth') return 'export const currentUser = { value: null }; export const getEffectiveOrgKey = () => null'
    },
    configureServer(server) {
      if (server.config.server.port === 5189) {
        server.middlewares.use(stripeSandboxMiddleware(loadEnv(mode, server.config.root, 'HFL_STRIPE_PREVIEW_')))
      }
      server.middlewares.use((request, response, next) => {
        if (request.url?.split('?')[0] !== '/') return next()
        let location = `/personal-subscription.html${request.url.slice(1)}`
        if (server.config.server.port === 5187) {
          const home = new URL('http://localhost:5188')
          const host = request.headers.host?.replace(/:\d+$/, '')
          if (host) home.hostname = host
          const preferred = request.headers['accept-language']?.split(',')[0]?.toLowerCase() ?? ''
          home.pathname = /^zh(?:-|;|$)/.test(preferred) ? '/zh/' : /^es(?:-|;|$)/.test(preferred) ? '/es/' : '/'
          location = home.href
        }
        response.writeHead(302, { Location: location, 'Cache-Control': 'no-store' })
        response.end()
      })
    },
  }],
  base: './',
  define: { __HFL_EXTENSIONS_FRONTEND__: 'false' },
  resolve: {
    alias: [
      { find: '/brand', replacement: fileURLToPath(new URL('./public/brand', import.meta.url)) },
      ...['platform-ops', 'ops', 'governance'].map(name => ({
        find: `@ext/platform/${name}`,
        replacement: fileURLToPath(new URL(`./src/${name}/ext-empty`, import.meta.url)),
      })),
    ],
  },
  publicDir: false,
  server: {
    strictPort: true,
    warmup: { clientFiles: ['./src/pages/protection/DataProtection.vue'] },
  },
  optimizeDeps: { esbuildOptions: { target: 'es2022' } },
  build: {
    target: 'es2022',
    outDir: 'dist/personal-subscription',
    rollupOptions: { input: {
      subscription: fileURLToPath(new URL('./personal-subscription.html', import.meta.url)),
      recovery: fileURLToPath(new URL('./personal-subscription-recovery.html', import.meta.url)),
    } },
  },
}))
