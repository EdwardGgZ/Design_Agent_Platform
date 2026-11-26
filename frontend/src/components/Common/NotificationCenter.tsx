// 顶栏通知中心：消息通知（产物更新）+ 公告通知（平台更新通知）。
//
// 三层交互：
//   ① 铃铛入口：生成中显示呼吸红点，有未读显示数字，两者都没有则无标记。
//   ② 下拉面板：两个 tab 分别列消息 / 公告；公告项点击展开正文；底部「全部清空」
//      「一键已读」只作用于当前 tab。
//   ③ 两个浮层：公告首次进入弹窗（仅最新一条未读）、产物生成完成可点击浮层。
//
// 公告的正文不是一段话，而是「功能更新 / 缺陷修复」两个分节 —— 一条公告对应
// 一次投产，两者可以只有其一（见 config/announcements.ts）。
//
// 跨会话：消息通知来自全局 conversationStore，本页切到别的会话也在监听，
// 点通知会跳回对应会话并自动打开产物预览。

import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { Lightbulb, PencilLine } from 'lucide-react';
import {
  ANNOUNCEMENT_KIND_LABEL,
  formatNoticeTime,
  type Announcement,
} from '../../config/announcements';
import { getAgentBySessionType } from '../../platform/registry';
import { useConversationStore } from '../../store/conversationStore';
import {
  startNotificationWatcher,
  useNotificationStore,
  visibleAnnouncements,
  type ArtifactNotice,
} from '../../store/notificationStore';
import { useSessionStore } from '../../store/sessionStore';
import { useUiStore } from '../../store/uiStore';
import './notificationCenter.css';

type Tab = 'message' | 'announcement';

/** 生成完成浮层自动消失时长（点击前往会立即关闭）。 */
const ARTIFACT_POPUP_MS = 8000;

/**
 * 一条公告的两个固定分节：功能更新 / 缺陷修复。
 *
 * 分节属于同一条公告，不是两类公告 —— 一次投产可能只修缺陷。空分节直接不渲染，
 * 避免弹窗里挂着「缺陷修复」却一条内容都没有。
 *
 * 整块用 span：列表项本身是 <button>，里面放不下 div。样式靠 CSS 撑成块级。
 */
function AnnouncementSections({
  item,
  compact = false,
}: {
  item: Announcement;
  /** 下拉列表里的紧凑版：只压缩间距，不删内容 */
  compact?: boolean;
}) {
  const sections = [
    { label: '功能更新', Icon: Lightbulb, items: item.features },
    { label: '缺陷修复', Icon: PencilLine, items: item.fixes },
  ].filter((s) => s.items.length > 0);

  return (
    <>
      {sections.map(({ label, Icon, items }) => (
        <span
          key={label}
          className={`notif-section${compact ? ' notif-section--compact' : ''}`}
        >
          <span className="notif-section-head">
            <Icon size={14} aria-hidden="true" />
            <span>{label}</span>
          </span>
          {items.map((text, i) => (
            <span key={i} className="notif-section-item">
              {text}
            </span>
          ))}
        </span>
      ))}
    </>
  );
}

