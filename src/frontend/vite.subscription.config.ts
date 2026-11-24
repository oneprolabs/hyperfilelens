import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue(), {
    name: 'personal-subscription-entry',
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        if (request.url?.split('?')[0] !== '/') return next()
        response.writeHead(302, { Location: `/personal-subscription.html${request.url.slice(1)}` })
        response.end()
      })
    },
  }],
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
