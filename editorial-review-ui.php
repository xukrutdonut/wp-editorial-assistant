<?php
/**
 * Plugin Name: Control de Versiones y Reelaboración Editorial IA
 * Description: Comparador interactivo de versiones, panel de revisión dedicado, lectura bibliográfica y aprobación de artículos reelaborados por IA.
 * Version: 2.2.0
 * Author: Neuropedia Toolkit
 */

if (!defined('ABSPATH')) exit;

// ================= 0. Gate de figuras =================
// Rechaza propuestas con figuras inventadas, de hosts externos o sin texto alternativo.
if (!function_exists('npt_figure_gate_issues')) {
function npt_figure_gate_issues($html) {
    $issues = array();
    if (empty($html)) return $issues;
    $allowed = array('neuropediatoolkit.org', 'www.neuropediatoolkit.org');
    $fake = array('example.com', 'www.example.com', 'example.org', 'example.net',
        'via.placeholder.com', 'placehold.co', 'placeholder.com', 'dummyimage.com',
        'picsum.photos', 'lorempixel.com', 'source.unsplash.com', 'fakeimg.pl');
    preg_match_all('/<img\b[^>]*>/i', $html, $m);
    foreach ($m[0] as $tag) {
        $src = preg_match('/\bsrc\s*=\s*["\']([^"\']*)["\']/i', $tag, $s) ? trim($s[1]) : '';
        $alt = preg_match('/\balt\s*=\s*["\']([^"\']*)["\']/i', $tag, $a) ? trim($a[1]) : '';
        if ($src === '' || $src === '#' || $src === '-') {
            $issues[] = 'imagen sin src';
            continue;
        }
        if (stripos($src, 'data:') === 0) {
            if (strlen($src) > 250000) $issues[] = 'data URI >250KB';
            if ($alt === '') $issues[] = 'data URI sin alt';
            continue;
        }
        if (!preg_match('#^https?://#i', $src)) { $issues[] = 'src no absoluto: ' . $src; continue; }
        $host = strtolower((string) parse_url($src, PHP_URL_HOST));
        if (in_array($host, $fake, true)) { $issues[] = 'host de ejemplo: ' . $host . ' (' . $src . ')'; continue; }
        if (!in_array($host, $allowed, true)) $issues[] = 'host externo: ' . $host . ' (' . $src . ')';
        if ($alt === '') $issues[] = 'sin alt: ' . basename((string) parse_url($src, PHP_URL_PATH));
    }
    foreach (array('/figure\s+id\s*=/i', '/\{\{\s*\w+\s*\}\}/', '/\bVIDEO_ID\b/', '/\bTBD\b/', '/lorem ipsum/i') as $re) {
        if (preg_match($re, $html)) $issues[] = 'marcador de relleno en el contenido';
    }
    return array_values(array_unique($issues));
}
}

// ================= 1. AJAX Handlers =================
add_action('wp_ajax_apply_editorial_revision', 'handle_apply_editorial_revision');
function handle_apply_editorial_revision() {
    check_ajax_referer('editorial_revision_nonce', 'nonce');
    
    $post_id = isset($_POST['post_id']) ? intval($_POST['post_id']) : 0;
    if (!$post_id || !current_user_can('edit_post', $post_id)) {
        wp_send_json_error(array('message' => 'Permisos insuficientes o entrada no válida.'));
    }

    $rewritten_content = get_post_meta($post_id, '_editorial_rewritten_content', true);
    if (empty($rewritten_content)) {
        wp_send_json_error(array('message' => 'No hay ninguna propuesta de versión reelaborada disponible.'));
    }

    $gate = npt_figure_gate_issues($rewritten_content);
    update_post_meta($post_id, '_editorial_figure_gate', $gate);
    // Solo lo estructuralmente inválido impide aplicar. La falta de alt se registra
    // como aviso: bloquearla dejaría la propuesta sin forma de corregirse desde el hub.
    $blocking = array();
    foreach ($gate as $issue) {
        if (strpos($issue, 'sin alt') === false) {
            $blocking[] = $issue;
        }
    }
    if (!empty($blocking)) {
        wp_send_json_error(array(
            'message' => 'Propuesta bloqueada por el gate de figuras. Corrige estas incidencias antes de aplicar: '
                . implode(' | ', array_slice($blocking, 0, 8)),
            'issues'  => $gate
        ));
    }

    // Actualizar el post (esto crea automáticamente una revisión nativa en WordPress)
    $update_result = wp_update_post(array(
        'ID'           => $post_id,
        'post_content' => $rewritten_content
    ), true);

    if (is_wp_error($update_result)) {
        wp_send_json_error(array('message' => $update_result->get_error_message()));
    }

    update_post_meta($post_id, '_editorial_proposal_status', 'applied');
    update_post_meta($post_id, '_editorial_applied_date', current_time('mysql'));

    wp_send_json_success(array(
        'message' => '¡Versión reelaborada aplicada con éxito! Se ha registrado una nueva revisión en el historial de WordPress.',
        'post_id' => $post_id
    ));
}

add_action('wp_ajax_discard_editorial_revision', 'handle_discard_editorial_revision');

