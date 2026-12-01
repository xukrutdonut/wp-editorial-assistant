import sys, re
sys.path.insert(0, "/app")
import editorial_reviewer as er

php = '<?php require "/home/u691704582/domains/neuropediatoolkit.org/public_html/wp-load.php"; $m=get_post_meta(8852,"_editorial_rewritten_content",true); echo $m?$m:"NO_META";'
out = er.run_remote_php(php)
print("LEN", len(out))
if out and out != "NO_META":
    print("FIGURES", out.count("<figure"))
    print("CAPTIONS", len(re.findall(r"<figcaption", out)))
    print("IMG", len(re.findall(r"<img", out)))
    print("=== HEAD ===")
    print(out[:2000])
else:
    print("RAW:", repr(out))