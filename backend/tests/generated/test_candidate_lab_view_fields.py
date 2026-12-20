# -*- coding: utf-8 -*-
"""前后端字段对齐：`CandidateLabView.vue` 读的每个字段都必须真实存在于后端报告结构里。

★★ 为什么不做肉眼对照（MEMORY §4）：前端消费字段漂移已静默出错 3 次 —— `.vue` 里读了一个
后端根本没有的字段，vite 不报错、build 通过，页面只是显示 `—`/空白。
这里用**真实跑出来的**后端结构（SQLite 夹具 → `shadow.report()` / `paper.report()`）当字典，
正则抓出 `.vue` 里 `xxx.field` 的读法逐个断言。新增字段时两边必须一起改，否则本测试失败。
"""
import os
import re

import pytest

import lab_testkit as kit
from app import candidate_lab_paper as paper
from app import candidate_lab_shadow as shadow
from app.database import db

VUE = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                   "frontend", "src", "views", "CandidateLabView.vue")


def _keys(d):
    return set(d.keys()) if isinstance(d, dict) else set()


def _build_backend_shapes(mp):
    """真实生成两份报告，抽出各层字段集合。"""
    kit.ensure_tables()
    kit.cleanup()
    try:
        kit.seed_cal()
        kit.seed_scan(kit.DAYS[0])
        db.execute("INSERT INTO sync_meta (key, updated_at, rows, note) VALUES (%s, 'x', 1, 'y')",
                   ("candidate_lab_shadow",))
        cands = kit.cands(8)
        kit.patch_sources(mp, {kit.DAYS[0]: cands})
        r = shadow.record_day(kit.DAYS[0], now=kit.bj(kit.DAYS[0], "20:30"))
        assert r["ok"]
        # 让至少一个策略有已成交行 ⇒ strategies 里 filled 相关字段都被填充
        for c in ("990001", "990002", "990003", "990004", "990005"):
            kit.seed_stock(c, {d: (10.0, 10.0) for d in kit.DAYS})
        assert shadow.update_shadow(now=kit.bj(kit.DAYS[9]))["ok"]
        # P2：建一个账户 + 持仓，accounts / holdings 字段才会出现
        s = kit.TEST_STRAT
        for c in ("990001", "990002"):
            kit.seed_shadow(s, c, kit.DAYS[5])
        paper.step(kit.DAYS[5], strategies=[s])
        paper.step(kit.DAYS[6], strategies=[s])
        rep = shadow.report(now=kit.bj(kit.DAYS[9]))
        prep = paper.report(as_of=kit.DAYS[6])
        assert rep["ok"] and prep["ok"] and rep["strategies"] and prep["accounts"]
        strat = next(x for x in rep["strategies"] if x["n"] > 0)
        hl = rep["health"]
        acc = prep["accounts"][0]
        return {
            "shadow": _keys(rep),
            "strategy": _keys(strat),
            "health": _keys(hl),
            "notice": _keys((hl.get("warnings") or hl.get("notices") or [{}])[0]),
            "progress": _keys(next(iter(hl.get("progress", {}).values()), {})),
            "batch": _keys(next(iter(hl.get("last_batch", {}).values()), {})),
            "period": _keys(rep.get("period") or {}),
            "paper": _keys(prep),
            "account": _keys(acc),
            "holding": _keys((acc.get("holdings") or [{}])[0]),
        }
    finally:
        kit.cleanup()


@pytest.fixture
def shapes(monkeypatch):
    return _build_backend_shapes(monkeypatch)


def test_vue_consumed_fields_exist_in_backend(shapes):
    if not os.path.exists(VUE):
        pytest.skip("前端文件不存在：" + VUE)
    src = open(VUE, encoding="utf-8").read()
    # 页面里每个标识符读的是哪一层（见 Vue 模板/脚本的变量命名）
    ident_layer = {
        "s": {"strategy"},
        "a": {"account"},
        "h": {"holding", "health"},
        "p": {"period", "progress", "paper"},
        "w": {"notice"},
        "n": {"notice"},
        "b": {"batch"},
        "pr": {"progress", "strategy"},       # 进度表行 = 后端 progress + 策略标签（前端拼装）
    }
    frontend_only = {"pr.gap"}                # 前端派生（距门槛文案），不来自后端
    # 只在失败分支才出现的字段（ok=False 时后端才带 error）：登记在此，页面在失败分支里读
    failure_only = {"shadow.error"}
    js_only = {"length", "toFixed", "join", "map", "filter", "reduce", "sort", "keys",
               "value", "reason", "message", "key"}
    missing = []
    seen = set()
    for ident, layers in ident_layer.items():
        allowed = set().union(*(shapes[l] for l in layers))
        for m in re.finditer(r"(?<![\w.$])" + ident + r"\.(\w+)", src):
            f = m.group(1)
            if f in js_only:
                continue
            seen.add(f"{ident}.{f}")
            if f"{ident}.{f}" in frontend_only:
                continue
            if f not in allowed:
                missing.append(f"{ident}.{f} ∉ {sorted(layers)}")
    # 顶层引用：shadow.value?.x / paper.value.x / hl.value?.x
    for ident, layer in (("shadow", "shadow"), ("paper", "paper"), ("hl", "health")):
        for m in re.finditer(r"\b" + ident + r"\.value\??\.(\w+)", src):
            f = m.group(1)
            seen.add(f"{ident}.{f}")
            if f"{ident}.{f}" in failure_only:
                continue
            if f not in shapes[layer]:
                missing.append(f"{ident}.{f} ∉ {layer}")
    assert not missing, "前端读了后端没有的字段：\n" + "\n".join(sorted(set(missing)))
    # 反向抽查：后端几个关键字段页面必须消费（防止"后端加了告警、页面不显示"）
    must = {"health.warnings": ("w", "text"), "health.status": ("hl", "status"),
            "account.skip_reasons": ("a", "skip_reasons"),
            "account.cooldown_day": ("a", "cooldown_day"),
            "strategy.signal_days": ("s", "signal_days"),
            "paper.p1_ok": ("p", "p1_ok")}       # 页面里是 const p = paper.value
    for name, (ident, f) in must.items():
        assert f"{ident}.{f}" in seen, f"后端字段 {name} 已提供但页面没有消费"
