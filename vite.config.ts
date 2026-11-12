import tailwindcss from '@tailwindcss/vite';
import fs from 'fs';
import react from '@vitejs/plugin-react';
import path from 'path';
import { defineConfig } from 'vite';

export default defineConfig(() => {
  const vault = process.env.SECOND_BRAIN_VAULT || path.resolve(__dirname);
  const tokenPath = path.join(vault, '.trust', 'http-token');
  let bearerToken = '';
  try {
    bearerToken = fs.readFileSync(tokenPath, 'utf8').trim();
  } catch {
    // `brain serve` creates it; the proxy will retry after Vite is restarted.
  }
  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, '.'),
      },
    },
    server: {
      port: 3000,
      host: '0.0.0.0',
      proxy: {
        '/api': {
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
          headers: bearerToken ? { Authorization: `Bearer ${bearerToken}` } : {},
        },
      },
      hmr: process.env.DISABLE_HMR !== 'true',
      watch: process.env.DISABLE_HMR === 'true' ? null : {},
    },
  };
});
