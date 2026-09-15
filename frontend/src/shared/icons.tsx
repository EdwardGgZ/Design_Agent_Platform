// demo 内联 SVG 图标库（与 demo/设计智能体平台.html 的图标一致）。
// 统一 currentColor 描边，尺寸由外层 CSS 控制。

import type { SVGProps } from 'react';

type IconProps = SVGProps<SVGSVGElement>;

const base = {
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeLinecap: 'round',
  strokeLinejoin: 'round',
} as const;

/** 平台 logo（饺子，与「饺小创 Dumpling Work」HTML .brand-logo 的饺子 SVG 一致）。 */
export function LogoIcon(props: IconProps) {
  return (
    <svg viewBox="0 0 44 44" fill="none" xmlns="http://www.w3.org/2000/svg" {...props}>
      {/* 饺子主体 */}
      <path d="M22 10 C14 10 8 17 8 25 C8 33 15 38 22 38 C29 38 36 33 36 25 C36 17 30 10 22 10 Z" fill="#1B5BA8" opacity="0.1" />
      <path d="M22 10 C14 10 8 17 8 25 C8 33 15 38 22 38 C29 38 36 33 36 25 C36 17 30 10 22 10 Z" stroke="#1B5BA8" strokeWidth="2" fill="none" />
      {/* 饺子褶皱 */}
      <path d="M13 18 Q16 14 19 18" stroke="#1B5BA8" strokeWidth="1.5" strokeLinecap="round" fill="none" />
      <path d="M19 18 Q22 14 25 18" stroke="#1B5BA8" strokeWidth="1.5" strokeLinecap="round" fill="none" />
      <path d="M25 18 Q28 14 31 18" stroke="#1B5BA8" strokeWidth="1.5" strokeLinecap="round" fill="none" />
      {/* 创意星星 */}
      <path d="M30 28 L31.5 31 L34.5 31.5 L32.2 33.8 L32.8 36.8 L30 35.3 L27.2 36.8 L27.8 33.8 L25.5 31.5 L28.5 31 Z" fill="#E08A3C" />
    </svg>
  );
}

/** 首页图标（房子，配色与 LogoIcon 一致：品牌蓝描边 + 浅蓝填充 + 橙色点缀）。 */
export function HomeIcon(props: IconProps) {
  return (
    <svg viewBox="0 0 44 44" fill="none" xmlns="http://www.w3.org/2000/svg" {...props}>
      {/* 房屋整体浅色填充（屋顶 + 房身轮廓） */}
      <path
        d="M6.5 22.5 L22 8.5 L37.5 22.5 H33.5 V32.5 A4 4 0 0 1 29.5 36.5 H14.5 A4 4 0 0 1 10.5 32.5 V22.5 Z"
        fill="#1B5BA8"
        opacity="0.1"
      />
      {/* 屋顶 */}
      <path
        d="M6.5 22.5 L22 8.5 L37.5 22.5"
        stroke="#1B5BA8"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeLinejoin="round"
        fill="none"
      />
      {/* 房身 */}
      <path
        d="M10.5 22.5 V32.5 A4 4 0 0 0 14.5 36.5 H29.5 A4 4 0 0 0 33.5 32.5 V22.5"
        stroke="#1B5BA8"
        strokeWidth="2"
        strokeLinecap="round"
        fill="none"
      />
      {/* 门（橙色点缀，呼应 logo 创意星星） */}
      <rect x="19" y="26" width="6" height="10.5" rx="2.2" fill="#E08A3C" />
    </svg>
  );
}

export function BackIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={2} {...props}>
      <path d="M19 12H5M12 19l-7-7 7-7" />
    </svg>
  );
}

export function ArrowRightIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={2} {...props}>
      <path d="M5 12h14M12 5l7 7-7 7" />
    </svg>
  );
}

export function PlusIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={2} {...props}>
      <line x1="12" y1="5" x2="12" y2="19" />
      <line x1="5" y1="12" x2="19" y2="12" />
    </svg>
  );
}

export function ChatIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={2} {...props}>
      <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
    </svg>
  );
}

export function MonitorIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={2} {...props}>
      <rect x="2" y="3" width="20" height="14" rx="2" ry="2" />
      <line x1="8" y1="21" x2="16" y2="21" />
      <line x1="12" y1="17" x2="12" y2="21" />
    </svg>
  );
}

/** 网页原型界面生成助手模块图标。 */
export function UiModuleIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={1.8} {...props}>
      <rect x="3" y="3" width="18" height="18" rx="2" ry="2" />
      <line x1="3" y1="9" x2="21" y2="9" />
      <line x1="9" y1="21" x2="9" y2="9" />
    </svg>
  );
}

/** Drawio 设计模块图标。 */
export function DrawioModuleIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={1.8} {...props}>
      <rect x="3" y="3" width="7" height="7" />
      <rect x="14" y="3" width="7" height="7" />
      <rect x="3" y="14" width="7" height="7" />
      <rect x="14" y="14" width="7" height="7" />
      <line x1="10" y1="6.5" x2="14" y2="6.5" />
      <line x1="6.5" y1="10" x2="6.5" y2="14" />
      <line x1="17.5" y1="10" x2="17.5" y2="14" />
      <line x1="10" y1="17.5" x2="14" y2="17.5" />
    </svg>
  );
}

/** 文本生成视频模块图标。 */
export function VideoModuleIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={1.8} {...props}>
      <polygon points="23 7 16 12 23 17 23 7" />
      <rect x="1" y="5" width="15" height="14" rx="2" ry="2" />
    </svg>
  );
}

/** 个人空间模块图标。 */
export function SpaceModuleIcon(props: IconProps) {
  return (
    <svg {...base} strokeWidth={1.8} {...props}>
      <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
      <circle cx="12" cy="7" r="4" />
    </svg>
  );
}
