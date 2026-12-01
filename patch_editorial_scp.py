#!/usr/bin/env python3
"""Parchea editorial_reviewer.py: un fallo de transporte SCP/SSH ya no se
confunde con 'no hay entradas pendientes'."""
import re, shutil, sys, time

P = "/home/arkantu/wp-editorial-assistant/editorial_reviewer.py"
src = open(P, encoding="utf-8").read()
orig = src
bak = P + ".bak-scpguard-" + time.strftime("%Y%m%d-%H%M%S")

def sub(old, new, count=1):
    global src
    n = src.count(old)
    if n != count:
        print(f"[FALLO] esperaba {count} coincidencia(s), encontradas {n}:\n{old[:120]!r}")
        sys.exit(1)
    src = src.replace(old, new)
    print(f"[ok] parche aplicado ({n}x): {old.strip().splitlines()[0][:70]}")

# 1) excepcion propia, justo antes de run_remote_php
sub(
    "# ================= Remote Execution Helper =================\ndef run_remote_php(php_code, timeout=120):",
    "# ================= Remote Execution Helper =================\n"
    "class RemoteFetchError(RuntimeError):\n"
    "    \"\"\"Fallo de transporte/consulta con WordPress.\n"
    "    NO es lo mismo que 'no hay entradas pendientes': antes se enmascaraba\n"
    "    como lista vacia y el ciclo se daba por bueno sin trabajar (2026-10-30).\"\"\"\n\n\n"
    "def run_remote_php(php_code, timeout=120):",
)

# 2) fetch_posts_to_review deja de devolver [] cuando el fetch falla
sub(
    "    out = run_remote_php(php_code)\n"
    "    if out:\n"
    "        try:\n"
    "            return json.loads(out)\n"
    "        except Exception as e:\n"
    "            print(f\"[ERROR] Parsing posts JSON: {e}\", flush=True)\n"
    "    return []\n",
    "    out = run_remote_php(php_code)\n"
    "    if out is None:\n"
    "        raise RemoteFetchError(\n"
    "            \"sin respuesta de WordPress (fallo SCP/SSH; ver errores arriba)\")\n"
    "    if out.strip():\n"
    "        try:\n"
    "            data = json.loads(out)\n"
    "        except Exception as e:\n"
    "            print(f\"[ERROR] Parsing posts JSON: {e}\", flush=True)\n"
    "            raise RemoteFetchError(f\"respuesta ilegible de WordPress: {e}\")\n"
    "        if not isinstance(data, list):\n"
    "            raise RemoteFetchError(\n"
    "                f\"respuesta inesperada de WordPress (no es lista): {str(data)[:120]}\")\n"
    "        return data\n"
    "    return []\n",
)

# 3) el ciclo distingue fallo de lista vacia y reintenta
sub(
    "        posts = fetch_posts_to_review(limit=min(BATCH_SIZE, quota))\n",
    "        posts = None\n"
    "        for _attempt in (1, 2):\n"
    "            try:\n"
    "                posts = fetch_posts_to_review(limit=min(BATCH_SIZE, quota))\n"
    "                break\n"
    "            except RemoteFetchError as _exc:\n"
    "                print(f\"[FETCH] ⛔ Intento {_attempt}/2 fallido: {_exc}\", flush=True)\n"
    "                if _attempt == 2:\n"
    "                    print(\"[FETCH] ⛔ CICLO ABORTADO: WordPress no respondió. NO se asume \"\n"
    "                          \"'sin pendientes'; se reintenta en el siguiente ciclo.\", flush=True)\n"
    "                    return\n"
    "                time.sleep(20)\n",
)

# 4) mensaje de lista vacia: dejar claro que WordPress SI respondio
sub(
    '        print("[✓] No hay entradas pendientes de reelaboración editorial.", flush=True)',
    '        print("[✓] WordPress respondió: no hay entradas pendientes de reelaboración editorial.",\n'
    '              flush=True)',
)

open(bak, "w", encoding="utf-8").write(orig)
open(P, "w", encoding="utf-8").write(src)
print(f"[ok] backup: {bak}")
import subprocess
print(subprocess.run([sys.executable, "-m", "py_compile", P], capture_output=True, text=True).stderr or "[ok] py_compile limpio")
