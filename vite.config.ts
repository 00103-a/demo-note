import { defineConfig } from 'vite'

export default defineConfig({
  server: {
    watch: {
      ignored: [
        '**/poc/**', '**/artifacts/**', '**/backend/**', '**/src-tauri/**',
        '**/tests/**', '**/.pnpm-store/**', '**/.pnpm-cache/**',
        '**/desktop-test-*/**', '**/rustfmt-1.100.1-x86_64-pc-windows-msvc/**',
      ],
    },
  },
  build: {
    rolldownOptions: {
      onLog(level, log, handle) {
        // Mantine marks client components for SSR consumers. This bundle runs entirely in the WebView.
        const id = (log.id ?? log.loc?.file ?? '').replaceAll('\\', '/')
        if (log.code === 'MODULE_LEVEL_DIRECTIVE' && id.includes('node_modules/@mantine/')) return
        handle(level, log)
      },
    },
  },
})
