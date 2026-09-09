// 文本判空工具：模型偶尔会输出「只有空白字符」的内容（空格、换行、制表、
// 全角空格、NBSP），这类内容不应渲染成助手气泡，也不应进入消息列表。

/**
 * 文本是否为空白：空串 / null / undefined，或仅由空白字符组成
 * （空格、\t、\n、\r、NBSP \u00a0、全角空格 \u3000）。
 */
export function isBlankText(text: string | null | undefined): boolean {
  if (!text) return true;
  return /^[\s\u00a0\u3000]*$/.test(text);
}
