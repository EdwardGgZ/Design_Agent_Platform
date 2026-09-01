// 对话头像：优先渲染图片，图片缺失或加载失败时回退为文字徽标
// （用户「用户」/ 设计智能体「设计」）—— 头像资源尚未接入时也有稳定的视觉锚点。

import { useEffect, useState } from 'react';

export interface AvatarProps {
  /** 头像图片地址（可选）。为空或加载失败时回退为文字。 */
  src?: string;
  /** 文字回退内容（如「用户」/「设计」）。 */
  fallback: string;
  /** 语义变体，决定回退徽标的配色。 */
  variant: 'user' | 'agent';
  /** 附加类名（如思考中的呼吸动画）。 */
  className?: string;
}

export function Avatar({ src, fallback, variant, className }: AvatarProps) {
  const [broken, setBroken] = useState(false);
  // src 变化（切换用户 / 更新头像）后允许重新尝试加载
  useEffect(() => setBroken(false), [src]);

  const cls = `msg-avatar msg-avatar-${variant}${className ? ` ${className}` : ''}`;
  return (
    <span className={cls} aria-hidden>
      {src && !broken ? (
        <img src={src} alt="" className="msg-avatar-img" onError={() => setBroken(true)} />
      ) : (
        fallback
      )}
    </span>
  );
}