function npt_discard_reasons() {
    return array(
        'invented'  => 'Contenido inventado o no respaldado por las fuentes',
        'lost_info' => 'Se pierde información clínica relevante del original',
        'off_topic' => 'Se aleja del enfoque o del tema del artículo',
        'too_long'  => 'Demasiado largo o redundante',
        'too_bland' => 'Aporta poco: tono genérico o relleno',
        'bad_style' => 'Estilo o registro inadecuado para el público',
        'bad_refs'  => 'Referencias incorrectas, mal citadas o inventadas',
        'medical'   => 'Imprecisión médica o error conceptual',
        'format'    => 'Formato o estructura HTML incorrecta',
        'other'     => 'Otro motivo (especificar)',
    );
}

function handle_discard_editorial_revision() {
    check_ajax_referer('editorial_revision_nonce', 'nonce');
    
    $post_id = isset($_POST['post_id']) ? intval($_POST['post_id']) : 0;
    if (!$post_id || !current_user_can('edit_post', $post_id)) {
        wp_send_json_error(array('message' => 'Permisos insuficientes.'));
    }

    // --- Encuesta de rechazo: motivo obligatorio + comentario libre ---
    $reasons   = npt_discard_reasons();
    $reason_key = isset($_POST['feedback_reason']) ? sanitize_key($_POST['feedback_reason']) : '';
    $comment    = isset($_POST['feedback_comment']) ? sanitize_textarea_field(wp_unslash($_POST['feedback_comment'])) : '';
    $comment = trim($comment);
    $comment = function_exists('mb_substr') ? mb_substr($comment, 0, 1000) : substr($comment, 0, 1000);

    if (!isset($reasons[$reason_key])) {
        wp_send_json_error(array('message' => 'Debes indicar el motivo del rechazo.'));
    }

    $entry = array(
        'date'    => current_time('mysql'),
        'user'    => wp_get_current_user()->user_login,
        'reason'  => $reasons[$reason_key],
        'reason_key' => $reason_key,
        'comment' => $comment,
    );

    // 1) Historial por entrada (lo lee el reviewer para esta entrada)
    $own = get_post_meta($post_id, '_editorial_feedback', true);
    $own = is_array($own) ? $own : array();
    $own[] = $entry;
    update_post_meta($post_id, '_editorial_feedback', array_slice($own, -20));

    // 2) Registro global (patrones que se inyectan en toda propuesta futura)
    $log = get_option('npt_editorial_feedback_log', array());
    $log = is_array($log) ? $log : array();
    $entry['post_id'] = $post_id;
    $log[] = $entry;
    update_option('npt_editorial_feedback_log', array_slice($log, -500), false);

    update_post_meta($post_id, '_editorial_proposal_status', 'discarded');
    update_post_meta($post_id, '_editorial_feedback_date', current_time('mysql'));

    // 3) Reencolar la entrada para que el reviewer proponga otra versión
    //    corrigiendo lo señalado (fetch_posts_to_review la vuelve a coger
    //    mientras _editorial_retry_count < RETRY_MAX).
    $retries = (int) get_post_meta($post_id, '_editorial_retry_count', true);
    $requeued = $retries < 3;
    if ($requeued) {
        update_post_meta($post_id, '_editorial_review_status', 'pending');
    }

    wp_send_json_success(array(
        'message' => $requeued
            ? 'Propuesta descartada y motivo registrado. Se generará una nueva versión aplicando tu feedback.'
            : 'Propuesta descartada y motivo registrado. Esta entrada alcanzó el máximo de reintentos.',
        'post_id'  => $post_id,
        'requeued' => $requeued,
    ));
}

// ================= 1c. Encuesta de rechazo (modal reutilizable) =================
add_action('admin_footer', function() {
    $screen = function_exists('get_current_screen') ? get_current_screen() : null;
    $is_our_page = $screen && (
        (isset($screen->id) && strpos($screen->id, 'editorial') !== false) ||
        ($screen->base === 'post' && $screen->post_type === 'post')
    );
    if (!$is_our_page) return;

    $reasons = npt_discard_reasons();
    ?>
    <div id="npt-feedback-overlay" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:100000;">
      <div style="position:absolute;top:8%;left:50%;transform:translateX(-50%);width:560px;max-width:94vw;background:#fff;border-radius:8px;box-shadow:0 12px 40px rgba(0,0,0,.35);font-size:13px;color:#1d2327;">
        <div style="padding:14px 18px;border-bottom:1px solid #dcdcde;display:flex;justify-content:space-between;align-items:center;">
          <strong style="font-size:14px;">¿Por qué rechazas esta propuesta?</strong>
          <span style="color:#787c82;">Ayuda a mejorar la siguiente</span>
        </div>
        <div style="padding:16px 18px;">
          <label style="display:block;font-weight:600;margin-bottom:6px;">Motivo <span style="color:#d63638;">*</span></label>
          <select id="npt-feedback-reason" style="width:100%;margin-bottom:12px;">
            <option value="">— Selecciona un motivo —</option>
            <?php foreach ($reasons as $k => $label): ?>
              <option value="<?php echo esc_attr($k); ?>"><?php echo esc_html($label); ?></option>
            <?php endforeach; ?>
          </select>

          <label style="display:block;font-weight:600;margin-bottom:6px;">Comentario (opcional)</label>
          <textarea id="npt-feedback-comment" rows="4" maxlength="1000" placeholder="Ej.: la segunda sección inventa cifras de prevalencia que no están en las fuentes; mantén los datos del original."
                    style="width:100%;resize:vertical;"></textarea>

          <p id="npt-feedback-error" style="display:none;color:#d63638;margin:8px 0 0;"></p>
          <p style="color:#646970;margin:8px 0 0;">El motivo, junto con tu comentario, se guarda en la entrada y se inyecta en el prompt de la próxima propuesta.</p>
        </div>
        <div style="padding:12px 18px;border-top:1px solid #dcdcde;display:flex;justify-content:flex-end;gap:8px;">
          <button type="button" class="button" id="npt-feedback-cancel">Cancelar</button>
          <button type="button" class="button button-primary" id="npt-feedback-send">Descartar y enviar</button>
        </div>
      </div>
    </div>
    <script>
    window.nptRejectWithSurvey = function(postId, done) {
        var overlay = document.getElementById('npt-feedback-overlay');
        var sel     = document.getElementById('npt-feedback-reason');
        var txt     = document.getElementById('npt-feedback-comment');
        var err     = document.getElementById('npt-feedback-error');

        sel.value = ''; txt.value = ''; err.style.display = 'none';
        overlay.style.display = 'block';
        sel.focus();

        function close() {
            overlay.style.display = 'none';
            document.getElementById('npt-feedback-send').onclick = null;
            document.getElementById('npt-feedback-cancel').onclick = null;
        }

        document.getElementById('npt-feedback-cancel').onclick = close;

        document.getElementById('npt-feedback-send').onclick = function() {
            if (!sel.value) {
                err.textContent = 'Selecciona un motivo.';
                err.style.display = 'block';
                return;
            }
            var btn = this;
            btn.disabled = true;
            jQuery.post(ajaxurl, {
                action: 'discard_editorial_revision',
                post_id: postId,
                nonce: '<?php echo wp_create_nonce('editorial_revision_nonce'); ?>',
                feedback_reason: sel.value,
                feedback_comment: txt.value
            }, function(response) {
                btn.disabled = false;
                if (response && response.success) {
                    close();
                    if (typeof done === 'function') { done(response); }
                    else { alert(response.data.message); window.location.reload(); }
                } else {
                    err.textContent = 'Error: ' + (response && response.data ? response.data.message : 'desconocido');
                    err.style.display = 'block';
                }
            }).fail(function() {
                btn.disabled = false;
                err.textContent = 'Error de red. Inténtalo de nuevo.';
                err.style.display = 'block';
            });
        };
    };
    </script>
    <?php
});

