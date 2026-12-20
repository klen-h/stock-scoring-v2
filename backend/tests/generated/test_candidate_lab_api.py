# -*- coding: utf-8 -*-
"""候选策略实验台只读 API 冒烟：真实路由函数经 ASGI 走一遍 HTTP（不是 import 调用）。

· 鉴权：不带 token ⇒ 401；覆盖鉴权后两个 GET 均 200；
· 序列化：返回体必须能被 `json.dumps`（报告里混进 set/datetime 会让接口 500，而 build/单测都发现不了）；
· 契约：`shadow` 带 health/go/strategies，`paper` 带 p1_ok/go/accounts。
"""
import json

import pytest

from app.routers import candidate_lab as api
from app.database import db

fastapi_testclient = pytest.importorskip("fastapi.testclient")


def _client(auth: bool):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(api.router, prefix="/api/candidate-lab")
    if auth:
        app.dependency_overrides[api.get_current_user] = lambda: {"user_id": 1, "username": "t"}
    return TestClient(app)


def test_candidate_lab_api_requires_auth():
    c = _client(auth=False)
    assert c.get("/api/candidate-lab/shadow").status_code == 401
    assert c.get("/api/candidate-lab/paper").status_code == 401


def test_candidate_lab_api_reports_are_json_serializable():
    kit = pytest.importorskip("lab_testkit")
    assert not getattr(db, "is_postgres", False), "测试禁止连 PostgreSQL（生产库）"
    kit.ensure_tables()
    kit.cleanup()
    try:
        c = _client(auth=True)
        r1 = c.get("/api/candidate-lab/shadow")
        r2 = c.get("/api/candidate-lab/paper")
        assert r1.status_code == 200 and r2.status_code == 200
        s = json.loads(r1.text)
        p = json.loads(r2.text)
        assert s["ok"] is True and "health" in s and "go" in s and "strategies" in s
        assert s["health"]["status"] in ("not_started", "ok", "warn")
        assert p["ok"] is True and "p1_ok" in p and "go" in p and "accounts" in p
    finally:
        kit.cleanup()
