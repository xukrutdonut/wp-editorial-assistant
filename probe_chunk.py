#!/usr/bin/env python3
"""Genera un PHP con payload base64 troceado en líneas cortas y lo prueba en el hosting."""
import base64, subprocess, sys, os

n = int(sys.argv[1]) if len(sys.argv) > 1 else 50000
payload = base64.b64encode(b"a" * n).decode()
parts = [payload[i:i + 1000] for i in range(0, len(payload), 1000)]
body = "\n".join("$c .= '" + p + "';" for p in parts)
php = "<?php\n$c='';\n" + body + "\necho json_encode(array('len'=>strlen(base64_decode($c))));\n"
path = "/tmp/chunk_%d.php" % n
open(path, "w").write(php)

HOST = "u691704582@89.117.169.108"
remote = "/home/u691704582/tmp/%s" % os.path.basename(path)
sshpass = ["sshpass", "-p", os.environ.get("HPPASS", "")]
scp_base = ["-o", "StrictHostKeyChecking=no", "-P", "65002"]
ssh_base = ["-o", "StrictHostKeyChecking=no", "-p", "65002"]
subprocess.run(sshpass + ["scp"] + scp_base + [path, HOST + ":" + remote], check=True)
out = subprocess.run(sshpass + ["ssh"] + ssh_base + [HOST, "php -d display_errors=1 %s; echo; echo rc=$?" % remote],
                     capture_output=True, text=True)
print("bytes_php", len(php), "payload", n)
print(out.stdout.strip())
print(out.stderr.strip()[:400])
