#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gate de figuras para wp-editor.

Motivo: el reviewer copia <img>/<figure> del original sin validarlos y el LLM a
veces inventa URLs (p. ej. https://example.com/...). Este módulo es la única
autoridad sobre qué figura es publicable.

Niveles:
  block  -> la figura/propuesta NO se publica.
  warn   -> se publica pero queda registrado para curación.

API:
  audit_html(html, remote=False)   -> lista de issues
  sanitize(html)                   -> (html_limpio, figuras_eliminadas)
  blocking(issues) / summary(issues)
"""

import os
import re
import urllib.request
from urllib.parse import urlparse

ALLOWED_HOSTS = tuple(
    h.strip().lower()
    for h in os.getenv(
        "FIGURE_ALLOWED_HOSTS", "neuropediatoolkit.org,www.neuropediatoolkit.org"
    ).split(",")
    if h.strip()
)
FAKE_HOSTS = (
    "example.com", "www.example.com", "example.org", "example.net",
    "via.placeholder.com", "placehold.co", "placeholder.com", "dummyimage.com",
    "picsum.photos", "lorempixel.com", "source.unsplash.com", "fakeimg.pl",
)
MAX_DATA_URI = int(os.getenv("FIGURE_MAX_DATA_URI", "250000"))
MIN_BYTES = int(os.getenv("FIGURE_MIN_BYTES", "8000"))
GENERIC_NAME_RE = re.compile(r"^image(?:[-_ ]?\d+)?\.(?:png|jpe?g|gif|webp)$", re.I)
IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
FIG_RE = re.compile(r"<figure\b.*?</figure>", re.I | re.S)
SRC_RE = re.compile(r"\bsrc\s*=\s*[\"']([^\"']*)[\"']", re.I)
ALT_RE = re.compile(r"\balt\s*=\s*[\"']([^\"']*)[\"']", re.I)
PLACEHOLDER_PATTERNS = (
    (r"figure\s+id\s*=", "figure-id-fabricado"),
    (r"\{\{\s*\w+\s*\}\}", "plantilla-sin-rellenar"),
    (r"\bVIDEO_ID\b", "video-id-fabricado"),
    (r"\bTBD\b", "tbd"),
    (r"lorem ipsum", "lorem-ipsum"),
    (r"\[imagen\b|\b\[figura\b", "marcador-de-imagen"),
)


def _issue(level, code, detail, src=""):
    return {"level": level, "code": code, "detail": detail, "src": src}


def _host(src):
    try:
        return (urlparse(src).hostname or "").lower()
    except ValueError:
        return ""


def _filename(src):
    try:
        return os.path.basename(urlparse(src).path)
    except ValueError:
        return ""


def check_img(src, alt, remote=False, timeout=8):
    """Valida una sola figura. Devuelve lista de issues."""
    out = []
    if not src or src.strip() in ("#", "-"):
        return [_issue("block", "sin-src", "imagen sin src", src)]
    if src.startswith("data:"):
        if len(src) > MAX_DATA_URI:
            out.append(_issue("block", "data-uri-pesada",
                              f"data URI de {len(src)} chars (> {MAX_DATA_URI})", src[:60]))
        if not alt.strip():
            out.append(_issue("block", "sin-alt", "data URI sin alt", src[:60]))
        return out
    if not src.startswith(("http://", "https://")):
        out.append(_issue("block", "src-relativo-o-roto", "src no absoluto", src))
        return out
    host = _host(src)
    if host in FAKE_HOSTS:
        out.append(_issue("block", "host-fabricado", f"host de ejemplo: {host}", src))
        return out
    if host not in ALLOWED_HOSTS:
        out.append(_issue("block", "host-externo", f"host no permitido: {host}", src))
    if "/wp-content/uploads/" not in src:
        out.append(_issue("warn", "fuera-de-uploads", "no vive en wp-content/uploads", src))
    fn = _filename(src)
    if GENERIC_NAME_RE.match(fn):
        out.append(_issue("warn", "nombre-generico",
                          f"nombre genérico tipo IA: {fn}", src))
    if not alt.strip():
        out.append(_issue("block", "sin-alt", "sin texto alternativo", src))
    else:
        if len(alt.strip()) < 8:
            out.append(_issue("warn", "alt-corto", f"alt de {len(alt.strip())} chars", src))
        if fn and alt.strip().lower() == os.path.splitext(fn)[0].lower():
            out.append(_issue("warn", "alt-igual-fichero", "alt repite el nombre del fichero", src))
        if re.search(r"\.(png|jpe?g|gif|webp|svg)\b", alt, re.I):
            out.append(_issue("warn", "alt-con-extension", "alt contiene nombre de fichero", src))
    if remote and host in ALLOWED_HOSTS:
        try:
            req = urllib.request.Request(src, method="HEAD", headers={
                "User-Agent": "NeuropediatoolkitEditorialBot/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                size = int(r.headers.get("Content-Length") or 0)
            if not ctype.startswith("image/"):
                out.append(_issue("block", "no-es-imagen", f"Content-Type {ctype}", src))
            elif size and size < MIN_BYTES:
                out.append(_issue("block", "imagen-diminuta", f"{size} bytes", src))
        except Exception as exc:  # 404, DNS, timeout
            out.append(_issue("block", "url-muerta", f"no responde: {exc}", src))
    return out


def audit_html(html, remote=False, timeout=8):
    issues = []
    if not html:
        return issues
    for m in IMG_RE.finditer(html):
        tag = m.group(0)
        src_m, alt_m = SRC_RE.search(tag), ALT_RE.search(tag)
        issues.extend(check_img(src_m.group(1) if src_m else "",
                                alt_m.group(1) if alt_m else "",
                                remote=remote, timeout=timeout))
    for fig in FIG_RE.finditer(html):
        block = fig.group(0)
        if not IMG_RE.search(block):
            issues.append(_issue("warn", "figure-sin-img",
                                 "bloque <figure> sin imagen", ""))
        if not re.search(r"<figcaption\b", block, re.I):
            issues.append(_issue("warn", "figure-sin-pie", "<figure> sin figcaption", ""))
    low = html.lower()
    for pat, code in PLACEHOLDER_PATTERNS:
        if re.search(pat, low, re.I):
            issues.append(_issue("block", code, f"marcador detectado: {code}", ""))
    return issues


def sanitize(html):
    """Elimina figuras no publicables. Devuelve (html, eliminadas)."""
    removed = []

    def _img_sub(m):
        tag = m.group(0)
        src_m, alt_m = SRC_RE.search(tag), ALT_RE.search(tag)
        bad = check_img(src_m.group(1) if src_m else "",
                        alt_m.group(1) if alt_m else "")
        if any(i["level"] == "block" and i["code"] != "sin-alt" for i in bad):
            removed.append({"src": (src_m.group(1) if src_m else "")[:200], "code": bad[0]["code"]})
            return ""
        return tag

    clean = IMG_RE.sub(_img_sub, html)
    # <figure> que se ha quedado sin imagen ni texto -> fuera
    def _fig_sub(m):
        block = m.group(0)
        if re.search(r"<(img|video|iframe|svg|object|table)\b", block, re.I):
            return block
        removed.append({"src": "", "code": "figure-vacia"})
        return ""

    clean = FIG_RE.sub(_fig_sub, clean)
    clean = re.sub(r"(<p>\s*</p>\s*){2,}", "<p></p>", clean)
    return clean, removed


def blocking(issues):
    return [i for i in issues if i["level"] == "block"]


def summary(issues, limit=8):
    seen, out = set(), []
    for i in issues:
        key = (i["code"], i["src"])
        if key in seen:
            continue
        seen.add(key)
        out.append(f"{i['level']}:{i['code']} {i['src'][:70]}")
    return "; ".join(out[:limit])
