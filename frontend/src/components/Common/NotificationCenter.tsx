import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation } from 'react-router-dom';
import { Lightbulb, PencilLine } from 'lucide-react';
import {
  ANNOUNCEMENT_KIND_LABEL,
  formatNoticeTime,
  type Announcement,
} from '../../config/announcements';
import { ANNOUNCEMENT_POPUP_PATHS } from '../../config/notificationEntry';
import { stripBasePath } from '../../platform/registry';
import {
  claimAnnouncementPopup,
  useNotificationStore,
  visibleAnnouncements,
} from '../../store/notificationStore';
import './notificationCenter.css';

const POPUP_PATHS = new Set(ANNOUNCEMENT_POPUP_PATHS);

function AnnouncementSections({
  item,
  compact = false,
}: {
  item: Announcement;
  compact?: boolean;
}) {
  const sections = [
    { label: '功能更新', Icon: Lightbulb, items: item.features },
    { label: '缺陷修复', Icon: PencilLine, items: item.fixes },
  ].filter((section) => section.items.length > 0);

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
          {items.map((text, index) => (
            <span key={index} className="notif-section-item">
              {text}
            </span>
          ))}
        </span>
      ))}
    </>
  );
}

export function NotificationCenter({ variant = 'header' }: { variant?: 'header' | 'nav' }) {
  const { pathname: rawPathname } = useLocation();
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [announcementPopup, setAnnouncementPopup] = useState<Announcement | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const readIds = useNotificationStore((state) => state.readAnnouncementIds);
  const clearedBefore = useNotificationStore((state) => state.clearedBefore);
  const markAnnouncementRead = useNotificationStore((state) => state.markAnnouncementRead);
  const markAllAnnouncementsRead = useNotificationStore((state) => state.markAllAnnouncementsRead);
  const clearAnnouncements = useNotificationStore((state) => state.clearAnnouncements);
  const announcements = useMemo(() => visibleAnnouncements(clearedBefore), [clearedBefore]);
  const unread = announcements.filter((announcement) => !readIds.includes(announcement.id)).length;

  useEffect(() => {
    const pathname = stripBasePath(rawPathname);
    if (!POPUP_PATHS.has(pathname)) return;
    const state = useNotificationStore.getState();
    const latest = visibleAnnouncements(state.clearedBefore).find(
      (announcement) => !state.readAnnouncementIds.includes(announcement.id),
    );
    if (!latest || !claimAnnouncementPopup()) return;
    setAnnouncementPopup(latest);
    // 公告弹窗只在页面首次进入时判断一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const closeAnnouncement = () => {
    if (!announcementPopup) return;
    markAnnouncementRead(announcementPopup.id);
    setAnnouncementPopup(null);
  };

  return (
    <div className="notif" ref={rootRef}>
      <button
        type="button"
        className={`notif-btn${variant === 'nav' ? ' notif-btn--nav' : ''}${open ? ' is-open' : ''}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((value) => !value)}
      >
        公告通知
        {unread > 0 ? <span className="notif-badge">{unread > 99 ? '99+' : unread}</span> : null}
      </button>

      {open && (
        <div className="notif-panel" role="dialog" aria-label="公告通知">
          <div className="notif-panel-head">
            <strong>公告通知</strong>
            <span>{unread > 0 ? `${unread} 条未读` : '全部已读'}</span>
          </div>
          <div className="notif-list">
            {announcements.length === 0 ? <div className="notif-empty">暂无公告</div> : null}
            {announcements.map((announcement) => {
              const isOpen = expanded === announcement.id;
              const isRead = readIds.includes(announcement.id);
              return (
                <button
                  key={announcement.id}
                  type="button"
                  className={`notif-item${isRead ? '' : ' unread'}`}
                  aria-expanded={isOpen}
                  onClick={() => {
                    setExpanded(isOpen ? null : announcement.id);
                    markAnnouncementRead(announcement.id);
                  }}
                >
                  <span className="notif-item-head">
                    <span className="notif-kind notif-kind--update">
                      {ANNOUNCEMENT_KIND_LABEL}
                    </span>
                    <span className="notif-title">{announcement.title}</span>
                    {!isRead ? <span className="notif-unread-dot" /> : null}
                  </span>
                  <span className="notif-meta">{formatNoticeTime(announcement.at)}</span>
                  {isOpen ? (
                    <span className="notif-body">
                      <AnnouncementSections item={announcement} compact />
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>
          <div className="notif-actions">
            <button
              type="button"
              className="notif-action"
              disabled={announcements.length === 0}
              onClick={() => {
                clearAnnouncements();
                setExpanded(null);
              }}
            >
              全部清空
            </button>
            <button
              type="button"
              className="notif-action notif-action--primary"
              disabled={announcements.length === 0}
              onClick={markAllAnnouncementsRead}
            >
              一键已读
            </button>
          </div>
        </div>
      )}

      {createPortal(
        announcementPopup ? (
          <div className="notif-modal-mask" role="presentation">
            <div className="notif-modal" role="dialog" aria-modal="true" aria-label="公告通知">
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
        ) : null,
        document.body,
      )}
    </div>
  );
}
