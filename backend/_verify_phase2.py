"""Phase 2 记忆系统离线验证:短期 TTL + 长期三表落库(无外部服务依赖)"""
import os
import sys
import tempfile
import time

# 离线模式:避免 BGE 模型联网重试浪费时间
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

tmp_db = os.path.join(tempfile.gettempdir(), f"verify_phase2_{os.getpid()}.db")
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


# ============================================================ 1. 三表建表
import app.main as main_mod  # noqa: E402  (startup 里 create_all)
from fastapi.testclient import TestClient  # noqa: E402

with TestClient(main_mod.app) as client:
    API = main_mod.settings.API_PREFIX

    from sqlalchemy import inspect

    from app.core.database import engine

    tables = set(inspect(engine).get_table_names())
    need = {"meal_records", "nutrition_analysis", "diet_plans"}
    check("长期记忆三表建表", need <= tables, f"缺失={need - tables}")

    # ========================================================= 2. 登录
    resp = client.post(
        f"{API}/auth/register",
        json={"username": "phase2_user", "email": "p2@test.com", "password": "Passw0rd!"},
    )
    check("测试用户注册", resp.status_code in (200, 201), f"status={resp.status_code}")
    resp = client.post(f"{API}/auth/login", data={"username": "phase2_user", "password": "Passw0rd!"})
    token = resp.json().get("access_token", "")
    headers = {"Authorization": f"Bearer {token}"}
    check("测试用户登录", bool(token))
    from app.core.database import SessionLocal  # noqa: E402
    from app.models.user import User  # noqa: E402

    db = SessionLocal()
    uid = db.query(User).filter(User.username == "phase2_user").first().id
    db.close()

    # ========================================================= 3. 饮食记录落库(MCP 层)
    from app.mcp.tools import registry  # noqa: E402

    r = registry.call("record_diet", user_id=uid, action="record", meal_type="lunch",
                      foods=["鸡胸肉", "西兰花", "糙米"])
    check("record_diet 写入", r.get("ok") and r.get("已记录"), f"营养={r.get('本餐营养估算')}")

    from app.models.memory import MealRecord  # noqa: E402

    db = SessionLocal()
    row = db.query(MealRecord).filter(MealRecord.user_id == uid).first()
    db.close()
    check("meal_records 行落库(列映射)", row is not None and row.calories > 0 and row.foods == ["鸡胸肉", "西兰花", "糙米"],
          f"calories={getattr(row, 'calories', None)}")

    # 模拟"进程重启":丢弃单例与回退桶,重新从 DB 读
    import app.services.meal_memory as mm  # noqa: E402

    mm._meal_memory = None
    q = registry.call("record_diet", user_id=uid, action="query")
    check("重启后记录仍在(DB 持久化)", q.get("ok") and q.get("记录数") == 1, f"记录数={q.get('记录数')}")
    rec = (q.get("饮食记录") or [{}])[0]
    check("重启后营养字段还原", rec.get("nutrition", {}).get("蛋白质", 0) > 0, f"蛋白={rec.get('nutrition', {}).get('蛋白质')}")

    # ========================================================= 4. 对话链路:方案/分析自动落库
    resp = client.post(f"{API}/agent/chat", json={"message": "帮我生成三天减脂食谱"}, headers=headers)
    body = resp.json()
    check("对话·膳食计划", body.get("intent") == "meal_plan" and any("diet_plans#" in s for s in body.get("steps", [])),
          f"steps={[s for s in body.get('steps', []) if '落库' in s]}")

    client.post(f"{API}/agent/chat", json={"message": "今天早餐吃了鸡蛋和牛奶"}, headers=headers)
    resp = client.post(f"{API}/agent/chat", json={"message": "这周蛋白质摄入够不够"}, headers=headers)
    body = resp.json()
    check("对话·营养分析", body.get("intent") == "nutrition_analysis" and any("nutrition_analysis#" in s for s in body.get("steps", [])),
          f"steps={[s for s in body.get('steps', []) if '落库' in s]}")

    from app.models.memory import DietPlan, NutritionAnalysis  # noqa: E402

    db = SessionLocal()
    plan_cnt = db.query(DietPlan).filter_by(user_id=uid).count()
    snap_cnt = db.query(NutritionAnalysis).filter_by(user_id=uid).count()
    db.close()
    check("diet_plans 落库 ≥1", plan_cnt >= 1, f"count={plan_cnt}")
    check("nutrition_analysis 落库 ≥1", snap_cnt >= 1, f"count={snap_cnt}")

    # ========================================================= 5. 短期记忆:多轮上下文
    resp1 = client.post(f"{API}/agent/chat", json={"message": "鸡蛋的蛋白质高吗"}, headers=headers)
    resp2 = client.post(f"{API}/agent/chat", json={"message": "那牛奶呢"}, headers=headers)
    t1 = resp1.json().get("context_turns", -1)
    t2 = resp2.json().get("context_turns", -1)
    check("短期记忆·轮次递增", t1 >= 0 and t2 > t1, f"turns {t1}→{t2}")

    from app.services import chat_memory  # noqa: E402

    ctx = chat_memory.get_context(f"user:{uid}")
    check("短期记忆·上下文可读", len(ctx) >= 4 and ctx[-2]["role"] == "user", f"msgs={len(ctx)}")

    # TTL 过期(直接验缓存原语:ttl=0.05s)
    tiny = chat_memory._TTLCache(maxsize=4, ttl=0.05)
    tiny.set("k", ["v"])
    ok_before = tiny.get("k") == ["v"]
    time.sleep(0.08)
    ok_after = tiny.get("k") is None
    check("短期记忆·TTL 过期", ok_before and ok_after)

    # LRU 上限
    lru = chat_memory._TTLCache(maxsize=2, ttl=60)
    lru.set("a", 1)
    lru.set("b", 2)
    lru.set("c", 3)
    check("短期记忆·maxsize 逐出", lru.get("a") is None and lru.get("c") == 3)

    # ========================================================= 6. 记忆 API
    resp = client.get(f"{API}/agent/memory", headers=headers)
    m = resp.json()
    check("GET /agent/memory", resp.status_code == 200 and len(m.get("diet_plans", [])) >= 1
          and m.get("latest_analysis") is not None and len(m.get("recent_meals", [])) >= 1,
          f"plans={len(m.get('diet_plans', []))} meals={len(m.get('recent_meals', []))}")
    check("memory·短期统计字段", m.get("short_term", {}).get("ttl_seconds") == 1800)

    resp = client.delete(f"{API}/agent/memory/session", headers=headers)
    check("DELETE /agent/memory/session", resp.status_code == 200 and resp.json().get("ok") is True)
    after = client.get(f"{API}/agent/memory", headers=headers).json()
    check("清空后轮次归零(长期保留)", after.get("session_turns") == 0 and len(after.get("diet_plans", [])) >= 1)

    # ========================================================= 7. 鉴权回归
    resp = client.get(f"{API}/agent/memory")
    check("记忆接口需登录", resp.status_code in (401, 403), f"status={resp.status_code}")

print(f"\n结果: {passed} 通过 / {failed} 失败")
sys.exit(1 if failed else 0)
