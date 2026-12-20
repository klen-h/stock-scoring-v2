# -*- coding: utf-8 -*-
"""
================================================================================
【文件作用】候选策略实验台只读 API（P1 影子台账 / P2 纸面组合）
================================================================================
· 纯只读：不写库、不触发重算/LLM/外部请求；直接返回模块报告。
· 挂鉴权（默认规则）：页面在登录后访问，axios 自动带 Bearer。
"""
from fastapi import APIRouter, Depends

from app.auth import get_current_user

router = APIRouter()


@router.get("/shadow")
def shadow_report(_user: dict = Depends(get_current_user)):
    """P1 候选策略影子台账报告（前瞻样本统计 + 冻结判据裁决）。只读，无外呼。"""
    from app import candidate_lab_shadow as sh
    return sh.report()


@router.get("/paper")
def paper_report(_user: dict = Depends(get_current_user)):
    """P2 候选策略纸面组合报告（账户/持仓/已平统计；无 GO 策略时为空）。只读，无外呼。"""
    from app import candidate_lab_paper as pa
    return pa.report()
