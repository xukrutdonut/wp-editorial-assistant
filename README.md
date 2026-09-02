# WordPress Medical Editorial Assistant & AI Version Control

Asistente editorial médico y motor de reelaboración automatizada con IA local y control de versiones nativo para WordPress.

## ✨ Características Principales

1. **Lectura y Síntesis Bibliográfica Automática**:
   - Detección de shortcodes de **Zotpress** (`[zotpress items="{...}"]`), enlaces a **PubMed** y códigos **DOI**.
   - Consulta a la API de Zotero y Crossref para extraer títulos, autores y **abstracts científicos completos**.
   - Redacción de artículos clínicos completos en formato HTML para WordPress basados en la evidencia del paper.

2. **Control de Versiones y Comparador Visual en WordPress**:
   - MU-Plugin interactivo en `wp-admin/post.php`.
   - Comparador Lado a Lado (Contenido Original vs Propuesta Reelaborada).
   - Visualizador de papers científicos y abstracts analizados.
   - Aprobación en 1 clic que **crea una nueva revisión nativa en el historial de WordPress** (`wp_posts revision`).

3. **Inferencia Local Eficiente**:
   - Soporte para LLMs locales (`qwen2.5-coder-7b-openvino` en GPU Intel ARC / AMD RX 480 con Vulkan).
   - Concurrencia optimizada mediante Docker Swarm.

## 🚀 Despliegue en Docker Swarm

```bash
docker stack deploy -c wp-editorial-stack.yml wp-editorial
```

## ⚙️ Variables de Entorno

| Variable | Descripción | Valor por Defecto |
|---|---|---|
| `SSH_HOST` | Host remoto de WordPress | `89.117.169.108` |
| `SSH_PORT` | Puerto SSH | `65002` |
| `SSH_USER` | Usuario SSH | `u691704582` |
| `WP_PATH` | Ruta a public_html en el servidor WP | `/home/.../public_html/` |
| `LLM_API_URL` | Endpoint de LM Studio / OpenAI API | `http://192.168.0.100:1236/v1` |
| `LLM_MODEL` | Identificador del modelo LLM | `qwen2.5-coder-7b-openvino` |
| `BATCH_SIZE` | Número de posts por ciclo | `350` |
| `CYCLE_INTERVAL_HOURS` | Intervalo entre revisiones (horas) | `24` |
