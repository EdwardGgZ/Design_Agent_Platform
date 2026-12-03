// 公告配置：一条公告 = 一次投产的「平台更新通知」。
//
// 结构照需求文档：标题 + 时间 + 功能更新 + 缺陷修复。两个分节是**同一条公告
// 的两个部分**，不是两类公告 —— 一次投产既可能只修缺陷，也可能两者都有。
//
// 维护方式：发版时在 ANNOUNCEMENTS 顶部追加一条，id 必须唯一且不变 ——
// 已读状态按 id 存在浏览器本地，改 id 等于让所有人重新看到一次。
// 顺序即展示顺序（新的在前）；「最新一条」取数组首项。
//
// 面板只展示最近 MAX_ANNOUNCEMENTS 条（5）。数组可以一直往前堆历史记录，
// 超出部分用户看不到 —— 想保留可查的旧公告就留着，不想保留就删掉最老的几条。
//
// 本文件两套前端各一份（frontend/ 与 design-ui-frontend/，对应 /design_agent/
// 与 /design_ui/），只改一边会出现「换个入口进来公告不一样」。两份内容必须逐字相同。
// 两套之间**唯一**允许不同的配置是弹窗入口白名单，放在 config/notificationEntry.ts。
//
// 将来若改为后端下发（管理员填写）：把 ANNOUNCEMENTS 换成接口返回即可，
// 组件只依赖本文件的类型与函数，不需要改动。

export interface Announcement {
  /** 稳定 id（已读状态按它记录，发布后不要再改） */
  id: string;
  /** 弹窗标题，如「2026.11.26 平台更新通知」 */
  title: string;
  /** 发布时间（ISO 8601，排序与「全部清空」的时间下界都按它算） */
  at: string;
  /** 功能更新条目；某次投产没有就留空数组，弹窗不渲染该分节 */
  features: string[];
  /** 缺陷修复条目；同上 */
  fixes: string[];
}

/** 列表项的类型标签：一条公告整体是一次平台更新，不再分「功能/缺陷」两类。 */
export const ANNOUNCEMENT_KIND_LABEL = '平台更新';

/** 面板最多展示最近几条公告。更早的仍在 ANNOUNCEMENTS 里，只是不展示。 */
export const MAX_ANNOUNCEMENTS = 5;

export const ANNOUNCEMENTS: Announcement[] = [
  {
    id: 'ann-20261126',
    title: '2026.11.26 平台更新通知',
    at: '2026-11-26T11:30:00+08:00',
    features: [
      '存量页面编辑的上传按钮拆成两个：「上传已有页面」只传要改造的原型本身（HTML / Vue / 截图），'
        + '「上传文件」传改造要求（Word / PDF / 图片等）。参考页面、竞品截图不会再被误当成待改造的原型。',
      '产物生成完成后会通过任务中心和轻量提醒通知，点击可直接跳到对应会话并展开产物；'
        + '轮次因超时等异常结束、但产物已保留时，同样会提示，并标明「异常结束」。',
    ],
    fixes: [
      '修复一次上传多张超过 3MB 的图片导致对话中断、无法恢复的问题；'
        + '图片现在发送前自动压缩（长边 1600），你上传的原图不做任何改动。',
      '修复公告弹窗位置错乱、标题被裁掉半行的问题。',
    ],
  },
  {
    id: 'ann-20261120',
    title: '2026.11.20 平台更新通知',
    at: '2026-11-20T09:15:00+08:00',
    features: [
      '产物预览支持多轮切换：同一会话改过几版页面后，可在预览区顶部切换任意一轮的产物，历史版本不再互相覆盖。',
    ],
    fixes: [],
  },
];

/** 时间展示：2026.11.26 10:30（按浏览器本地时区，点分隔对齐行内文档写法）。 */
export function formatNoticeTime(iso: string, withSeconds = false): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n: number) => String(n).padStart(2, '0');
  const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
  const clock = withSeconds ? `${hm}:${p(d.getSeconds())}` : hm;
  return `${d.getFullYear()}.${p(d.getMonth() + 1)}.${p(d.getDate())} ${clock}`;
}
