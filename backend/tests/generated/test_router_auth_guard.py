# -*- coding: utf-8 -*-
"""路由鉴权护栏（AUTH_POLICY）：写 / 副作用接口必须挂 `Depends(get_current_user)`。

★★ 2026-12-20 审查发现 `market.py` 有 5 个写 / 副作用接口匿名（盯盘清单增删、候选池移除、
   手动扫描+推送、LLM 解读）+ `amreview.py` 的 AI 解读生成（烧 LLM）—— 都违反 AUTH_POLICY §1
   （写库 / 烧 LLM / 外部请求禁止匿名）。同组后加的 rotation/news 写接口都挂了鉴权 ⇒ 是遗漏不是设计。
   这里两道防线：
     ① 静态 AST 护栏：所有 routers 的 POST/PUT/PATCH/DELETE 必须挂鉴权，例外只许是下面
        `ANONYMOUS_WRITES` 里逐条登记的（与 `AUTH_POLICY.md` §2 一一对应）——
        新增匿名写接口 ⇒ 测试失败，逼着人先更新政策文档。
     ② API 冒烟：真实路由经 ASGI 走一遍 —— 无 token ⇒ 401 且处理函数**没有被调用**；
        有登录态 ⇒ 进入处理函数。
"""
import ast
import os
import time

import pytest

from app.database import db

ROUTERS = os.path.join(os.path.dirname(__file__), "..", "..", "app", "routers")
WRITE_METHODS = ("post", "put", "patch", "delete")

# 匿名写接口白名单（= AUTH_POLICY.md §2 的非 GET 条目；改这里必须同步改文档）
ANONYMOUS_WRITES = {
    ("auth.py", "POST", "/register"),               # 认证入口
    ("auth.py", "POST", "/login"),
    ("market.py", "POST", "/lidaxiao/push"),        # xiaopage 回调，X-Lidx-Token 共享密钥
    ("market.py", "POST", "/lidaxiao/comments/push"),   # 同上，复用 LIDX_PUSH_TOKEN
    ("scoring.py", "POST", "/weight-advice"),       # POST 形态的只读查询
    ("scoring.py", "POST", "/ranking-persistence"), # POST 形态的只读查询
    ("stock.py", "POST", "/finance/batch"),         # POST 形态的只读查询（带缓存）
    ("system.py", "POST", "/batch-done"),           # 日批回调，X-Batch-Token 共享密钥
    ("wecom_callback.py", "POST", "/callback"),     # 企业微信回调，验签解密
}


def _routes(fn: str):
    src = open(os.path.join(ROUTERS, fn), encoding="utf-8").read()
    tree = ast.parse(src)
    router_auth = any(
        isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
        and "get_current_user" in ast.dump(node.value)
        for node in tree.body if isinstance(node, ast.Assign))
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
                continue
            method = dec.func.attr.lower()
            if method != "get" and method not in WRITE_METHODS:
                continue
            path = (dec.args[0].value if dec.args and isinstance(dec.args[0], ast.Constant) else None)
            if not isinstance(path, str):
                continue
            auth = router_auth or "get_current_user" in (ast.dump(node.args) + ast.dump(dec))
            yield method.upper(), path, node.name, node.lineno, auth


def _all_routes():
    for fn in sorted(os.listdir(ROUTERS)):
        if fn.endswith(".py"):
            for r in _routes(fn):
                yield (fn,) + r


def test_write_routes_require_auth_unless_registered():
    bad, n = [], 0
    for fn, method, path, name, line, auth in _all_routes():
        if method == "GET":
            continue
        n += 1
        if not auth and (fn, method, path) not in ANONYMOUS_WRITES:
            bad.append(f"{fn}:{line}  {method} {path}  ({name})")
    assert n >= 60, f"写接口数量异常（{n}），扫描器可能失效"
    assert not bad, ("以下写/副作用接口没有挂鉴权，也不在 AUTH_POLICY 匿名白名单里：\n"
                     + "\n".join(bad)
                     + "\n⇒ 加 `_user: dict = Depends(get_current_user)`；确需匿名则先登记 AUTH_POLICY.md")


def test_registered_anonymous_writes_match_reality():
    found = {(fn, m, p) for fn, m, p, _n, _l, auth in _all_routes()
             if m != "GET" and not auth}
    assert found == ANONYMOUS_WRITES, (
        "匿名写接口与登记不一致：多出 %s / 登记 but 实际不是匿名 %s"
        % (sorted(found - ANONYMOUS_WRITES), sorted(ANONYMOUS_WRITES - found)))