// ================= 2. Admin Menu: Dedicated Review Hub =================
add_action('admin_menu', function() {
    add_submenu_page(
        'edit.php',
        'Revisiones Editoriales IA',
        '🔬 Revisiones IA',
        'edit_posts',
        'editorial-proposals-hub',
        'render_editorial_proposals_hub_page'
    );
});

function render_editorial_proposals_hub_page() {
    $current_filter = isset($_GET['status']) ? sanitize_text_field($_GET['status']) : 'pending_review';
    $nonce = wp_create_nonce('editorial_revision_nonce');
    
    $meta_query = array();
    if ($current_filter === 'pending_review') {
        $meta_query = array(
            'relation' => 'AND',
            array('key' => '_editorial_proposal_status', 'value' => 'pending_review', 'compare' => '='),
            array('key' => '_editorial_rewritten_content', 'compare' => 'EXISTS')
        );
    } elseif ($current_filter === 'applied') {
        $meta_query = array(
            array('key' => '_editorial_proposal_status', 'value' => 'applied', 'compare' => '=')
        );
    } elseif ($current_filter === 'discarded') {
        $meta_query = array(
            array('key' => '_editorial_proposal_status', 'value' => 'discarded', 'compare' => '=')
        );
    } else {
        $meta_query = array(
            array('key' => '_editorial_proposal_status', 'compare' => 'EXISTS')
        );
    }

    $posts = get_posts(array(
        'post_type'      => 'post',
        'post_status'    => 'publish',
        'posts_per_page' => 100,
        'meta_query'     => $meta_query,
        'orderby'        => 'ID',
        'order'          => 'DESC'
    ));

    // Conteos rápidos
    global $wpdb;
    $count_pending = $wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->postmeta} WHERE meta_key = '_editorial_proposal_status' AND meta_value = 'pending_review'");
    $count_applied = $wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->postmeta} WHERE meta_key = '_editorial_proposal_status' AND meta_value = 'applied'");
    $count_discarded = $wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->postmeta} WHERE meta_key = '_editorial_proposal_status' AND meta_value = 'discarded'");
    ?>
    <div class="wrap" style="max-width: 1300px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;">
        <h1 style="display: flex; align-items: center; gap: 10px; margin-bottom: 20px;">
            <span>🔬 Panel de Revisiones Editoriales con IA</span>
            <span style="font-size: 14px; font-weight: normal; background: #e5f5fa; color: #0073aa; border: 1px solid #0073aa; padding: 4px 10px; border-radius: 20px;">
                <?php echo intval($count_pending); ?> propuestas pendientes
            </span>
        </h1>

        <!-- Filtros superiores tipo Pestañas -->
        <ul class="subsubsub" style="margin-bottom: 20px; font-size: 14px;">
            <li><a href="<?php echo admin_url('edit.php?page=editorial-proposals-hub&status=pending_review'); ?>" class="<?php echo $current_filter === 'pending_review' ? 'current' : ''; ?>">🔵 Pendientes de Revisión (<?php echo intval($count_pending); ?>)</a> |</li>
            <li><a href="<?php echo admin_url('edit.php?page=editorial-proposals-hub&status=applied'); ?>" class="<?php echo $current_filter === 'applied' ? 'current' : ''; ?>">✓ Versiones Aplicadas (<?php echo intval($count_applied); ?>)</a> |</li>
            <li><a href="<?php echo admin_url('edit.php?page=editorial-proposals-hub&status=discarded'); ?>" class="<?php echo $current_filter === 'discarded' ? 'current' : ''; ?>">Descartadas (<?php echo intval($count_discarded); ?>)</a> |</li>
            <li><a href="<?php echo admin_url('edit.php?page=editorial-proposals-hub&status=all'); ?>" class="<?php echo $current_filter === 'all' ? 'current' : ''; ?>">Todas las evaluadas</a></li>
        </ul>
        <div class="clear"></div>

        <?php if (empty($posts)): ?>
            <div style="background: #fff; border: 1px solid #ccd0d4; border-radius: 6px; padding: 30px; text-align: center; margin-top: 20px;">
                <p style="font-size: 16px; color: #50575e; margin: 0;">✨ No hay entradas en este estado de revisión.</p>
            </div>
        <?php else: ?>
            <div style="display: flex; flex-direction: column; gap: 15px; margin-top: 15px;">
                <?php foreach ($posts as $p): 
                    $rewritten = get_post_meta($p->ID, '_editorial_rewritten_content', true);
                    $summary = get_post_meta($p->ID, '_editorial_rewritten_summary', true);
                    $score = get_post_meta($p->ID, '_editorial_evaluation_score', true);
                    $status = get_post_meta($p->ID, '_editorial_proposal_status', true);
                    $date = get_post_meta($p->ID, '_editorial_review_date', true);
                    $refs = get_post_meta($p->ID, '_editorial_reference_data', true);
                    $refs_count = (!empty($refs) && is_array($refs)) ? count($refs) : 0;
                ?>
                <div id="ed-row-<?php echo $p->ID; ?>" style="background: #fff; border: 1px solid #c3c4c7; border-left: 5px solid <?php echo $status === 'applied' ? '#28a745' : ($status === 'discarded' ? '#d63638' : '#0073aa'); ?>; border-radius: 6px; padding: 18px 24px; box-shadow: 0 1px 3px rgba(0,0,0,0.05);">
                    <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 20px;">
                        <div style="flex: 1;">
                            <div style="display: flex; align-items: center; gap: 12px; margin-bottom: 6px;">
                                <h3 style="margin: 0; font-size: 17px;">
                                    <a href="<?php echo get_edit_post_link($p->ID); ?>" style="text-decoration: none; color: #1d2327;">
                                        #<?php echo $p->ID; ?>: <?php echo esc_html($p->post_title); ?>
                                    </a>
                                </h3>
                                <?php if ($status === 'applied'): ?>
                                    <span style="background: #e8f5e9; color: #28a745; border: 1px solid #28a745; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: bold;">✓ APLICADA</span>
                                <?php elseif ($status === 'discarded'): ?>
                                    <span style="background: #fbeae5; color: #d63638; border: 1px solid #d63638; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: bold;">✕ DESCARTADA</span>
                                <?php else: ?>
                                    <span style="background: #e5f5fa; color: #0073aa; border: 1px solid #0073aa; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: bold;">🔵 PROPUESTA LISTA</span>
                                <?php endif; ?>

                                <?php if ($score): ?>
                                    <span style="font-size: 12px; color: #50575e;">📊 Puntuación: <strong><?php echo intval($score); ?>/100</strong></span>
                                <?php endif; ?>

                                <?php if ($refs_count > 0): ?>
                                    <span style="font-size: 12px; color: #0073aa; background: #f0f6fc; padding: 2px 8px; border-radius: 4px;">📚 <?php echo $refs_count; ?> Paper(s) Zotero</span>
                                <?php endif; ?>
                            </div>

                            <p style="margin: 0 0 10px 0; font-size: 13.5px; color: #50575e; line-height: 1.5;">
                                <strong>Mejora clínica:</strong> <?php echo esc_html($summary ? $summary : 'Reelaboración y ampliación clínica basada en evidencia.'); ?>
                            </p>

                            <div style="font-size: 12px; color: #8c8f94;">
                                📅 Evaluado: <?php echo esc_html($date ? $date : 'Reciente'); ?> | 
                                <a href="<?php echo get_permalink($p->ID); ?>" target="_blank" style="color: #0073aa; text-decoration: none;">Ver Entrada en Web ↗</a> | 
                                <a href="<?php echo get_edit_post_link($p->ID); ?>" style="color: #0073aa; text-decoration: none;">Abrir Editor ↗</a>
                            </div>
                        </div>

                        <!-- Botones de Acción Inmediata -->
                        <div style="display: flex; flex-direction: column; gap: 8px; min-width: 180px;">
                            <button type="button" class="button button-secondary" onclick="toggleDetails(<?php echo $p->ID; ?>)" id="btn-toggle-<?php echo $p->ID; ?>" style="font-weight: bold;">
                                👁️ Comparar Versiones
                            </button>
                            <?php if ($status !== 'applied'): ?>
                                <button type="button" class="button button-primary" onclick="hubApplyRevision(<?php echo $p->ID; ?>)" style="background: #28a745; border-color: #28a745; font-weight: bold;">
                                    🚀 Aplicar Versión IA
                                </button>
                            <?php endif; ?>
                            <?php if ($status !== 'discarded' && $status !== 'applied'): ?>
                                <button type="button" class="button" onclick="hubDiscardRevision(<?php echo $p->ID; ?>)" style="color: #d63638; border-color: #d63638;">
                                    ✕ Descartar
                                </button>
                            <?php endif; ?>
                        </div>
                    </div>

                    <!-- Panel Desplegable Comparador -->
                    <div id="details-<?php echo $p->ID; ?>" style="display: none; margin-top: 18px; padding-top: 18px; border-top: 1px solid #e0e0e0;">
                        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 20px;">
                            <div style="background: #fafafa; border: 1px solid #dcdcde; border-radius: 6px; padding: 16px;">
                                <h4 style="margin: 0 0 10px 0; color: #d63638; border-bottom: 1px solid #eee; padding-bottom: 8px;">📄 Contenido Original Actual</h4>
                                <div style="max-height: 400px; overflow-y: auto; font-size: 13.5px; line-height: 1.6; color: #50575e;">
                                    <?php echo !empty($p->post_content) ? wp_kses_post($p->post_content) : '<em>(Entrada original vacía o solo con shortcode/imagen)</em>'; ?>
                                </div>
                            </div>
                            <div style="background: #fcfcfc; border: 1px solid #28a745; border-radius: 6px; padding: 16px;">
                                <h4 style="margin: 0 0 10px 0; color: #28a745; border-bottom: 1px solid #e8f5e9; padding-bottom: 8px;">✨ Propuesta Reelaborada con IA</h4>
                                <div style="max-height: 400px; overflow-y: auto; font-size: 13.5px; line-height: 1.6; color: #1d2327;">
                                    <?php echo wp_kses_post($rewritten); ?>
                                </div>
                            </div>
                        </div>

                        <?php if ($refs_count > 0 && is_array($refs)): ?>
                            <div style="margin-top: 15px; background: #f0f6fc; border: 1px solid #c8d8ea; border-radius: 6px; padding: 14px 18px;">
                                <h4 style="margin: 0 0 10px 0; color: #0073aa; font-size: 14px;">📚 Referencias Zotero Analizadas para este artículo:</h4>
                                <?php foreach ($refs as $r): if (!is_array($r)) continue; ?>
                                    <div style="margin-bottom: 8px; font-size: 13px; color: #1d2327;">
                                        <strong><?php echo esc_html($r['title'] ?? ''); ?></strong> 
                                        <span style="color: #646970;">(<?php echo esc_html($r['authors'] ?? ''); ?> <?php echo esc_html($r['date'] ?? ''); ?>)</span>
                                        <?php if (!empty($r['doi'])): ?> | <em>DOI: <?php echo esc_html($r['doi']); ?></em><?php endif; ?>
                                    </div>
                                <?php endforeach; ?>
                            </div>
                        <?php endif; ?>
                    </div>
                </div>
                <?php endforeach; ?>
            </div>
        <?php endif; ?>
    </div>

    <script>
    function toggleDetails(id) {
        const el = document.getElementById('details-' + id);
        const btn = document.getElementById('btn-toggle-<?php echo $p->ID; ?>');
        if (el.style.display === 'none') {
            el.style.display = 'block';
        } else {
            el.style.display = 'none';
        }
    }

    function hubApplyRevision(postId) {
        if (!confirm('¿Deseas aplicar la versión reelaborada por la IA a esta entrada?\n\nSe creará una nueva revisión en WordPress preservando el historial.')) {
            return;
        }

        jQuery.post(ajaxurl, {
            action: 'apply_editorial_revision',
            post_id: postId,
            nonce: '<?php echo $nonce; ?>'
        }, function(response) {
            if (response.success) {
                alert(response.data.message);
                const row = document.getElementById('ed-row-' + postId);
                if (row) {
                    row.style.borderLeftColor = '#28a745';
                    row.style.opacity = '0.6';
                }
                window.location.reload();
            } else {
                alert('Error: ' + response.data.message);
            }
        });
    }

    function hubDiscardRevision(postId) {
        window.nptRejectWithSurvey(postId, function(response) {
            alert(response.data.message);
            window.location.reload();
        });
    }
    </script>
    <?php
}

