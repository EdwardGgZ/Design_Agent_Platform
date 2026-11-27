"""MHTML（浏览器「网页，单个文件」）→ 自包含单文件 HTML。

为什么在**上传时**转换，而不是把 .mhtml 原样交给模型：

- 模型要改的是页面本身。MHTML 是 MIME 归档，正文、样式、图片是并列的几段，
  模型读到的会是一堆 boundary 与 base64 —— 既看不懂结构，也没法预览；
- 转换一次，下游（轮次注入、产物定位、预览、下载）全部只认 ``.html``，
  不需要为「归档」再开一条分支。

转换规则：归档里被引用的样式表内联成 ``<style>``、图片与字体内联成 data URI，
字符集统一成 UTF-8。**归档里没有的资源保持原 URL 不动** —— 没有内容可内联，
改写地址只会制造 404。
"""

from __future__ import annotations

import base64
import email
import email.policy
import re
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urljoin

# 浏览器另存单文件网页的两种后缀：Chrome / Edge / IE 用 .mhtml，
# 部分 Windows 环境按 MIME 类型落成 .mht。
MHTML_EXTS = (".mhtml", ".mht")

# 防御：正常页面几十段，上千段只可能是异常归档或恶意构造。
_MAX_PARTS = 2000


class MhtmlError(ValueError):
    """归档无法解析为 HTML（不是单文件网页 / 找不到正文部分）。"""


