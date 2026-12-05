import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Everything is bundled locally: no CDN, font or tile-server URLs anywhere.
export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5173 },
  preview: { host: '127.0.0.1', port: 4173 },
  build: { target: 'es2022', sourcemap: false },
});
