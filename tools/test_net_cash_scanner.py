#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
東証全銘柄 実質ネットキャッシュ株スキャナー 単体検証テスト (test_net_cash_scanner.py)
"""

import os
import sys
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tools.universe import get_all_tse_stocks
from tools.net_cash_scanner import (
    is_excluded_financial_company,
    evaluate_net_cash_metrics,
    export_net_cash_outputs,
    export_net_cash_charts,
)


class TestNetCashScanner(unittest.TestCase):

    def test_1_universe_includes_alphanumeric_and_excludes_pro_market(self):
        """JPX内国普通株式（プライム・スタンダード・グロース）に英数字コードが含まれ、PRO Market等が除外されること"""
        stocks = get_all_tse_stocks(force_refresh=True)
        self.assertGreater(len(stocks), 3500)
        codes = {s["code"] for s in stocks}
        self.assertIn("296A", codes)  # 英数字の上場普通株式
        for s in stocks:
            self.assertNotIn("PRO Market", s["market"])
            self.assertNotIn("ETF", s["market"])

    def test_2_financial_sector_exclusion(self):
        """銀行・証券・保険・その他金融およびYahoo側Financial Servicesが確実に除外されること"""
        self.assertTrue(is_excluded_financial_company("銀行業"))
        self.assertTrue(is_excluded_financial_company("証券、商品先物取引業"))
        self.assertTrue(is_excluded_financial_company("保険業"))
        self.assertTrue(is_excluded_financial_company("その他金融業"))
        self.assertTrue(is_excluded_financial_company("情報・通信業", yf_sector="Financial Services"))
        self.assertFalse(is_excluded_financial_company("卸売業", yf_sector="Industrials"))

    def test_3_net_cash_calculation_and_currency_safety(self):
        """(現預金 - 有利子負債) >= 時価総額 の比率・超過額・無借金・黒字判定が正確であること"""
        fx = {"JPY": 1.0, "USD": 150.0}
        meta = {"code": "9872", "name": "北恵", "market": "スタンダード（内国株式）", "sector": "卸売業"}
        info = {
            "currency": "JPY",
            "financialCurrency": "JPY",
            "currentPrice": 840.0,
            "marketCap": 8_000_000_000,   # 80億円
            "totalCash": 10_800_000_000,  # 108億円
            "totalDebt": 0,               # 無借金
            "enterpriseValue": -2_800_000_000,
            "priceToBook": 0.65,
            "trailingPE": 11.2,
            "dividendRate": 28.0,
            "operatingMargins": 0.025,
            "returnOnEquity": 0.06,
        }
        rec = evaluate_net_cash_metrics(meta, info, fx)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["market"], "スタンダード")
        self.assertEqual(rec["market_cap_oku"], 80.0)
        self.assertEqual(rec["net_cash_oku"], 108.0)
        self.assertEqual(rec["excess_cash_oku"], 28.0)
        self.assertAlmostEqual(rec["net_cash_ratio"], 1.35, places=2)
        self.assertTrue(rec["is_debt_free"])
        self.assertTrue(rec["is_profitable"])
        self.assertAlmostEqual(rec["dividend_yield_pct"], 3.33, places=2)

    def test_4_net_cash_chart_precache_export(self):
        """実質ネットキャッシュ銘柄の6ヶ月日足データが6要素タプル配列でキャッシュ出力されること"""
        import json
        chart_path = export_net_cash_charts([{"code": "7034"}, {"code": "9872"}])
        self.assertTrue(os.path.exists(chart_path))
        with open(chart_path, "r", encoding="utf-8") as f:
            c_map = json.load(f)
        self.assertIn("7034", c_map)
        self.assertGreater(len(c_map["7034"]), 60)
        first_bar = c_map["7034"][0]
        self.assertEqual(len(first_bar), 6)  # [date, open, high, low, close, volume]


if __name__ == "__main__":
    unittest.main()