# ── 正则 ────────────────────────────────────────────────────────────────
_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.I)
_SRC_ATTR_RE = re.compile(
    r"""(\bsrc\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I
)
_SRCSET_ATTR_RE = re.compile(
    r"""(\bsrcset\s*=\s*)(?:"([^"]*)"|'([^']*)')""", re.I
)
_URL_FUNC_RE = re.compile(
    r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)'"]*))\s*\)""", re.I
)
_CID_REF_RE = re.compile(r"""cid:[^"')>\s]+""", re.I)
_ATTR_RE = re.compile(
    r"""\b(rel|href|type|media)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I
)
_META_CHARSET_RE = re.compile(
    r"""(<meta[^>]+charset\s*=\s*["']?)([^"'>\s]+)""", re.I
)
_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.I)
# 样式表开头的 @charset 只对外部 CSS 文件有效，内联进 <style> 后是无效规则；
# 留着会让模型以为页面里还需要它。
_CSS_CHARSET_RE = re.compile(r"^\s*@charset\s+[\"'][^\"']*[\"']\s*;", re.I)


def _norm_url(url: str) -> str:
    """去掉片段（#hash）并去掉首尾空白：同一个资源只应有一个键。"""
    return urldefrag(str(url or "").strip())[0]


def _basename(url: str) -> str:
    path = _norm_url(url).split("?")[0].rstrip("/")
    return path.rsplit("/", 1)[-1].lower()


@dataclass
class _Resources:
    """归档里的非正文分段索引。

    三张表各有用处：``by_url`` 命中绝大多数（浏览器写的是绝对 URL），
    ``by_cid`` 处理 ``cid:`` 引用，``by_path`` 是 URL 写法有差异时的兜底
    —— 只在同名资源唯一时才用，否则宁可留外链也不张冠李戴。
    """

    by_url: dict[str, str] = field(default_factory=dict)
    by_cid: dict[str, str] = field(default_factory=dict)
    by_path: dict[str, list[str]] = field(default_factory=dict)
    css: dict[str, tuple[str, str]] = field(default_factory=dict)  # 位置 → (CSS 文本, 位置)


def _decode_payload(part) -> bytes:
    payload = part.get_payload(decode=True)
    return payload if isinstance(payload, (bytes, bytearray)) else b""


def _part_text(part, payload: bytes) -> str:
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:  # 归档里写了不认识的字符集
        return payload.decode("utf-8", errors="replace")


def _pick_root(msg, parts):
    """挑出正文分段：优先 Content-Location 与 Snapshot-Content-Location 相同的那段。"""
    htmls = [p for p in parts if p.get_content_type() == "text/html"]
    if not htmls:
        raise MhtmlError("归档里没有 HTML 正文")
    snapshot = _norm_url(msg.get("Snapshot-Content-Location") or "")
    if snapshot:
        for p in htmls:
            if _norm_url(p.get("Content-Location") or "") == snapshot:
                return p
    return htmls[0]


def _build_resources(parts, root) -> _Resources:
    res = _Resources()
    for p in parts:
        if p is root:
            continue
        payload = _decode_payload(p)
        if not payload:
            continue
        ctype = p.get_content_type()
        loc = _norm_url(p.get("Content-Location") or "")
        cid = str(p.get("Content-ID") or "").strip().strip("<>").lower()
        if ctype == "text/css" and loc:
            res.css[loc] = (_part_text(p, payload), loc)
        uri = f"data:{ctype};base64,{base64.b64encode(payload).decode('ascii')}"
        if loc:
            res.by_url[loc] = uri
            res.by_path.setdefault(_basename(loc), []).append(uri)
        if cid:
            res.by_cid[cid] = uri
    return res


def _lookup(ref: str, base: str, res: _Resources) -> str | None:
    """把一个引用解析成归档里的 data URI；归档里没有就返回 None（保留原样）。"""
    ref = (ref or "").strip()
    if not ref or ref.startswith("#"):
        return None
    low = ref.lower()
    if low.startswith(("data:", "javascript:", "mailto:", "blob:", "about:")):
        return None
    if low.startswith("cid:"):
        return res.by_cid.get(ref[4:].strip().lower())
    absolute = _norm_url(urljoin(base, ref) if base else ref)
    hit = res.by_url.get(absolute)
    if hit:
        return hit
    same = res.by_path.get(_basename(absolute))
    if same and len(same) == 1:
        return same[0]
    return None


def _rewrite_css(css: str, base: str, res: _Resources) -> str:
    def repl(m: re.Match) -> str:
        raw = next((g for g in m.groups() if g is not None), "")
        uri = _lookup(raw, base, res)
        return f"url({uri})" if uri else m.group(0)

    return _URL_FUNC_RE.sub(repl, css)


def _tag_attr(tag: str, name: str) -> str:
    for m in _ATTR_RE.finditer(tag):
        if m.group(1).lower() == name:
            return next((g for g in m.groups()[1:] if g is not None), "")
    return ""


def _replace_stylesheets(html: str, base: str, res: _Resources) -> str:
    """外链样式表 → 内联 ``<style>``，其余 link 的 href 换成 data URI。

    内联比 ``<link href="data:text/css;...">`` 更稳：后者在部分浏览器/预览
    沙箱里会被 CSP 拦掉，且模型改样式时看不到 CSS 正文。
    """

    def repl(m: re.Match) -> str:
        tag = m.group(0)
        href = _tag_attr(tag, "href")
        if not href:
            return tag
        absolute = _norm_url(urljoin(base, href) if base else href)
        css = res.css.get(absolute)
        if css is not None:
            text, css_base = css
            text = _rewrite_css(_CSS_CHARSET_RE.sub("", text, count=1), css_base, res)
            return f"<style>\n{text.strip()}\n</style>"
        uri = _lookup(href, base, res)
        if uri:
            return tag.replace(href, uri)
        return tag

    return _LINK_TAG_RE.sub(repl, html)


def _rewrite_src(html: str, base: str, res: _Resources) -> str:
    def repl(m: re.Match) -> str:
        raw = next((g for g in m.groups()[1:] if g is not None), "")
        uri = _lookup(raw, base, res)
        return f'{m.group(1)}"{uri}"' if uri else m.group(0)

    return _SRC_ATTR_RE.sub(repl, html)


def _rewrite_srcset(html: str, base: str, res: _Resources) -> str:
    def repl(m: re.Match) -> str:
        value = next((g for g in m.groups()[1:] if g is not None), "")
        out: list[str] = []
        for item in value.split(","):
            item = item.strip()
            if not item:
                continue
            parts = item.split()
            uri = _lookup(parts[0], base, res)
            if uri:
                parts[0] = uri
            out.append(" ".join(parts))
        return f'{m.group(1)}"{", ".join(out)}"'

    return _SRCSET_ATTR_RE.sub(repl, html)


def _rewrite_url_funcs(html: str, base: str, res: _Resources) -> str:
    return _rewrite_css(html, base, res)


def _rewrite_cid(html: str, res: _Resources) -> str:
    def repl(m: re.Match) -> str:
        return res.by_cid.get(m.group(0)[4:].lower(), m.group(0))

    return _CID_REF_RE.sub(repl, html)


def _force_utf8_meta(html: str) -> str:
    """正文按 UTF-8 重新编码写出，声明也必须是 UTF-8，否则浏览器按原字符集解码。"""
    if _META_CHARSET_RE.search(html):
        return _META_CHARSET_RE.sub(lambda m: f"{m.group(1)}utf-8", html, count=1)
    head = _HEAD_OPEN_RE.search(html)
    if head:
        return html[: head.end()] + '<meta charset="utf-8">' + html[head.end() :]
    return '<meta charset="utf-8">' + html


def convert_mhtml(data: bytes) -> str:
    """MHTML 字节流 → 自包含单文件 HTML 文本。无法解析时抛 :class:`MhtmlError`。"""
    if not data or not data.strip():
        raise MhtmlError("文件为空")
    msg = email.message_from_bytes(data, policy=email.policy.compat32)
    parts = [p for p in msg.walk() if not p.is_multipart()][:_MAX_PARTS]
    root = _pick_root(msg, parts)
    payload = _decode_payload(root)
    if not payload:
        raise MhtmlError("归档正文为空")

    # 相对地址要有基准才能对上归档里的绝对 URL：优先正文自己的
    # Content-Location，退而用 Snapshot-Content-Location。
    base = _norm_url(
        root.get("Content-Location") or msg.get("Snapshot-Content-Location") or ""
    )
    res = _build_resources(parts, root)

    html = _part_text(root, payload)
    html = _replace_stylesheets(html, base, res)
    html = _rewrite_src(html, base, res)
    html = _rewrite_srcset(html, base, res)
    html = _rewrite_url_funcs(html, base, res)
    html = _rewrite_cid(html, res)
    return _force_utf8_meta(html)
