// 拆分模型回复里的 </think> 尾标。
//
// 该模型思考结束后只在正文里输出尾标 `</think>`（没有开标签），实际只有
// 三种位置：
// - 回复开头：`</think>正文`          → 无思考段，正文照常
// - 回复末尾：`思考内容</think>`       → 思考内容进灰色折叠块
// - 单独一行（正文中间）：`思考</think>正文` → 尾标前思考、之后正文
//
// 规则统一：把 </think> 当「思考 / 正文」分隔符 —— 尾标之前的内容都是思考
// 段（灰字可折叠），最后一个尾标之后才是正文；尾标本身一律丢弃，绝不作为
// 文本显示。助手正文走 react-markdown 且未启用 raw HTML，不切的话标签会
// 连同思考内容一起以纯文本露出（"直接换行一个气泡"）。
//
// 流式期间尾标未到时整段按正文显示，尾标到达后前文跳入折叠块（一次重渲染）。

export interface ContentSegment {
  kind: 'text' | 'think';
  text: string;
}

/** 尾标（思考 / 正文分隔符）。 */
const CLOSE_TAG = /<\/think>/gi;

/**
 * 截掉正文尾部的半截尾标：流式 delta 可能把 `</think>` 劈成 `</thi` + `nk>`
 * 两帧，前一帧里半截标签会作为文本闪现。截掉后不渲染，下一帧全文重算自愈
 * （代价：若最终定格文本里真有 `</thi` 这类残缺串会被吞，概率极低）。
 */
function stripPartialCloseTag(text: string): string {
  for (let len = Math.min(text.length, 7); len >= 1; len--) {
    const tail = text.slice(-len);
    if (tail[0] !== '<') continue;
    if ('</think>'.startsWith(tail) && tail.length < 8) return text.slice(0, -len);
  }
  return text;
}

export function splitThinkSegments(raw: string): ContentSegment[] {
  if (!raw) return [];
  const parts = raw.split(CLOSE_TAG);
  // 没有尾标：整段就是正文（仍需截掉尾部半截尾标 —— 流式中 `</thi` 正在到达）
  if (parts.length === 1) return [{ kind: 'text', text: stripPartialCloseTag(raw) }];

  const out: ContentSegment[] = [];
  // 最后一个尾标之前的部分都是思考内容（空段跳过：开头尾标 / 连续尾标）
  for (let i = 0; i < parts.length - 1; i++) {
    if (parts[i].trim()) out.push({ kind: 'think', text: parts[i] });
  }
  // 最后一个尾标之后是正文
  const body = parts[parts.length - 1];
  if (body) out.push({ kind: 'text', text: stripPartialCloseTag(body) });
  return out;
}
