import sys, json, time, urllib.request
sys.path.insert(0, "/app")
import editorial_reviewer as er

base = "http://192.168.0.100:8090/v1"
headers = {"Content-Type": "application/json", "User-Agent": "probe-test/1.0"}

t = time.time()
try:
    req = urllib.request.Request(base + "/models", headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    print("MODELS ok", round(time.time()-t,2), [m.get("id") for m in d.get("data",[])])
except Exception as e:
    print("MODELS FAIL", e)

payload = json.dumps({"model": "qwen3.8-35b-a3b",
                      "messages": [{"role":"user","content":"/no_think ping"}],
                      "max_tokens": 4}).encode()
t = time.time()
try:
    req = urllib.request.Request(base + "/chat/completions", data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=25) as r:
        body = r.read()
    print("CHAT ok", round(time.time()-t,2), body[:120])
except Exception as e:
    print("CHAT FAIL", round(time.time()-t,2), type(e).__name__, e)

print("--- er module view ---")
print("HEALTH_PROBE_TIMEOUT", getattr(er, "HEALTH_PROBE_TIMEOUT", None))
print("LLM_ENDPOINTS", getattr(er, "LLM_ENDPOINTS", None))