// ================= 3. Top Banner Notice in Post Editor =================
add_action('edit_form_top', function($post) {
    if (!$post || $post->post_type !== 'post') return;
    
    $status = get_post_meta($post->ID, '_editorial_proposal_status', true);
    $rewritten = get_post_meta($post->ID, '_editorial_rewritten_content', true);
    $summary = get_post_meta($post->ID, '_editorial_rewritten_summary', true);
    $nonce = wp_create_nonce('editorial_revision_nonce');

    if (empty($rewritten)) return;

    if ($status === 'pending_review' || (empty($status) && !empty($rewritten))): ?>
        <div style="background: #e5f5fa; border: 2px solid #0073aa; border-radius: 6px; padding: 16px 20px; margin: 20px 0; box-shadow: 0 2px 4px rgba(0,0,0,0.08);">
            <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 15px;">
                <div>
                    <h3 style="margin: 0 0 6px 0; color: #0073aa; font-size: 16px; display: flex; align-items: center; gap: 8px;">
                        <span>🔬 Propuesta de Versión Clínica IA Lista para Revisión</span>
                    </h3>
                    <p style="margin: 0; font-size: 13.5px; color: #1d2327; max-width: 800px; line-height: 1.5;">
                        <?php echo esc_html($summary ? $summary : 'Se ha generado una versión ampliada y estructurada con base clínica.'); ?>
                    </p>
                </div>
                <div style="display: flex; gap: 10px;">
                    <button type="button" class="button button-primary button-large" onclick="applyEditorialRevision()" style="background: #28a745; border-color: #28a745; font-weight: bold; font-size: 14px; padding: 4px 16px;">
                        🚀 Aplicar esta Versión IA Directamente
                    </button>
                    <a href="#editorial_version_control_box" class="button button-secondary button-large" style="font-size: 14px;">
                        🔍 Ver Comparador Lado a Lado
                    </a>
                </div>
            </div>
        </div>
    <?php elseif ($status === 'applied'): ?>
        <div style="background: #e8f5e9; border: 1px solid #28a745; border-radius: 6px; padding: 12px 18px; margin: 15px 0;">
            <p style="margin: 0; color: #28a745; font-weight: bold; font-size: 13.5px;">
                ✓ Esta entrada ya cuenta con la versión IA aplicada y registrada en el historial de revisiones.
            </p>
        </div>
    <?php endif;
});

