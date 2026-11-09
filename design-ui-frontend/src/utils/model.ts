// OpenHarness 主 agent 模型切换。
// 候选列表由前端常量维护（对齐 OpenHarness CLAUDE_MODEL_ALIAS_OPTIONS 中
// 可通过 extra_oh_args 白名单校验的别名；[1m] 变体含 shell 元字符被排除）。

export interface ModelOption {
  /** oh --model 的 alias 或完整模型 ID；null 表示后端默认。 */
  value: string | null;
  label: string;
  description: string;
}

export const DEFAULT_MODEL_LABEL = 'DeepSeek V4 Flash';

/** 默认模型 value（创建会话 / 平台级 selectedModel 兜底）。 */
export const DEFAULT_MODEL = 'deepseek-v4-flash';

// 自建 / OpenAI 兼容网关（model_gateway_*）按 --model 名称路由到具体模型。
// 下列 value 即传给 oh 的 --model 名称，后端会据此注入网关 base_url/api_key/api_format。
export const OH_MODEL_OPTIONS: readonly ModelOption[] = [
  { value: 'deepseek-v4-flash', label: 'DeepSeek V4 Flash', description: 'DeepSeek V4 Flash（网关路由）' },
  { value: 'deepseek-v4-pro', label: 'DeepSeek V4 Pro', description: 'DeepSeek V4 Pro（网关路由）' },
];

/**
 * 多模态模型名（下拉项需标注「(多模态)」并对悬停说明「可选图片」的模型）。
 * 名单来自 MODELS 注册表中的实际模型名；比对时统一 trim + 小写 + 去空白，
 * 容忍网关侧的大小写/空格书写差异（如 `qwen3.8-27b-ipe`）。
 */
const MULTIMODAL_MODEL_NAMES = ['Qwen3.8-27B-IPE', 'Qwen3.8-27B'];

/** 多模态模型在下拉项名称后的标注（前导空格是文案的一部分）。 */
const MULTIMODAL_SUFFIX = ' (多模态)';

// 图片扩展名（多模态模型额外放行）
export const IMAGE_EXTS = '.jpg,.jpeg,.png,.webp,.gif';
// 文档扩展名（所有模型均支持，html 必须在内）
export const DOC_EXTS = '.pdf,.docx,.pptx,.html,.md,.txt';

// 按当前模型返回文件选择器的 accept 字符串。
// 图片对所有主模型放开：主模型是多模态时直接看图；纯文本主模型由容器内配置的
// vision 模型（OPENHARNESS_VISION_*）先把图片转成文字描述，再交给主模型。
// isMultimodalModel 仍用于下拉项标注「(多模态)」与悬停说明。
export function acceptForModel(modelName?: string | null): string {
  void modelName; // 参数保留给调用方语义，当前不再按模型裁剪
  return `${DOC_EXTS},${IMAGE_EXTS}`;
}
/**
 * 每个模型的固定说明文案，悬停下拉项时浮出。
 * 键为模型名（比对时统一小写去空白，容忍网关侧书写差异）。
 * GLM 两条为规则 5（接入 GLM）预留：模型未出现在 OH_MODEL_OPTIONS /
 * MODELS 注册表前不会渲染，接入后自动生效，无需再改代码。
 */
export const MODEL_HINTS: Record<string, string> = {
  'deepseek-v4-flash': '文本模型，不支持图片输入，速度较快',
  'glm-5.3-flash': '多模态模型，支持图片输入或需求书中含有大量图片的需求',
  'glm-5.1': '文本模型，适合稳定性优先、复杂 HTML 结构生成，不支持图片输入，长页面原型一致性更好',
};

function normalizeModelName(name: string): string {
  return name.trim().toLowerCase().replace(/\s+/g, '');
}

/** 是否为多模态模型（按模型名精确匹配，不区分大小写）。 */
export function isMultimodalModel(name: string | null | undefined): boolean {
  if (!name) return false;
  const normalized = normalizeModelName(name);
  return MULTIMODAL_MODEL_NAMES.some((m) => normalizeModelName(m) === normalized);
}

/**
 * 取模型对应的说明文案；未登记的模型返回 null（下拉项不显示提示）。
 * 与 MODEL_HINTS 的键做归一化比对，模型名大小写/空格不影响命中。
 */
export function modelHintFor(name: string | null | undefined): string | null {
  if (!name) return null;
  const normalized = normalizeModelName(name);
  const hit = Object.entries(MODEL_HINTS).find(
    ([key]) => normalizeModelName(key) === normalized,
  );
  return hit ? hit[1] : null;
}

/**
 * 下拉展示用的模型名：多模态模型在原名后追加「(多模态)」。
 * 只影响显示态 —— 提交给后端的 `--model` / `/model` 仍是原始 value，
 * 已带后缀的入参不重复追加（避免「(多模态) (多模态)」）。
 */
export function modelDisplayLabel(label: string): string {
  if (!isMultimodalModel(label)) return label;
  return label.endsWith(MULTIMODAL_SUFFIX.trim()) ? label : `${label}${MULTIMODAL_SUFFIX}`;
}

/**
 * 通道①（建会话）：向 extra_oh_args 注入 `--model <name>`。
 * 用户已在高级参数中手写 --model 时以用户输入优先，不重复注入。
 */
export function withModelArg(args: string[], model: string | null): string[] {
  if (!model || args.includes('--model')) return args;
  return [...args, '--model', model];
}

/** 通道②（运行时切模）：经 WS submit 提交的斜杠命令文本。 */
export function modelSwitchCommand(model: string): string {
  return `/model ${model}`;
}

/**
 * 严格判定 `/model` 切换命令：仅 `/model` 本身或 `/model <name>`。
 *
 * 必须与后端 `_is_model_command`（backend/app/session/turn.py）同规则：
 * 宽松的 `startsWith('/model')` 会把 `/models` 这类普通输入误判为命令，
 * 而前端一旦按普通消息处理就会 `addUserMessage` 置 `turnActive=true`，
 * 后端却拦截为命令且不产出任何轮次终态帧 —— `turnActive` 永久卡死。
 */
export function isModelSwitchCommand(text: string): boolean {
  const t = text.trim();
  return t === '/model' || t.startsWith('/model ');
}
