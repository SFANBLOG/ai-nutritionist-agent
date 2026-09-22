"""Phase 1 架构对齐离线验证:MCP 工具层 / 意图路由 / A2A 三代理(无外部服务依赖)"""
import os
import sys
import tempfile

# 离线模式:避免 BGE 模型联网重试浪费时间
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

tmp_db = os.path.join(tempfile.gettempdir(), f"verify_phase1_{os.getpid()}.db")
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


# ============================================================ 1. MCP 注册表
from app.mcp.tools import registry  # noqa: E402

EXPECTED_TOOLS = {
    "query_nutrition_database", "generate_recipe", "query_ingredients",
    "query_allergens", "check_food_allergen", "nutritionist_consult",
    "record_diet", "query_body_metrics", "query_health_goal", "meal_photo_recognition",
    "nutrition_model", "diet_plan_engine", "analyze_nutrition",
}
names = set(registry.list_names())
check("MCP 注册 13 个工具", names == EXPECTED_TOOLS, f"实际={len(names)}")
check("MCP 按 Agent 过滤", len(registry.list_names("AllergyAgent")) == 3)
check("OpenAI schema 导出", registry.to_openai_tools()[0]["function"]["name"] in names)

r = registry.call("query_nutrition_database", food_name="鸡蛋", portion=200)
check("营养查询(鸡蛋200g)", r.get("ok") and r["营养成分"]["蛋白质"] == 26.6, f"蛋白={r.get('营养成分', {}).get('蛋白质')}")

r = registry.call("check_food_allergen", food_name="蛋糕", allergens=["花生", "鸡蛋", "乳制品"])
check("过敏检测(蛋糕含蛋奶)", r.get("ok") and set(r["检出过敏原"]) >= {"鸡蛋", "乳制品"} and r["风险等级"] != "none")

r = registry.call("query_ingredients", ingredient_name="燕麦")
check("食材查询(燕麦)", r.get("ok") and "β-葡聚糖" in str(r.get("营养亮点")))

r = registry.call("unknown_tool")
check("未知工具返回结构化错误", r.get("ok") is False and "未知工具" in r.get("error", ""))

# ============================================================ 2. 意图路由
from app.agents.intent import route  # noqa: E402

cases = [
    ("我对花生过敏,能不能吃这块蛋糕", "allergy_check"),
    ("帮我生成一周减脂食谱,每天1500大卡", "meal_plan"),
    ("鸡蛋的蛋白质高吗", "nutrition_query"),
    ("今天午餐吃了鸡胸肉和西兰花", "diet_record"),
    ("这周蛋白质摄入够不够", "nutrition_analysis"),
    ("查一下我的体测数据", "body_metrics"),
    ("我的健康目标是什么", "health_goal"),
    ("燕麦是什么产地的,多少钱", "ingredient_query"),
    ("帮我识别这张餐食照片", "meal_photo"),
    ("你好,你能做什么", "general"),
]
for text, expect in cases:
    got = route(text)["intent"]
    check(f"意图路由「{text[:14]}…」", got == expect, f"→ {got}")

p = route("帮我生成一周减脂食谱,每天1500大卡")["params"]
check("参数抽取(热量/天数)", p.get("calories") == 1500 and p.get("days") == 7, f"{p}")

# ============================================================ 3. A2A 代理(经 HTTP API 走全链路)
import app.main as main_mod  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

with TestClient(main_mod.app) as client:
    API = main_mod.settings.API_PREFIX
    # 注册并登录一个测试用户
    resp = client.post(
        f"{API}/auth/register",
        json={"username": "phase1_user", "email": "p1@test.com", "password": "Passw0rd!"},
    )
    check("测试用户注册", resp.status_code in (200, 201), f"status={resp.status_code}")
    resp = client.post(
        f"{API}/auth/login",
        data={"username": "phase1_user", "password": "Passw0rd!"},
    )
    token = resp.json().get("access_token", "")
    headers = {"Authorization": f"Bearer {token}"}
    check("测试用户登录", bool(token))

    # MCP HTTP 端点
    resp = client.get(f"{API}/mcp/tools")
    check("GET /mcp/tools", resp.status_code == 200 and resp.json()["count"] == 13)
    resp = client.post(
        f"{API}/mcp/tools/call",
        json={"tool": "query_nutrition_database", "arguments": {"food_name": "燕麦", "portion": 50}},
    )
    check("POST /mcp/tools/call", resp.status_code == 200 and resp.json().get("ok") is True)

    # 对话链路:营养问答
    resp = client.post(f"{API}/agent/chat", json={"message": "鸡蛋的蛋白质高吗"}, headers=headers)
    body = resp.json()
    check(
        "对话·营养问答",
        resp.status_code == 200 and body["intent"] == "nutrition_query" and "蛋白质" in body["answer"],
        f"intent={body.get('intent')}",
    )
    check("对话·工具调用轨迹", len(body.get("tool_calls", [])) >= 1, f"calls={len(body.get('tool_calls', []))}")
    check("对话·免责声明", "不能替代医疗诊断" in body["answer"])

    # 对话链路:膳食计划(DietAgent → AllergyAgent 协作链)
    resp = client.post(f"{API}/agent/chat", json={"message": "帮我生成三天减脂食谱"}, headers=headers)
    body = resp.json()
    agents = [t["agent"] for t in body.get("tool_calls", [])]
    check(
        "对话·膳食计划",
        body["intent"] == "meal_plan" and "AllergyAgent" in str(body.get("steps")),
        f"intent={body.get('intent')}",
    )
    check("A2A 协作链(Diet+Allergy)", "DietAgent" in agents and "AllergyAgent" in agents, f"agents={set(agents)}")

    # 对话链路:饮食记录 → 营养分析闭环
    client.post(f"{API}/agent/chat", json={"message": "今天午餐吃了鸡胸肉和西兰花"}, headers=headers)
    resp = client.post(f"{API}/agent/chat", json={"message": "这周蛋白质摄入够不够"}, headers=headers)
    body = resp.json()
    check(
        "对话·营养分析(有记录)",
        body["intent"] == "nutrition_analysis" and ("达标率" in body["answer"] or "偏低" in body["answer"] or "正常" in body["answer"]),
        f"answer={body['answer'][:60]}…",
    )

    # 越权防护:AnalysisAgent 不允许调 generate_recipe
    from app.agents.a2a.analysis_agent import AnalysisAgent  # noqa: E402
    from app.agents.a2a.base import A2AMessage  # noqa: E402

    aa = AnalysisAgent()
    denied = aa.call_tool("generate_recipe", user_id=1)
    check("A2A 越权调用被拒绝", denied.get("ok") is False and "越权" in denied.get("error", ""))

print(f"\n结果: {passed} 通过 / {failed} 失败")
sys.exit(1 if failed else 0)
