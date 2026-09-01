// 主题与密度偏好（change: add-frontend-theme-density-a11y）。
//
// 主题三态：light | dark | system（默认 system，跟随 prefers-color-scheme 并响应
// 其运行时变化）；持久化到 localStorage 键 design-agent.theme。
// 密度两档：comfortable | compact（默认 comfortable）；键 design-agent.density。
// 生效方式：在 <html> 上写 data-theme / data-density 属性，与 tailwind.config.ts
// 声明的 [data-theme="dark"] 选择器一致；首屏防闪脚本见 index.html。
//
// localStorage 在隐私模式下可能抛错 → 全部读写用 try/catch 包裹并降级为默认值。

import { useCallback, useEffect, useState } from 'react';

export type ThemePref = 'light' | 'dark' | 'system';
export type Density = 'comfortable' | 'compact';

const THEME_KEY = 'design-agent.theme';
const DENSITY_KEY = 'design-agent.density';

/** 系统深色模式查询（SSR / 老浏览器无 matchMedia 时降级为 false）。 */
function systemPrefersDark(): boolean {
  try {
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false;
  } catch {
    return false;
  }
}

function readPref(): ThemePref {
  try {
    const v = localStorage.getItem(THEME_KEY);
    if (v === 'light' || v === 'dark' || v === 'system') return v;
  } catch {
    // ignore
  }
  return 'system';
}

function readDensity(): Density {
  try {
    const v = localStorage.getItem(DENSITY_KEY);
    if (v === 'compact' || v === 'comfortable') return v;
  } catch {
    // ignore
  }
  return 'comfortable';
}

export interface ThemeController {
  /** 偏好值（可能是 system）。 */
  theme: ThemePref;
  /** 实际生效主题（system 解析后）。 */
  resolved: 'light' | 'dark';
  density: Density;
  setTheme: (t: ThemePref) => void;
  /** 循环切换 light → dark → system。 */
  cycleTheme: () => void;
  setDensity: (d: Density) => void;
}

export function useTheme(): ThemeController {
  const [theme, setThemeState] = useState<ThemePref>(readPref);
  const [density, setDensityState] = useState<Density>(readDensity);
  const [systemDark, setSystemDark] = useState<boolean>(systemPrefersDark);

  // 跟随系统偏好变化（仅 theme==='system' 时影响实际渲染）
  useEffect(() => {
    if (!window.matchMedia) return;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = (e: MediaQueryListEvent) => setSystemDark(e.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const resolved: 'light' | 'dark' =
    theme === 'system' ? (systemDark ? 'dark' : 'light') : theme;

  // 应用到 <html>：暗色写 data-theme="dark"，亮色移除该属性
  useEffect(() => {
    const root = document.documentElement;
    if (resolved === 'dark') root.setAttribute('data-theme', 'dark');
    else root.removeAttribute('data-theme');
  }, [resolved]);

  useEffect(() => {
    const root = document.documentElement;
    if (density === 'compact') root.setAttribute('data-density', 'compact');
    else root.removeAttribute('data-density');
  }, [density]);

  const setTheme = useCallback((t: ThemePref) => {
    setThemeState(t);
    try {
      localStorage.setItem(THEME_KEY, t);
    } catch {
      // ignore
    }
  }, []);

  const cycleTheme = useCallback(() => {
    setTheme(theme === 'light' ? 'dark' : theme === 'dark' ? 'system' : 'light');
  }, [theme, setTheme]);

  const setDensity = useCallback((d: Density) => {
    setDensityState(d);
    try {
      localStorage.setItem(DENSITY_KEY, d);
    } catch {
      // ignore
    }
  }, []);

  return { theme, resolved, density, setTheme, cycleTheme, setDensity };
}
