"""最小 EPUB3 生成器：把 HTML 正文打包成合法 EPUB，供 Wikisource/Wikibooks 等文本源使用。"""

import html as html_lib
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from lxml import etree, html as lxml_html

_DROP_TAGS = {"script", "style", "iframe", "form", "noscript", "svg", "canvas", "audio", "video", "input", "button", "select", "textarea"}
_DROP_CLASS_HINTS = (
    "mw-editsection", "navbox", "metadata", "printfooter", "catlinks",
    "mw-references-wrap", "mw-jump-link", "sidebar", "ambox", "mbox",
    "toc", "mw-indicators", "navbox-inner", "vertical-navbox",
)


def _strip_elements(node, base_url: str = "") -> None:
    for tag in _DROP_TAGS:
        for el in node.xpath(f".//{tag}"):
            el.drop_tree()
    for el in list(node.xpath(".//*[@class]")):
        try:
            cls = " ".join(el.get("class", "").split()).lower()
            if cls and any(hint in cls for hint in _DROP_CLASS_HINTS):
                el.drop_tree()
        except Exception:
            pass
    for el in list(node.xpath(".//*[@id]")):
        try:
            ident = (el.get("id") or "").lower()
            if ident in {"toc", "mw-navigation", "mw-panel", "footer", "mw-head", "mw-panel"}:
                el.drop_tree()
        except Exception:
            pass
    for img in list(node.xpath(".//img")):
        alt = (img.get("alt") or "").strip()
        try:
            if alt:
                img.drop_tag()
            else:
                img.drop_tree()
        except Exception:
            try:
                img.drop_tree()
            except Exception:
                pass
    for a in list(node.xpath(".//a")):
        try:
            href = a.get("href") or ""
            if href.startswith("http://") or href.startswith("https://"):
                continue
            if href.startswith("/") and base_url:
                a.set("href", base_url.rstrip("/") + href)
            elif href.startswith("#"):
                a.attrib.pop("href", None)
            else:
                a.attrib.pop("href", None)
        except Exception:
            pass


def _plain_text_paragraphs(html_text: str) -> str:
    try:
        root = lxml_html.fragment_fromstring(html_text or "", create_parent="div")
        text = root.text_content()
    except Exception:
        text = re.sub(r"<[^>]+>", "\n", html_text or "")
        text = html_lib.unescape(text)
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    if not paras:
        return "<p></p>"
    return "".join(f"<p>{html_lib.escape(p)}</p>" for p in paras)


def _clean_fragment(body_html: str, base_url: str = "") -> str:
    if not body_html or not body_html.strip():
        return "<p></p>"
    try:
        node = lxml_html.fragment_fromstring(body_html, create_parent="div")
        _strip_elements(node, base_url=base_url)
        parts = []
        for child in node:
            try:
                parts.append(etree.tostring(child, method="xml", encoding="unicode"))
            except Exception:
                continue
        if node.text and node.text.strip():
            parts.insert(0, f"<p>{html_lib.escape(node.text.strip())}</p>")
        return "".join(parts).strip() or _plain_text_paragraphs(body_html)
    except Exception:
        return _plain_text_paragraphs(body_html)


def _xhtml_document(title: str, author: str, content: str, language: str) -> str:
    esc_title = html_lib.escape(title or "Untitled")
    esc_author = html_lib.escape(author or "")
    author_block = f'<p class="book-author">{esc_author}</p>' if esc_author else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{html_lib.escape(language)}" lang="{html_lib.escape(language)}">\n'
        f'<head><meta charset="utf-8"/><title>{esc_title}</title>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        f'<body><h1 class="book-title">{esc_title}</h1>\n'
        f"{author_block}\n"
        f'<div class="content">{content}</div></body></html>'
    )


_CSS = """
body { font-family: serif; line-height: 1.7; margin: 1.2em; }
h1.book-title { font-size: 1.6em; text-align: center; margin: 0.8em 0 0.2em; }
p.book-author { text-align: center; color: #555; margin: 0 0 1.4em; }
div.content p { margin: 0.6em 0; text-indent: 2em; }
div.content h2, div.content h3 { margin: 1.2em 0 0.5em; }
div.content table { width: 100%; border-collapse: collapse; margin: 0.8em 0; }
div.content td, div.content th { border: 1px solid #999; padding: 4px; font-size: 0.9em; }
""".strip()


def build_epub(
    title: str,
    author: str,
    body_html: str,
    out_path: Path,
    *,
    language: str = "zh",
    base_url: str = "",
    source_url: str = "",
    identifier: Optional[str] = None,
) -> str:
    """把 HTML 正文打包为 EPUB3 并返回文件路径；失败抛出异常。"""
    title = (title or "Untitled").strip()
    author = (author or "").strip()
    language = (language or "zh").strip()
    content = _clean_fragment(body_html, base_url=base_url)
    xhtml = _xhtml_document(title, author, content, language)
    try:
        etree.fromstring(xhtml.encode("utf-8"))
    except Exception:
        content = _plain_text_paragraphs(body_html)
        xhtml = _xhtml_document(title, author, content, language)
        etree.fromstring(xhtml.encode("utf-8"))

    esc_title = html_lib.escape(title)
    esc_author = html_lib.escape(author or "Unknown")
    esc_uid = html_lib.escape(identifier or f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, source_url or title)}")
    esc_lang = html_lib.escape(language)
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    creator = f"<dc:creator>{esc_author}</dc:creator>" if author else ""
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="'
        + esc_lang + '">\n'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'  <dc:identifier id="bookid">{esc_uid}</dc:identifier>\n'
        f'  <dc:title>{esc_title}</dc:title>\n'
        f"  {creator}\n"
        f'  <dc:language>{esc_lang}</dc:language>\n'
        f'  <meta property="dcterms:modified">{modified}</meta>\n'
        "</metadata>\n"
        '<manifest>\n'
        '  <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>\n'
        '  <item id="text" href="text.xhtml" media-type="application/xhtml+xml"/>\n'
        '  <item id="style" href="style.css" media-type="text/css"/>\n'
        "</manifest>\n"
        '<spine><itemref idref="text"/></spine>\n'
        "</package>"
    )
    nav = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{esc_lang}" lang="{esc_lang}">\n'
        f'<head><meta charset="utf-8"/><title>{esc_title}</title></head>\n'
        '<body><nav epub:type="toc" id="toc"><h1>Contents</h1><ol>'
        f'<li><a href="text.xhtml">{esc_title}</a></li>'
        "</ol></nav></body></html>"
    )
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        "</container>"
    )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".part")
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/text.xhtml", xhtml, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", _CSS, compress_type=zipfile.ZIP_DEFLATED)
    if out_path.exists():
        out_path.unlink()
    tmp.rename(out_path)
    return str(out_path)

