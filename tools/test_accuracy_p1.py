#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
精度改善フェーズ2（戦略B営業日化、非重複出来高、ATRキャップ、戦略C強化）検証テスト
"""

import sys
import os
import unittest
import pandas as pd
import numpy as np

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.auto_screener import evaluate_strategy_b, evaluate_strategy_c, evaluate_stock_for_earnings_trade
from tools.market_data import fetch_stock_live_data, _save_market_cache


class TestAccuracyPhase2(unittest.TestCase):

    def test_01_strategy_b_trading_days_timing(self):
        """戦略Bがカレンダー日ではなく東証営業日ベースで直前タイミングを高得点化することの検証"""
        base_data = {
            "current_price": 1000.0,
            "target_price": 1150.0,
            "stop_loss": 950.0,
            "expected_return_pct": 15.0,
            "risk_reward_ratio": 3.0,
            "technical_pattern": "直近高値ブレイク型",
            "ma25": 980.0,
            "ma75": 920.0,
            "ma25_bias_pct": 2.0,
            "volume_ratio": 1.5,
            "market_cap": 30_000_000_000,  # 300億円（S高急騰ゾーン）
            "revision_stars": 4,
            "earnings_growth": 25.0
        }

        # 金曜夜に火曜決算を見る場合：カレンダー4日後だが東証2営業日後
        # カレンダー判定のみだと 4日後 = 18点に下がるが、営業日判定なら 2営業日後 = 20点（好機）
        eval_res = evaluate_strategy_b(base_data, days_until=4, business_days_until=2)
        self.assertEqual(eval_res["breakdown"]["timing"], 20.0)

        # 直前1営業日前（翌日決算）なら最高点 25点
        eval_res_1d = evaluate_strategy_b(base_data, days_until=1, business_days_until=1)
        self.assertEqual(eval_res_1d["breakdown"]["timing"], 25.0)

        # 7営業日後（2週間後）なら早期仕込みのため点数が低減
        eval_res_7d = evaluate_strategy_b(base_data, days_until=11, business_days_until=7)
        self.assertEqual(eval_res_7d["breakdown"]["timing"], 3.0)

    def test_02_strategy_c_pead_scoring(self):
        """戦略Cが決算発表直後（0〜2営業日）の大商いブレイクを最高評価することの検証"""
        pead_data = {
            "current_price": 2000.0,
            "target_price": 2300.0,
            "stop_loss": 1900.0,
            "expected_return_pct": 15.0,
            "risk_reward_ratio": 3.0,
            "technical_pattern": "直近高値ブレイク型",
            "ma25": 1940.0,
            "bias25": 3.1,
            "ma25_bias_pct": 3.1,
            "volume_ratio": 2.2,  # 2.2倍の大商い（機関買い）
            "market_cap": 50_000_000_000
        }

        # 発表当日（0営業日後）かつ出来高2倍以上
        eval_c = evaluate_strategy_c(pead_data, days_until=0, business_days_until=0)
        self.assertEqual(eval_c["breakdown"]["timing"], 30.0)
        self.assertEqual(eval_c["breakdown"]["volume"], 25.0)
        self.assertEqual(eval_c["breakdown"]["technical"], 25.0)
        self.assertGreaterEqual(eval_c["score"], 85.0)

    def test_03_atr_capping_and_stop_safety(self):
        """極端な波動計算値がATR上限キャップにより現実的な目標株価に制御されることの検証"""
        # 直近30日に極端な乱高下があったモック
        sample = {
            "ticker": "8888",
            "name": "ボラティリティ株",
            "sector": "情報通信",
            "current_price": 1000.0,
            "price_date": "2026-10-16",
            "target_price": 1250.0,  # ATRキャップにより+25%近辺に抑制される
            "stop_loss": 940.0,      # 損切り幅は適正(-6.0%)
            "expected_return_pct": 25.0,
            "risk_reward_ratio": 4.16,
            "technical_pattern": "直近高値ブレイク型",
            "ma25": 970.0,
            "ma75": 900.0,
            "ma25_bias_pct": 3.1,
            "volume_ratio": 1.6,
            "avg_turnover_25d": 300_000_000,
            "atr14": 45.0,
            "atr_pct": 4.5,
            "wave_targets": {"N_target": 1150.0, "V_target": 1200.0, "E_target": 1250.0},
            "earnings_date": "2026-10-23"
        }
        _save_market_cache("8888", sample)

        evaluated = evaluate_stock_for_earnings_trade("8888", 7, allow_stale=True)
        self.assertIsNotNone(evaluated)
        self.assertLessEqual(evaluated["target_price"], 1000.0 * 1.30, "目標株価は上限キャップ内に収まること")
        self.assertGreaterEqual(evaluated["stop_loss"], 1000.0 * 0.90, "損切り幅は安全圏内に維持されること")


if __name__ == "__main__":
    unittest.main()
