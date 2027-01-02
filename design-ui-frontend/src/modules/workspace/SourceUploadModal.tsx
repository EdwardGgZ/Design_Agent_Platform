// 存量页面编辑「上传已有页面」指引与上传弹窗：
// 左栏给出 3 种原型获取方式（重点推荐浏览器 Ctrl+S 另存为 *.mhtml 单文件网页），
// 右栏提供拖拽 / 点选文件与已选列表预览；确认后交由上层统一入库或暂存。

import { useEffect, useRef, useState } from 'react';
import type { ChangeEvent, DragEvent } from 'react';
import {
  FileCode2,
  FileText,
  Globe,
  Image as ImageIcon,
  Loader2,
  ShieldAlert,
  Sparkles,
  UploadCloud,
  X,
} from 'lucide-react';
import { ModalShell } from '../../components/Common/ModalShell';
import { acceptForUploadRole, isAcceptedForRole } from '../../utils/model';
import { DOC_ICON_CLASS, docIconType, formatDocSize } from './DocChips';
import './sourceUploadModal.css';

export interface SourceUploadModalProps {
  open: boolean;
  uploading?: boolean;
  onClose: () => void;
  /** 用户点击「确认上传」后，把通过校验的文件列表交给上层处理。 */
  onConfirm: (files: File[]) => Promise<void> | void;
}

const FORMAT_BADGES = ['.mhtml', '.html', '.png', '.jpg'] as const;

