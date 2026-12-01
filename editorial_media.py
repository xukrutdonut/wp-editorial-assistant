#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pase de medios autónomo del asistente editorial wp-editor.

Se ejecuta SOLO, dentro del bucle de ciclos del reviewer (cada CYCLE_INTERVAL_HOURS),
sin intervención humana y sin agente externo:

  1. IMAGEN DESTACADA: si la entrada no tiene destacada válida, reutiliza una
     imagen propia del cuerpo; si no la hay, busca candidatas libres
     (Wikimedia Commons + Openverse), descarta las que no cumplen licencia,
     tamaño o tipo, y deja que el LLM local elija la más pertinente. Si no hay
     candidata defendible, marca la entrada como `needs_human` (nunca publica
     una aproximación).
  2. PIES DE IMAGEN: a cada figura del cuerpo sin `<figcaption>`, el LLM local
     le redacta un pie breve en español a partir del párrafo contiguo y del
     `alt`/fichero, y se aplica directamente a la entrada viva (con guarda de
     md5 + backup del contenido original).
  3. MEDIOS FABRICADOS: detecta embeds/placeholders inventados (VIDEO_ID,
     example.com, figure id=) y los marca para revisión humana sin tocarlos.

La marca de progreso vive en post_meta: `_editorial_media_status`
(pending | done | needs_human), `_editorial_media_log` y
`_editorial_media_backup` (contenido original previo a la primera edición).
"""

import base64
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

# ── Configuración (override por entorno) ────────────────────────────────────
MEDIA_PASS_ENABLED = os.getenv("MEDIA_PASS_ENABLED", "true").lower() in ("true", "1", "yes")
MEDIA_BATCH = int(os.getenv("MEDIA_BATCH", "15"))
MEDIA_MIN_WIDTH = int(os.getenv("MEDIA_MIN_WIDTH", "900"))
MEDIA_AUTOAPPLY_CAPTIONS = os.getenv("MEDIA_AUTOAPPLY_CAPTIONS", "true").lower() in ("true", "1", "yes")
MEDIA_RETRY_NEEDS_HUMAN = os.getenv("MEDIA_RETRY_NEEDS_HUMAN", "false").lower() in ("true", "1", "yes")
MEDIA_CANDIDATES = int(os.getenv("MEDIA_CANDIDATES", "6"))
MEDIA_MAX_ATTEMPTS = int(os.getenv("MEDIA_MAX_ATTEMPTS", "3"))
MEDIA_UA = os.getenv(
    "MEDIA_UA",
    "NeuropediatoolkitEditorialBot/1.0 (clinical editorial; contact: webmaster@neuropediatoolkit.org)",
)

ALLOWED_LICENSE_HINTS = (
    "cc0", "public domain", "cc by", "cc-by", "cc by-sa", "cc-by-sa",
    "cc by-nc", "cc-by-nc", "pdm", "no known copyright",
)
BANNED_LICENSE_HINTS = ("fair use", "non-free", "gfdl", "copyright", "all rights reserved")

BAD_TITLE_RE = re.compile(
    r"logo|coat of arms|map of|flag|icon|seal|screenshot|stamp|poster|"
    r"portrait of|politician|president|minister|selfie|screenshot",
    re.I,
)


# ── Utilidades PHP remotas (reutiliza el ejecutor del reviewer) ─────────────
def _reviewer():
    import editorial_reviewer as R
    return R


def _apply_remote(payload, timeout=300):
    """Un único viaje SSH por entrada: aplica acciones de medios en WordPress."""
    R = _reviewer()
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    lit = R.php_b64_literal("job_b64", b64)
    php = f"""<?php
{lit}
$job = json_decode(base64_decode($job_b64), true);
$out = array();
$upload = wp_upload_dir();

