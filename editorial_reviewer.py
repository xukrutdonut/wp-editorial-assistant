#!/usr/bin/env python3
"""
WordPress Medical Editorial Reviewer & Article Rewriting Engine
Reads posts in WordPress, extracts attached bibliographic references (Zotero API, PubMed, DOI),
reads the abstracts/papers, and uses local LLMs (OpenVINO / LM Studio) to completely rewrite
and clinically expand the article.

Saves the rewritten article as a pending revision proposal in WordPress with full version control.
"""

import os
import sys
import time
import json
import re
import signal
import random
import subprocess
import urllib.request
import urllib.parse
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

# ================= Configuration =================
SSH_HOST = os.getenv("SSH_HOST", "89.117.169.108")
SSH_PORT = os.getenv("SSH_PORT", "65002")
SSH_USER = os.getenv("SSH_USER", "u691704582")
SSH_PASS = os.getenv("SSH_PASS", "Mayo-1968!")
WP_PATH = os.getenv("WP_PATH", "/home/u691704582/domains/neuropediatoolkit.org/public_html/")

# Multi-GPU Load Balancing Pool (Intel ARC + AMD Radeon RX 480)
DEFAULT_ENDPOINTS = [
    {
        "url": "http://192.168.0.100:1236/v1",
        "model": "qwen2.5-coder-7b-instruct:2",
        "name": "Intel-ARC (Khazad-dum)"
    },
    {
        "url": "http://192.168.0.80:1234/v1",
        "model": "qwen2.5-coder-7b-instruct [rx480 20.04t-s tool]",
        "name": "AMD-RX480 (rpi5-4-hailo)"
    }
]

raw_endpoints = os.getenv("LLM_ENDPOINTS_JSON", "")
if raw_endpoints:
    try:
        LLM_ENDPOINTS = json.loads(raw_endpoints)
    except:
        LLM_ENDPOINTS = DEFAULT_ENDPOINTS
else:
    LLM_ENDPOINTS = DEFAULT_ENDPOINTS

LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT", "300"))
NUM_WORKERS = int(os.getenv("NUM_WORKERS", str(len(LLM_ENDPOINTS))))

BATCH_SIZE = int(os.getenv("BATCH_SIZE", "350"))
CYCLE_INTERVAL_HOURS = float(os.getenv("CYCLE_INTERVAL_HOURS", "24"))
AUTO_SAVE_PROPOSALS = os.getenv("AUTO_SAVE_PROPOSALS", "true").lower() in ("true", "1", "yes")

ZOTERO_USER_ID = os.getenv("ZOTERO_USER_ID", "19955111")
ZOTERO_API_KEY = os.getenv("ZOTERO_API_KEY", "JbIarZkaZSILanH84m6ehALe")

RUNNING = True
SSH_LOCK = threading.Lock()
ENDPOINT_LOCK = threading.Lock()
ENDPOINT_INDEX = 0

def handle_signal(sig, frame):
    global RUNNING
    print("\n[INFO] Señal de terminación recibida. Cerrando asistente editorial...", flush=True)
    RUNNING = False

signal.signal(signal.SIGINT, handle_signal)
signal.signal(signal.SIGTERM, handle_signal)

def get_next_endpoint():
    global ENDPOINT_INDEX
    with ENDPOINT_LOCK:
        ep = LLM_ENDPOINTS[ENDPOINT_INDEX % len(LLM_ENDPOINTS)]
        ENDPOINT_INDEX += 1
        return ep

# ================= Remote Execution Helper =================
def run_remote_php(php_code, timeout=90):
    """Executes a PHP snippet in the remote WordPress environment using WP-CLI."""
    local_temp = f"/tmp/wp_review_{int(time.time()*1000)}_{random.randint(100,999)}.php"
    remote_temp = f"/home/{SSH_USER}/tmp/{os.path.basename(local_temp)}"

    with open(local_temp, "w", encoding="utf-8") as f:
        f.write(php_code)

    scp_cmd = [
        "sshpass", "-p", SSH_PASS,
        "scp", "-P", SSH_PORT,
        "-o", "StrictHostKeyChecking=no",
        "-o", "ConnectTimeout=15",
        local_temp, f"{SSH_USER}@{SSH_HOST}:{remote_temp}"
    ]
    try:
        res_scp = subprocess.run(scp_cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"[ERROR] SCP timeout ({timeout}s)", file=sys.stderr, flush=True)
        return None
    finally:
        try:
            os.remove(local_temp)
        except:
            pass

    if res_scp.returncode != 0:
        print(f"[ERROR] Error SCP: {res_scp.stderr.strip()}", file=sys.stderr, flush=True)
        return None

    ssh_cmd = [
        "sshpass", "-p", SSH_PASS,
        "ssh", "-p", SSH_PORT,
        "-o", "StrictHostKeyChecking=no",
        "-o", "ConnectTimeout=15",
        f"{SSH_USER}@{SSH_HOST}",
        f"wp --path={WP_PATH} eval-file {remote_temp} && rm -f {remote_temp}"
    ]
    try:
        res_ssh = subprocess.run(ssh_cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"[ERROR] SSH timeout ({timeout}s)", file=sys.stderr, flush=True)
        return None

    if res_ssh.returncode != 0 and not res_ssh.stdout:
        print(f"[ERROR] Error SSH WP eval: {res_ssh.stderr.strip()}", file=sys.stderr, flush=True)
        return None

    return res_ssh.stdout

