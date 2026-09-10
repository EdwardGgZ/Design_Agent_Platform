// 拆分模型回复正文里的 <think> / <thinking> 思考段。
//
// 背景：思考型模型（混元 / DeepSeek 等）把推理过程内联输出成
// `<think>…</think>` 后接正文。助手正文走 react-markdown 渲染，未启用
// raw HTML —— 标签会被当纯文本显示，思考内容与正文挤在同一个气泡里，
// 标签也露出来（"直接换行一个气泡"）。这里在渲染前切段，由
// AssistantStream 把思考段以灰色小字弱化展示。
//
// 现实里这套标签经常残缺，一次性扫全才稳：
// - `<think>…</think>`（完整配对 / `<thinking>` 变体）：最常见
// - 只有开标签（流式未闭合）：半截内容归思考段，避免标签外泄
// - 只有尾标：开标签被上游 / 网关吞掉，闭标签之前的内容算思考
// - 多个独立尾标（如 `A</think>B</think>C`）：逐个识别，绝不漏
//
// 一次性状态机比「先正则切完整块、再扫孤儿」的两阶段方案稳：后者会在多
// 个连续孤儿闭标签时只消化第一个，剩下的 `</think>` 仍当文本显示。
// 状态机按字符流推进，任意位置的标签都按当前模式（think / text）正确归类。

export interface ContentSegment {
  kind: 'text' | 'think';
  text: string;
}

/** 所有 think 标签（开 / 闭 / 两种变体）。 */
const THINK_TAG = /<think(?:ing)?\b[^>]*>|<\/think(?:ing)?>/gi;

/**
 * 孤儿尾标把「之前内容」判为思考的最小长度。
 * 兜底无法区分「开标签被吞的思考」与「正文里正好写了 </think>」——
 * 用长度过滤后者短句，代价是极短思考段（< 12 字）不弱化，仅以正文
 * 显示；无论如何，闭标签本身都会被丢弃，不会再出现裸 `</think>` 行。
 */
const ORPHAN_PROMOTE_MIN_LEN = 12;

export function splitThinkSegments(raw: string): ContentSegment[] {
  if (!raw) return [];
  const out: ContentSegment[] = [];
  let cursor = 0;
  let inThink = false;
  let thinkStart = 0;

  for (const m of raw.matchAll(THINK_TAG)) {
    const start = m.index ?? 0;
    const tag = m[0];
    const isClose = tag.startsWith('</');

    if (inThink) {
      if (isClose) {
        out.push({ kind: 'think', text: raw.slice(thinkStart, start) });
        cursor = start + tag.length;
        inThink = false;
      }
      // 嵌套开标签：继续等闭标签
      continue;
    }

    if (isClose) {
      // 孤儿闭标签：丢弃标签；之前的内容足够长则升格为思考段
      const before = raw.slice(cursor, start);
      if (before.length > 0) {
        if (before.trim().length >= ORPHAN_PROMOTE_MIN_LEN) {
          out.push({ kind: 'think', text: before });
        } else {
          out.push({ kind: 'text', text: before });
        }
      }
      cursor = start + tag.length;
    } else {
      // 开标签：先结算之前的正文
      if (start > cursor) {
        out.push({ kind: 'text', text: raw.slice(cursor, start) });
      }
      cursor = start + tag.length;
      thinkStart = cursor;
      inThink = true;
    }
  }

  // 结尾剩余
  const remaining = raw.slice(cursor);
  if (inThink) {
    // 流式未闭合：整段当思考
    out.push({ kind: 'think', text: remaining });
  } else if (remaining.length > 0) {
    out.push({ kind: 'text', text: remaining });
  }

  return out;
}
