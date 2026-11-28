#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
精度改善（P0 & P1）包括検証テスト (test_accuracy_p0.py)
"""

import sys
import os
import unittest
from datetime import datetime, date, timedelta
import pandas as pd

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.calendar_util import (
    is_tse_trading_day,
    get_latest_closed_tse_session,
    is_price_date_fresh,
    get_previous_tse_trading_day,
    get_next_tse_trading_day
)
from tools.market_data import get_market_regime
from tools.tracker import simulate_strategy_execution, evaluate_and_record_result
from tools.db import (
    init_db, add_prediction, add_or_update_result,
    get_all_records, get_prediction_by_id, get_connection
)
from tools.auto_screener import evaluate_strategy_a, evaluate_strategy_b, evaluate_stock_for_earnings_trade


class TestAccuracyP0AndP1(unittest.TestCase):

    def setUp(self):
        init_db()

    def test_01_calendar_freshness_logic(self):
        """P0-1: 東証営業日と株価鮮度判定の検証"""
        latest_closed = get_latest_closed_tse_session()
        self.assertIsInstance(latest_closed, date)
        self.assertTrue(is_tse_trading_day(latest_closed))

        # 最新の確定営業日なら鮮度OK
        self.assertTrue(is_price_date_fresh(latest_closed.strftime("%Y-%m-%d")))

        # 30日前の古い日付なら鮮度NG
        old_date = (latest_closed - timedelta(days=30)).strftime("%Y-%m-%d")
        self.assertFalse(is_price_date_fresh(old_date))

        # 空文字やフォーマット不正は鮮度NG
        self.assertFalse(is_price_date_fresh(""))
        self.assertFalse(is_price_date_fresh("invalid-date"))

    def test_02_simulation_strategy_a_time_exit(self):
        """P0-3: 戦略Aが決算前日に確実にタイムアウト手仕舞いし、翌日Openでエントリーすることの検証"""
        # モック日足データ作成: 2026-10-19(月)〜2026-10-23(金)
        # pick_date: 2026-10-16(金) -> エントリー日: 2026-10-19(月) Open
        # earnings_date: 2026-10-23(金) -> 戦略Aのウィンドウ: 10-19〜10-22(木)引け
        dates = ["2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23"]
        df = pd.DataFrame({
            "Open":   [1000.0, 1010.0, 1020.0, 1030.0, 1150.0],  # 10-23に急騰しても戦略Aは持っていない
            "High":   [1020.0, 1025.0, 1035.0, 1045.0, 1200.0],
            "Low":    [ 990.0, 1005.0, 1015.0, 1025.0, 1140.0],
            "Close":  [1015.0, 1020.0, 1030.0, 1040.0, 1180.0],
            "Volume": [10000, 12000, 11000, 15000, 50000]
        }, index=dates)

        res = simulate_strategy_execution(
            ticker="9999",
            pick_date="2026-10-16",
            earnings_date="2026-10-23",
            target_price=1100.0,  # 期間中は未到達
            stop_loss=950.0,      # 期間中は未到達
            strategy="A",
            current_price=995.0,
            daily_df=df
        )

        # エントリーは翌営業日 10-19 の寄付値 1000.0円
        self.assertEqual(res["entry_date"], "2026-10-19")
        self.assertEqual(res["entry_price"], 1000.0)

        # 戦略Aの手仕舞いは決算前日 10-22 の引け 1040.0円（10-23の決算日には持ち越さない）
        self.assertEqual(res["exit_date"], "2026-10-22")
        self.assertEqual(res["exit_price"], 1040.0)
        self.assertEqual(res["exit_reason"], "TIME")
        self.assertEqual(res["win_loss"], "WIN")  # +4.0%
        self.assertAlmostEqual(res["actual_return_pct"], 4.0, places=1)

    def test_03_simulation_first_touch_and_ambiguous_stop(self):
        """P0-4: 目標・損切りの先着判定および同日両接触の保守的損切り判定の検証"""
        dates = ["2026-10-19", "2026-10-20"]
        
        # ケースA: 1日目に目標到達（TARGET利確）
        df_target = pd.DataFrame({
            "Open":   [1000.0, 1050.0],
            "High":   [1110.0, 1060.0], # 目標1100円に1日目で到達
            "Low":    [ 990.0, 1040.0],
            "Close":  [1080.0, 1055.0],
            "Volume": [10000, 8000]
        }, index=dates)

        res_t = simulate_strategy_execution(
            ticker="9999",
            pick_date="2026-10-16",
            earnings_date="2026-10-23",
            target_price=1100.0,
            stop_loss=950.0,
            strategy="A",
            daily_df=df_target
        )
        self.assertEqual(res_t["exit_reason"], "TARGET")
        self.assertEqual(res_t["exit_price"], 1100.0)
        self.assertEqual(res_t["win_loss"], "WIN")

        # ケースB: 1日目に目標1100円と損切り950円の両方に接触（STOP_AMBIGUOUS）
        df_ambiguous = pd.DataFrame({
            "Open":   [1000.0, 1050.0],
            "High":   [1120.0, 1060.0], # 目標到達
            "Low":    [ 940.0, 1040.0], # 損切り到達
            "Close":  [1080.0, 1055.0],
            "Volume": [10000, 8000]
        }, index=dates)

        res_amb = simulate_strategy_execution(
            ticker="9999",
            pick_date="2026-10-16",
            earnings_date="2026-10-23",
            target_price=1100.0,
            stop_loss=950.0,
            strategy="A",
            daily_df=df_ambiguous
        )
        self.assertEqual(res_amb["exit_reason"], "STOP_AMBIGUOUS")
        self.assertEqual(res_amb["exit_price"], 950.0)
        self.assertEqual(res_amb["win_loss"], "LOSS")

    def test_04_db_strategy_and_simulation_persistence(self):
        """DBマイグレーションと新カラム（strategy, entry/exit情報）の永続化検証"""
        pred_id = add_prediction({
            "season_id": "TEST_P0",
            "ticker": "7777",
            "name": "テスト銘柄",
            "sector": "情報通信",
            "pick_date": "2026-10-16",
            "earnings_date": "2026-10-23",
            "current_price": 2000.0,
            "target_price": 2300.0,
            "stop_loss": 1900.0,
            "expected_return_pct": 15.0,
            "risk_reward_ratio": 3.0,
            "technical_pattern": "直近高値ブレイク型",
            "strategy": "B"
        })
        self.assertGreater(pred_id, 0)

        # 予測取得で strategy が反映されていること
        pred = get_prediction_by_id(pred_id)
        self.assertEqual(pred["strategy"], "B")

        # 結果を記録
        res_data = {
            "prediction_id": pred_id,
            "earnings_actual_date": "2026-10-23",
            "post_open_price": 2200.0,
            "week_high_price": 2300.0,
            "week_low_price": 1980.0,
            "week_close_price": 2250.0,
            "max_gain_pct": 15.0,
            "actual_return_pct": 12.5,
            "target_hit": 1,
            "stop_hit": 0,
            "strategy": "B",
            "entry_date": "2026-10-19",
            "entry_price": 2010.0,
            "exit_date": "2026-10-23",
            "exit_price": 2300.0,
            "exit_reason": "TARGET"
        }
        res_id = add_or_update_result(res_data)
        self.assertGreater(res_id, 0)

        # レコード取得で新カラムが結合されていること
        records = get_all_records("TEST_P0")
        target_rec = next((r for r in records if r["pred_id"] == pred_id), None)
        self.assertIsNotNone(target_rec)
        self.assertEqual(target_rec["strategy"], "B")
        self.assertEqual(target_rec["result_strategy"], "B")
        self.assertEqual(target_rec["exit_reason"], "TARGET")
        self.assertEqual(target_rec["entry_price"], 2010.0)

    def test_05_market_regime_and_liquidity_filter(self):
        """P1: 地合い判定構造と流動性フィルター（25日売買代金）の検証"""
        regime = get_market_regime()
        self.assertIn("status", regime)
        self.assertIn("score_modifier_a", regime)
        self.assertIn("score_modifier_b", regime)
        self.assertIn("strategy_b_allowed", regime)

        # 薄商い銘柄（売買代金2000万円 < 5000万円）の除外テスト
        sample_data = {
            "ticker": "1111",
            "name": "薄商い株",
            "sector": "小売業",
            "current_price": 500.0,
            "target_price": 600.0,
            "stop_loss": 470.0,
            "expected_return_pct": 20.0,
            "risk_reward_ratio": 3.3,
            "technical_pattern": "直近高値ブレイク型",
            "ma25": 480.0,
            "ma75": 460.0,
            "ma25_bias_pct": 4.1,
            "volume_ratio": 1.2,
            "avg_turnover_25d": 20_000_000,  # 2000万円（極小）
            "earnings_date": "2026-10-28"
        }
        
        # 内部評価で足切りされること
        from tools.market_data import _save_market_cache
        _save_market_cache("1111", sample_data)
        
        eval_res = evaluate_stock_for_earnings_trade("1111", 10, allow_stale=True)
        self.assertIsNone(eval_res, "売買代金5000万円未満の銘柄は流動性不足で除外されるべき")


if __name__ == "__main__":
    unittest.main()
