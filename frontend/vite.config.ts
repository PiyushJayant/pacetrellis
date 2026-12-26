import { resolve } from 'node:path';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  base: '/console/',
  plugins: [
    react(),
    {
      name: 'pacetrellis-html-contract',
      enforce: 'post',
      transformIndexHtml(html) {
        // Keep classic deferred script matching CSP & test_console_browser.py injection.
        return html
          .replace(/ type="module" crossorigin/g, ' defer')
          .replace(/ crossorigin/g, '');
      },
    },
  ],
  build: {
    outDir: resolve(__dirname, '../pacetrellis/console'),
    emptyOutDir: true,
    cssCodeSplit: false,
    sourcemap: false,
    assetsInlineLimit: 0,
    rollupOptions: {
      input: resolve(__dirname, 'index.html'),
      output: {
        format: 'iife',
        name: 'PaceTrellisConsole',
        entryFileNames: 'console.js',
        inlineDynamicImports: true,
        assetFileNames: (info) =>
          info.names?.some((n) => n.endsWith('.css')) || info.name?.endsWith('.css')
            ? 'console.css'
            : 'assets/[name][extname]',
      },
    },
  },
});
