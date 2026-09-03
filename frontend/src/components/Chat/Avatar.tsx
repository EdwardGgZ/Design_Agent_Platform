// 对话头像 —— 样式对齐「对话详情优化.html」：
//   智能体：紫罗兰渐变圆角方块（135° #8b5cf6→#6366f1）+ 顶部高光 + 魔方图标
//   用户  ：青柠渐变正圆（135° #84cc16→#16a34a）+ 顶部高光 + 人物图标
// 图片（GUIP 头像 / 能力域头像）仍优先；缺失或加载失败时回退为对应图标而非文字。
// 高光与图标通过 .msg-avatar::before / 组件内 SVG 呈现，见 demo.css。

import { useEffect, useState, type CSSProperties } from 'react';
import { Box, User } from 'lucide-react';

export interface AvatarProps {
  /** 头像图片地址（可选）。为空或加载失败时回退为图标。 */
  src?: string;
  /** 语义变体，决定图标与配色（agent=魔方 / user=人物）。 */
  variant: 'user' | 'agent';
  /** 附加类名（如思考中的呼吸动画）。 */
  className?: string;
  /**
   * 附加样式。注意：头像的悬出定位请用 style 而非 Tailwind 类 ——
   * .msg-avatar 的 position 定义在非 @layer 的 demo.css，优先级恒高于
   * Tailwind utilities 层的 .absolute，类里的 left/top 即使生效也会在
   * position 仍是 relative 时造成错位。inline style 优先级最高，可同时
   * 覆盖 position 与偏移。
   */
  style?: CSSProperties;
}

export function Avatar({ src, variant, className, style }: AvatarProps) {
  const [broken, setBroken] = useState(false);
  // src 变化（切换用户 / 更新头像）后允许重新尝试加载
  useEffect(() => setBroken(false), [src]);

  const cls = `msg-avatar msg-avatar-${variant}${className ? ` ${className}` : ''}`;
  return (
    <span className={cls} style={style} aria-hidden>
      {src && !broken ? (
        <img src={src} alt="" className="msg-avatar-img" onError={() => setBroken(true)} />
      ) : variant === 'agent' ? (
        // 魔方图标（原型 .avatar.agent svg），随容器缩放
        <Box className="msg-avatar-ico" strokeWidth={2.2} />
      ) : (
        <User className="msg-avatar-ico" strokeWidth={2.2} />
      )}
    </span>
  );
}
