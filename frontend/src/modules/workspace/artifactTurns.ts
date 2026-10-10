// 产物轮次派生（通用工作台）：从消息列表提取携带产物的轮次 + 预览轮次单一权威推导。

import type { Message } from '../../types/conversation';

/** 从消息列表提取已完成且携带产物的轮次索引（升序去重）。 */
export function extractArtifactTurns(messages: Message[]): number[] {
  const turns = new Set<number>();
  for (const m of messages) {
    if (m.kind === 'assistant' && m.hasArtifact && !m.streaming && m.turnIndex >= 0) {
      turns.add(m.turnIndex);
    }
  }
  return [...turns].sort((a, b) => a - b);
}

/**
 * 会话轮次索引 → 该产物在「产物序列」中的序号（1-based）。
 *
 * 展示用途：一个会话可能有多轮对话但仅部分轮产出产物（如第 2、4、6 轮），
 * 直接显示 `turnIndex + 1` 会让用户以为是「会话进行的第 N 轮」，与产物本身
 * 的先后次序脱节。改为「第 N 轮」（N = 该轮在 artifactTurns 中的位置，即产物序号），
 * 才是产物预览真正的「产物轮次」（文案沿用「轮」，即便与会话轮不匹配）。turnIndex 不在序列中时回退 1（单产物兜底）。
 */
export function artifactOrdinal(turns: number[], turnIndex: number): number {
  const idx = turns.indexOf(turnIndex);
  return idx >= 0 ? idx + 1 : 1;
}

/**
 * 多轮产物预览「当前预览轮次」派生规则（activeTurn 单一权威）。
 *
 * `activeTurn` 由 **turn lifecycle**（conversation.turnActive）与 **artifactTurns**
 * （latestArtifact）两个异步来源推导，但本纯函数**不依赖两者的到达时序**，对任意
 * 输入稳定收敛到正确轮次——这是修复「乱序到达导致 activeTurn 停在首轮」的核心：
 *
 *   1. 无产物轮（artifactTurns 空）            → null（预览占位）
 *   2. 用户在当前 artifact 集合下主动钉选某轮   → 保持该轮（pinned）
 *   3. 否则（首屏 / 未钉选 / 新产物轮到达后解除钉选）→ 最新轮（artifactTurns 末位）
 *
 * 派生优先级（高 → 低）：用户主动选择历史轮次 > 首屏默认最新 > 新 artifact 自动最新。
 *
 * @param current        当前 activeTurn（可能为 null 或用户钉选的历史轮）
 * @param artifactTurns  所有带产物的轮次索引（升序）
 * @param pinned         用户是否在「当前 artifact 集合」下主动钉选了某历史轮
 */
export function resolveActiveTurn(
  current: number | null,
  artifactTurns: number[],
  pinned: boolean,
): number | null {
  if (artifactTurns.length === 0) return null;
  if (pinned && current !== null && artifactTurns.includes(current)) return current;
  return artifactTurns[artifactTurns.length - 1];
}
