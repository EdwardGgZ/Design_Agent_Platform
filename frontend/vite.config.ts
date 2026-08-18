import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// 所有页面/资源/API 统一挂在 /design_agent/ 前缀下（与生产网关一致）：
//   - base：构建产物资源引用（/assets/*、/GuipAPI.xc2.js 等）自动带前缀
//   - dev proxy：API/WS/健康请求剥离 /design_agent 前缀后转发到 design-agent-backend
//     (localhost:8001)。`ws: true` 让 /v1/sessions/{sid}/ws upgrade 透传。
export default defineConfig({
  base: '/design_agent/',
  plugins: [react(), tailwindcss()],
  server: {
    port: 3002,
    proxy: {
      '/design_agent/v1': {
        target: 'http://localhost:8001',
        changeOrigin: true,
        ws: true,
        rewrite: (path) => path.replace(/^\/design_agent/, ''),
      },
      '/design_agent/healthz': {
        target: 'http://localhost:8001',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/design_agent/, ''),
      },
      '/design_agent/readyz': {
        target: 'http://localhost:8001',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/design_agent/, ''),
      },
    },
  },
});
