"""MHTML → 单文件 HTML 的转换。

重点验三件容易静默出错的事：
  1. 外链样式表变成内联 ``<style>``，且 CSS 里的相对地址按**样式表自己的**
     位置解析（按页面位置解析会指错目录）；
  2. 图片（含 ``cid:`` 引用的、内联 style 里的）换成 data URI；
  3. 正文按 UTF-8 重新写出时字符集声明同步改掉，否则浏览器按旧字符集解码。
"""

from __future__ import annotations

import base64
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import pytest

from app.core.mhtml import MhtmlError, convert_mhtml

PAGE_URL = "https://site.example/portal/page.html"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24  # 内容不重要，只验搬运


def _sample() -> bytes:
    html = (
        "<html><head><meta charset='gbk'>"
        f"<link rel='stylesheet' href='{PAGE_URL.replace('page.html', '')}css/app.css'>"
        "</head><body>"
        "<img src='img/logo.png'>"
        "<img src='cid:frame-1@mhtml.blink'>"
        "<div style=\"background:url('/portal/img/bg.png')\">x</div>"
        "<a href='/portal/other.html'>其他页</a>"
        "</body></html>"
    )
    root = MIMEMultipart("related", type="text/html")
    root["Snapshot-Content-Location"] = PAGE_URL

    body = MIMEText(html, "html", "utf-8")
    body["Content-Location"] = PAGE_URL
    root.attach(body)

    css = MIMEText("body { background: url('../img/bg.png') }", "css", "utf-8")
    css["Content-Location"] = "https://site.example/portal/css/app.css"
    root.attach(css)

    logo = MIMEImage(PNG, "png")
    logo["Content-Location"] = "https://site.example/portal/img/logo.png"
    root.attach(logo)

    # 页面里以 /portal/img/bg.png 引用、样式表里以 ../img/bg.png 引用，同一份资源
    bg = MIMEImage(PNG, "png")
    bg["Content-Location"] = "https://site.example/portal/img/bg.png"
    root.attach(bg)

    frame = MIMEImage(PNG, "png")
    frame["Content-ID"] = "<frame-1@mhtml.blink>"
    root.attach(frame)
    return root.as_bytes()


def _data_uri() -> str:
    return "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")


def test_stylesheet_becomes_inline_style_and_keeps_relative_resolution():
    html = convert_mhtml(_sample())

    assert "<style>" in html
    assert "<link" not in html
    # 图片地址按 css 自身位置解析成 /portal/img/bg.png，而不是按页面位置猜
    assert f"url({_data_uri()})" in html


def test_images_become_data_uris_including_cid_and_inline_style():
    html = convert_mhtml(_sample())

    assert f"src=\"{_data_uri()}\"" in html  # img 相对地址
    assert "cid:" not in html  # Content-ID 引用被就地替换
    # 四处引用同一张图：img 相对地址、img 的 cid、内联 style 背景、样式表里的背景
    assert html.count(_data_uri()) == 4


def test_external_links_are_left_alone():
    html = convert_mhtml(_sample())

    # 归档里没有的资源不改写：改地址只会制造 404
    assert "href='/portal/other.html'" in html


def test_charset_declaration_follows_utf8_output():
    html = convert_mhtml(_sample())

    assert "charset='utf-8'" in html
    assert "charset='gbk'" not in html


def test_plain_bytes_raise_mhtml_error():
    with pytest.raises(MhtmlError):
        convert_mhtml(b"this is not an mhtml archive")

    with pytest.raises(MhtmlError):
        convert_mhtml(b"")
