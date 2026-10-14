// 需求文档相关控件（输入框附件区与工具按钮共用）：
// - DocChip：单个文件卡片，样式对齐「聊天输入框文件上传优化.html」的 .file-chip
// - UploadButton：「上传文档」按钮；有 sid 时直接上传并入库，
//   无 sid 时（StartView：首条消息即建会话，此时还没有会话）改为把 File 交给
//   调用方暂存，待会话创建后再统一上传。悬停时经 HoverTip 浮出上传须知。

import { useRef, useState } from 'react';
import type { ChangeEvent } from 'react';
import { FileText, Loader2, X } from 'lucide-react';
import { deleteSessionFile, uploadSessionFile } from '../../api/sessions';
import { extractErrorDetail } from '../../api/client';
import { useConversationStore } from '../../store/conversationStore';
import { HoverTip } from '../../components/Common/HoverTip';

/** 允许的需求文档类型（与后端 read-document 技能一致）。 */
export const UPLOAD_ACCEPT = '.pdf,.docx,.pptx,.html,.md,.txt';

/**
 * 「上传文档」悬停须知（逐行展示）。
 * 第 1 行的 10MB 与后端硬拦截同源：`document_parser.MAX_UPLOAD_SIZE`（超限
 * 返回 413）；调整那一侧时需同步本文案。
 */
export const UPLOAD_TIP_LINES = [
  '1、文件大小<10MB',
  '2、请勿上传涉密文件',
  '3、若需上传图片或文档内含有较多图片，选用QWEN模型',
] as const;

