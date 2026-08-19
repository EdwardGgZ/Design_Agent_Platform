import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// 所有页面/资源/API 统一挂在 /design_agent/ 前缀下（与生产网关一致）：
//   - base：构建产物资源引用（/assets/*、/GuipAPI.xc2.js 等）自动带前缀
// 注意：已取消 dev proxy —— backend 端口不再发布到宿主机（见 docker-compose.yml），
// dev server 无法直连后端。本地调试统一走生产链路：
//   docker compose up -d design-frontend 后访问 http://localhost:5175
//   （或经 gateway:80 的 http://localhost/design_agent/）
export default defineConfig({
  base: '/design_agent/',
  plugins: [react(), tailwindcss()],
});