export function SourceUploadModal({
  open,
  uploading = false,
  onClose,
  onConfirm,
}: SourceUploadModalProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // 每次重新打开时重置暂存列表与报错
  useEffect(() => {
    if (!open) return;
    setFiles([]);
    setDragging(false);
    setErrorMsg(null);
  }, [open]);

  const appendFiles = (incoming: File[]) => {
    if (incoming.length === 0) return;
    const valid: File[] = [];
    const rejected: string[] = [];
    for (const f of incoming) {
      if (isAcceptedForRole(f.name, 'source')) valid.push(f);
      else rejected.push(f.name);
    }
    if (rejected.length > 0) {
      setErrorMsg(
        `不支持的文件：${rejected.join('、')}（仅支持 .mhtml / .mht / .html / .png / .jpg）`,
      );
    } else {
      setErrorMsg(null);
    }
    if (valid.length === 0) return;

    setFiles((prev) => {
      // 按文件名去重：后选的同名文件覆盖先选的
      const map = new Map<string, File>();
      for (const f of prev) map.set(f.name, f);
      for (const f of valid) map.set(f.name, f);
      return Array.from(map.values());
    });
  };

  const handleInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(e.target.files ?? []);
    e.target.value = '';
    appendFiles(picked);
  };

  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    if (!uploading) setDragging(true);
  };

  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    if (uploading) return;
    appendFiles(Array.from(e.dataTransfer.files ?? []));
  };

  const handleRemove = (name: string) => {
    setFiles((prev) => prev.filter((f) => f.name !== name));
  };

  const handleConfirm = async () => {
    if (files.length === 0 || uploading) return;
    await onConfirm(files);
    onClose();
  };

  const hasFiles = files.length > 0;

  return (
    <ModalShell
      open={open}
      onClose={() => {
        if (!uploading) onClose();
      }}
      ariaLabel="上传原型文件"
      closeOnOverlayClick={!uploading}
      overlayDimClass="bg-slate-900/45 backdrop-blur-[3px]"
      containerClassName="sum-modal"
      dataTestId="source-upload-modal"
    >
      {/* 顶部标题栏 */}
      <div className="sum-header">
        <div className="sum-header-left">
          <div className="sum-header-icon">
            <FileCode2 size={20} strokeWidth={2} />
          </div>
          <div className="sum-header-text">
            <div className="sum-title-row">
              <h2 className="sum-title">上传已有页面</h2>
              <span className="sum-mode-pill">存量页面编辑</span>
            </div>
            <p className="sum-subtitle">
              AI 将基于原页面结构进行改造，未涉及区域保持原样；优先推荐使用 MHTML / HTML 文件
            </p>
          </div>
        </div>
        <button
          type="button"
          className="sum-close-btn"
          onClick={onClose}
          disabled={uploading}
          aria-label="关闭"
        >
          <X size={18} />
        </button>
      </div>

      {/* 主体左右分栏 */}
      <div className="sum-body">
        {/* 左栏：获取方式指引（浅蓝灰底色，与右侧白底形成清晰层次） */}
        <div className="sum-guide-pane">
          <div className="sum-pane-label">如何获取原型文件</div>

          {/* 方式一：核心推荐卡片 */}
          <div className="sum-rec-card">
            <div className="sum-rec-head">
              <div className="sum-rec-title">
                <Globe size={15} className="sum-rec-icon" />
                <span>浏览器保存当前网页</span>
              </div>
              <span className="sum-rec-badge">
                <Sparkles size={11} />
                还原最佳
              </span>
            </div>

            <ol className="sum-timeline">
              <li className="sum-timeline-item">
                <span className="sum-step-dot">1</span>
                <div className="sum-step-content">
                  <div className="sum-step-text">
                    打开要改造的网页，按 <kbd className="sum-kbd">Ctrl</kbd>
                    <span className="sum-kbd-plus">+</span>
                    <kbd className="sum-kbd">S</kbd> 弹出保存窗口
                  </div>
                </div>
              </li>
              <li className="sum-timeline-item">
                <span className="sum-step-dot">2</span>
                <div className="sum-step-content">
                  <div className="sum-step-text">
                    保存类型选择 <strong>网页，单个文件 (*.mhtml)</strong>
                  </div>
                  <div className="sum-save-preview" aria-hidden="true">
                    <span className="sum-save-label">保存类型</span>
                    <span className="sum-save-select">
                      <span>网页，单个文件 (*.mhtml)</span>
                      <span className="sum-save-caret">▾</span>
                    </span>
                  </div>
                  <div className="sum-step-note">样式与图片完整打包为 1 个文件，直接拖入右侧即可</div>
                </div>
              </li>
            </ol>
          </div>

          {/* 方式二 & 三：轻量列表，无多余套娃边框 */}
          <div className="sum-alt-list">
            <div className="sum-alt-item">
              <div className="sum-alt-icon">
                <FileCode2 size={15} />
              </div>
              <div className="sum-alt-text">
                <div className="sum-alt-title">已有 HTML 文件直接上传</div>
                <div className="sum-alt-desc">能正常打开预览的存量 HTML 页面，无需重新保存</div>
              </div>
            </div>

            <div className="sum-alt-item">
              <div className="sum-alt-icon">
                <ImageIcon size={15} />
              </div>
              <div className="sum-alt-text">
                <div className="sum-alt-title">上传页面截图（PNG / JPG）</div>
                <div className="sum-alt-desc">支持多张上传；仅还原视觉样式，结构精度弱于 MHTML / HTML</div>
              </div>
            </div>
          </div>
        </div>

        {/* 右栏：上传工作区 */}
        <div className="sum-upload-pane">
          <div className="sum-pane-label">选择或拖拽文件</div>

          <input
            ref={inputRef}
            type="file"
            accept={acceptForUploadRole('source')}
            multiple
            className="upload-input-hidden"
            onChange={handleInputChange}
            disabled={uploading}
          />

          <div
            className={`sum-dropzone${dragging ? ' dragging' : ''}${hasFiles ? ' compact' : ''}`}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
            onClick={() => !uploading && inputRef.current?.click()}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if ((e.key === 'Enter' || e.key === ' ') && !uploading) {
                e.preventDefault();
                inputRef.current?.click();
              }
            }}
          >
            <div className="sum-dropzone-halo">
              <div className="sum-dropzone-icon">
                <UploadCloud size={24} strokeWidth={1.8} />
              </div>
            </div>
            <div className="sum-dropzone-title">
              {dragging ? '松开鼠标即可添加文件' : '拖拽原型文件到这里'}
            </div>
            <button
              type="button"
              className="sum-pick-btn"
              disabled={uploading}
              onClick={(e) => {
                e.stopPropagation();
                inputRef.current?.click();
              }}
            >
              点击选择文件
            </button>
            <div className="sum-format-row">
              {FORMAT_BADGES.map((ext) => (
                <span key={ext} className="sum-format-chip">
                  {ext}
                </span>
              ))}
            </div>
            <p className="sum-size-hint">图片 &lt; 5MB · 代码文件 &lt; 10MB</p>
          </div>

          {errorMsg && <div className="sum-error-tip">{errorMsg}</div>}

          {hasFiles && (
            <div className="sum-file-section">
              <div className="sum-file-section-head">
                <span>已选文件</span>
                <span className="sum-file-count">{files.length}</span>
              </div>
              <div className="sum-file-list">
                {files.map((f) => {
                  const iconType = docIconType(f.name);
                  return (
                    <div key={f.name} className="sum-file-item">
                      <span
                        className={`flex h-7 w-7 flex-none items-center justify-center rounded-lg ${DOC_ICON_CLASS[iconType] ?? DOC_ICON_CLASS.generic}`}
                      >
                        <FileText size={14} />
                      </span>
                      <div className="sum-file-meta">
                        <span className="sum-file-name" title={f.name}>
                          {f.name}
                        </span>
                        <span className="sum-file-size">{formatDocSize(f.size)}</span>
                      </div>
                      <button
                        type="button"
                        className="sum-file-remove"
                        onClick={() => handleRemove(f.name)}
                        disabled={uploading}
                        aria-label={`移除 ${f.name}`}
                      >
                        <X size={14} />
                      </button>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* 底部操作栏 */}
      <div className="sum-footer">
        <div className="sum-footer-tip">
          <ShieldAlert size={14} className="sum-footer-tip-icon" />
          <span>请勿上传涉密文件 · 上传后在输入框描述改造需求即可</span>
        </div>
        <div className="sum-footer-actions">
          <button
            type="button"
            className="sum-btn-cancel"
            onClick={onClose}
            disabled={uploading}
          >
            取消
          </button>
          <button
            type="button"
            className="sum-btn-confirm"
            onClick={() => void handleConfirm()}
            disabled={!hasFiles || uploading}
          >
            {uploading && <Loader2 size={14} className="animate-spin" />}
            {uploading
              ? '上传中…'
              : hasFiles
                ? `确认上传 (${files.length})`
                : '确认上传'}
          </button>
        </div>
      </div>
    </ModalShell>
  );
}
