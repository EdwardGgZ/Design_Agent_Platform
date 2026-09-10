// 拆分模型回复正文里的 <think> / <thinking> 思考段。
//
// 背景：思考型模型（混元 / DeepSeek 等）会把推理过程内联输出成
// `<think>…</think>` 再接正文。助手正文统一走 react-markdown 渲染，而它
// 未启用 raw HTML —— 标签会被当作普通文本原样显示，思考内容与正文挤在
// 同一个气泡里，标签本身也露出来（"直接换行一个气泡"）。
//
// 这里在渲染前把思考段切出来，由 AssistantStream 以灰色小字弱化展示。
//
// 两种残缺形态都要兜住：
// - 只有开标签：delta 逐段到达，`</think>` 还没到（流式未闭合）——正则以
//   `(?:<\/think(?:ing)?>|$)` 收尾，半截内容也算思考段，标签不外泄；
// - 只有尾标：开标签被上游 / 网关吞掉，只剩 `…</think>` ——此时没有起点
//   标记，退而求其次：把尾标之前的内容判为思考段（见 pushText）。

export interface ContentSegment {
  kind: 'text' | 'think';
  text: string;
}

/** 思考块：开标签（可带属性）→ 内容 → 闭标签或文本结尾（流式未闭合）。 */
const THINK_BLOCK = /<think(?:ing)?\b[^>]*>([\s\S]*?)(?:<\/think(?:ing)?>|$)/gi;

/** 孤儿尾标：开标签缺失时，尾标之前的内容即思考内容。 */
const ORPHAN_CLOSE = /^([\s\S]*?)<\/think(?:ing)?>/i;

/**
 * 孤儿尾标生效的最小内容长度：低于此值按正文处理。
 * 兜底无法区分「开标签被吞的思考内容」与「正文里正好写了 </think> 这几个
 * 字」，用长度过滤掉后者的常见形态（短句引用），代价是极短的思考内容
 * （<12 字）不会被弱化——此时标签当纯文本显示，无害。
 */
const ORPHAN_MIN_LEN = 12;

/** 把原始助手文本切成「正文 / 思考」交替的段；无思考标签时返回单段正文。 */
export function splitThinkSegments(raw: string): ContentSegment[] {
  if (!raw) return [];
  const out: ContentSegment[] = [];
  let cursor = 0;
  for (const m of raw.matchAll(THINK_BLOCK)) {
    const start = m.index ?? 0;
    if (start > cursor) pushText(out, raw.slice(cursor, start));
    push(out, 'think', m[1]);
    cursor = start + m[0].length;
  }
  if (cursor < raw.length) pushText(out, raw.slice(cursor));
  return out;
}

/** 正文段入列：先消化「没有开标签、只有尾标」的情形，其余才是正文。 */
function pushText(out: ContentSegment[], text: string): void {
  const m = ORPHAN_CLOSE.exec(text);
  if (!m || m[1].trim().length < ORPHAN_MIN_LEN) {
    push(out, 'text', text);
    return;
  }
  push(out, 'think', m[1]);
  pushText(out, text.slice(m[0].length));
}

function push(out: ContentSegment[], kind: ContentSegment['kind'], text: string): void {
  if (!text) return;
  out.push({ kind, text });
}
