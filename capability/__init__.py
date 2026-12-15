# -*- coding: utf-8 -*-
"""capability/ — 自建能力模块（E4「能力沉淀」的分母右半边）。

准入三条（见 scripts/verify_all.py 的 e4() docstring，逐个列名、不许 glob）：
  1. 手写（非生成物）
  2. 单一职责、承载 PURPOSE 第 ③ 层业务
  3. 有调用方（E5 已核）

当前成员：
  lottery_harness.py — 抽奖 e2e 回归公共底座（断言/密文 HTTP/WS 等帧/独立服务拉起）
"""