foreach ($job['actions'] as $a) {{
    $pid = intval($a['post_id']);
    $post = get_post($pid);
    if (!$post) {{ $out[] = array('action' => $a['op'], 'ok' => false, 'msg' => 'no post'); continue; }}

    if ($a['op'] === 'thumb_existing') {{
        $aid = intval($a['att_id']);
        $file = get_attached_file($aid);
        if (!$file || !file_exists($file)) {{
            $out[] = array('action' => $a['op'], 'ok' => false, 'msg' => "adjunto $aid sin fichero");
            continue;
        }}
        update_post_meta($pid, '_editorial_media_backup', $post->post_content);
        update_post_meta($pid, '_thumbnail_id', $aid);
        $out[] = array('action' => $a['op'], 'ok' => true, 'thumb' => $aid,
                       'url' => wp_get_attachment_url($aid));
        continue;
    }}

    if ($a['op'] === 'thumb_new') {{
        $name = sanitize_file_name($a['filename']);
        $dest = $upload['path'] . '/' . $name;
        $i = 2;
        while (file_exists($dest)) {{
            $stem = pathinfo($name, PATHINFO_FILENAME);
            $ext  = pathinfo($name, PATHINFO_EXTENSION);
            $dest = $upload['path'] . '/' . $stem . '-' . $i . '.' . $ext;
            $i++;
        }}
        $raw = base64_decode($a['b64']);
        if (file_put_contents($dest, $raw) === false) {{
            $out[] = array('action' => $a['op'], 'ok' => false, 'msg' => 'no se pudo escribir');
            continue;
        }}
        require_once ABSPATH . 'wp-admin/includes/image.php';
        $ft = wp_check_filetype($dest);
        $sz = @getimagesize($dest);
        if (!$sz || $sz[0] < {MEDIA_MIN_WIDTH}) {{
            @unlink($dest);
            $out[] = array('action' => $a['op'], 'ok' => false, 'msg' => 'imagen invalida o pequena');
            continue;
        }}
        $aid = wp_insert_attachment(array(
            'post_mime_type' => $ft['type'],
            'post_title'     => $a['title'],
            'post_excerpt'   => $a['credit'],
            'post_content'   => $a['credit'] . ' — ' . $a['source_url'],
            'post_status'    => 'inherit',
        ), $dest, $pid);
        if (is_wp_error($aid)) {{ @unlink($dest); $out[] = array('action' => $a['op'], 'ok' => false, 'msg' => $aid->get_error_message()); continue; }}
        $meta = wp_generate_attachment_metadata($aid, $dest);
        wp_update_attachment_metadata($aid, $meta);
        update_post_meta($aid, '_wp_attachment_image_alt', $a['alt']);
        update_post_meta($aid, 'license', $a['license']);
        update_post_meta($aid, 'credit', $a['credit']);
        update_post_meta($aid, 'source_url', $a['source_url']);
        update_post_meta($pid, '_thumbnail_id', $aid);
        $out[] = array('action' => $a['op'], 'ok' => true, 'thumb' => $aid,
                       'url' => wp_get_attachment_url($aid), 'w' => $meta['width'], 'h' => $meta['height']);
        continue;
    }}

    if ($a['op'] === 'captions') {{
        if (md5($post->post_content) !== $a['expect_md5']) {{
            $out[] = array('action' => $a['op'], 'ok' => false, 'msg' => 'md5 cambiado, SKIP');
            continue;
        }}
        if (!get_post_meta($pid, '_editorial_media_backup', true)) {{
            update_post_meta($pid, '_editorial_media_backup', $post->post_content);
        }}
        $new = base64_decode($a['content_b64']);
        $r = wp_update_post(array('ID' => $pid, 'post_content' => $new), true);
        if (is_wp_error($r)) {{ $out[] = array('action' => $a['op'], 'ok' => false, 'msg' => $r->get_error_message()); continue; }}
        $out[] = array('action' => $a['op'], 'ok' => true, 'len_before' => strlen($post->post_content), 'len_after' => strlen(get_post($pid)->post_content));
        continue;
    }}

    if ($a['op'] === 'mark') {{
        if (!empty($a['status'])) {{
            update_post_meta($pid, '_editorial_media_status', $a['status']);
        }}
        if (isset($a['attempts'])) {{
            update_post_meta($pid, '_editorial_media_attempts', intval($a['attempts']));
        }}
        update_post_meta($pid, '_editorial_media_log', json_encode($a['log'], JSON_UNESCAPED_UNICODE));
        update_post_meta($pid, '_editorial_media_date', current_time('mysql'));
        $out[] = array('action' => $a['op'], 'ok' => true, 'status' => isset($a['status']) ? $a['status'] : '');
        continue;
    }}
}}
echo json_encode($out, JSON_UNESCAPED_UNICODE);
"""
    return R.run_remote_php(php, timeout=timeout)


def _fetch_batch(limit):
    """Entradas publicadas pendientes de pase de medios (con su estado de medios)."""
    R = _reviewer()
    skip = "('done')" if not MEDIA_RETRY_NEEDS_HUMAN else "('done')"
    php = f"""<?php
