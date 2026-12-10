import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { existsSync } from 'node:fs'
import { defineConfig, loadEnv, normalizePath, searchForWorkspaceRoot } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { stripeSandboxMiddleware } from './src/prototypes/personal-subscription/stripeSandbox.server'

const productRouterDirectory = normalizePath(fileURLToPath(new URL('./src/router', import.meta.url)))
const previewRouter = fileURLToPath(new URL('./src/prototypes/personal-subscription/previewRouter.ts', import.meta.url))
const hostSrc = fileURLToPath(new URL('./src', import.meta.url))
const extensionSrc = [
  ...(process.env.HFL_EXTENSIONS || '').split(/[,;:]/).filter(Boolean),
  fileURLToPath(new URL('../../../hyperfilelens-ee', import.meta.url)),
].map(root => resolve(root, 'src/frontend/src')).find(src => existsSync(resolve(src, 'governance/routes.ts')))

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
    transform(code, id) {
      if (normalizePath(id) !== normalizePath(resolve(hostSrc, 'lib/organizationStorage.ts'))) return
      return code.replace('export function readStoredOrganizationKey(): string {', `export function readStoredOrganizationKey(): string {
        if (location.pathname.endsWith('/personal-subscription-configuration.html')) return 'preview-other'`)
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
  define: { __HFL_EXTENSIONS_FRONTEND__: JSON.stringify(Boolean(extensionSrc)) },
  resolve: {
    alias: [
      { find: '/brand', replacement: fileURLToPath(new URL('./public/brand', import.meta.url)) },
      { find: '@host', replacement: hostSrc },
      { find: '@ext/platform/personal-billing/contribution', replacement: resolve(hostSrc, 'account/ext-empty/contribution.ts') },
      ...['platform-ops', 'ops', 'governance'].map(name => ({
        find: `@ext/platform/${name}`,
        replacement: name === 'governance' && extensionSrc ? resolve(extensionSrc, name) : resolve(hostSrc, name, 'ext-empty'),
      })),
    ],
    dedupe: ['vue', 'vue-router', 'vue-i18n', 'element-plus', 'lucide-vue-next'],
  },
  publicDir: false,
  server: {
    strictPort: true,
    fs: { allow: [searchForWorkspaceRoot(process.cwd()), ...(extensionSrc ? [extensionSrc] : [])] },
    warmup: { clientFiles: ['./src/pages/protection/DataProtection.vue'] },
  },
  optimizeDeps: { esbuildOptions: { target: 'es2022' } },
  build: {
    target: 'es2022',
    outDir: 'dist/personal-subscription',
    rollupOptions: { input: {
      subscription: fileURLToPath(new URL('./personal-subscription.html', import.meta.url)),
      recovery: fileURLToPath(new URL('./personal-subscription-recovery.html', import.meta.url)),
      configuration: fileURLToPath(new URL('./personal-subscription-configuration.html', import.meta.url)),
    } },
  },
}))
