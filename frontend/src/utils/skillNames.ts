// 后端/oh 英文技能名 → 简略中文展示名。
// 仅用于聊天内「调用技能」卡片展示：不暴露原始技能名（技能目录名 / 子技能名，
// 如 design-taste-frontend / product-launch-video 等），统一映射为中性中文名。
// 未知技能同样不暴露原文，回退到通用的「设计技能」。

const SKILL_NAME_ZH: Record<string, string> = {
  // 三大设计技能
  'design-taste-frontend': '网页设计技能',
  'drawio-skill': '图表设计技能',
  hyperframes: '视频生成技能',
  // 通用辅助技能
  'read-document': '文档解析技能',
  icons: '图标辅助技能',
  'h3-prompt-writing': '提示词辅助技能',
  docs: '文档辅助技能',
  // hyperframes 子技能：统一归入「视频生成技能」，不暴露具体子技能名
  'embedded-captions': '视频生成技能',
  'faceless-explainer': '视频生成技能',
  figma: '视频生成技能',
  'general-video': '视频生成技能',
  'hyperframes-animation': '视频生成技能',
  'hyperframes-audio': '视频生成技能',
  'hyperframes-cli': '视频生成技能',
  'hyperframes-core': '视频生成技能',
  'hyperframes-creative': '视频生成技能',
  'hyperframes-keyframes': '视频生成技能',
  'hyperframes-registry': '视频生成技能',
  'media-use': '视频生成技能',
  'motion-graphics': '视频生成技能',
  'music-to-video': '视频生成技能',
  'pr-to-video': '视频生成技能',
  'product-launch-video': '视频生成技能',
  'qwen3-asr': '视频生成技能',
  'qwen3-tts': '视频生成技能',
  'remotion-to-hyperframes': '视频生成技能',
  slideshow: '视频生成技能',
  'talking-head-recut': '视频生成技能',
};

/** 兜底：未知/未登记技能不暴露原文。 */
const SKILL_FALLBACK_ZH = '设计技能';

/** 技能输入值 → 简略中文展示名；空值返回 null（不渲染技能名）。 */
export function skillDisplayName(raw: string | null | undefined): string | null {
  if (!raw || !raw.trim()) return null;
  // skill 字段偶见带路径前缀（如 "hyperframes/product-launch-video"），取末段
  const name = raw.trim().split('/').pop() ?? '';
  if (!name) return null;
  return SKILL_NAME_ZH[name] ?? SKILL_FALLBACK_ZH;
}