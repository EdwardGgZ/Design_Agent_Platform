// OpenHarness 主 agent 模型切换（spec design-agent-video：双通道）。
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
