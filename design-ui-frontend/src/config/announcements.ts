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
    id: 'ann-20261211',
    title: '2026.12.11 平台更新通知',
    at: '2026-12-11T20:00:00+08:00',
    features: [
      '首页新增「存量需求编辑」专区，支持上传 mhtml、html、jpg 等多种格式的存量页面文件，并在此基础上生成 html 原型。',
      '生成新原型模块支持选择多种模式，新增「行内 PC 端规范」和「行内移动端规范」两种模式，用户可按需选择生成原型的设计风格。',
      '支持一次性上传多个文件。',
      '新增任务中心、公告通知功能，展示最新的任务消息与公告信息。',
    ],
    fixes: [
      '解决偶现的原型生成产物丢失问题。',
      '解决标题栏过长遮挡其他按钮的问题。',
    ],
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
