"""Phase 3 验证:SSE 流式对话 + 滑动窗口限流(无外部服务依赖)"""
import json
import os
import sys
import tempfile
import time

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

tmp_db = os.path.join(tempfile.gettempdir(), f"verify_phase3_{os.getpid()}.db")
if os.path.exists(tmp_db):
    os.remove(tmp_db)

os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["VECTOR_DB_TYPE"] = "memory"
os.environ["MINIO_ENDPOINT"] = ""

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

passed = 0
failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"[PASS] {name} {extra}")
    else:
        failed += 1
        print(f"[FAIL] {name} {extra}")


# ============================================================ 1. 限流器单元行为
from app.core.rate_limit import SlidingWindowLimiter  # noqa: E402

lim = SlidingWindowLimiter(limit=3, window_seconds=0.3)
ok1 = [lim.check("u")[0] for _ in range(4)]
check("限流器·窗口内放行至配额", ok1 == [True, True, True, False], f"{ok1}")
time.sleep(0.35)
check("限流器·窗口滑过后恢复", lim.check("u")[0] is True)
check("限流器·按 key 隔离", lim.check("other")[0] is True)

# ============================================================ 2. HTTP 全链路
import app.main as main_mod  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

with TestClient(main_mod.app) as client:
    API = main_mod.settings.API_PREFIX
    client.post(f"{API}/auth/register", json={"username": "phase3_user", "email": "p3@test.com", "password": "Passw0rd!"})
    client.post(f"{API}/auth/register", json={"username": "phase3_bystander", "email": "p3b@test.com", "password": "Passw0rd!"})
    t = client.post(f"{API}/auth/login", data={"username": "phase3_user", "password": "Passw0rd!"}).json()["access_token"]
    t2 = client.post(f"{API}/auth/login", data={"username": "phase3_bystander", "password": "Passw0rd!"}).json()["access_token"]
    h = {"Authorization": f"Bearer {t}"}
    h2 = {"Authorization": f"Bearer {t2}"}

    # ---------------------------------------------------------- SSE 流式
    with client.stream("POST", f"{API}/agent/chat/stream", json={"message": "鸡蛋的蛋白质高吗"}, headers=h) as resp:
        check("SSE·状态与类型", resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream"),
              f"ctype={resp.headers.get('content-type')}")
        events = []
        name = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:") and name:
                events.append((name, json.loads(line[5:].strip())))
    names = [e[0] for e in events]
    check("SSE·事件序列 meta→delta…→done", names[0] == "meta" and names[-1] == "done" and set(names[1:-1]) == {"delta"},
          f"帧数={len(names)}")
    meta_payload = events[0][1]
    check("SSE·meta 含路由信息", meta_payload.get("intent") == "nutrition_query" and "steps" in meta_payload,
          f"intent={meta_payload.get('intent')}")
    delta_text = "".join(p["text"] for n, p in events if n == "delta")
    done_text = events[-1][1]["answer"]
    check("SSE·逐段拼接=全文", delta_text == done_text and len(done_text) > 30, f"len={len(done_text)}")
    check("SSE·免责声明在流内", "不能替代医疗诊断" in done_text)

    # ---------------------------------------------------------- 限流·429
    limit = main_mod.settings.RATE_LIMIT_CHAT_REQUESTS
    codes = []
    for i in range(limit):  # 已耗 1 配额(SSE 请求)
        r = client.post(f"{API}/agent/chat", json={"message": "你好"}, headers=h)
        codes.append(r.status_code)
    r_over = client.post(f"{API}/agent/chat", json={"message": "你好"}, headers=h)
    check("限流·超配额返回 429", r_over.status_code == 429, f"前置{limit}次={set(codes)}")
    check("限流·Retry-After 头", "retry-after" in {k.lower() for k in r_over.headers},
          f"Retry-After={r_over.headers.get('retry-after')}")
    check("限流·429 提示文案", "频繁" in r_over.json().get("detail", ""))

    # 用户隔离:另一用户不受影响
    r_b = client.post(f"{API}/agent/chat", json={"message": "你好"}, headers=h2)
    check("限流·用户隔离", r_b.status_code == 200, f"bystander={r_b.status_code}")

    # SSE 端点同样受限(当前用户配额已耗尽)
    with client.stream("POST", f"{API}/agent/chat/stream", json={"message": "你好"}, headers=h) as r_s:
        check("限流·SSE 端点同样生效", r_s.status_code == 429, f"status={r_s.status_code}")

    # ---------------------------------------------------------- 鉴权
    with client.stream("POST", f"{API}/agent/chat/stream", json={"message": "你好"}) as r_a:
        check("SSE·未登录 401", r_a.status_code == 401, f"status={r_a.status_code}")

print(f"\n结果: {passed} 通过 / {failed} 失败")
sys.exit(1 if failed else 0)