$args = array(
    'post_type'      => 'post',
    'post_status'    => 'publish',
    'posts_per_page' => {limit},
    'orderby'        => 'ID',
    'order'          => 'DESC',
    'meta_query'     => array(
        'relation' => 'AND',
        array(
            'relation' => 'OR',
            array('key' => '_editorial_media_status', 'compare' => 'NOT EXISTS'),
            array('key' => '_editorial_media_status', 'value' => array('done', 'needs_human'), 'compare' => 'NOT IN'),
        ),
    ),
);
$q = new WP_Query($args);
$posts = array();
foreach ($q->posts as $p) {{
    $content = $p->post_content;
    $thumb = intval(get_post_meta($p->ID, '_thumbnail_id', true));
    $thumb_ok = false; $thumb_url = '';
    if ($thumb) {{
        $f = get_attached_file($thumb);
        $thumb_ok = ($f && file_exists($f));
        $thumb_url = wp_get_attachment_url($thumb);
    }}

    // adjuntos usados en el cuerpo (bloques wp-image-NNNN)
    $used = array();
    if (preg_match_all('/wp-image-(\\d+)/', $content, $mm)) {{
        foreach (array_unique($mm[1]) as $aid) {{
            $f = get_attached_file(intval($aid));
            if ($f && file_exists($f)) {{
                $sz = @getimagesize($f);
                if ($sz && $sz[0] >= {MEDIA_MIN_WIDTH}) {{
                    $used[] = array('id' => intval($aid), 'url' => wp_get_attachment_url(intval($aid)),
                                    'w' => $sz[0], 'h' => $sz[1]);
                }}
            }}
        }}
    }}

    // figuras y pies
    $figs_total = 0; $figs_no_caption = 0; $caps_total = 0; $imgs_libres = 0;
    if (preg_match_all('/<figure\\b[^>]*>[\\s\\S]*?<\\/figure>/i', $content, $ff)) {{
        $figs_total = count($ff[0]);
        foreach ($ff[0] as $f) {{
            if (stripos($f, '<figcaption') === false) {{ $figs_no_caption++; }}
        }}
    }}
    $caps_total = preg_match_all('/<figcaption/i', $content, $tmp);
    // <img> sueltas fuera de figure
    $body_no_figs = preg_replace('/<figure\\b[^>]*>[\\s\\S]*?<\\/figure>/i', '', $content);
    $imgs_libres = preg_match_all('/<img\\b[^>]*>/i', $body_no_figs, $tmp2);

    // medios fabricados
    $fake = array();
    if (strpos($content, 'VIDEO_ID') !== false) $fake[] = 'iframe con VIDEO_ID';
    if (stripos($content, 'example.com') !== false) $fake[] = 'URL example.com';
    if (preg_match('/<figure\\s+id=/i', $content)) $fake[] = 'figure id= inventado';
    if (preg_match('/"figure":\\s*\\{{/', $content)) $fake[] = 'JSON de figura filtrado';

    $posts[] = array(
        'id' => $p->ID,
        'title' => html_entity_decode($p->post_title, ENT_QUOTES, 'UTF-8'),
        'slug' => $p->post_name,
        'content' => $content,
        'md5' => md5($content),
        'thumb_id' => $thumb,
        'thumb_ok' => $thumb_ok,
        'thumb_url' => $thumb_url,
        'used_attachments' => $used,
        'figs_total' => $figs_total,
        'figs_no_caption' => $figs_no_caption,
        'caps_total' => intval($caps_total),
        'imgs_libres' => intval($imgs_libres),
        'fake_media' => $fake,
        'attempts' => intval(get_post_meta($p->ID, '_editorial_media_attempts', true)),
        'permalink' => get_permalink($p->ID),
    );
}}
echo json_encode($posts, JSON_UNESCAPED_UNICODE);
"""
    out = R.run_remote_php(php, timeout=300)
    if not out:
        return []
    try:
        return json.loads(out)
    except Exception as exc:
        print(f"   [MEDIA] JSON de lote ilegible: {exc}", flush=True)
        return []


# ── LLM local (mismo pool que el reviewer) ─────────────────────────────────
def _llm_json(system, user, max_tokens=700, temperature=0.2, timeout=None):
    R = _reviewer()
    headers = {"Content-Type": "application/json", "User-Agent": "WP-Editorial-Media/1.0"}
    for ep in R.LLM_ENDPOINTS:
        payload = json.dumps({
            "model": ep["model"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
            "top_p": 0.9,
            "max_tokens": max_tokens,
        }).encode("utf-8")
        try:
            req = urllib.request.Request(f"{ep['url'].rstrip('/')}/chat/completions",
                                         data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout or R.LLM_TIMEOUT) as resp:
                if resp.status != 200:
                    continue
                raw = json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            print(f"   [MEDIA] LLM {ep.get('name')} error: {exc}", flush=True)
            continue
        if "```" in raw:
            m = re.search(r"```(?:json)?\s*(.*?)\s*```", raw, re.DOTALL)
            if m:
                raw = m.group(1)
        try:
            return json.loads(raw, strict=False)
        except Exception:
            m = re.search(r"\{[\s\S]*\}", raw)
            if m:
                try:
                    return json.loads(m.group(0), strict=False)
                except Exception:
                    pass
    return None


# ── Candidatas de imagen libre ─────────────────────────────────────────────
def _http_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": MEDIA_UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _license_ok(lic):
    l = (lic or "").lower()
    if not l:
        return False
    if any(b in l for b in BANNED_LICENSE_HINTS) and not l.startswith("cc"):
        return False
    return any(a in l for a in ALLOWED_LICENSE_HINTS)


def search_candidates(title, slug, extra_terms=(), limit=None):
    """Candidatas libres para la destacada: Commons + Openverse, filtradas."""
    limit = limit or MEDIA_CANDIDATES
    terms = [title] + [t for t in extra_terms if t] + ([slug.replace("-", " ")] if slug else [])
    out, seen = [], set()
    for term in terms[:2]:
        q = urllib.parse.urlencode({
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": term, "gsrnamespace": 6, "gsrlimit": 10,
            "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1400})
        try:
            d = _http_json("https://commons.wikimedia.org/w/api.php?" + q)
        except Exception as exc:
            print(f"   [MEDIA] Commons error ({term}): {exc}", flush=True)
            d = {}
        for pg in (d.get("query", {}).get("pages", {}) or {}).values():
            ii = (pg.get("imageinfo") or [{}])[0]
            if ii.get("mime", "").split("/")[-1] not in ("jpeg", "png", "webp"):
                continue
            em = ii.get("extmetadata", {})
            lic = (em.get("LicenseShortName", {}) or {}).get("value", "")
            t = pg["title"].replace("File:", "")
            if t.lower() in seen or BAD_TITLE_RE.search(t) or not _license_ok(lic):
                continue
            seen.add(t.lower())
            out.append({
                "title": t,
                "desc": re.sub("<[^>]+>", " ", (em.get("ImageDescription", {}) or {}).get("value", ""))[:220],
                "artist": re.sub("<[^>]+>", "", (em.get("Artist", {}) or {}).get("value", "")).strip()[:80],
                "license": lic, "url": ii.get("thumburl") or ii.get("url"),
                "w": ii.get("width"), "h": ii.get("height"),
                "page": ii.get("descriptionurl"), "src": "commons"})

        q = urllib.parse.urlencode({"q": term, "license_type": "commercial,modification",
                                    "page_size": 10, "size": "large"})
        try:
            d = _http_json("https://api.openverse.org/v1/images/?" + q)
        except Exception as exc:
            print(f"   [MEDIA] Openverse error ({term}): {exc}", flush=True)
            d = {}
        for r in d.get("results", []):
            t = (r.get("title") or "").strip()
            lic = ((r.get("license") or "") + " " + (r.get("license_version") or "")).strip()
            if not t or t.lower() in seen or BAD_TITLE_RE.search(t) or not _license_ok(lic):
                continue
            seen.add(t.lower())
            out.append({"title": t, "desc": (r.get("description") or "")[:220],
                        "artist": (r.get("creator") or "")[:80], "license": lic,
                        "url": r.get("url"), "w": r.get("width"), "h": r.get("height"),
                        "page": r.get("foreign_landing_url"), "src": "openverse"})

    good = []
    for c in out:
        w, h = c.get("w") or 0, c.get("h") or 0
        if w < MEDIA_MIN_WIDTH or not h:
            continue
        if not (0.5 <= w / h <= 2.6):     # descarta panorámicas y tiras verticales
            continue
        good.append(c)
    good.sort(key=lambda c: -(c["w"] * c["h"]))
    return good[:limit]


def choose_candidate(post_title, summary, cands):
    """El LLM local elige la candidata más pertinente (o 0 = ninguna)."""
    if not cands:
        return 0, 0.0, "sin candidatas"
    listing = "\n".join(
        f"{i}. {c['title'][:110]} | {c.get('desc', '')[:150]} | autor: {c.get('artist','')[:40]} | "
        f"{c['license']} | {c['w']}x{c['h']} | fuente: {c['src']}"
        for i, c in enumerate(cands, 1))
    system = (
        "Eres un editor gráfico de un portal clínico de neuropediatría. Eliges la imagen de "
        "portada (destacada) más adecuada para una entrada, entre candidatas de licencia libre.\n"
        "Reglas: prioriza ilustraciones, diagramas, esquemas, material clínico u objetos; "
        "evita fotos de personas identificables (menores, políticos, actos públicos), logos, "
        "mapas, banderas y capturas genéricas. La imagen debe ilustrar el TEMA de la entrada "
        "de forma inequívoca; si ninguna lo hace con claridad, elige 0.\n"
        "Responde SOLO JSON: {\"choice\": <nº o 0>, \"confidence\": <0-1>, \"reason\": \"...\"}"
    )
    user = (f"Entrada: {post_title}\nResumen: {summary[:900]}\n\nCandidatas:\n{listing}\n\n"
            "¿Cuál es la más adecuada como imagen destacada?")
    r = _llm_json(system, user, max_tokens=400, temperature=0.1)
    if not isinstance(r, dict):
        return 0, 0.0, "LLM sin respuesta válida"
    try:
        ch = int(r.get("choice", 0))
    except Exception:
        ch = 0
    try:
        conf = float(r.get("confidence", 0))
    except Exception:
        conf = 0.0
    if ch < 1 or ch > len(cands):
        return 0, conf, str(r.get("reason", "ninguna candidata válida"))[:200]
    return ch, conf, str(r.get("reason", ""))[:200]


def download(url, max_bytes=9_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": MEDIA_UA})
    with urllib.request.urlopen(req, timeout=90) as r:
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("imagen demasiado grande")
    if not data[:4] in (b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"\xff\xd8\xff\xdb") and data[:8] not in (b"\x89PNG\r\n\x1a\n",):
        if not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            raise ValueError("no es JPEG/PNG/WEBP")
    return data


# ── Pies de imagen ─────────────────────────────────────────────────────────
FIGURE_RE = re.compile(r"<figure\b[^>]*>[\s\S]*?</figure>", re.I)
IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
FIGCAP_RE = re.compile(r"<figcaption\b([^>]*)>([\s\S]*?)</figcaption>", re.I)
FIGNUM_RE = re.compile(r"Figura\s*(\d{1,3})", re.I)
# Maquinaria de plugins (Zotpress y similares) que ocupa el pie sin ser texto de pie.
CAP_MACHINE_RE = re.compile(r"zotpress|zp-InText|zp-ID|ZP_|shortcode|\{\s*\d{4,}|\bvancouver\b", re.I)


def _plain(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _cap_ok(text):
    """¿El pie existente sirve como pie (texto humano, no maquinaria ni URLs)?"""
    t = re.sub(r"\s+", " ", text or "").strip()
    if len(t) < 20:
        return False
    if CAP_MACHINE_RE.search(t) or re.search(r"https?://|\{\s*\d", t):
        return False
    return True


SPANISH_RE = re.compile(
    r"\b(el|la|los|las|un|una|unos|unas|de|del|que|con|para|en|por|se|su|sus|al|es|son|este|esta)\b", re.I)


def _cap_lint(v, t, strict=False):
    """Descarta pies que repiten el título/fichero o no están en español.

    strict=True (pies generados por el LLM) exige además frase completa."""
    low = re.sub(r"\s+", " ", v.lower())
    stem = re.sub(r"\.[a-z0-9]{2,4}$", "", (t.get("file") or "").lower())
    stem = re.sub(r"[-_]+", " ", stem).strip()
    if len(stem) > 6 and stem in low:
        return False
    alt = re.sub(r"\s+", " ", (t.get("alt") or "")).strip().lower()
    if len(alt) > 12 and alt in low:
        return False
    eng = re.findall(r"\b(the|of|and|with|for|from|showing|different|care|pathways|between|"
                     r"using|which|also|based|clinical|image|figure|chart|overview)\b", low)
    if len(eng) >= 2 or re.search(r"\bv\d+\b", low):
        return False
    if not SPANISH_RE.search(v):
        return False
    if strict and len(re.findall(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]+", v)) < 8:
        return False
    return True


def generate_captions(post, targets):
    """Redacta pies para las figuras indicadas (lista de dicts con contexto)."""
    if not targets:
        return {}
    system = (
        "Eres editor médico de un portal de neuropediatría en español de España. Redactas pies de figura "
        "(<figcaption>) para las imágenes de una entrada clínica.\n"
        "Reglas ESTRICTAS:\n"
        "1) Entre 140 y 260 caracteres, una o dos frases, tono descriptivo y didáctico.\n"
        "2) Empieza directamente por el contenido: nunca 'Imagen de', 'Esta imagen', 'En esta imagen' "
        "ni 'Figura N.' (el número lo añade el sistema). Primera letra en mayúscula y punto final.\n"
        "3) Di qué muestra la imagen (esquema, gráfico, prueba de imagen, fotografía clínica) y qué aporta "
        "al texto. Si se distinguen zonas, ejes, series o pasos (izquierda/derecha, arriba/abajo, A/B), nómbralos.\n"
        "4) Nombres completos de escalas, síndromes y estructuras; sin abreviaturas que el texto no aclare.\n"
        "5) No inventes cifras, autores, procedencias, licencias ni hallazgos: usa solo lo que se deduce del "
        "contexto y del texto de la entrada. Si la imagen no es identificable, describe solo lo defendible.\n"
        "6) Sin fuente ni créditos salvo que aparezcan en el contexto.\n"
        "Responde SOLO JSON con las claves numéricas exactas de las imágenes listadas, sin corchetes: "
        '{"captions": {"1": "texto del pie", "2": "texto del pie"}}'
    )
    caps = {}

    def _call(tg, extra=""):
        blocks = "\n\n".join(
            f"[{t['n']}] alt=\"{t['alt'][:120]}\" fichero=\"{t['file']}\"\n"
            f"    pie actual: {t.get('cur') or '(ninguno)'}\n"
            f"    antes: {t['context'].split(' […] ')[0][-420:]}\n"
            f"    después: {t['context'].split(' […] ')[-1][:240]}"
            for t in tg)
        user = (f"Entrada: {post['title']}\n\nResumen del texto:\n{_plain(post['content'])[:1200]}\n\n"
                f"Imágenes:\n{blocks}\n\nRedacta el pie de cada imagen.")
        r = _llm_json(system + extra, user, max_tokens=260 * len(tg) + 400, temperature=0.25)
        out = {}
        if isinstance(r, dict) and isinstance(r.get("captions"), dict):
            for k, v in r["captions"].items():
                k = re.sub(r"^\D*(\d+)\D*$", r"\1", str(k))
                if not isinstance(v, str) or len(v.strip()) < 20:
                    continue
                v = re.sub(r"\s+", " ", v.strip())
                v = re.sub(r"^(Figura\s*\d+\s*[.:\-–]\s*)", "", v, flags=re.I)
                v = re.sub(r"^(Imagen|Foto)\s+(de|del)\s+", "", v, flags=re.I)
                v = re.sub(r"\s*\(?\bpunto final\b\)?\.?$", ".", v, flags=re.I)
                v = re.sub(r"[\s,;:\.]+$", ".", v)
                v = re.sub(r"\.{2,}$", ".", v)
                if not v.endswith((".", "!", "?")):
                    v += "."
                v = v[0].upper() + v[1:]
                if len(v) > 280:
                    first = re.split(r"(?<=[.!?])\s", v)[0]
                    if len(first) >= 140:
                        v = first
                    else:
                        cut = v[:260].rsplit(" ", 1)[0]
                        v = cut + "."
                if not v.endswith((".", "!", "?")):
                    v += "."
                v = re.sub(r"\.{2,}$", ".", v)
                out[k] = v
        return out

    for rnd in range(2):
        rest = [t for t in targets if str(t["n"]) not in caps]
        if not rest:
            break
        extra = "" if rnd == 0 else (
            "\n7) IMPORTANTE: no copies el título del fichero ni el texto alternativo (suelen estar en inglés); "
            "redacta en español correcto y completo, sin dejar frases a medias.")
        got = _call(rest, extra)
        by_n = {str(t["n"]): t for t in rest}
        for k, v in got.items():
            if k in by_n and _cap_lint(v, by_n[k], strict=True):
                caps[k] = v
            else:
                print(f"   ⚠️  Pie descartado para figura {k}: {v[:90]!r}", flush=True)
    return caps


def _apply_captions_to_content(content, post, targets, caps):
    """Inserta (o reescribe) el <figcaption> de cada figura objetivo."""
    applied, new_content = [], content
    for t in targets:
        cap = caps.get(str(t["n"]))
        if not cap:
            continue
        block = t["block"]
        fc = FIGCAP_RE.search(block)
        if fc and not t.get("replace"):
            continue
        machine = (t.get("machine") or "").strip() if fc else ""
        label = f'<figcaption class="wp-element-caption">Figura {t["n"]}. {cap}</figcaption>'
        if fc:  # pie vacío o inutilizable -> reescribir
            attrs = fc.group(1)
            if "class=" not in attrs:
                attrs += ' class="wp-element-caption"'
            fig = block[:fc.start()] + f"<figcaption{attrs}>Figura {t['n']}. {cap}</figcaption>" + block[fc.end():]
        elif block.lower().rstrip().endswith("</figure>"):
            fig = block.rstrip()[:-len("</figure>")].rstrip() + label + "</figure>"
        else:  # <img> suelta -> envolver en figure
            fig = f'<figure class="wp-block-image size-large">{block}{label}</figure>'
        tail = ""
        if machine:  # no perder la cita que ocupaba el pie: va justo después
            tail = machine if machine.lstrip().lower().startswith("<div") else f"<p>{machine}</p>"
        if block in new_content:
            new_content = new_content.replace(block, fig + tail, 1)
            applied.append({"n": t["n"], "att": t.get("att"), "caption": cap,
                            "mode": "rewrite" if fc else "insert"})
    return new_content, applied


def _collect_targets(post):
    """Figuras sin pie utilizable e <img> sueltas, con contexto y numeración correlativa."""
    content = post["content"]
    targets, spans = [], []
    maxn = 0
    for m in FIGNUM_RE.finditer(_plain(content)):
        maxn = max(maxn, int(m.group(1)))
    n0 = maxn or int(post.get("caps_total") or 0)
    for m in FIGURE_RE.finditer(content):
        spans.append((m.start(), m.end()))
        block = m.group(0)
        img = IMG_RE.search(block)
        att = None
        if img:
            a = re.search(r"wp-image-(\d+)", img.group(0))
            att = int(a.group(1)) if a else None
        alt = ""
        if img:
            am = re.search(r'alt=["\']([^"\']*)', img.group(0))
            alt = am.group(1) if am else ""
        src0 = re.search(r'src=["\']([^"\']+)', img.group(0)) if img else None
        file0 = os.path.basename(src0.group(1)) if src0 else ""
        fc = FIGCAP_RE.search(block)
        machine = ""
        if fc:
            ftext = _plain(fc.group(2))
            if _cap_ok(ftext) and _cap_lint(ftext, {"file": file0, "alt": alt}):
                continue
            machine = fc.group(2)
        before = _plain(content[max(0, m.start() - 900):m.start()])[-450:]
        after = _plain(content[m.end():m.end() + 600])[:300]
        n0 += 1
        src = re.search(r'src=["\']([^"\']+)', img.group(0)) if img else None
        targets.append({"n": n0, "block": block, "att": att, "alt": alt,
                        "replace": bool(fc), "machine": machine,
                        "cur": _plain(fc.group(2))[:200] if fc else "",
                        "file": os.path.basename(src.group(1)) if src else "",
                        "w": 0, "h": 0, "context": (before + " […] " + after).strip()})
    for m in IMG_RE.finditer(content):
        if any(s <= m.start() < e for s, e in spans):
            continue
        n0 += 1
        block = m.group(0)
        am = re.search(r'alt=["\']([^"\']*)', block)
        a = re.search(r"wp-image-(\d+)", block)
        src = re.search(r'src=["\']([^"\']+)', block)
        before = _plain(content[max(0, m.start() - 900):m.start()])[-450:]
        after = _plain(content[m.end():m.end() + 600])[:300]
        targets.append({"n": n0, "block": block, "att": int(a.group(1)) if a else None,
                        "alt": am.group(1) if am else "",
                        "replace": False, "machine": "", "cur": "",
                        "file": os.path.basename(src.group(1)) if src else "",
                        "w": 0, "h": 0, "context": (before + " […] " + after).strip()})
    return targets


# ── Procesado de una entrada ───────────────────────────────────────────────
def process_media_post(idx, total, post):
    pid, title = post["id"], post["title"]
    print(f"\n[{idx+1}/{total}] 🖼️  Medios #{pid}: '{title[:70]}'", flush=True)
    log = {"featured": None, "captions": [], "fake_media": post.get("fake_media", [])}
    actions = []

    # 1. Imagen destacada
    needs_human = bool(post.get("fake_media"))

    # 1bis. Gate de figuras del cuerpo: detecta inventadas/externas/sin alt.
    # No edita el artículo publicado; bloquea pies y manda a curación humana.
    gate_issues = []
    fig_blocked = False
    try:
        import figure_gate
        gate_issues = figure_gate.audit_html(post["content"])
        log["figure_gate"] = gate_issues
        blocked = figure_gate.blocking(gate_issues)
        if blocked:
            needs_human = True
            fig_blocked = True
            log["fake_media"] = sorted(set(log["fake_media"]) | {i["src"] for i in blocked if i["src"]})
            print(f"   [{pid}] ⛔ Gate figuras: {len(blocked)} incidencia(s) bloqueante(s) -> "
                  f"{figure_gate.summary(blocked)}", flush=True)
        warns = [i for i in gate_issues if i["level"] == "warn"]
        if warns:
            print(f"   [{pid}] ⚠️  Gate figuras (avisos): {figure_gate.summary(warns)}", flush=True)
    except Exception as exc:
        print(f"   [{pid}] ⚠️  Gate figuras no ejecutado: {exc}", flush=True)

    if post["thumb_ok"]:
        log["featured"] = f"ya tiene destacada ({post['thumb_url']})"
        print(f"   [{pid}] ✓ Destacada ya presente.", flush=True)
    else:
        used = post.get("used_attachments") or []
        if used:
            pick = used[0]
            actions.append({"op": "thumb_existing", "post_id": pid, "att_id": pick["id"]})
            log["featured"] = f"reutilizada del cuerpo: adjunto {pick['id']} ({pick['w']}x{pick['h']})"
            print(f"   [{pid}] ↺ Destacada reutilizada del propio cuerpo (adjunto {pick['id']}).", flush=True)
        else:
            cands = search_candidates(title, post.get("slug", ""))
            summary = _plain(post["content"])[:1400]
            ch, conf, reason = choose_candidate(title, summary, cands)
            print(f"   [{pid}] 🔎 {len(cands)} candidata(s) libre(s) -> elección {ch} "
                  f"(confianza {conf:.2f}): {reason}", flush=True)
            if ch and conf >= 0.55:
                c = cands[ch - 1]
                try:
                    raw = download(c["url"])
                    ext = "jpg" if raw[:2] == b"\xff\xd8" else ("png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else "webp")
                    credit = f"{c['title']} — {c.get('artist','')} — {c['license']} — {c['src']}"
                    actions.append({
                        "op": "thumb_new", "post_id": pid,
                        "filename": f"destacada-{pid}.{ext}",
                        "b64": base64.b64encode(raw).decode("ascii"),
                        "title": f"{title} (imagen destacada)",
                        "credit": credit.strip(" —"), "alt": title,
                        "license": c["license"], "source_url": c.get("page") or ""})
                    log["featured"] = f"nueva destacada libre: {c['title']} ({conf:.2f}) — {reason}"
                    print(f"   [{pid}] ⬆️  Subiendo destacada: {c['title'][:70]} ({c['w']}x{c['h']}, "
                          f"{c['license']})", flush=True)
                except Exception as exc:
                    log["featured"] = f"fallo al descargar candidata: {exc}"
                    print(f"   [{pid}] ⚠️  No se pudo descargar la candidata: {exc}", flush=True)
            else:
                log["featured"] = f"sin candidata defendible (confianza {conf:.2f}): {reason}"
                needs_human = True
                print(f"   [{pid}] ⚠️  Sin candidata defendible -> marcada para curación humana.", flush=True)

    # 2. Pies de imagen
    targets = _collect_targets(post)
    if fig_blocked:
        # No se adorna una figura inválida con un pie: primero curación humana.
        print(f"   [{pid}] ⏸️  Pies automáticos omitidos por figuras bloqueadas.", flush=True)
        targets = []
    pending = list(targets)
    if targets and MEDIA_AUTOAPPLY_CAPTIONS:
        caps = generate_captions(post, targets)
        if caps:
            new_content, applied = _apply_captions_to_content(post["content"], post, targets, caps)
            if applied:
                actions.append({"op": "captions", "post_id": pid, "expect_md5": post["md5"],
                                "content_b64": base64.b64encode(new_content.encode("utf-8")).decode("ascii")})
                log["captions"] = applied
                done_n = {str(a["n"]) for a in applied}
                pending = [t for t in targets if str(t["n"]) not in done_n]
                rewr = sum(1 for a in applied if a.get("mode") == "rewrite")
                print(f"   [{pid}] 🖊️  {len(applied)} pie(s) redactados "
                      f"({rewr} reescrito(s)): {sorted(a['n'] for a in applied)}", flush=True)
        if pending:
            print(f"   [{pid}] ⚠️  Quedan {len(pending)} figura(s) sin pie: "
                  f"{[t['n'] for t in pending]} (intento {post.get('attempts', 0) + 1}/{MEDIA_MAX_ATTEMPTS}).",
                  flush=True)
    elif targets:
        print(f"   [{pid}] ℹ️  {len(targets)} figura(s) sin pie (auto-aplicación desactivada).", flush=True)
        needs_human = True
    else:
        print(f"   [{pid}] ✓ Todas las figuras tienen pie.", flush=True)

    if log["fake_media"]:
        print(f"   [{pid}] ⚠️  Medios fabricados detectados: {', '.join(log['fake_media'])}", flush=True)

    # Estado: solo 'done' cuando de verdad no queda nada pendiente.
    attempts = int(post.get("attempts") or 0) + 1
    if pending and MEDIA_AUTOAPPLY_CAPTIONS and attempts >= MEDIA_MAX_ATTEMPTS:
        needs_human = True
        print(f"   [{pid}] 🔴 {len(pending)} figura(s) sin pie tras {attempts} intentos -> curación humana.",
              flush=True)
    status = "needs_human" if needs_human else ("done" if not pending else None)

    # 3. Aplicar y marcar estado (una sola llamada SSH)
    R = _reviewer()
    with R.SSH_LOCK:
        res = _apply_remote({"actions": actions + [{
            "op": "mark", "post_id": pid, "status": status, "attempts": attempts,
            "log": log}]}, timeout=300)
    ok = False
    if res:
        try:
            out = json.loads(res)
            ok = all(o.get("ok") for o in out) if out else False
            for o in out:
                if not o.get("ok"):
                    print(f"   [{pid}] ✗ {o.get('action')}: {o.get('msg')}", flush=True)
                elif o.get("action") == "thumb_new":
                    print(f"   [{pid}] ✓ Nueva destacada subida: {o.get('url')}", flush=True)
        except Exception as exc:
            print(f"   [{pid}] ⚠️  Respuesta remota ilegible: {exc}", flush=True)
    else:
        print(f"   [{pid}] ✗ Sin respuesta del hosting.", flush=True)
    return ok


def run_media_cycle():
    """Pase de medios del ciclo: destacadas + pies, sin intervención humana."""
    if not MEDIA_PASS_ENABLED:
        return
    start = datetime.now()
    print("\n───────────────────────────────────────────────────────", flush=True)
    print(f"🖼️  PASE DE MEDIOS AUTÓNOMO (destacadas + pies de imagen): {start.strftime('%Y-%m-%d %H:%M:%S')}",
          flush=True)
    print("───────────────────────────────────────────────────────", flush=True)
    posts = _fetch_batch(MEDIA_BATCH)
    print(f"[*] {len(posts)} entrada(s) sin pase de medios completado.", flush=True)
    done = 0
    for i, p in enumerate(posts):
        if not _reviewer().RUNNING:
            break
        try:
            if process_media_post(i, len(posts), p):
                done += 1
        except Exception as exc:
            print(f"   [{p.get('id')}] [ERROR MEDIA] {exc}", flush=True)
    print(f"\n✨ PASE DE MEDIOS COMPLETADO: {done}/{len(posts)} entradas "
          f"(Duración: {datetime.now() - start})\n", flush=True)


if __name__ == "__main__":
    run_media_cycle()