# ================= Bibliographic Reference Fetcher =================
def fetch_zotero_item(item_key, user_id=ZOTERO_USER_ID, api_key=ZOTERO_API_KEY):
    """Queries Zotero API to fetch full item metadata including abstract and title."""
    url = f"https://api.zotero.org/users/{user_id}/items/{item_key}?key={api_key}"
    req = urllib.request.Request(url, headers={"Zotero-API-Version": "3", "User-Agent": "NeuropediaToolkit/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                item = data.get("data", {})
                authors = [c.get("lastName", "") for c in item.get("creators", []) if c.get("lastName")]
                return {
                    "source": "Zotero",
                    "key": item_key,
                    "title": item.get("title", ""),
                    "abstract": item.get("abstractNote", ""),
                    "publication": item.get("publicationTitle", ""),
                    "doi": item.get("DOI", ""),
                    "date": item.get("date", ""),
                    "authors": ", ".join(authors[:4])
                }
    except Exception as e:
        print(f"   [WARN Zotero API] Error consultando item {item_key}: {e}", flush=True)
    return None

def fetch_doi_metadata(doi):
    """Queries Crossref / Europe PMC for abstract and title given a DOI."""
    cleaned_doi = doi.replace("https://doi.org/", "").replace("http://dx.doi.org/", "").strip()
    url = f"https://api.crossref.org/works/{cleaned_doi}"
    req = urllib.request.Request(url, headers={"User-Agent": "NeuropediaToolkit/1.0 (mailto:admin@neuropediatoolkit.org)"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                msg = data.get("message", {})
                title = msg.get("title", [""])[0] if msg.get("title") else ""
                abstract = msg.get("abstract", "")
                if abstract:
                    abstract = re.sub(r"<[^>]+>", "", abstract).strip()
                return {
                    "source": "DOI",
                    "doi": cleaned_doi,
                    "title": title,
                    "abstract": abstract,
                    "publication": msg.get("container-title", [""])[0] if msg.get("container-title") else ""
                }
    except Exception as e:
        pass
    return None

def extract_and_fetch_references(post_content, links):
    """Scans content for Zotpress shortcodes, DOIs, and PubMed links and fetches details."""
    references = []

    # 1. Detect Zotpress shortcodes
    zp_keys = re.findall(r'\[zotpress[^\]]*items=["\']?\{?(?:[0-9]+:)?([A-Za-z0-9]+)\}?["\']?', post_content)
    zp_ref_keys = re.findall(r'\[zotpress_reference[^\]]*key=["\']([A-Za-z0-9]+)["\']', post_content)
    all_zp_keys = list(set(zp_keys + zp_ref_keys))

    for key in all_zp_keys[:3]:
        ref = fetch_zotero_item(key)
        if ref:
            if not ref.get("abstract") and ref.get("doi"):
                doi_info = fetch_doi_metadata(ref["doi"])
                if doi_info and doi_info.get("abstract"):
                    ref["abstract"] = doi_info["abstract"]
            references.append(ref)

    # 2. Detect DOIs in text or links
    if not references:
        for link in links:
            doi_match = re.search(r'10\.\d{4,9}/[-._;()/:A-Za-z0-9]+', link)
            if doi_match:
                doi_info = fetch_doi_metadata(doi_match.group(0))
                if doi_info and (doi_info.get("title") or doi_info.get("abstract")):
                    references.append(doi_info)
                    break

    return references

# ================= WordPress Post Fetcher & Updater =================
def fetch_posts_to_review(limit=350):
    """Fetches published posts needing editorial review."""
    php_code = f"""<?php
$args = array(
    'post_type'      => 'post',
    'post_status'    => 'publish',
    'posts_per_page' => {limit},
    'meta_query'     => array(
        'relation' => 'OR',
        array(
            'key'     => '_editorial_review_status',
            'compare' => 'NOT EXISTS'
        ),
        array(
            'key'     => '_editorial_review_status',
            'value'   => 'pending'
        )
    ),
    'orderby'        => 'ID',
    'order'          => 'DESC'
);
$query = new WP_Query($args);
$posts_data = array();

foreach ($query->posts as $p) {{
    $has_zotpress = (has_shortcode($p->post_content, 'zotpress') || strpos($p->post_content, '[zotpress') !== false);
    $links = array();
    preg_match_all('/<a\\s+[^>]*href=[\"\\\'](http[^\"\\\']+)[\"\\\'][^>]*>/i', $p->post_content, $m_links);
    if (!empty($m_links[1])) {{
        $links = array_slice(array_unique($m_links[1]), 0, 10);
    }}

    $posts_data[] = array(
        'id'           => $p->ID,
        'title'        => $p->post_title,
        'slug'         => $p->post_name,
        'content'      => $p->post_content,
        'has_zotpress' => $has_zotpress,
        'links'        => $links,
        'char_count'   => mb_strlen(strip_tags($p->post_content))
    );
}}

echo json_encode($posts_data);
"""
    out = run_remote_php(php_code)
    if out:
        try:
            return json.loads(out)
        except Exception as e:
            print(f"[ERROR] Parsing posts JSON: {e}", flush=True)
    return []

def save_editorial_revision_proposal(post_id, rewritten_data, references):
    """Saves the rewritten article and analysis into WordPress post meta as a version proposal."""
    import base64
    
    rewritten_b64 = base64.b64encode((rewritten_data.get("rewritten_content") or "").encode("utf-8")).decode("ascii")
    summary_b64 = base64.b64encode((rewritten_data.get("changes_summary") or "").encode("utf-8")).decode("ascii")
    refs_b64 = base64.b64encode(json.dumps(references, ensure_ascii=False).encode("utf-8")).decode("ascii")
    score = int(rewritten_data.get("evaluation_score", 85))

    php_code = f"""<?php
$post_id = {post_id};
$rewritten = base64_decode('{rewritten_b64}');
$summary = base64_decode('{summary_b64}');
$refs = json_decode(base64_decode('{refs_b64}'), true);

update_post_meta($post_id, '_editorial_rewritten_content', $rewritten);
update_post_meta($post_id, '_editorial_rewritten_summary', $summary);
update_post_meta($post_id, '_editorial_reference_data', $refs);
update_post_meta($post_id, '_editorial_evaluation_score', {score});
update_post_meta($post_id, '_editorial_proposal_status', 'pending_review');
update_post_meta($post_id, '_editorial_review_date', current_time('mysql'));
update_post_meta($post_id, '_editorial_review_status', 'reviewed');

echo json_encode(array('success' => true));
"""
    out = run_remote_php(php_code)
    if out:
        try:
            return json.loads(out).get("success", False)
        except:
            pass
    return False

def addslashes_php(s):
    if not isinstance(s, str):
        return ""
    return s.replace('\\', '\\\\').replace("'", "\\'").replace('$', '\\$')

# ================= LLM Article Rewriting Engine =================
def generate_full_article_rewrite(post_title, post_content, references, has_zotpress, target_endpoint=None):
    """Uses LLM Pool (Intel ARC + AMD RX 480) to rewrite and expand the article with automatic failover."""
    ref_text = ""
    if references:
        ref_text = "\n\n=== BIBLIOGRAFÍA / PAPERS CIENTÍFICOS DETECTADOS ===\n"
        for r in references:
            ref_text += f"- Título del Paper: {r.get('title')}\n"
            if r.get('authors'):
                ref_text += f"  Autores: {r.get('authors')}\n"
            if r.get('publication'):
                ref_text += f"  Revista: {r.get('publication')}\n"
            if r.get('doi'):
                ref_text += f"  DOI: {r.get('doi')}\n"
            if r.get('abstract'):
                ref_text += f"  Resumen / Abstract del Paper:\n  \"\"\"{r.get('abstract')}\"\"\"\n"

    system_prompt = (
        "Eres un Editor Médico Senior, Neuropediatra y Especialista en Contenido Científico para 'Neuropedia Toolkit'.\n"
        "Tu misión es REELABORAR Y DESARROLLAR COMPLETAMENTE el artículo de WordPress para convertirlo en una guía clínica rigurosa, clara y de alto valor formativo.\n\n"
        "REGLAS OBLIGATORIAS:\n"
        "1. APLICACIÓN DE LA EVIDENCIA:\n"
        "   - Si se adjunta información de un paper o Zotero, explica detalladamente sus hallazgos, clasificaciones, criterios diagnósticos o algoritmos en el texto.\n"
        "   - Si la entrada original era corta (solo un enlace o imagen), redacta el artículo clínico completo en base al paper o a la mejor evidencia neuropediátrica.\n\n"
        "2. ESTRUCTURA DEL ARTÍCULO (HTML):\n"
        "   - Introducción y contexto clínico.\n"
        "   - Criterios diagnósticos / desarrollo de evidencia / algoritmo clínico.\n"
        "   - Recomendaciones prácticas para la consulta.\n"
        "   - Sección final de Bibliografía (conserva intactos los shortcodes [zotpress ...] si existían).\n\n"
        "3. CONSERVACIÓN DE ELEMENTOS:\n"
        "   - Conserva intactas las imágenes (<!-- wp:image --> o <img>) y shortcodes [zotpress ...] del original.\n\n"
        "4. FORMATO DE RESPUESTA:\n"
        "   Responde OBLIGATORIAMENTE en JSON con esta estructura exacta:\n"
        "   {\n"
        '     "evaluation_score": 85,\n'
        '     "changes_summary": "Resumen conciso en 2 frases de las mejoras clínicas realizadas",\n'
        '     "rewritten_content": "<h2>...</h2><p>Contenido completo reelaborado...</p>"\n'
        "   }"
    )

    user_prompt = (
        f"Título del Artículo: {post_title}\n\n"
        f"Contenido Actual:\n{post_content}\n"
        f"{ref_text}"
    )

    endpoints_to_try = [target_endpoint] if target_endpoint else []
    for ep in LLM_ENDPOINTS:
        if ep not in endpoints_to_try:
            endpoints_to_try.append(ep)

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "WP-Editorial-Rewriter/2.0"
    }

    for ep in endpoints_to_try:
        endpoint_url = f"{ep['url'].rstrip('/')}/chat/completions"
        payload = json.dumps({
            "model": ep["model"],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            "temperature": 0.2,
            "max_tokens": 1200
        }).encode("utf-8")

        for attempt in range(2):
            try:
                req = urllib.request.Request(endpoint_url, data=payload, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as response:
                    if response.status == 200:
                        data = json.loads(response.read().decode("utf-8"))
                        choices = data.get("choices", [])
                        if choices and "message" in choices[0] and "content" in choices[0]["message"]:
                            raw = choices[0]["message"]["content"].strip()
                            
                            # 1. Try standard JSON extraction
                            json_str = raw
                            if "```json" in raw:
                                m = re.search(r"```json\s*(.*?)\s*```", raw, re.DOTALL)
                                if m: json_str = m.group(1)
                            elif "```" in raw:
                                m = re.search(r"```\s*(.*?)\s*```", raw, re.DOTALL)
                                if m: json_str = m.group(1)

                            try:
                                parsed = json.loads(json_str, strict=False)
                                parsed["_node_name"] = ep.get("name", "Unknown")
                                return parsed
                            except:
                                pass

                            # 2. Fallback: regex extraction of fields
                            score_m = re.search(r'"evaluation_score"\s*:\s*(\d+)', raw)
                            summary_m = re.search(r'"changes_summary"\s*:\s*"([^"]+)"', raw)
                            content_m = re.search(r'"rewritten_content"\s*:\s*"([\s\S]+?)"\s*\}', raw)
                            
                            if content_m:
                                content_val = content_m.group(1).encode().decode('unicode_escape', 'ignore')
                                return {
                                    "evaluation_score": int(score_m.group(1)) if score_m else 85,
                                    "changes_summary": summary_m.group(1) if summary_m else "Reelaboración y ampliación clínica completa",
                                    "rewritten_content": content_val,
                                    "_node_name": ep.get("name", "Unknown")
                                }
                            
                            # 3. If raw is already HTML
                            if "<h2" in raw or "<p>" in raw:
                                return {
                                    "evaluation_score": 85,
                                    "changes_summary": "Reelaboración clínica ampliada",
                                    "rewritten_content": raw,
                                    "_node_name": ep.get("name", "Unknown")
                                }
            except Exception as e:
                time.sleep(2)

    return None

def process_single_post(idx, total, p):
    """Processes a single post on an assigned GPU endpoint."""
    if not RUNNING:
        return False

    ep = get_next_endpoint()
    node_name = ep.get("name", "GPU")
    print(f"\n[{idx+1}/{total}] 🚀 Procesando #{p['id']}: '{p['title']}' ({p['char_count']} chars) en {node_name}...", flush=True)

    # 1. Extraer y consultar referencias bibliográficas (Zotero / DOI / PubMed)
    refs = extract_and_fetch_references(p["content"], p["links"])
    if refs:
        print(f"   [{p['id']}] 📚 {len(refs)} Referencia(s) leída(s) para #{p['id']}", flush=True)
    else:
        print(f"   [{p['id']}] ℹ️ Sin referencias Zotpress detectadas. Reelaborando con base médica general.", flush=True)

    # 2. Generar el artículo completo reelaborado en GPU
    result = generate_full_article_rewrite(
        post_title=p["title"],
        post_content=p["content"],
        references=refs,
        has_zotpress=p["has_zotpress"],
        target_endpoint=ep
    )

    if result and "rewritten_content" in result:
        generated_node = result.get("_node_name", node_name)
        print(f"   [{p['id']}] ✓ Artículo reelaborado en {generated_node} ({len(result['rewritten_content'])} chars).", flush=True)
        print(f"   [{p['id']}] Resumen: {result.get('changes_summary', 'N/A')}", flush=True)

        if AUTO_SAVE_PROPOSALS:
            with SSH_LOCK:
                saved = save_editorial_revision_proposal(p["id"], result, refs)
            if saved:
                print(f"   [{p['id']}] 💾 Propuesta de versión guardada en WordPress (lista para revisión en WP-Admin).", flush=True)
        return True
    else:
        print(f"   [{p['id']}] [WARN] No se pudo generar la versión reelaborada para #{p['id']}.", flush=True)
        return False

# ================= Review Cycle =================
def run_editorial_cycle():
    start_time = datetime.now()
    print(f"\n=======================================================", flush=True)
    print(f"📖 INICIANDO CICLO DE REELABORACIÓN EDITORIAL (DUAL-GPU PARALELO): {start_time.strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
    print(f"=======================================================", flush=True)
    for ep in LLM_ENDPOINTS:
        print(f"  • Nodo GPU Activo: {ep['name']} -> {ep['url']} (Modelo: {ep['model']})", flush=True)
    print(f"  • Concurrencia: {NUM_WORKERS} workers simultáneos", flush=True)
    print(f"=======================================================", flush=True)

    posts = fetch_posts_to_review(limit=BATCH_SIZE)
    if not posts:
        print("[✓] No hay entradas pendientes de reelaboración editorial.", flush=True)
        return

    print(f"[*] Se han encontrado {len(posts)} entradas para analizar y reelaborar en paralelo...", flush=True)

    processed_count = 0
    with ThreadPoolExecutor(max_workers=NUM_WORKERS) as executor:
        futures = []
        for idx, p in enumerate(posts):
            if not RUNNING:
                break
            futures.append(executor.submit(process_single_post, idx, len(posts), p))

        for f in futures:
            try:
                if f.result():
                    processed_count += 1
            except Exception as e:
                print(f"[ERROR Worker] {e}", flush=True)

    duration = datetime.now() - start_time
    print(f"\n=======================================================", flush=True)
    print(f"✨ CICLO EDITORIAL COMPLETADO: {processed_count}/{len(posts)} entradas reelaboradas (Duración: {duration})", flush=True)
    print(f"=======================================================\n", flush=True)

def main():
    print("=======================================================", flush=True)
    print("✍️ REELABORACIÓN EDITORIAL Y CONTROL DE VERSIONES IA", flush=True)
    print("=======================================================", flush=True)
    print(f"Host WordPress: {SSH_HOST}:{SSH_PORT} ({SSH_USER})", flush=True)
    for ep in LLM_ENDPOINTS:
        print(f"Servidor IA: {ep['name']} ({ep['url']} - {ep['model']})", flush=True)
    print(f"Lote por ciclo: {BATCH_SIZE} entradas | Frecuencia: Cada {CYCLE_INTERVAL_HOURS} horas", flush=True)
    print("=======================================================", flush=True)

    while RUNNING:
        run_editorial_cycle()
        if not RUNNING:
            break
        sleep_secs = int(CYCLE_INTERVAL_HOURS * 3600)
        print(f"[💤] Pausando por {CYCLE_INTERVAL_HOURS} horas hasta el siguiente ciclo editorial...", flush=True)
        for _ in range(int(sleep_secs / 5)):
            if not RUNNING:
                break
            time.sleep(5)

    print("[INFO] Asistente editorial detenido limpiamente.", flush=True)

if __name__ == "__main__":
    main()

