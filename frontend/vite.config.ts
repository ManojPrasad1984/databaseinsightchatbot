import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const environment = loadEnv(mode, process.cwd(), '')
  const appEnvironment = environment.VITE_APP_ENV ?? (
    mode === 'development' ? 'local' : mode === 'production' ? 'production' : mode
  )
  const authMode = environment.VITE_AUTH_MODE || (appEnvironment === 'local' ? 'development' : 'entra')

  return {
    plugins: [react()],
    define: {
      'import.meta.env.VITE_APP_ENV': JSON.stringify(appEnvironment),
      'import.meta.env.VITE_AUTH_MODE': JSON.stringify(authMode),
    },
    server: {
      proxy: {
        '/api/v1': 'http://127.0.0.1:8000',
      },
    },
  }
})