// ================= 4. Editor Meta Box =================
add_action('add_meta_boxes', function() {
    add_meta_box(
        'editorial_version_control_box',
        '🔬 Control de Versiones: Reelaboración Editorial con IA',
        'render_editorial_version_control_box',
        'post',
        'normal',
        'high'
    );
});

function render_editorial_version_control_box($post) {
    $rewritten_content = get_post_meta($post->ID, '_editorial_rewritten_content', true);
    $summary = get_post_meta($post->ID, '_editorial_rewritten_summary', true);
    $refs = get_post_meta($post->ID, '_editorial_reference_data', true);
    $status = get_post_meta($post->ID, '_editorial_proposal_status', true);
    $date = get_post_meta($post->ID, '_editorial_review_date', true);
    $score = get_post_meta($post->ID, '_editorial_evaluation_score', true);

    $nonce = wp_create_nonce('editorial_revision_nonce');
    $revisions = wp_get_post_revisions($post->ID);
    $has_revisions = !empty($revisions);
    $refs_array = (!empty($refs) && is_array($refs)) ? $refs : array();

    if (empty($rewritten_content)) {
        ?>
        <div style="padding: 16px; background: #f9f9fb; border-left: 4px solid #72777c; border-radius: 4px;">
            <p style="margin: 0; font-size: 14px; color: #555;">
                ⏳ <em>Esta entrada aún no tiene una propuesta de reelaboración generada en el ciclo automático.</em>
            </p>
        </div>
        <?php
        return;
    }

    $status_badge = '<span style="display:inline-block; padding: 4px 10px; border-radius: 4px; font-weight: bold; background: #e5f5fa; color: #0073aa; border: 1px solid #0073aa;">🔵 Propuesta Lista para Revisión</span>';
    if ($status === 'applied') {
        $status_badge = '<span style="display:inline-block; padding: 4px 10px; border-radius: 4px; font-weight: bold; background: #e8f5e9; color: #28a745; border: 1px solid #28a745;">✓ Versión Aplicada</span>';
    } elseif ($status === 'discarded') {
        $status_badge = '<span style="display:inline-block; padding: 4px 10px; border-radius: 4px; font-weight: bold; background: #fbeae5; color: #d63638; border: 1px solid #d63638;">✕ Propuesta Descartada</span>';
    }
    ?>

    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen-Sans, Ubuntu, Cantarell, sans-serif;">
        <div style="display: flex; justify-content: space-between; align-items: center; background: #fff; border: 1px solid #c3c4c7; border-left: 5px solid #0073aa; border-radius: 4px; padding: 14px 18px; margin-bottom: 20px;">
            <div>
                <div style="font-size: 15px; margin-bottom: 4px;">
                    <strong>Estado de la Versión:</strong> <?php echo $status_badge; ?>
                    <?php if ($score): ?>
                        <span style="margin-left: 12px; font-size: 13px; color: #50575e;">📊 Puntuación Editorial: <strong><?php echo intval($score); ?>/100</strong></span>
                    <?php endif; ?>
                </div>
                <?php if ($date): ?>
                    <div style="font-size: 12px; color: #646970;">📅 Generado el: <?php echo esc_html($date); ?></div>
                <?php endif; ?>
            </div>
            
            <div style="display: flex; gap: 10px;">
                <?php if ($status !== 'applied'): ?>
                    <button type="button" class="button button-primary button-large" onclick="applyEditorialRevision()" style="background: #28a745; border-color: #28a745; font-weight: bold;">
                        🚀 Aplicar esta Versión IA
                    </button>
                <?php endif; ?>
                <?php if ($status !== 'discarded' && $status !== 'applied'): ?>
                    <button type="button" class="button button-secondary button-large" onclick="discardEditorialRevision()" style="color: #d63638;">
                        Descartar
                    </button>
                <?php endif; ?>
                <?php if ($has_revisions): ?>
                    <a href="<?php echo esc_url(admin_url('revision.php?revision=' . array_key_first($revisions))); ?>" class="button button-secondary button-large" target="_blank">
                        🕒 Ver Historial de Revisiones
                    </a>
                <?php endif; ?>
            </div>
        </div>

        <?php if (!empty($summary)): ?>
            <div style="background: #f0f6fc; border-left: 4px solid #0073aa; padding: 12px 16px; margin-bottom: 20px; border-radius: 4px;">
                <h4 style="margin: 0 0 5px 0; color: #0073aa; font-size: 14px;">💡 Resumen de Mejoras y Ampliación Clínica Realizada:</h4>
                <p style="margin: 0; font-size: 13.5px; color: #1d2327; line-height: 1.5;"><?php echo esc_html($summary); ?></p>
            </div>
        <?php endif; ?>

        <!-- Pestañas de Navegación -->
        <div style="border-bottom: 1px solid #dcdcde; margin-bottom: 15px; display: flex; gap: 10px;">
            <button type="button" class="ed-tab-btn" onclick="switchEdTab('preview')" id="btn-tab-preview" style="padding: 8px 16px; font-weight: bold; border: none; background: transparent; cursor: pointer; border-bottom: 3px solid #0073aa; color: #0073aa;">
                🌟 Vista Previa Artículo Reelaborado
            </button>
            <button type="button" class="ed-tab-btn" onclick="switchEdTab('diff')" id="btn-tab-diff" style="padding: 8px 16px; font-weight: bold; border: none; background: transparent; cursor: pointer; color: #50575e;">
                ⚖️ Comparador Lado a Lado (Original vs IA)
            </button>
            <?php if (!empty($refs_array)): ?>
                <button type="button" class="ed-tab-btn" onclick="switchEdTab('refs')" id="btn-tab-refs" style="padding: 8px 16px; font-weight: bold; border: none; background: transparent; cursor: pointer; color: #50575e;">
                    📚 Bibliografía / Papers Analizados (<?php echo count($refs_array); ?>)
                </button>
            <?php endif; ?>
        </div>

        <!-- Contenido Pestaña 1: Vista Previa Renderizada -->
        <div id="tab-content-preview" class="ed-tab-content">
            <div style="background: #fff; border: 1px solid #dcdcde; border-radius: 6px; padding: 24px 30px; font-size: 15px; line-height: 1.7; color: #2c3338; max-height: 600px; overflow-y: auto;">
                <?php echo wp_kses_post($rewritten_content); ?>
            </div>
        </div>

        <!-- Contenido Pestaña 2: Comparador Lado a Lado -->
        <div id="tab-content-diff" class="ed-tab-content" style="display: none;">
            <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 15px;">
                <div style="background: #fafafa; border: 1px solid #dcdcde; border-radius: 6px; padding: 16px;">
                    <h4 style="margin: 0 0 10px 0; color: #d63638; border-bottom: 1px solid #eee; padding-bottom: 8px;">📄 Contenido Original Actual</h4>
                    <div style="max-height: 500px; overflow-y: auto; font-size: 14px; line-height: 1.6; color: #50575e;">
                        <?php echo !empty($post->post_content) ? wp_kses_post($post->post_content) : '<em>(Entrada original vacía o sin texto)</em>'; ?>
                    </div>
                </div>
                <div style="background: #fcfcfc; border: 1px solid #28a745; border-radius: 6px; padding: 16px;">
                    <h4 style="margin: 0 0 10px 0; color: #28a745; border-bottom: 1px solid #e8f5e9; padding-bottom: 8px;">✨ Propuesta Reelaborada con IA</h4>
                    <div style="max-height: 500px; overflow-y: auto; font-size: 14px; line-height: 1.6; color: #1d2327;">
                        <?php echo wp_kses_post($rewritten_content); ?>
                    </div>
                </div>
            </div>
        </div>

        <!-- Contenido Pestaña 3: Referencias Bibliográficas -->
        <?php if (!empty($refs_array)): ?>
            <div id="tab-content-refs" class="ed-tab-content" style="display: none;">
                <div style="background: #fff; border: 1px solid #dcdcde; border-radius: 6px; padding: 16px;">
                    <?php foreach ($refs_array as $r): if (!is_array($r)) continue; ?>
                        <div style="margin-bottom: 15px; padding-bottom: 15px; border-bottom: 1px solid #eee;">
                            <h4 style="margin: 0 0 5px 0; color: #0073aa; font-size: 15px;">
                                <?php echo esc_html($r['title'] ?? ''); ?>
                            </h4>
                            <div style="font-size: 13px; color: #646970; margin-bottom: 8px;">
                                <?php if (!empty($r['authors'])): ?><strong>Autores:</strong> <?php echo esc_html($r['authors']); ?> | <?php endif; ?>
                                <?php if (!empty($r['publication'])): ?><strong>Revista:</strong> <?php echo esc_html($r['publication']); ?> | <?php endif; ?>
                                <?php if (!empty($r['doi'])): ?><strong>DOI:</strong> <?php echo esc_html($r['doi']); ?><?php endif; ?>
                            </div>
                            <?php if (!empty($r['abstract'])): ?>
                                <div style="background: #f8f9fa; padding: 10px 14px; border-radius: 4px; font-size: 13px; line-height: 1.5; color: #3c434a;">
                                    <strong>Resumen / Abstract analizado:</strong><br>
                                    <?php echo esc_html($r['abstract']); ?>
                                </div>
                            <?php endif; ?>
                        </div>
                    <?php endforeach; ?>
                </div>
            </div>
        <?php endif; ?>
    </div>

    <script>
    function switchEdTab(tab) {
        document.querySelectorAll('.ed-tab-content').forEach(el => el.style.display = 'none');
        document.querySelectorAll('.ed-tab-btn').forEach(el => {
            el.style.borderBottom = 'none';
            el.style.color = '#50575e';
        });
        
        const content = document.getElementById('tab-content-' + tab);
        const btn = document.getElementById('btn-tab-' + tab);
        if (content) content.style.display = 'block';
        if (btn) {
            btn.style.borderBottom = '3px solid #0073aa';
            btn.style.color = '#0073aa';
        }
    }

    function applyEditorialRevision() {
        if (!confirm('¿Deseas aplicar la versión reelaborada por la IA?\n\nSe creará una nueva revisión en el historial de WordPress para que puedas comparar o revertir cuando quieras.')) {
            return;
        }
        
        jQuery.post(ajaxurl, {
            action: 'apply_editorial_revision',
            post_id: <?php echo $post->ID; ?>,
            nonce: '<?php echo $nonce; ?>'
        }, function(response) {
            if (response.success) {
                alert(response.data.message);
                window.location.reload();
            } else {
                alert('Error: ' + response.data.message);
            }
        });
    }

    function discardEditorialRevision() {
        window.nptRejectWithSurvey(<?php echo $post->ID; ?>, function(response) {
            alert(response.data.message);
            window.location.reload();
        });
    }
    </script>
    <?php
}

