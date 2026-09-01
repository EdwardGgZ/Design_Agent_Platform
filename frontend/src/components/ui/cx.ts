/** 类名拼接（零依赖替代 clsx）：过滤 falsy 后以空格连接。 */
export function cx(
  ...parts: Array<string | false | null | undefined>
): string {
  return parts.filter(Boolean).join(' ');
}
