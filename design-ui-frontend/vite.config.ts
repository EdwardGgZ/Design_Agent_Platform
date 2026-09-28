import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// 本工程是独立拆分出来的**单入口**前端（只承载网页原型设计），因此 base 是常量，
// 不再有「按构建模式切换前缀」那套机制。
//
// 前缀的传播全部从 base 派生，改这一处即可，不存在第二个需要同步的地方：
//   - 静态资源引用：index.html 的 %BASE_URL%（/assets/*、GuipAPI.xc2.js、favicon）
//   - 路由 basename：src/router.tsx
//   - 前缀剥离：src/platform/registry.tsx 的 stripBasePath
//   - API / WS 基址：src/utils/constants.ts 的 API_BASE_PATH
// 前三条是 vite 的既有行为，第四条是本工程刻意写成读 import.meta.env.BASE_URL 的：
// 只改 base 而漏改 API 路径，页面能正常打开但所有接口 404，症状极隐蔽。
//
// 该前缀必须与**对外 URL** 的前缀一致。经平台网关访问时是
// http://<host>:8848/design_ui/ —— 网关剥掉 /design_ui/ 再转发到本容器（:80），
// 容器内 nginx 看到的始终是根路径（见 nginx.conf.template）。
//
// 若要改成独立域名 / 根路径部署：把下面这行改成 '/'，重新构建即可；资源与 API
// 路径都会跟随（路由 basename 与 stripBasePath 的实现见上述两个源文件）。
const BASE = '/design_ui/';

export default defineConfig({
  base: BASE,
  plugins: [react(), tailwindcss()],
});
