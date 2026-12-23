import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const api = process.env.KANBAN_API || 'http://127.0.0.1:8000'
const paths = ['/board', '/tasks', '/labels', '/columns', '/undo', '/uploads', '/export', '/settings', '/router', '/chat', '/health']

export default defineConfig({
  plugins: [react()],
  server: { proxy: Object.fromEntries(paths.map((p) => [p, { target: api }])) },
})