// ================= 5. Column in Post List =================
add_filter('manage_post_posts_columns', function($columns) {
    $columns['editorial_version'] = '🔬 Versión IA';
    return $columns;
});

add_action('manage_post_posts_custom_column', function($column, $post_id) {
    if ($column === 'editorial_version') {
        $status = get_post_meta($post_id, '_editorial_proposal_status', true);
        $rewritten = get_post_meta($post_id, '_editorial_rewritten_content', true);
        
        if ($status === 'applied') {
            echo '<span style="display:inline-block; padding: 3px 8px; border-radius: 4px; font-weight: bold; background: #e8f5e9; color: #28a745; border: 1px solid #28a745; font-size: 12px;">✓ Versión Aplicada</span>';
        } elseif (!empty($rewritten) && $status !== 'discarded') {
            $edit_url = get_edit_post_link($post_id);
            echo '<a href="' . esc_url($edit_url) . '" style="display:inline-block; padding: 3px 8px; border-radius: 4px; font-weight: bold; background: #e5f5fa; color: #0073aa; border: 1px solid #0073aa; text-decoration: none; font-size: 12px;">🔵 Propuesta Lista</a>';
        } elseif ($status === 'discarded') {
            echo '<span style="color: #a7aaad; font-size: 12px;">Descartada</span>';
        } else {
            echo '<span style="color: #c3c4c7; font-size: 12px;">—</span>';
        }
    }
}, 10, 2);

