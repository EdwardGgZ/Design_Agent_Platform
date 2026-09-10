// 身份缺失阻断页：URL ?User= / GUIP / 本地持久化三者都拿不到登录名时挂载
// （不再降级 'local-dev' 假身份）。独立成文件：main.tsx 内定义组件会触发
// react-refresh/only-export-components 告警。
//
// 文案面向最终用户：`?User=` 是开发 / 联调后门，不得在页面上提示，这里只
// 引导用户从内网门户进入并联系管理员。

import type { CSSProperties } from 'react';
import { useAuthStore } from '../store/authStore';

const card: CSSProperties = {
  maxWidth: 520,
  margin: '18vh auto',
  padding: '28px 32px',
  borderRadius: 12,
  background: '#fff',
  boxShadow: '0 8px 32px rgba(15, 23, 42, 0.12)',
  fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif',
  color: '#0f172a',
  lineHeight: 1.7,
};

const btn: CSSProperties = {
  marginTop: 18,
  padding: '8px 16px',
  borderRadius: 8,
  border: '1px solid #cbd5e1',
  background: '#f8fafc',
  cursor: 'pointer',
  fontSize: 14,
};

export function IdentityMissing() {
  return (
    <div style={card}>
      <h1 style={{ margin: '0 0 12px', fontSize: 20 }}>未获取到用户身份</h1>
      <p style={{ margin: 0, fontSize: 14 }}>
        请从GUWP门户重新进入本平台。若反复出现此提示，请联系系统管理员处理。
      </p>
      <button
        type="button"
        style={btn}
        onClick={() => {
          // 清掉本机残留身份（persist 落盘）后重载，重新走一遍身份解析
          useAuthStore.getState().clearGuipUser();
          window.location.reload();
        }}
      >
        重试
      </button>
    </div>
  );
}
