import { defineConfig } from 'vite'

export default defineConfig({
  base: './',
  build: {
    outDir: '../mail_radar/web',
    emptyOutDir: true,
    assetsDir: '',
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        entryFileNames: 'app.js',
        chunkFileNames: 'chunk-[name].js',
        assetFileNames: (assetInfo) => {
          if (assetInfo.names.some((name) => name.endsWith('.css'))) {
            return 'styles.css'
          }
          return '[name][extname]'
        },
      },
    },
  },
})