/** 字节数 → 展示文案（附件卡副标题用，格式对齐原型 formatSize）。 */
export function formatDocSize(n: number): string {
  if (n >= 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

/** 扩展名 → 图标底色类型（照搬原型 getIconType）。 */
export function docIconType(name: string): string {
  const ext = name.split('.').pop()?.toLowerCase() ?? '';
  if (['md', 'markdown'].includes(ext)) return 'md';
  if (ext === 'pdf') return 'pdf';
  if (['doc', 'docx', 'txt'].includes(ext)) return 'doc';
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg'].includes(ext)) return 'img';
  if (['js', 'ts', 'py', 'java', 'c', 'cpp', 'go', 'rs', 'html', 'css', 'json', 'xml', 'yml', 'yaml', 'sh'].includes(ext)) return 'code';
  return 'generic';
}

/** 图标底色类型 → 30×30 圆角块的底色/前景色（原型 .file-ico.* 精确色值）。 */
export const DOC_ICON_CLASS: Record<string, string> = {
  md: 'bg-[#fef3c7] text-[#d97706]',
  pdf: 'bg-[#fee2e2] text-[#dc2626]',
  doc: 'bg-[#dbeafe] text-[#2563eb]',
  img: 'bg-[#dcfce7] text-[#16a34a]',
  code: 'bg-[#f3e8ff] text-[#7c3aed]',
  generic: 'bg-[#eef2ff] text-[#3d6ef7]',
};

/** 入场动画 keyframes（原型 chipIn）：组件内 <style>，不污染全局。 */
const ChipKeyframes = () => (
  <style>{`@keyframes oh-chip-in{from{opacity:0;transform:translateY(-6px) scale(.96)}to{opacity:1;transform:translateY(0) scale(1)}}`}</style>
);

export interface DocChipProps {
  filename: string;
  size: number;
  /** 会话内文档为路径；StartView 暂存 File 无路径（仅作 key 兜底）。 */
  path?: string;
  onDelete: () => void;
  disabled?: boolean;
}

/**
 * 已上传/待上传需求文档附件卡（显示在输入框顶部、输入文本上方）。
 * 44px 高卡片 / 30×30 分色文件图标 / 13px 加粗文件名 + ext 徽章与大小 /
 * 22×22 关闭按钮（hover 红底红字）/ chipIn 入场动画。
 */
export function DocChip({ filename, size, path = filename, onDelete, disabled }: DocChipProps) {
  const ext = (filename.split('.').pop() ?? '').toUpperCase();
  const iconType = docIconType(filename);
  return (
    <div
      title={path}
      className="flex h-11 min-w-0 max-w-[260px] flex-none items-center gap-2.5 rounded-[10px] border border-[#e7e8ec] bg-[#f7f8fa] transition-all duration-150 hover:border-[#d6d8dd] hover:bg-[#f0f2f5]"
      style={{
        animation: 'oh-chip-in .25s ease-out',
        paddingLeft: 11,
        paddingRight: 14,
      }}
    >
      <span
        className={`flex h-[30px] w-[30px] flex-none items-center justify-center rounded-lg ${DOC_ICON_CLASS[iconType] ?? DOC_ICON_CLASS.generic}`}
      >
        <FileText size={16} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[13px] font-semibold leading-[1.3] text-[#1c1f26]">
          {filename}
        </span>
        <span className="mt-px flex items-center gap-1.5 text-[11px] text-[#9aa0ad]">
          <span className="rounded bg-[#f0f2f5] px-[5px] text-[10px] font-semibold text-[#5f6472]">
            {ext || 'FILE'}
          </span>
          <span>{formatDocSize(size)}</span>
        </span>
      </span>
      <button
        type="button"
        className="flex h-[22px] w-[22px] flex-none items-center justify-center rounded-md text-[#9aa0ad] transition-all duration-150 hover:bg-[#fdecec] hover:text-[#dc2626] disabled:opacity-40"
        onClick={onDelete}
        disabled={disabled}
        aria-label={`移除 ${filename}`}
        title="移除该文档"
      >
        <X size={13} strokeWidth={2.5} />
      </button>
    </div>
  );
}

/** 附件卡容器（横向排布、自动换行；无文件时返回 null）。 */
export function DocChipList({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap gap-2" role="list" aria-label="已上传需求文档">
      <ChipKeyframes />
      {children}
    </div>
  );
}

/**
 * 「上传文档」按钮：有 sid → 上传并写入会话状态（随每次消息提交注入 Agent）；
 * 无 sid → 交给 onPickFile 暂存（StartView 建会话前）。
 * 外层 HoverTip 展示上传须知（大小 / 涉密 / 图片选 QWEN）：卡片走 Portal，
 * 因为按钮所在的 .upload-wrap 与 .chat-input-box 都带 overflow:hidden；
 * 按钮上原有的原生 title 同时移除，避免与说明卡重叠出两层悬浮提示。
 */
export function UploadButton({
  sid,
  onPickFile,
  disabled,
}: {
  sid?: string | null;
  onPickFile?: (file: File) => void;
  disabled?: boolean;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);

  const handlePick = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ''; // 清空以允许重复选择同一文件
    if (!file) return;
    if (!sid) {
      onPickFile?.(file);
      return;
    }
    setUploading(true);
    try {
      const doc = await uploadSessionFile(sid, file);
      const store = useConversationStore.getState();
      store.addUploadedDoc(sid, doc);
      store.addSystemMessage(sid, 'info', `需求文档「${doc.filename}」上传成功，Agent 将在对话中解析`);
    } catch (err) {
      const detail = (await extractErrorDetail(err)) ?? '上传失败';
      useConversationStore.getState().addSystemMessage(sid, 'error', detail);
    } finally {
      setUploading(false);
    }
  };

  return (
    <HoverTip lines={UPLOAD_TIP_LINES} ariaLabel="上传须知">
      <div className="upload-wrap">
        <input
          ref={inputRef}
          type="file"
          accept={UPLOAD_ACCEPT}
          className="upload-input-hidden"
          onChange={(e) => void handlePick(e)}
          disabled={uploading || disabled}
        />
        <button
          type="button"
          className="btn-toolbar btn-upload"
          onClick={() => inputRef.current?.click()}
          disabled={uploading || disabled}
        >
          {uploading ? <Loader2 size={14} className="animate-spin" /> : <FileText size={14} />}
          {uploading ? '上传中…' : '上传文档'}
        </button>
      </div>
    </HoverTip>
  );
}

/** 删除会话内已上传文档（后端 + 本地状态）。 */
export async function removeUploadedDoc(sid: string, doc: { filename: string; path: string }): Promise<void> {
  try {
    await deleteSessionFile(sid, doc.filename);
  } catch {
    // 后端删除失败（文件已不存在等）也清理本地 chip，避免残留
  }
  useConversationStore.getState().removeUploadedDoc(sid, doc.path);
}
