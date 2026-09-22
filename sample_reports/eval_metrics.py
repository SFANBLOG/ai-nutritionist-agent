"""体检报告解析器「量化评测」脚本。

与 verify_50.py / verify_reports.py 的区别:
  - 那两个是**通过/失败断言**(回归门禁),本脚本输出**可写进简历的量化指标**:
      1. 字段级抽取准确率(6 项指标 × N 份报告)
      2. 指标分级一致率(分级标签是否与临床阈值判定一致)
      3. 营养风险(异常指标)识别 Precision / Recall / F1(micro)
      4. 报告级异常项数一致率
  - 同时输出**鲁棒性(对抗)测试**结果,量化版式扰动下的失败边界。

ground truth 来源:报告由 generate_50.py / _generate_reports.py 以「设计值」生成,
故设计值即为标注(label),无需人工标注。分级标注由设计值 + 临床阈值推导。

用法(在 sample_reports/ 目录下执行):
    python eval_metrics.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(HERE))

from _generate_reports import PERSONAS as P10  # noqa: E402
from generate_50 import PERSONAS as P50_RAW, build  # noqa: E402
from app.services.health_report_parser import HealthReportParser  # noqa: E402

# ------------------------------------------------------------------ 临床阈值
# 与解析器分级阈值一致(源自《中国高血压防治指南》《中国2型糖尿病防治指南》
# 《中国成人血脂异常防治指南》《高尿酸血症与痛风诊疗指南》)
# 约定:「正常高值 / 边缘升高」属于「需干预风险」,计入异常(positive)。
def expected_levels(glu: float, sys: int, dia: int, ua: float, tc: float, tg: float) -> dict:
    if glu < 3.9:
        glu_lv = "偏低"
    elif glu < 6.1:
        glu_lv = "正常"
    elif glu < 7.0:
        glu_lv = "偏高(空腹血糖受损)"
    else:
        glu_lv = "显著偏高(疑似糖尿病)"

    if sys >= 160 or dia >= 100:
        bp_lv = "2级高血压"
    elif sys >= 140 or dia >= 90:
        bp_lv = "1级高血压"
    elif sys >= 120 or dia >= 80:
        bp_lv = "正常高值"
    elif sys < 90 or dia < 60:
        bp_lv = "偏低"
    else:
        bp_lv = "正常"

    if ua >= 540:
        ua_lv = "显著偏高"
    elif ua >= 420:
        ua_lv = "偏高"
    else:
        ua_lv = "正常"

    tc_lv = "正常" if tc < 5.2 else ("边缘升高" if tc < 6.2 else "升高")
    tg_lv = "正常" if tg < 1.7 else ("边缘升高" if tg < 2.3 else "升高")

    return {
        "blood_glucose": glu_lv,
        "blood_pressure": bp_lv,
        "uric_acid": ua_lv,
        "cholesterol": tc_lv,
        "triglycerides": tg_lv,
    }


def _resolve(fname: str) -> Path:
    """基础 10 份可能位于 sample_reports/ 或 sample_reports/reports_50/。"""
    for cand in (HERE / fname, HERE / "reports_50" / fname):
        if cand.exists():
            return cand
    return HERE / fname


def collect() -> list[dict]:
    """把 10 份基础样本 + 50 份批量样本统一成 (file, path, designed) 列表。"""
    cases: list[dict] = []
    for p in P10:
        cases.append({
            "set": "sample_reports(基础10)",
            "file": p["file"],
            "path": _resolve(p["file"]),
            "name": p["name"],
            "sys": p["sys"], "dia": p["dia"],
            "glu": float(p["lab"]["空腹血糖(FPG)"]),
            "ua": float(p["lab"]["尿酸(UA)"]),
            "tc": float(p["lab"]["总胆固醇(TC)"]),
            "tg": float(p["lab"]["甘油三酯(TG)"]),
        })
    for i, raw in enumerate(P50_RAW, 1):
        p = build(raw, i)
        cases.append({
            "set": "reports_50(批量50)",
            "file": p["file"],
            "path": HERE / "reports_50" / p["file"],
            "name": p["name"],
            "sys": p["sys"], "dia": p["dia"],
            "glu": float(p["lab"]["空腹血糖(FPG)"]),
            "ua": float(p["lab"]["尿酸(UA)"]),
            "tc": float(p["lab"]["总胆固醇(TC)"]),
            "tg": float(p["lab"]["甘油三酯(TG)"]),
        })
    return cases


def run(cases: list[dict]) -> dict:
    parser = HealthReportParser()
    fields = ["blood_glucose", "blood_pressure_systolic", "blood_pressure_diastolic",
              "uric_acid", "cholesterol", "triglycerides"]

    field_total = field_hit = 0
    level_total = level_hit = 0
    tp = fp = fn = tn = 0
    report_total = report_hit = 0
    missing: list[str] = []
    detail: list[str] = []
    per_set: dict[str, list[int]] = {}
    parse_ms: list[float] = []

    for c in cases:
        if not c["path"].exists():
            missing.append(c["file"])
            continue

        text = c["path"].read_text(encoding="utf-8")
        _t0 = time.perf_counter()
        r = parser.parse(text)
        parse_ms.append((time.perf_counter() - _t0) * 1000)

        st = per_set.setdefault(c["set"], [0, 0])
        st[1] += 1
        designed = {
            "blood_glucose": c["glu"], "blood_pressure_systolic": c["sys"],
            "blood_pressure_diastolic": c["dia"], "uric_acid": c["ua"],
            "cholesterol": c["tc"], "triglycerides": c["tg"],
        }

        # ---- 1) 字段级抽取准确率
        rep_ok = True
        for f in fields:
            field_total += 1
            got = r.get(f)
            if got is not None and abs(float(got) - float(designed[f])) < 1e-6:
                field_hit += 1
            else:
                rep_ok = False

        # ---- 2) 分级一致率 + 3) 异常识别 P/R/F1
        exp_lv = expected_levels(c["glu"], c["sys"], c["dia"], c["ua"], c["tc"], c["tg"])
        got_lv = {it["key"]: it["level"] for it in r["indicators"]}
        for k, ev in exp_lv.items():
            level_total += 1
            av = got_lv.get(k)
            if av == ev:
                level_hit += 1
            else:
                rep_ok = False
            # 二值化:是否「需要关注/干预」
            e_pos = ev != "正常"
            a_pos = av is not None and av != "正常"
            if e_pos and a_pos:
                tp += 1
            elif not e_pos and a_pos:
                fp += 1
            elif e_pos and not a_pos:
                fn += 1
            else:
                tn += 1

        # ---- 4) 报告级异常项数一致
        report_total += 1
        exp_abn = sum(1 for v in exp_lv.values() if v != "正常")
        if r["abnormal_count"] == exp_abn:
            report_hit += 1
        else:
            rep_ok = False
            detail.append(f"{c['file']}: 异常项 {r['abnormal_count']} vs 期望 {exp_abn}")

        if rep_ok:
            st[0] += 1

    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0

    return {
        "n_reports": report_total,
        "missing": missing,
        "field_acc": field_hit / field_total if field_total else 0.0,
        "field_hit": field_hit, "field_total": field_total,
        "level_acc": level_hit / level_total if level_total else 0.0,
        "level_hit": level_hit, "level_total": level_total,
        "precision": prec, "recall": rec, "f1": f1,
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "report_acc": report_hit / report_total if report_total else 0.0,
        "report_hit": report_hit, "report_total": report_total,
        "detail": detail,
        "per_set": per_set,
        "parse_avg_ms": (sum(parse_ms) / len(parse_ms)) if parse_ms else 0.0,
        "parse_max_ms": max(parse_ms) if parse_ms else 0.0,
    }


# ------------------------------------------------------------------ 鲁棒性测试
def robustness(sample_dir: Path, n: int = 20) -> list[tuple[str, int, int]]:
    """对同一批报告做版式扰动,量化解析器的失败边界。

    返回 [(扰动说明, 通过数, 总数), ...]
    """
    parser = HealthReportParser()
    base = [p for p in sorted(sample_dir.glob("report_*.txt"))][:n]
    texts = [p.read_text(encoding="utf-8") for p in base]

    def score(mutate) -> int:
        ok = 0
        for t in texts:
            try:
                r = parser.parse(mutate(t))
                if len(r["indicators"]) == 5:
                    ok += 1
            except Exception:
                pass
        return ok

    out: list[tuple[str, int, int]] = []
    n_rep = len(texts)

    # 基准:原版
    out.append(("原版版式(基线)", score(lambda t: t), n_rep))

    # 扰动 A:把化验单的 `|` 分隔换成宽空格(间隔 > 12 字符)
    def p_wide(t: str) -> str:
        return "\n".join(
            ln.replace("|", " " * 8) if ln.count("|") >= 2 else ln
            for ln in t.splitlines()
        ) if any(ln.count("|") >= 2 for ln in t.splitlines()) else \
            t.replace("  ", " " * 12)

    out.append(("版式扰动:宽空格对齐(>12字符)", score(p_wide), n_rep))

    # 扰动 B:血脂顺序把 HDL-C 提到总胆固醇之前
    def p_order(t: str) -> str:
        lines = t.splitlines()
        idx_tc = next((i for i, l in enumerate(lines) if "总胆固醇" in l), None)
        idx_hdl = next((i for i, l in enumerate(lines) if "高密度脂蛋白" in l), None)
        if idx_tc is not None and idx_hdl is not None and idx_hdl > idx_tc:
            lines[idx_tc], lines[idx_hdl] = lines[idx_hdl], lines[idx_tc]
        return "\n".join(lines)

    out.append(("版式扰动:HDL-C 排到总胆固醇之前", score(p_order), n_rep))

    # 扰动 C:删掉体格检查段的"收缩压"/"舒张压"字样(模拟只给"血压 145/95")
    def p_bp(t: str) -> str:
        return t.replace("收缩压", "SBP").replace("舒张压", "DBP")

    out.append(("版式扰动:血压使用英文缩写 SBP/DBP", score(p_bp), n_rep))

    # 扰动 D:尿常规 pH 写成"尿酸碱度"(会被尿酸正则吞掉)
    def p_ph(t: str) -> str:
        return t.replace("酸碱度(pH)", "尿酸碱度")

    out.append(("版式扰动:pH 写作「尿酸碱度」", score(p_ph), n_rep))

    return out


def main() -> None:
    cases = collect()
    m = run(cases)

    print("=" * 78)
    print("体检报告解析器 · 量化评测报告")
    print("=" * 78)
    print(f"评测集: sample_reports(基础10) + reports_50(批量50) = {m['n_reports']} 份")
    if m["missing"]:
        print(f"[WARN] 缺失 {len(m['missing'])} 份: {m['missing'][:5]} ...")
    print()
    print("【1】字段级抽取准确率(6 项指标 × 每份报告)")
    print(f"     {m['field_hit']} / {m['field_total']} = {m['field_acc'] * 100:.2f}%")
    print()
    print("【2】指标分级一致率(与临床阈值判定对照)")
    print(f"     {m['level_hit']} / {m['level_total']} = {m['level_acc'] * 100:.2f}%")
    print()
    print("【3】营养风险(异常指标)识别 — micro 平均")
    print(f"     TP={m['tp']}  FP={m['fp']}  FN={m['fn']}  TN={m['tn']}")
    print(f"     Precision = {m['precision'] * 100:.2f}%")
    print(f"     Recall    = {m['recall'] * 100:.2f}%")
    print(f"     F1        = {m['f1'] * 100:.2f}%")
    print()
    print("【4】报告级异常项数一致率")
    print(f"     {m['report_hit']} / {m['report_total']} = {m['report_acc'] * 100:.2f}%")
    if m["detail"]:
        print("     不一致明细:")
        for d in m["detail"][:10]:
            print(f"       - {d}")
    print()
    print("【5】单份报告解析耗时(正则规则引擎,离线实测)")
    print(f"     平均 {m['parse_avg_ms']:.3f} ms/份    最大 {m['parse_max_ms']:.3f} ms")
    print()
    print("【6】分子集通过情况(字段+分级+异常项数 全对才算通过)")
    for name, (ok, tot) in sorted(m["per_set"].items()):
        print(f"     {name}: {ok}/{tot} = {ok / tot * 100:.1f}%")
    print()

    print("=" * 78)
    print("鲁棒性(对抗)测试 — 版式扰动下的链路完整率")
    print("=" * 78)
    for desc, ok, tot in robustness(HERE / "reports_50"):
        flag = "OK " if ok == tot else "!! "
        print(f"  {flag}{desc}: {ok}/{tot} = {ok / tot * 100:.1f}%")
    print()


if __name__ == "__main__":
    main()
