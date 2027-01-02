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
import { useUiStore } from '../../store/uiStore';
import { HoverTip } from '../../components/Common/HoverTip';
import { acceptForUploadRole, isAcceptedForRole } from '../../utils/model';
import type { UploadRole } from '../../utils/model';
import { SourceUploadModal } from './SourceUploadModal';


/**
 * 悬停须知（逐行展示）。上限与后端硬拦截同源（超限返回 413）：图片为
 * `document_parser.MAX_IMAGE_UPLOAD_SIZE`，其余为 `MAX_UPLOAD_SIZE`；
 * 调整那一侧时需同步本文案。
 *
 * 三份文案对应三种按钮：生成专区的「上传文件」、编辑专区的「上传已有页面」、
 * 编辑专区的「上传文件」。分开写是因为三者的白名单与处理方式都不同 ——
 * 原型原样作改造基线，资料要先解析，混在一张提示里用户读不出区别。
 */
export const UPLOAD_TIP_LINES = [
  '1、图片<5MB、文档<10MB',
  '2、请勿上传涉密文件',
  '3、若对图片理解能力要求较高，建议优先选用多模态模型',
  '4、本对话最多保留 5 个文件，超出自动删除最早的文件',
] as const;

/** 「上传已有页面」按钮（编辑专区）：传要改造的那一个原型。 */
export const SOURCE_UPLOAD_TIP_LINES = [
  '1、这里传「要改造的原型」：HTML / MHTML / 截图',
  '2、图片每张<5MB、代码文件<10MB',
  '3、一个会话只改一个页面，截图可以传多张',
  '4、请勿上传涉密文件',
  '5、本对话最多保留 5 个文件，超出自动删除最早的文件',
] as const;

/** 「上传文件」按钮（编辑专区）：传改成什么样，会先解析成文本。 */
export const EDIT_DOC_UPLOAD_TIP_LINES = [
  '1、这里传「改造要求」：PDF / Word / PPT / 文本 / 图片',
  '2、图片每张<5MB、文档<10MB',
  '3、会先解析成文本，再作为改造依据',
  '4、请勿上传涉密文件',
  '5、本对话最多保留 5 个文件，超出自动删除最早的文件',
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
  if (['js', 'ts', 'py', 'java', 'c', 'cpp', 'go', 'rs', 'html', 'vue', 'css', 'json', 'xml', 'yml', 'yaml', 'sh'].includes(ext)) return 'code';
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
        title="移除该文件"
      >
        <X size={13} strokeWidth={2.5} />
      </button>
    </div>
  );
}

/** 附件卡容器（横向排布、自动换行；无文件时返回 null）。 */
export function DocChipList({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap gap-2" role="list" aria-label="已上传需求文件">
      <ChipKeyframes />
      {children}
    </div>
  );
}

/**
 * 上传按钮：有 sid → 上传并写入会话状态（随每次消息提交注入 Agent）；
 * 无 sid → 交给 onPickFile 暂存（StartView 建会话前）。
 *
 * 角色由按钮决定，不看扩展名：编辑专区渲染两个实例（「上传已有页面」= source、
 * 「上传文件」= requirement），各自只有一张白名单，用户点了哪个按钮就是哪类
 * 文件。扩展名推断做不到这件事 —— .html 与 .png 两种按钮都收，语义相反。
 *
 * 外层 HoverTip 展示须知（大小 / 涉密 / 图片选多模态）：卡片走 Portal，
 * 因为按钮所在的 .upload-wrap 与 .chat-input-box 都带 overflow:hidden；
 * 按钮上原有的原生 title 同时移除，避免与说明卡重叠出两层悬浮提示。
 */