export function NotificationCenter({ variant = 'header' }: { variant?: 'header' | 'nav' }) {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<Tab>('message');
  const [expanded, setExpanded] = useState<string | null>(null);
  const [announcementPopup, setAnnouncementPopup] = useState<Announcement | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  const readIds = useNotificationStore((s) => s.readAnnouncementIds);
  const clearedBefore = useNotificationStore((s) => s.clearedBefore);
  const messages = useNotificationStore((s) => s.messages);
  const artifactPopup = useNotificationStore((s) => s.artifactPopup);
  const markAnnouncementRead = useNotificationStore((s) => s.markAnnouncementRead);
  const markAllAnnouncementsRead = useNotificationStore((s) => s.markAllAnnouncementsRead);
  const clearAnnouncements = useNotificationStore((s) => s.clearAnnouncements);
  const markMessageRead = useNotificationStore((s) => s.markMessageRead);
  const markAllMessagesRead = useNotificationStore((s) => s.markAllMessagesRead);
  const clearMessages = useNotificationStore((s) => s.clearMessages);
  const dismissArtifactPopup = useNotificationStore((s) => s.dismissArtifactPopup);

  // 任一会话正在生成 → 呼吸红点（跨会话，不限于当前打开的会话）
  const generating = useConversationStore((s) =>
    Object.values(s.conversations).some((c) => c.turnActive),
  );

  const announcements = useMemo(
    () => visibleAnnouncements(clearedBefore),
    [clearedBefore],
  );
  const unreadAnnouncements = announcements.filter((a) => !readIds.includes(a.id)).length;
  const unreadMessages = messages.filter((m) => !m.read).length;
  const unreadTotal = unreadAnnouncements + unreadMessages;

  // 监听产物完成（全局一次）。放在顶栏组件里：所有页面都挂载它。
  useEffect(() => {
    startNotificationWatcher();
  }, []);

  // 首次进入：只弹最新一条未读公告。关闭即标已读，因此「新增公告后再进入」
  // 才会再次弹出 —— 不需要额外的「已弹过」标记。
  useEffect(() => {
    const state = useNotificationStore.getState();
    const latest = visibleAnnouncements(state.clearedBefore).find(
      (a) => !state.readAnnouncementIds.includes(a.id),
    );
    if (latest) setAnnouncementPopup(latest);
  }, []);

  // 点击面板外部关闭
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  // 产物浮层自动消失（异常提示多留 4 秒：用户需要看清「为什么这次不一样」）
  useEffect(() => {
    if (!artifactPopup) return;
    const t = setTimeout(dismissArtifactPopup, artifactPopup.abnormal ? 12000 : ARTIFACT_POPUP_MS);
    return () => clearTimeout(t);
  }, [artifactPopup, dismissArtifactPopup]);

  /** 跳回产物所在会话，并让工作台自动打开产物预览。 */
  const openArtifact = (notice: ArtifactNotice) => {
    markMessageRead(notice.id);
    dismissArtifactPopup();
    setOpen(false);
    const agent = getAgentBySessionType(notice.sessionType);
    if (!agent) return;
    useSessionStore.getState().selectSession(notice.sid);
    useUiStore.getState().requestArtifactOpen(notice.sid);
    navigate(`${agent.route}/${notice.sid}`);
  };

  /** 关闭公告弹窗 → 标记已读，下次进入不再弹这一条。 */
  const closeAnnouncement = () => {
    if (!announcementPopup) return;
    markAnnouncementRead(announcementPopup.id);
    setAnnouncementPopup(null);
  };

  const currentCount = tab === 'announcement' ? announcements.length : messages.length;

  return (
    <div className="notif" ref={rootRef}>
      <button
        type="button"
        className={`notif-btn${variant === 'nav' ? ' notif-btn--nav' : ''}${open ? ' is-open' : ''}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((v) => !v)}
      >
        消息通知
        {generating ? (
          <span className="notif-dot notif-dot--pulse" aria-label="产物生成中" />
        ) : unreadTotal > 0 ? (
          <span className="notif-badge">{unreadTotal > 99 ? '99+' : unreadTotal}</span>
        ) : null}
      </button>

      {open && (
        <div className="notif-panel" role="dialog" aria-label="通知中心">
          <div className="notif-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'message'}
              className={`notif-tab${tab === 'message' ? ' active' : ''}`}
              onClick={() => setTab('message')}
            >
              消息通知
              {unreadMessages > 0 && <span className="notif-tab-count">{unreadMessages}</span>}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'announcement'}
              className={`notif-tab${tab === 'announcement' ? ' active' : ''}`}
              onClick={() => setTab('announcement')}
            >
              公告通知
              {unreadAnnouncements > 0 && (
                <span className="notif-tab-count">{unreadAnnouncements}</span>
              )}
            </button>
          </div>

          <div className="notif-list">
            {currentCount === 0 && (
              <div className="notif-empty">
                {tab === 'announcement' ? '暂无公告' : '暂无消息，产物生成完成后会在这里提醒'}
              </div>
            )}

            {tab === 'message' &&
              messages.map((m) => (
                <button
                  key={m.id}
                  type="button"
                  className={`notif-item${m.read ? '' : ' unread'}`}
                  onClick={() => openArtifact(m)}
                >
                  <span className="notif-item-head">
                    <span className={`notif-kind notif-kind--${m.abnormal ? 'warn' : 'artifact'}`}>
                      {m.abnormal ? '异常结束' : '产物更新'}
                    </span>
                    <span className="notif-title">{m.title}</span>
                    {!m.read && <span className="notif-unread-dot" />}
                  </span>
                  <span className="notif-meta">
                    {formatNoticeTime(new Date(m.at).toISOString())}
                    {m.detail ? ` · ${m.detail}` : ''}
                  </span>
                </button>
              ))}

            {tab === 'announcement' &&
              announcements.map((a) => {
                const isOpen = expanded === a.id;
                return (
                  <button
                    key={a.id}
                    type="button"
                    className={`notif-item${readIds.includes(a.id) ? '' : ' unread'}`}
                    aria-expanded={isOpen}
                    onClick={() => {
                      setExpanded(isOpen ? null : a.id);
                      markAnnouncementRead(a.id);
                    }}
                  >
                    <span className="notif-item-head">
                      <span className="notif-kind notif-kind--update">
                        {ANNOUNCEMENT_KIND_LABEL}
                      </span>
                      <span className="notif-title">{a.title}</span>
                      {!readIds.includes(a.id) && <span className="notif-unread-dot" />}
                    </span>
                    <span className="notif-meta">{formatNoticeTime(a.at)}</span>
                    {isOpen && (
                      <span className="notif-body">
                        <AnnouncementSections item={a} compact />
                      </span>
                    )}
                  </button>
                );
              })}
          </div>

          <div className="notif-actions">
            <button
              type="button"
              className="notif-action"
              onClick={() => (tab === 'announcement' ? clearAnnouncements() : clearMessages())}
              disabled={currentCount === 0}
            >
              全部清空
            </button>
            <button
              type="button"
              className="notif-action notif-action--primary"
              onClick={() =>
                tab === 'announcement' ? markAllAnnouncementsRead() : markAllMessagesRead()
              }
              disabled={currentCount === 0}
            >
              一键已读
            </button>
          </div>
        </div>
      )}

      {/* 公告弹窗与产物浮层都 Portal 到 body：顶栏有 backdrop-filter（见
          AppHeader.css），它会让 position:fixed 以顶栏为包含块，弹窗的
          inset:0 于是变成「顶栏那 80px」，居中后整体被顶出视口、只剩半截标题。
          挂到 body 才真正相对视口定位。 */}
      {createPortal(
        <>
          {/* 公告弹窗：每次有未读公告时，进入后弹最新的一条 */}
          {announcementPopup && (
            <div className="notif-modal-mask" role="presentation">
              <div
                className="notif-modal"
                role="dialog"
                aria-modal="true"
                aria-label="公告通知"
              >
                <button
                  type="button"
                  className="notif-modal-close"
                  aria-label="关闭"
                  onClick={closeAnnouncement}
                >
                  ×
                </button>
                <h3 className="notif-modal-title">{announcementPopup.title}</h3>
                <time className="notif-modal-time">
                  {formatNoticeTime(announcementPopup.at, true)}
                </time>
                <div className="notif-modal-body">
                  <AnnouncementSections item={announcementPopup} />
                </div>
                <div className="notif-modal-foot">
                  <button
                    type="button"
                    className="notif-action notif-action--primary"
                    onClick={closeAnnouncement}
                  >
                    关闭
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* 产物完成浮层：可点击前往 */}
          {artifactPopup && (
            <div
              className={`notif-toast${artifactPopup.abnormal ? ' notif-toast--warn' : ''}`}
              role="status"
            >
              <span className="notif-toast-dot" aria-hidden="true" />
              <button
                type="button"
                className="notif-toast-body"
                onClick={() => openArtifact(artifactPopup)}
              >
                <span className="notif-toast-title">{artifactPopup.title}</span>
                <span className="notif-toast-sub">
                  {artifactPopup.abnormal
                    ? '本轮出错或超时，点击查看已保留的产物'
                    : '点击前往查看'}
                </span>
              </button>
              <button
                type="button"
                className="notif-toast-close"
                aria-label="关闭提示"
                onClick={dismissArtifactPopup}
              >
                ×
              </button>
            </div>
          )}
        </>,
        document.body,
      )}
    </div>
  );
}