// ================= 6. Sortable Column & Sorting Logic =================
add_filter('manage_edit-post_sortable_columns', function($columns) {
    $columns['editorial_version'] = 'editorial_version';
    return $columns;
});

add_action('pre_get_posts', function($query) {
    if (!is_admin() || !$query->is_main_query() || ($query->get('post_type') && $query->get('post_type') !== 'post')) {
        return;
    }

    // 1. Manejo del Filtro desplegable
    if (isset($_GET['filter_editorial_status']) && $_GET['filter_editorial_status'] !== '') {
        $filter_val = sanitize_text_field($_GET['filter_editorial_status']);
        if ($filter_val === 'pending_review') {
            $query->set('meta_query', array(
                'relation' => 'AND',
                array(
                    'key'     => '_editorial_proposal_status',
                    'value'   => 'pending_review',
                    'compare' => '='
                ),
                array(
                    'key'     => '_editorial_rewritten_content',
                    'compare' => 'EXISTS'
                )
            ));
        } elseif ($filter_val === 'applied') {
            $query->set('meta_query', array(
                array(
                    'key'     => '_editorial_proposal_status',
                    'value'   => 'applied',
                    'compare' => '='
                )
            ));
        } elseif ($filter_val === 'discarded') {
            $query->set('meta_query', array(
                array(
                    'key'     => '_editorial_proposal_status',
                    'value'   => 'discarded',
                    'compare' => '='
                )
            ));
        } elseif ($filter_val === 'none') {
            $query->set('meta_query', array(
                array(
                    'key'     => '_editorial_proposal_status',
                    'compare' => 'NOT EXISTS'
                )
            ));
        }
    }

    // 2. Manejo de Ordenación por columna
    $orderby = $query->get('orderby');
    if ($orderby === 'editorial_version') {
        $order = strtoupper($query->get('order')) === 'ASC' ? 'ASC' : 'DESC';
        
        $query->set('meta_query', array(
            'relation' => 'OR',
            'status_clause' => array(
                'key'     => '_editorial_proposal_status',
                'compare' => 'EXISTS'
            ),
            'nostatus_clause' => array(
                'key'     => '_editorial_proposal_status',
                'compare' => 'NOT EXISTS'
            )
        ));
        $query->set('orderby', array(
            'status_clause' => $order,
            'ID'            => 'DESC'
        ));
    }
});

// ================= 7. Dropdown Filter in Post List =================
add_action('restrict_manage_posts', function($post_type) {
    if ($post_type !== 'post') return;
    
    $current = isset($_GET['filter_editorial_status']) ? sanitize_text_field($_GET['filter_editorial_status']) : '';
    ?>
    <select name="filter_editorial_status" id="filter_editorial_status">
        <option value="">🔬 Todas las Versiones IA</option>
        <option value="pending_review" <?php selected($current, 'pending_review'); ?>>🔵 Propuesta Lista (Pendientes)</option>
        <option value="applied" <?php selected($current, 'applied'); ?>>✓ Versión Aplicada</option>
        <option value="discarded" <?php selected($current, 'discarded'); ?>>Descartadas</option>
        <option value="none" <?php selected($current, 'none'); ?>>Sin Propuesta</option>
    </select>
    <?php
});
