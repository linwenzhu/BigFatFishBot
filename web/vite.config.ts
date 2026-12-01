import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
export default defineConfig({
  base: '/admin/',
  plugins: [vue()],
  server: { proxy: { '/v2/admin': 'http://127.0.0.1:8810' } },
})
