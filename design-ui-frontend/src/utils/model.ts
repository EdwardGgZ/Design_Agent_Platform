// OpenHarness 主 agent 模型切换。
// 候选列表由前端常量维护（对齐 OpenHarness CLAUDE_MODEL_ALIAS_OPTIONS 中
// 可通过 extra_oh_args 白名单校验的别名；[1m] 变体含 shell 元字符被排除）。

export interface ModelOption {
  /** oh --model 的 alias 或完整模型 ID；null 表示后端默认。 */
  value: string | null;
  label: string;
  description: string;
  /** 是否多模态（后端 MODELS 的 multimodal 标记，经 /model-types 下发）。 */
  multimodal?: boolean;
  /** 允许使用该模型的 session_type 列表；空数组表示所有界面通用。 */
  sessionTypes?: string[];
}

/** 按 sessionType 过滤可用模型；无匹配时回退全量以防下拉为空。 */
export function filterModelOptions(
  options: readonly ModelOption[],
  sessionType?: string | null,
): readonly ModelOption[] {
  if (!sessionType || options.length === 0) return options;
  const filtered = options.filter(
    (o) => !o.sessionTypes || o.sessionTypes.length === 0 || o.sessionTypes.includes(sessionType),
  );
  return filtered.length > 0 ? filtered : options;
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

/** 多模态模型在下拉项名称后的标注（前导空格是文案的一部分）。 */
const MULTIMODAL_SUFFIX = ' (多模态)';

// 图片扩展名（多模态模型额外放行）
export const IMAGE_EXTS = '.jpg,.jpeg,.png,.webp,.gif';
// 文档扩展名（所有模型均支持，html 必须在内）
export const DOC_EXTS = '.pdf,.docx,.pptx,.html,.md,.txt';

// 图片对所有主模型放开：多模态模型直接看图，其余由平台 vision 模型转文字。
export function acceptForModel(modelName?: string | null): string {
  void modelName;
  return `${DOC_EXTS},${IMAGE_EXTS}`;
}

// 「待改页面」的扩展名（后端 SUPPORTED_SOURCE_EXTS 同源白名单）。
// 与 DOC_EXTS 分开：.html 两边都有但语义相反（这边不解析，直接交给 Agent 改）。
// .mhtml / .mht 是浏览器「网页，单个文件」，上传后由后端转成 .html 再作为
// 改造基线；不含 .vue —— 存量页面拿到的是线上页面，而不是跑不起来的组件源码。
export const SOURCE_EXTS = ['.html', '.mhtml', '.mht', '.png', '.jpg', '.jpeg'] as const;

/** 上传角色：source = 待改页面本身（编辑专区），requirement = 需求资料（默认）。 */
export type UploadRole = 'requirement' | 'source';

/** 建会话前暂存的文件：角色由用户点的那个上传按钮决定。 */
export interface PendingUpload {
  file: File;
  role: UploadRole;
}

/**
 * 上传控件的 accept 值：由按钮角色决定。
 *
 * 编辑专区是两个按钮、各管一类 —— 页面按钮只收页面源码与截图，资料按钮收
 * 文档与图片。图片两边都收是故意的：按钮①的截图是「要改的页面现在长什么样」，
 * 按钮②的截图是「想改成什么样」的参考图，扩展名相同但语义相反，只能由按钮区分。
 */
export function acceptForUploadRole(role?: UploadRole): string {
  return role === 'source' ? SOURCE_EXTS.join(',') : acceptForModel();
}

/**
 * 文件名是否落在该按钮的白名单里（accept 的同源判断）。
 *
 * `accept` 只影响系统文件对话框的默认过滤，用户切到「所有文件」照样能选中
 * .vue 之类不在名单里的类型；选完在这里再挡一次，不用等上传到后端才被
 * 白名单 400 打回。
 */
export function isAcceptedForRole(name: string, role?: UploadRole): boolean {
  const dot = name.lastIndexOf('.');
  if (dot < 0) return false;
  const ext = name.slice(dot).toLowerCase();
  return acceptForUploadRole(role).split(',').includes(ext);
}

/** 是否为多模态模型（由后端 /model-types 的 multimodal 字段给出）。 */
export function isMultimodalModel(option: Pick<ModelOption, 'multimodal'>): boolean {
  return !!option.multimodal;
}

/** 下拉展示名：多模态模型追加「(多模态)」；提交给后端的仍是原始 value。 */
export function modelDisplayLabel(option: Pick<ModelOption, 'label' | 'multimodal'>): string {
  return option.multimodal ? `${option.label}${MULTIMODAL_SUFFIX}` : option.label;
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
