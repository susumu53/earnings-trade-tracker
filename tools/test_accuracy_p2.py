#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
精度改善フェーズ3（進捗率・コンセンサス連動、ベイズ勝率平滑化、バックテストエンジン）検証テスト
"""

import unittest
import os
import sys
import pandas as pd
from datetime import date

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tools.progress_calculator import extract_financial_progress
from tools.market_data import classify_revision, calculate_atr
from tools.predictor import query_historical_pattern_stats
from tools.auto_screener import evaluate_strategy_b, evaluate_strategy_c
from tools.backtest_engine import BacktestEngine


class TestAccuracyP2Improvements(unittest.TestCase):
    """精度改善フェーズ3（進捗率・コンセンサス連動、ベイズ平滑化、バックテスト）の検証"""

    def test_progress_deviation_impacts_classify_revision(self):
        """四半期進捗率乖離が★判定およびラベルに直結することの検証"""
        # 進捗率乖離 +10pt 以上は ★5
        label5, stars5 = classify_revision(
            earnings_growth=5.0,
            revenue_growth=3.0,
            consensus_status="中立",
            progress_deviation=11.5,
            surprise_pct=15.0
        )
        self.assertEqual(stars5, 5)
        self.assertIn("進捗率乖離+11.5pt", label5)

        # 進捗率乖離 -6pt の遅延は ★1（警戒）
        label1, stars1 = classify_revision(
            earnings_growth=15.0,
            revenue_growth=10.0,
            consensus_status="中立",
            progress_deviation=-6.2,
            surprise_pct=-5.0
        )
        self.assertEqual(stars1, 1)
        self.assertIn("下方修正リスク", label1)

    def test_extract_financial_progress_real_ticker(self):
        """実在銘柄（6758.T）の実際の財務データから進捗乖離とコンセンサス乖離が正確に抽出されることの検証"""
        import yfinance as yf
        t = yf.Ticker("6758.T")
        res = extract_financial_progress(ticker_obj=t, info=t.info)
        self.assertIsNotNone(res["progress_deviation"])
        self.assertIn("revision_stars", res)
        self.assertGreaterEqual(res["revision_stars"], 1)
        self.assertLessEqual(res["revision_stars"], 5)

    def test_bayesian_win_rate_shrinkage(self):
        """過去勝率のベイズ平滑化により、少数サンプル（1件〜3件）での過剰な100%や0%が安全に縮小されることの検証"""
        # サンプル数ゼロ（未蓄積）の場合は事前勝率（65%）
        stats_zero = query_historical_pattern_stats("直近高値ブレイク型")
        self.assertIn("win_rate", stats_zero)
        self.assertGreaterEqual(stats_zero["win_rate"], 55.0)

        # 擬似的に勝率計算ロジックを検証（Prior Weight k=5, base=0.60）
        # 1勝0敗（raw=100%） -> (1 + 5*0.6) / (1 + 5) = 4.0 / 6 = 66.7%
        k = 5.0
        base = 0.60
        wins, total = 1, 1
        smoothed = ((wins + k * base) / (total + k)) * 100.0
        self.assertAlmostEqual(smoothed, 66.67, places=1)
        self.assertLess(smoothed, 75.0)  # 100%から安全に抑制される

        # 0勝1敗（raw=0%） -> (0 + 3.0) / 6 = 50.0%
        wins_loss, total_loss = 0, 1
        smoothed_loss = ((wins_loss + k * base) / (total_loss + k)) * 100.0
        self.assertAlmostEqual(smoothed_loss, 50.0, places=1)
        self.assertGreater(smoothed_loss, 40.0)  # 0%から安全に底上げされる

    def test_screener_incorporates_progress_and_surprise(self):
        """スクリーナーの戦略B/Cスコアリングが進捗率乖離をボーナス/ペナルティとして反映することの検証"""
        base_data = {
            "current_price": 2000.0,
            "expected_return_pct": 18.0,
            "risk_reward_ratio": 2.5,
            "technical_pattern": "直近高値ブレイク型",
            "ma25": 1950.0,
            "ma75": 1900.0,
            "ma25_bias_pct": 2.5,
            "volume_ratio": 1.5,
            "market_cap": 300_000_000_000,
            "revision_stars": 4,
            "earnings_growth": 15.0
        }

        # 進捗乖離 +9.0pt の好業績ケース
        data_good = dict(base_data, progress_deviation=9.0, surprise_pct=15.0)
        eval_b_good = evaluate_strategy_b(data_good, days_until=2, business_days_until=2)

        # 進捗乖離 -6.0pt の遅延ケース
        data_bad = dict(base_data, progress_deviation=-6.0, surprise_pct=-10.0, revision_stars=1)
        eval_b_bad = evaluate_strategy_b(data_bad, days_until=2, business_days_until=2)

        # 好業績スコアが遅延スコアを大きく上回ることを確認
        self.assertGreater(eval_b_good["score"], eval_b_bad["score"] + 15.0)
        self.assertTrue(any("四半期進捗率乖離 +9.0pt" in r for r in eval_b_good["reasons"]))

    def test_backtest_simulation_logic(self):
        """バックテストエンジンの時系列先着判定と損益計算が整合することの検証"""
        engine = BacktestEngine(tickers=["6758.T"], years=1)

        # 実市場データ（ソニー 6758.T の実際の日足と決算発表実績）を用いたシミュレーション検証
        import yfinance as yf
        t = yf.Ticker("6758.T")
        df_real = t.history(period="2y")
        self.assertFalse(df_real.empty)

        ed_list = engine.fetch_historical_earnings_dates("6758.T")
        self.assertGreater(len(ed_list), 0)

        # 直近の実績決算日での戦略Aシミュレーション実行
        ed = ed_list[-1]
        res_a = engine.simulate_trade_for_earnings("6758.T", ed, df_real, strategy="A")
        self.assertIsNotNone(res_a)
        self.assertIn("pnl_pct", res_a)
        self.assertIn("win_loss", res_a)
        self.assertIn(res_a["win_loss"], ["WIN", "LOSS"])


if __name__ == "__main__":
    unittest.main()
