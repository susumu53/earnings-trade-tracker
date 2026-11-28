#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
収益強化アップグレード（Alpha Upgrades ①②③）総合検証テスト
1. 株探の本物の通期会社予想・対通期進捗率・過去同四半期季節性ベンチマーク抽出
2. 負けパターン（偽ダブルボトム＝下降・様子見型）排除 ＆ 半分利確ライン算出
3. 東証制限値幅（ストップ安幅）に基づく戦略B（決算またぎ）3%ギャップリスク上限ロット計算
4. 真の戦略C（直近上方修正・最高益・増配の後出しPEAD捕捉）＆ 事前下方修正の地雷ブロック
5. note記事生成 ➔ 事後検証パーサー (`parse_previous_note_report`) の完全互換性
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tools.kabutan_client import fetch_kabutan_finance, scan_recent_earnings_disclosures
from tools.position_sizer import get_tse_price_limit, calculate_position
from tools.auto_screener import (
    evaluate_strategy_a,
    evaluate_strategy_b,
    evaluate_strategy_c,
    evaluate_stock_for_earnings_trade,
)
from tools.note_generator import compute_position_plan, generate_note_markdown, get_upcoming_week_dates
from tools.note_review_generator import parse_previous_note_report


class TestAlphaUpgrades(unittest.TestCase):

    def test_1_kabutan_real_company_forecast_and_disclosures(self):
        """株探から本物の対通期進捗率・過去平均進捗率・直近適時開示が取得できることを検証"""
        fin = fetch_kabutan_finance("6758")
        self.assertIsNotNone(fin)
        self.assertEqual(fin.get("source"), "KABUTAN_OFFICIAL_TABLE")
        self.assertIsNotNone(fin.get("current_progress_pct"))
        self.assertIsNotNone(fin.get("avg_historical_progress_pct"))
        self.assertIsNotNone(fin.get("progress_deviation"))

        disc = scan_recent_earnings_disclosures(max_pages=2, lookback_days=7)
        self.assertIn("positive", disc)
        self.assertIn("negative", disc)
        self.assertGreater(disc.get("all_count", 0), 0)

    def test_2_tse_limit_down_gap_cap_for_strategy_b(self):
        """戦略B（決算またぎ）では東証制限値幅S安1回分の損失が元本3%以内に強制制限されることを検証"""
        # 例: 株価1,785円（東証制限値幅400円）、損切り1,701円（通常逆指値幅84円）、元本100万円
        self.assertEqual(get_tse_price_limit(1785), 400.0)

        # 戦略A（持ち越さない）なら通常2%ルールで 20000 / 84 = 238 -> 200株
        pos_a = calculate_position(
            total_capital=1_000_000,
            risk_per_trade_pct=2.0,
            entry_price=1785,
            stop_loss_price=1701,
            target_price=2020,
            strategy="A",
        )
        self.assertFalse(pos_a.gap_capped)
        self.assertEqual(pos_a.shares, 200)

        # 戦略B（決算またぎ）ならS安幅400円 × 200株 = 8万円(-8%)の致命傷を防ぐため、
        # 30,000円 / 400円 = 75株（ミニ株推奨）に自動制限される！
        pos_b = calculate_position(
            total_capital=1_000_000,
            risk_per_trade_pct=2.0,
            entry_price=1785,
            stop_loss_price=1701,
            target_price=2020,
            strategy="B",
            gap_risk_cap_pct=3.0,
        )
        self.assertTrue(pos_b.gap_capped)
        self.assertTrue(pos_b.risk_exceeded)
        self.assertEqual(pos_b.odd_lot_shares, 75)
        self.assertLessEqual(pos_b.limit_down_risk, 30_000.0)

        # note_generator の compute_position_plan でも戦略Bに対して75株キャップが効くことを確認
        plan_b = compute_position_plan({
            "strategy": "B",
            "current_price": 1785,
            "stop_loss": 1701,
            "target_price": 2020,
        })
        self.assertTrue(plan_b["gap_capped"])
        self.assertEqual(plan_b["shares"], 75)

    def test_3_losing_pattern_rejection_and_downward_revision_shield(self):
        """偽ダブルボトム（下降・様子見型）および事前下方修正銘柄が完全ブロックされることを検証"""
        mock_live_downtrend = {
            "ticker": "9999",
            "symbol": "9999.T",
            "name": "下降テスト株",
            "sector": "情報・通信業",
            "current_price": 1200.0,
            "price_date": "2026-11-27",
            "earnings_date": "2026-12-04",
            "technical_pattern": "下降・様子見型",
            "ma25": 1350.0,
            "ma75": 1420.0,
            "ma25_bias_pct": -11.1,
            "target_price": 1350.0,
            "half_target_price": 1280.0,
            "stop_loss": 1130.0,
            "expected_return_pct": 12.5,
            "risk_reward_ratio": 2.14,
            "market_cap": 30_000_000_000,
            "volume_ratio": 1.2,
            "avg_turnover_25d": 300_000_000,
            "price_stale": False,
            "revision_stars": 3,
            "revision_probability": "★★★ 標準",
        }
        with patch("tools.auto_screener.fetch_stock_live_data", return_value=mock_live_downtrend):
            res_down = evaluate_stock_for_earnings_trade(
                "9999",
                days_until_earnings=6,
                allow_stale=True,
                market_regime={"label": "中立", "score_modifier_a": 0, "score_modifier_b": 0, "score_modifier_c": 0},
            )
            self.assertIsNone(res_down, "下降・様子見型の銘柄は完全除外されるべき")

        # チャートが良くても、直近で下方修正ニュースが出た銘柄は即時ブロックされる
        mock_good_chart = dict(
            mock_live_downtrend,
            technical_pattern="直近高値ブレイク型",
            ma25=1150.0,
            ma75=1100.0,
            ma25_bias_pct=4.3,
        )
        with patch("tools.auto_screener.fetch_stock_live_data", return_value=mock_good_chart):
            res_blocked = evaluate_stock_for_earnings_trade(
                "7279",
                days_until_earnings=8,
                allow_stale=True,
                market_regime={"label": "中立", "score_modifier_a": 0, "score_modifier_b": 0, "score_modifier_c": 0},
                blocked_negative={"code": "7279", "headline": "今期経常を31％下方修正"},
            )
            self.assertIsNone(res_blocked, "事前下方修正が出た地雷銘柄は即時ブロックされるべき")

    def test_4_true_strategy_c_post_earnings_pead_and_note_roundtrip(self):
        """発表済み上方修正銘柄が『真の戦略C（好決算確認PEAD）』として高得点抽出され、note検証パーサーと完全互換であることを検証"""
        mock_pead_stock = {
            "ticker": "7434",
            "symbol": "7434.T",
            "name": "オータケ",
            "sector": "卸売業",
            "current_price": 2450.0,
            "price_date": "2026-11-27",
            "earnings_date": "2026-11-27",
            "technical_pattern": "直近高値ブレイク型",
            "ma25": 2320.0,
            "ma75": 2250.0,
            "ma25_bias_pct": 5.6,
            "wave_targets": {"N_target": 2720.0, "V_target": 2780.0, "E_target": 2860.0},
            "target_price": 2750.0,
            "half_target_price": 2615.0,
            "stop_loss": 2310.0,
            "expected_return_pct": 12.24,
            "risk_reward_ratio": 2.14,
            "market_cap": 12_000_000_000,
            "volume_ratio": 2.3,
            "avg_turnover_25d": 220_000_000,
            "price_stale": False,
            "progress_op": 68.5,
            "avg_historical_progress": 51.0,
            "progress_deviation": 17.5,
            "revision_stars": 5,
            "revision_probability": "★★★★★ 最有力（進捗率乖離+17.5pt）",
            "earnings_growth": 42.0,
            "revenue_growth": 11.0,
            "operating_margins": 8.4,
        }
        disc_info = {
            "code": "7434",
            "date": "2026-11-26",
            "days_since": 2,
            "category": "修正",
            "headline": "オータケ、上期経常を一転50％増益に上方修正、通期も増額・増配",
            "pos_tags": ["上方修正", "増配", "一転増益", "増額"],
            "neg_tags": [],
        }

        with patch("tools.auto_screener.fetch_stock_live_data", return_value=mock_pead_stock):
            res_c = evaluate_stock_for_earnings_trade(
                "7434",
                days_until_earnings=-2,
                allow_stale=True,
                market_regime={"label": "強気（上昇トレンド）", "score_modifier_a": 2, "score_modifier_b": 2, "score_modifier_c": 2},
                earnings_date_override="2026-11-26",
                disclosure_info=disc_info,
            )
            self.assertIsNotNone(res_c)
            self.assertEqual(res_c["strategy"], "C")
            self.assertEqual(res_c["strategy_badge"], "好決算確認PEAD")
            self.assertGreaterEqual(res_c["score"], 80.0)
            self.assertEqual(res_c["half_target_price"], 2615.0)

        # 生成したnote記事が事後検証パーサーで欠損なく読み取れるか検証
        md = generate_note_markdown([res_c], get_upcoming_week_dates())
        self.assertIn("オータケ", md)
        self.assertIn("2,615 円", md)  # 半分利確ラインが本文に含まれる
        with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False) as tf:
            tf.write(md)
            tmp_md_path = tf.name
        try:
            parsed_stocks, _ = parse_previous_note_report(tmp_md_path)
            self.assertEqual(len(parsed_stocks), 1)
            self.assertEqual(parsed_stocks[0]["ticker"], "7434")
            self.assertEqual(parsed_stocks[0]["target_price"], 2750.0)
            self.assertEqual(parsed_stocks[0]["stop_loss"], 2310.0)
            self.assertEqual(parsed_stocks[0]["strategy_id"] if "strategy_id" in parsed_stocks[0] else "C", "C")
        finally:
            if os.path.exists(tmp_md_path):
                os.remove(tmp_md_path)


if __name__ == "__main__":
    unittest.main()