export function UploadButton({
  sid,
  onPickFile,
  disabled,
  role = 'requirement',
  label = '上传文件',
  tipLines = UPLOAD_TIP_LINES,
  className,
}: {
  sid?: string | null;
  onPickFile?: (file: File, role: UploadRole) => void;
  disabled?: boolean;
  /** 上传角色：source = 待改造的页面本身，requirement = 需求资料（默认）。 */
  role?: UploadRole;
  /** 按钮文字：编辑专区传「上传已有页面」/「上传需求文件」，生成专区省略走默认。 */
  label?: string;
  /** 悬停须知：按角色传对应那份文案。 */
  tipLines?: readonly string[];
  /** 额外样式类（如编辑专区「上传需求文件」传 btn-upload-blue）。 */
  className?: string;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [sourceModalOpen, setSourceModalOpen] = useState(false);
  const isSource = role === 'source';
  // 上传成功后的系统消息尾注：说明这批文件接下来会被怎么用。
  const effectNote = isSource
    ? '页面将作为改造基线'
    : 'Agent 将在对话中解析';

  const processFiles = async (picked: File[]) => {
    if (picked.length === 0) return;

    // 同名去重：后端按 filename 落盘（req_dir / filename），同名直接覆盖
    // 并删除旧 .md 解析产物；若不去重，后传的会静默盖掉先传的，
    // 而前端会留下两个同名 chip，界面看起来两个都成功了。
    const seen = new Set<string>();
    const deduped = picked.filter((f) => {
      if (seen.has(f.name)) return false;
      seen.add(f.name);
      return true;
    });

    // accept 只是系统对话框的默认过滤：用户切「所有文件」仍能选中 .vue 这类
    // 不在名单里的类型。在这里按同一份白名单再挡一次，并当场说清为什么不行 ——
    // 否则文件会先暂存/上传，等后端 400 才报错，用户以为是自己传坏了。
    const rejected = deduped.filter((f) => !isAcceptedForRole(f.name, role));
    const files = deduped.filter((f) => isAcceptedForRole(f.name, role));
    if (rejected.length > 0) {
      useUiStore.getState().showToast({
        level: 'error',
        message: `不支持的文件类型：${rejected.map((f) => f.name).join('、')}`,
        detail: `这里只收 ${acceptForUploadRole(role).split(',').join(' / ')}`,
      });
    }
    if (files.length === 0) return;

    // 无会话（StartView 首条消息前）：逐个交给调用方暂存，连角色一起带上 ——
    // 建会话后按同一角色入库，不能到那时再按扩展名猜。
    if (!sid) {
      files.forEach((f) => onPickFile?.(f, role));
      return;
    }

    setUploading(true);
    const ok: string[] = [];
    const failed: string[] = [];
    const evicted: string[] = [];
    // 单文件网页（.mhtml）由后端转成 .html 落地：返回的文件名与用户选的文件名
    // 不同，据实提示一次，避免用户以为自己传错了文件。
    const converted: string[] = [];
    let unsynced = 0;
    // 后端每次上传返回「会话内当前留存总数 total」；串行上传时最后一次成功
    // 的 total 即最终留存数（跨轮累计，含本次淘汰）。
    let total = 0;
    // 串行而非并发：后端每次上传都会把整个需求文档目录镜像给池容器；
    // 并发 N 个等于 N 份全量快照同时覆盖同一目录，做重复的活且落地顺序不确定。
    for (const file of files) {
      try {
        // 角色就是本按钮的角色：按钮①恒 source（页面），按钮②恒 requirement
        // （资料）。不再逐文件按扩展名判 —— 同一批里不会混出两种语义。
        const doc = await uploadSessionFile(sid, file, role);
        useConversationStore.getState().addUploadedDoc(sid, doc);
        if (doc.evicted?.length) evicted.push(...doc.evicted);
        if (doc.synced === false) unsynced += 1;
        if (doc.filename !== file.name) converted.push(`「${file.name}」→「${doc.filename}」`);
        ok.push(doc.filename);
        total = doc.total ?? total;
      } catch (err) {
        // 单个文件失败不影响其余文件（后端每次请求是独立事务）
        failed.push(`${file.name}（${(await extractErrorDetail(err)) ?? '上传失败'}）`);
      }
    }

    const store = useConversationStore.getState();
    // 服务端按「最多保留 5 个」淘汰了更早的文件：同步移除对应附件卡，
    // 否则输入框继续显示服务端已删除的文件，用户会误以为它还在。
    const evictedNames = [...new Set(evicted)];
    for (const name of evictedNames) {
      store.removeUploadedDoc(sid, `requirement-docs/${name}`);
    }
    const evictedNote =
      evictedNames.length > 0 ? `；已自动删除最早的文件：${evictedNames.join('、')}` : '';
    // 统一「当前保留 N 个」快照口径：不报「本次传了几个」，避免用户
    // 拿本次数与上次留存数对不上而产生歧义。

    if (ok.length === 1 && failed.length === 0) {
      store.addSystemMessage(
        sid,
        'info',
        `文件「${ok[0]}」上传成功，当前会话共保留 ${total} 个文件（上限 5 个${evictedNote}），${effectNote}`,
      );
    } else {
      if (ok.length > 0) {
        store.addSystemMessage(
          sid,
          'info',
          `已上传 ${ok.length} 个文件，当前会话共保留 ${total} 个文件（上限 5 个${evictedNote}），${effectNote}`,
        );
      }
      if (failed.length > 0) {
        store.addSystemMessage(sid, 'error', `上传失败：${failed.join('；')}`);
      }
    }
    if (converted.length > 0) {
      store.addSystemMessage(
        sid,
        'info',
        `单文件网页已转换为可编辑 HTML：${converted.join('、')}，样式与图片已内联，改造基于转换后的页面进行`,
      );
    }
    // 容器未同步（槽位未激活 / 控制端口失败）：文件已落 backend，提交轮次前
    // 会再次收敛，明确告知用户不必重新上传。
    if (unsynced > 0) {
      store.addSystemMessage(sid, 'info', '文件已保存，将在下一轮对话同步到会话环境');
    }
    setUploading(false);
  };

  const handlePick = async (e: ChangeEvent<HTMLInputElement>) => {
    // 必须先拷成真数组再清空 value：清空会让 FileList 立即变空，
    // 顺序反了会拿到空列表，用户选了文件却一个都没传（且不报错）。
    const picked = Array.from(e.target.files ?? []);
    e.target.value = ''; // 清空以允许重复选择同一文件
    await processFiles(picked);
  };

  return (
    <>
      <HoverTip lines={tipLines} ariaLabel="上传须知">
        <div className="upload-wrap">
          <input
            ref={inputRef}
            type="file"
            accept={acceptForUploadRole(role)}
            multiple
            className="upload-input-hidden"
            onChange={(e) => void handlePick(e)}
            disabled={uploading || disabled}
          />
          <button
            type="button"
            className={className ? `btn-toolbar btn-upload ${className}` : 'btn-toolbar btn-upload'}
            onClick={() => {
              if (isSource) setSourceModalOpen(true);
              else inputRef.current?.click();
            }}
            disabled={uploading || disabled}
          >
            {uploading ? <Loader2 size={14} className="animate-spin" /> : <FileText size={14} />}
            {uploading ? '上传中…' : label}
          </button>
        </div>
      </HoverTip>
      {isSource && (
        <SourceUploadModal
          open={sourceModalOpen}
          uploading={uploading}
          onClose={() => setSourceModalOpen(false)}
          onConfirm={processFiles}
        />
      )}
    </>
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
