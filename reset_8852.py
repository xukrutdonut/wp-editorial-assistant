import sys
sys.path.insert(0, "/app")
import editorial_reviewer as er

php = r'''<?php
require "/home/u691704582/domains/neuropediatoolkit.org/public_html/wp-load.php";
$pid = 8852;
$keys = array(
  '_editorial_rewritten_content',
  '_editorial_rewritten_summary',
  '_editorial_reference_data',
  '_editorial_evaluation_score',
  '_editorial_proposal_status',
  '_editorial_review_date',
  '_editorial_review_status',
  '_editorial_retry_count',
  '_editorial_feedback'
);
$out = array();
foreach ($keys as $k) {
  $v = get_post_meta($pid, $k, true);
  $had = ($v !== '' && $v !== false) ? 'HAD' : 'absent';
  delete_post_meta($pid, $k);
  $out[] = $k . '=' . $had;
}
$post = get_post($pid);
$out[] = 'POST_STATUS=' . $post->post_status;
$out[] = 'POST_LEN=' . strlen($post->post_content);
$out[] = 'MODIFIED=' . $post->post_modified;
echo implode("\n", $out);
'''

out = er.run_remote_php(php)
print(out)