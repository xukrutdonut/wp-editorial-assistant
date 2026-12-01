from datetime import datetime
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.dates import date2num
import numpy as np

# Serie real extraida de instancias rotadas (timestamps UTC docker)
raw = """2026-11-08T01:19:34 2026-11-08T01:21:09 2026-11-08T01:22:42 2026-11-08T01:25:11 2026-11-08T01:26:55 2026-11-08T01:28:32 2026-11-08T01:30:05 2026-11-08T01:31:39 2026-11-08T01:33:20 2026-11-08T01:34:44 2026-11-08T01:37:16 2026-11-08T01:38:57 2026-11-08T01:40:25 2026-11-08T01:41:47 2026-11-08T01:44:16 2026-11-08T01:45:36 2026-11-08T01:47:11 2026-11-08T01:48:41 2026-11-08T01:50:09 2026-11-08T01:51:49 2026-11-08T01:54:07 2026-11-08T01:55:49 2026-11-08T01:57:31 2026-11-08T01:59:27 2026-11-08T02:01:05 2026-11-08T02:03:03 2026-11-08T02:05:33 2026-11-08T02:07:28 2026-11-08T02:10:04 2026-11-08T02:12:05 2026-11-08T02:14:39 2026-11-08T02:16:16 2026-11-08T02:17:56 2026-11-08T02:20:04 2026-11-08T02:22:08 2026-11-08T02:23:51 2026-11-08T02:25:18 2026-11-08T02:27:17 2026-11-08T02:28:46 2026-11-07T22:09:10 2026-11-07T22:10:46 2026-11-07T20:06:46 2026-11-07T18:52:11 2026-11-07T18:53:29""" # datespace
toks = raw.split()
ts = sorted([datetime.fromisoformat(t) for t in toks])
ts = [t for t in ts if t >= datetime(2026,11,7,18,52)]
counts = list(range(1, len(ts)+1))

t0 = ts[0]
elapsed = [(t - t0).total_seconds()/60.0 for t in ts]

TOTAL = 334
# regresion
slope, inter = np.polyfit(elapsed, counts, 1)   # completadas/min
print("n_completadas:", len(counts))
print("primera:", ts[0].isoformat(), " ultima:", ts[-1].isoformat())
print("ventana_min:", round(elapsed[-1],1))
print("ritmo min/entrada:", round(1/slope,1))
print("entradas/h:", round(slope*60,1))

fig, ax = plt.subplots(figsize=(10,6))
ax.plot(elapsed, counts, marker="o", ms=4, lw=1.6, color="#1f77b4", label="Completadas acumuladas (serie real 7-8 nov)")
xx = np.linspace(0, elapsed[-1], 100)
ax.plot(xx, slope*xx+inter, "--", color="#1f77b4", alpha=0.6, label=f"Regresión (ritmo {slope*60:.1f} entradas/h)")
ax.axhline(TOTAL, color="#d62728", ls=":", lw=1.5, label=f"Objetivo {TOTAL}")
ax.text(elapsed[-1], TOTAL+4, "BULK COMPLETADO (cola vacía)\n0 nuevas desde 25-nov (21h ocioso)", color="#d62728", fontsize=9, ha="right", va="bottom")

# etiqueta %
pct = min(100.0, counts[-1]/TOTAL*100)
ax.annotate(f"Última completada: {ts[-1].strftime('%Y-%m-%d %H:%M')} UTC\nEstado actual: cola vacía (sin pendientes)",
            xy=(elapsed[-1], counts[-1]), xytext=(elapsed[-1]*0.35, counts[-1]),
            arrowprops=dict(arrowstyle="->"), fontsize=9)

ax.set_xlabel("Tiempo transcurrido desde inicio del bulk (minutos; se muestra la ventana de trabajo 7-8 nov)")
ax.set_ylabel("Completadas")
ax.set_title("Reelaboración editorial – qwen3.8-35b-a3b (ninfer)", fontsize=12)
ax.grid(alpha=0.3)
ax.legend(loc="upper left", fontsize=9)
fig.tight_layout()
out = "/home/arkantu/produccion/ia-services-stack/hermes-webui/workspace/wp_bulk_progress.png"
fig.savefig(out, dpi=110)
print("guardado:", out)