def test_watch_radar_and_amreview_were_fixed():
    """2026-12-20 修的 6 条：现在必须挂鉴权（防回退）。"""
    by = {(fn, m, p): auth for fn, m, p, _n, _l, auth in _all_routes()}
    for key in (("market.py", "POST", "/watch-radar/targets"),
                ("market.py", "DELETE", "/watch-radar/targets/{code}"),
                ("market.py", "DELETE", "/watch-radar/rotation/{code}"),
                ("market.py", "POST", "/watch-radar/scan"),
                ("market.py", "POST", "/watch-radar/llm-review"),
                ("amreview.py", "POST", "/amreview/digest")):
        assert by.get(key) is True, f"{key} 未挂鉴权"


# ───────────────────────── API 冒烟（真实 ASGI） ─────────────────────────
fastapi_testclient = pytest.importorskip("fastapi.testclient")

CASES = [
    ("POST", "/api/market/watch-radar/targets?code=000725&name=甲", "add_target"),
    ("DELETE", "/api/market/watch-radar/targets/000725", "remove_target"),
    ("DELETE", "/api/market/watch-radar/rotation/000725", "remove_rotation"),
    ("POST", "/api/market/watch-radar/scan", "scan_once"),
    ("POST", "/api/market/watch-radar/llm-review?code=000725", "llm_review"),
    ("POST", "/api/market/amreview/digest", None),
]


def _client(auth: bool):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routers import amreview, market, system
    app = FastAPI()
    app.include_router(market.router, prefix="/api/market")
    app.include_router(amreview.router, prefix="/api/market")
    app.include_router(system.router, prefix="/api/system")
    if auth:
        me = lambda: {"user_id": 1, "username": "t"}
        app.dependency_overrides[market.get_current_user] = me
        app.dependency_overrides[amreview.get_current_user] = me
    return TestClient(app)


def _stub(monkeypatch, calls):
    from app import watch_radar as wr

    def mk(name, ret):
        def f(*a, **k):
            calls.append((name, a, k))          # 名字 / 位置参数 / 关键字参数
            return dict(ret)
        return f
    monkeypatch.setattr(wr, "add_target", mk("add_target", {"ok": True}))
    monkeypatch.setattr(wr, "remove_target", mk("remove_target", {"ok": True}))
    monkeypatch.setattr(wr, "remove_rotation", mk("remove_rotation", {"ok": True, "code": "x"}))
    monkeypatch.setattr(wr, "scan_once", mk("scan_once", {"ok": True, "n": 0}))
    monkeypatch.setattr(wr, "llm_review", mk("llm_review", {"ok": True}))


def test_write_endpoints_reject_anonymous(monkeypatch):
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    calls = []
    _stub(monkeypatch, calls)
    c = _client(auth=False)
    for method, url, _fn in CASES:
        r = c.request(method, url)
        assert r.status_code == 401, f"{method} {url} 匿名访问应 401，实际 {r.status_code}"
    assert calls == [], "匿名请求不得进入处理函数"


def test_write_endpoints_accept_logged_in(monkeypatch):
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    from app.routers import amreview
    calls = []
    _stub(monkeypatch, calls)
    # amreview digest：预置当日缓存 ⇒ 处理函数走缓存分支，不碰 LLM
    day = str(amreview._today())[:10]
    amreview._DIGEST_CACHE[day] = (time.time(), "缓存解读")
    c = _client(auth=True)
    r = c.post("/api/market/watch-radar/targets", params={"code": "000725", "name": "甲"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert calls[-1][0] == "add_target" and calls[-1][1] == ("000725", "甲")
    assert c.delete("/api/market/watch-radar/targets/000725").status_code == 200
    assert c.delete("/api/market/watch-radar/rotation/000725").status_code == 200
    assert calls[-1][0] == "remove_rotation" and calls[-1][1] == ("000725",)
    r = c.post("/api/market/watch-radar/scan", params={"push": "false"})
    assert r.status_code == 200 and calls[-1][0] == "scan_once" and calls[-1][2] == {"push": False}
    r = c.post("/api/market/watch-radar/llm-review", params={"code": "000725"})
    assert r.status_code == 200 and calls[-1][0] == "llm_review" and calls[-1][1][0] == "000725"
    r = c.post("/api/market/amreview/digest")
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["cached"] is True
    assert [x[0] for x in calls] == ["add_target", "remove_target", "remove_rotation",
                                     "scan_once", "llm_review"]


def test_machine_callbacks_still_require_shared_secret():
    """匿名 ≠ 无保护：回调类接口靠共享密钥，没带 token 一律 403（不透露细节）。"""
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    c = _client(auth=False)
    r = c.post("/api/market/lidaxiao/comments/push", json={})
    assert r.status_code == 403 and r.json()["detail"] == "invalid token"
    r = c.post("/api/market/lidaxiao/push", json={})
    assert r.status_code == 403
    r = c.post("/api/system/batch-done", json={})
    assert r.status_code == 403
