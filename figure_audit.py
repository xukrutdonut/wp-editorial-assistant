#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Auditoría de figuras de neuropediatoolkit.org (artículos ya procesados).

Recorre todos los posts publicados vía REST, valida cada <img> con figure_gate
(host permitido, alt, tamaño, HTTP real) y escribe un CSV + JSON.

Uso:
  ./figure_audit.py                 # informe en ./figure_audit.csv y .json
  ./figure_audit.py --remote        # además comprueba HTTP/tamaño de cada imagen (lento)
  ./figure_audit.py --mark          # marca en WP _editorial_media_status=needs_human
                                    # los posts con incidencias bloqueantes (vía wp-cli)
  ./figure_audit.py --post 6723     # auditar un solo ID (con --remote)
"""

import argparse
import csv
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.request import urlopen, Request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import figure_gate  # noqa: E402

API = os.getenv("WP_API", "https://neuropediatoolkit.org/wp-json/wp/v2/posts")
WPCLI = os.getenv("WPCLI", os.path.expanduser("~/wpcli-hosting.sh"))


def fetch_posts(per_page=100, max_pages=10):
    posts, page = [], 1
    while page <= max_pages:
        url = f"{API}?per_page={per_page}&page={page}&_fields=id,date,link,title,content,featured_media,status"
        try:
            with urlopen(Request(url, headers={"User-Agent": "figure-audit/1.0"}), timeout=60) as r:
                batch = json.load(r)
        except Exception as exc:
            print(f"  página {page}: {exc}", file=sys.stderr)
            break
        if not batch:
            break
        posts.extend(batch)
        if len(batch) < per_page:
            break
        page += 1
    return posts


def audit_post(post, remote=False):
    html = (post.get("content") or {}).get("rendered", "")
    issues = figure_gate.audit_html(html, remote=remote)
    blocks = [i for i in issues if i["level"] == "block"]
    warns = [i for i in issues if i["level"] == "warn"]
    return {
        "id": post["id"],
        "date": (post.get("date") or "")[:10],
        "title": (post.get("title") or {}).get("rendered", "")[:90],
        "link": post.get("link", ""),
        "images": len(figure_gate.IMG_RE.findall(html)),
        "block": len(blocks),
        "warn": len(warns),
        "codes": ",".join(sorted({i["code"] for i in issues})),
        "detail": figure_gate.summary(blocks, 6) or figure_gate.summary(warns, 4),
        "srcs": " ".join(sorted({i["src"] for i in blocks if i["src"]}))[:300],
    }


STRUCTURAL = {
    "host-fabricado", "host-externo", "sin-src", "figure-vacia",
    "data-uri-pesada", "src-relativo-o-roto", "plantilla-sin-rellenar",
    "marcador", "tbd", "no-es-imagen", "imagen-diminuta", "url-muerta",
}


def is_structural(row):
    return any(c in STRUCTURAL for c in row["codes"].split(",") if c)


def mark_needs_human(ids, note="audit"):
    if not ids:
        return
    php = "; ".join(
        f"update_post_meta({i}, '_editorial_media_status', 'needs_human'); "
        f"update_post_meta({i}, '_editorial_figure_gate', '{note}')" for i in ids)
    # WPCLI puede ser un prefijo remoto (`ssh wp105 ~/wpcli-hosting.sh`): se ejecuta
    # como shell para permitir ese uso; los ids ya vienen validados como enteros.
    cmd = f"{os.path.expanduser(WPCLI)} eval {json.dumps(php)}"
    print(f"marcando {len(ids)} post(s): {ids}")
    subprocess.run(cmd, shell=True, check=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--remote", action="store_true", help="comprobar HTTP/tamaño de cada imagen")
    ap.add_argument("--mark", action="store_true", help="marcar needs_human en WP")
    ap.add_argument("--post", type=int, action="append", default=[], help="ID concreto")
    ap.add_argument("--out", default="figure_audit")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    posts = fetch_posts()
    if args.post:
        posts = [p for p in posts if p["id"] in set(args.post)]
    if not posts:
        print("No se obtuvieron posts.", file=sys.stderr)
        return 1
    print(f"auditando {len(posts)} post(s) (remote={args.remote})…")

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        rows = list(ex.map(lambda p: audit_post(p, remote=args.remote), posts))

    with open(args.out + ".json", "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    with open(args.out + ".csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    bad = [r for r in rows if r["block"]]
    hard = [r for r in rows if is_structural(r)]
    print(f"\n{len(rows)} posts, {sum(r['images'] for r in rows)} imágenes")
    print(f"con incidencias bloqueantes: {len(bad)} (de ellas estructurales: {len(hard)})")
    from collections import Counter
    for code, n in Counter(c for r in rows for c in r["codes"].split(",") if c).most_common():
        print(f"  {code:22s} {n}")
    print(f"\ninforme: {os.path.abspath(args.out)}.csv / .json")
    if bad:
        print("\nposts bloqueados:")
        for r in sorted(bad, key=lambda x: x["date"], reverse=True)[:25]:
            print(f"  #{r['id']:<6} {r['date']} [{r['block']}B/{r['warn']}W] {r['title'][:60]} :: {r['detail'][:90]}")

    if hard:
        print("\nposts con figura estructuralmente inválida (revisión humana):")
        for r in sorted(hard, key=lambda x: x["date"], reverse=True):
            print(f"  #{r['id']:<6} {r['date']} {r['title'][:55]} :: {r['detail'][:100]}")

    if args.mark:
        mark_needs_human([r["id"] for r in hard], "audit-20261020: figura estructural invalida")
        print(f"\nmarcados {len(hard)} post(s) como needs_human")
    return 0


if __name__ == "__main__":
    sys.exit(main())
