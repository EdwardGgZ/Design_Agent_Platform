---
name: read-document
description: >
  Standalone document-parsing skill. Converts PDF, Word (.docx), and PowerPoint
  (.pptx/.pptm/.ppsx/...) files into clean Markdown using the bundled converters.
  Use when the user asks to "解析 PDF/Word/PPT", "把文档转成 Markdown", "提取文档内容",
  "文档转 md", or any task that needs the text content of a PDF / Word / PowerPoint
  file as Markdown.
---

# ReadDocument — 通用文件解析技能

> 将 **PDF / Word / PowerPoint** 三类文档解析为 Markdown 文件。
> 仅接收PDF（文件名后缀为.pdf）、word（文件名后缀为.docx）、PPT（文件名后缀为.pptx）三种文件类型，当且仅当文件类型和文件名后缀均符合要求才对文件进行解析处理，“文件类型不符合要求”或“文件类型符合要求但后缀名不符合要求”的情况不使用本技能进行处理。
> 转换脚本随技能自带，位于 `scripts/source_to_md/`；下文命令均使用相对路径，基准为本技能目录。

## 1. 工具脚本

| 文件类型 | 转换脚本（相对路径） |
|----------|----------------------|
| PDF (.pdf) | `scripts/source_to_md/pdf_to_md.py` |
| Word (.docx) | `scripts/source_to_md/doc_to_md.py` |
| PowerPoint (.pptx) | `scripts/source_to_md/ppt_to_md.py` |

> 命令均在**本技能目录**下执行；若从其他目录运行，请先 `cd` 到本技能目录，或把相对路径替换为绝对路径。

## 2. 转换用法（按格式）

### 2.1 PDF → Markdown

```bash
python3 scripts/source_to_md/pdf_to_md.py <file.pdf>
python3 scripts/source_to_md/pdf_to_md.py <file.pdf> -o <output.md>
python3 scripts/source_to_md/pdf_to_md.py <input_dir>
python3 scripts/source_to_md/pdf_to_md.py <input_dir> -o <output_dir>
```

能力（来自 `pdf_to_md.py`）：
- 基于字号自动识别标题层级（H1/H2/H3），识别加粗、斜体；
- 识别有序 / 无序列表；
- 抽取表格并转为 Markdown 表格；
- 智能剔除重复的页眉 / 页脚；
- 每页之间插入 `<!-- Page N -->` 分页标记，便于下游理解；
- 过滤掉过小 / 装饰性 / 重复图片，保留有意义图片到 `<原名>_files/`。

### 2.2 Word (.docx) → Markdown

```bash
python3 scripts/source_to_md/doc_to_md.py <file.docx>
python3 scripts/source_to_md/doc_to_md.py <file.docx> -o <output.md>
```

能力（来自 `doc_to_md.py`）：
- `.docx` 走原生 pure-Python 路径（基于 `mammoth`），无需外部二进制；
- 提取文档内图片到 `<原名>_files/`，并以相对路径引用。

> ⚠️ 旧版 `.doc`（Word 97-2003）非原生支持格式，本技能不进行解析。

### 2.3 PowerPoint → Markdown

```bash
python3 scripts/source_to_md/ppt_to_md.py <file.pptx>
python3 scripts/source_to_md/ppt_to_md.py <file.pptx> -o <output.md>
python3 scripts/source_to_md/ppt_to_md.py <input_dir>
python3 scripts/source_to_md/ppt_to_md.py <input_dir> -o <output_dir>
```

支持格式：仅`.pptx`格式的PPT文件

能力：
- 按阅读顺序抽取每页文本；
- PowerPoint 表格转为 Markdown 表格；
- 内嵌图片导出到 `<原名>_files/`，并以相对路径引用；
- 如幻灯片含备注（Speaker Notes），会追加到 `### Speaker Notes` 段落下；
- 每页以 `## Slide N` 为一级标题组织。

> ⚠️ 更老的 `.ppt` 格式无法直接解析，本技能不进行解析。

## 3. 格式 → 脚本 路由表（分流规则）

当用户给出任意文档时，按扩展名选择脚本：

| 扩展名 | 调用脚本 | 备注 |
|--------|----------|------|
| `.pdf` | `pdf_to_md.py` | — |
| `.docx` | `doc_to_md.py` | 原生 mammoth，无需 pandoc |
| `.pptx` | `ppt_to_md.py` | Open XML 格式 |


通用分流逻辑：
- 若 `ext == ".pdf"` → `pdf_to_md.py`
- 若 `ext == ".docx"` → `doc_to_md.py`
- 若 `ext == ".pptx"` → `ppt_to_md.py`
- 其他 → 提示用户：不支持该格式，建议先转换

## 4. 输出约定（三个脚本一致）

无论哪种格式，转换结果都遵循相同约定，便于下游统一处理：

- **Markdown 文件**：默认与输入同名、后缀改为 `.md`；可用 `-o` 指定。
- **图片资源目录**：与 Markdown 文件同级的 `<原名>_files/`，
  Markdown 内以相对路径引用（如 `![alt](<原名>_files/image_001.jpg)`）。
- 若文档无图片，部分脚本不会创建 `_files/` 目录。

例：转换 `<file>.pdf` 后的产物结构：
```
<file>.md
<file>_files/        # 仅当存在被保留的图片时生成
  └─ <file>_p3_0.png
```

## 5. 批处理建议

- PDF 与 PPTX 脚本**原生支持目录输入**：直接把目录作为 `input` 参数即可批量转换。
- Word（`.docx`）脚本一次只处理**单个文件**。批量时请用 shell 循环：

```bash
mkdir -p <output_dir>
for f in *.docx; do
  python3 scripts/source_to_md/doc_to_md.py "$f" -o "<output_dir>/${f%.docx}.md"
done
```

> 在 ppt-master 技能目录下执行上述循环时，需 `cd` 到本技能目录（或把相对路径替换为绝对路径）。

## 6. 注意事项与排错

- **路径基准**：所有相对路径都相对本技能目录。若从其他目录运行，请用绝对路径或先 `cd`。
- **命令行解释器**：Windows 上若默认 `python` 指向 Python 2，请改用 `python3`；
  脚本首行 `#!/usr/bin/env python3`，也可直接 `./scripts/source_to_md/pdf_to_md.py`（需可执行权限）。
- **运行环境**：所需依赖已由环境预先准备好；若脚本仍报缺少模块，说明环境不完整，
  按脚本打印的提示补装对应包即可。
- **扫描件 / 图片型 PDF**：`pdf_to_md.py` 基于 PyMuPDF 提取文本层，对扫描件或图片型 PDF
  效果有限；此类情况建议改用 OCR / 版面分析工具（如 MinerU）后再转 Markdown。
- **编码乱码**：若 PDF 提取中文乱码，通常是源文件内嵌字体缺失，可尝试其他解析器或导出为 Word 后走 `.docx` 路径。
