import pexpect, sys
cmd = sys.argv[1]
HOST, USER, PASS = "192.168.0.105", "arkantu", "akelarre"
ssh = f"ssh -o StrictHostKeyChecking=no -o ConnectTimeout=20 -o ServerAliveInterval=15 {USER}@{HOST}"
c = pexpect.spawn(ssh, encoding='utf-8', timeout=60, dimensions=(200,200))
i = c.expect([r"[Pp]assword:", r"\$\s*$", pexpect.EOF, pexpect.TIMEOUT], timeout=30)
if i in (2,3):
    print("LOGIN FAILED"); c.close(force=True); sys.exit(1)
if i == 0:
    c.sendline(PASS)
    j = c.expect([r"\$\s*$", pexpect.EOF, pexpect.TIMEOUT], timeout=40)
    if j in (1,2):
        print("PROMPT NOT REACHED"); c.close(force=True); sys.exit(1)
# send command; use a marker unlikely to collide; expect marker at start of a fresh line
MARK="__ZZDONE99__"
c.sendline(cmd + "; echo " + MARK)
c.expect("\n" + MARK + "\r")   # real echo output, at line start
print(c.before.strip())
c.close(force=True)
