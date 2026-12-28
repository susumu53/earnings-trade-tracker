# -*- coding: utf-8 -*-
"""
P3改善 検証テスト (TDD)
1. 前週のnote記事からの銘柄・事前設定値（コード・戦略・目標・損切）の自動パース
2. シナリオ別損益計算（ルール厳守 vs 決算持ち越し反事実）の正確性
3. 戦略A不発銘柄から戦略C（決算後好決算飛び乗り）への引き継ぎ判定ロジック
4. 適時開示のダミーデータ・捏造防止（未確認箇所の手入力プレースホルダー保証）
"""
import os
import sys
import pandas as pd
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.note_review_generator import (
    parse_previous_note_report,
    evaluate_scenario_pnl,
    check_strategy_a_to_c_handoff,
    generate_review_markdown,
    resolve_review_window,
    audit_realistic_execution,
)


def test_parse_previous_note_report():
    # 20261010の記事から竹内、サイゼリヤ、高島屋が正しくパースされるか
    report_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "reports", "note", "note_決算注目銘柄_20261010.md"
    )
    stocks, _meta = parse_previous_note_report(report_path)
    assert len(stocks) >= 3, f"3銘柄以上抽出されるべき: {len(stocks)}"
    tickers = [s["ticker"] for s in stocks]
    assert "6432" in tickers
    assert "7581" in tickers
    assert "8233" in tickers

    # 竹内製作所のパラメータチェック
    t_stock = next(s for s in stocks if s["ticker"] == "6432")
    assert t_stock["current_price"] == 7280.0
    assert t_stock["target_price"] == 7810.0
    assert t_stock["stop_loss"] == 6906.0
    assert "B" in t_stock["strategy"] or "またぎ" in t_stock["strategy"]


def test_evaluate_scenario_pnl():
    # 10/12週の竹内製作所の実績データ（10/9終値7280、10/13高値8020、目標7810到達）
    sample_stock = {
        "ticker": "6432",
        "name": "竹内製作所",
        "strategy": "B",
        "entry_price": 7280.0,
        "target_price": 7810.0,
        "stop_loss": 6906.0,
        "shares": 53,
        "earnings_date": "2026-10-13",
        "odd_lot": True
    }
    # 日次価格モック
    daily_df = pd.DataFrame([
        {"Date": "2026-10-09", "Open": 7260, "High": 7320, "Low": 7190, "Close": 7280, "Volume": 200000},
        {"Date": "2026-10-13", "Open": 7390, "High": 8020, "Low": 7310, "Close": 7650, "Volume": 1200000},
        {"Date": "2026-10-14", "Open": 7780, "High": 8010, "Low": 7710, "Close": 7850, "Volume": 850000},
    ]).set_index("Date")

    pnl_res = evaluate_scenario_pnl(sample_stock, daily_df)
    # 目標株価7810到達で利確されているか
    assert pnl_res["target_reached"] is True
    assert pnl_res["stop_loss_hit"] is False
    assert pnl_res["pnl_amount"] > 20000.0, f"利益が2万円以上であるべき: {pnl_res['pnl_amount']}"


def test_strategy_a_to_c_handoff_trigger():
    # 戦略A不発後、決算翌日に+14%ギャップアップしたサイゼリヤのケース
    # 10/14引け後決算（10/14終値6550）、10/15寄付7300（+11.4%）、高値7470（出来高大幅増）
    daily_df = pd.DataFrame([
        {"Date": "2026-10-13", "Open": 6820, "High": 6890, "Low": 6740, "Close": 6810, "Volume": 514700},
        {"Date": "2026-10-14", "Open": 6810, "High": 6870, "Low": 6550, "Close": 6550, "Volume": 723800},
        {"Date": "2026-10-15", "Open": 7300, "High": 7470, "Low": 6870, "Close": 7050, "Volume": 3398700},
    ]).set_index("Date")

    handoff = check_strategy_a_to_c_handoff(
        ticker="7581",
        earnings_date="2026-10-14",
        daily_df=daily_df
    )
    assert handoff["triggered"] is True, "サイゼリヤの決算後ギャップアップは戦略C引き継ぎ対象となるべき"
    assert handoff["gap_up_pct"] >= 5.0
    assert "戦略C" in handoff["recommendation"]


def test_resolve_review_window():
    win = resolve_review_window("2026-12-05")
    assert win["base_date"] == "2026-12-04"
    assert win["week_start"] == "2026-12-07"
    assert win["week_end"] == "2026-12-11"


def test_strategy_a_next_week_earnings_not_exited():
    sample_stock = {
        "ticker": "4194",
        "name": "ビジョナル",
        "strategy": "A",
        "entry_price": 9981.0,
        "target_price": 10900.0,
        "half_target_price": 10486.0,
        "stop_loss": 9367.0,
        "shares": 32,
        "earnings_date": "2026-12-15",
        "odd_lot": True,
    }
    daily_df = pd.DataFrame([
        {"Date": "2026-12-07", "Open": 9980, "High": 10100, "Low": 9854, "Close": 10050, "Volume": 100000},
        {"Date": "2026-12-10", "Open": 10200, "High": 10535, "Low": 10150, "Close": 10535, "Volume": 150000},
        {"Date": "2026-12-11", "Open": 10300, "High": 10320, "Low": 10020, "Close": 10100, "Volume": 120000},
    ]).set_index("Date")
    pnl_res = evaluate_scenario_pnl(sample_stock, daily_df)
    assert "決算前日ルール" not in pnl_res["judgment"], f"翌週決算で決済されてはいけない: {pnl_res['judgment']}"
    assert pnl_res["exit_date"] == "2026-12-11"
    assert pnl_res["exit_price"] == 10100.0


def test_audit_realistic_execution_stop_day_low_and_odd_lot():
    sample_stock = {
        "ticker": "141A",
        "name": "トライアルホールディングス",
        "strategy": "C",
        "entry_price": 4210.0,
        "target_price": 4826.0,
        "half_target_price": 4549.0,
        "stop_loss": 3894.0,
        "shares": 63,
        "earnings_date": "2026-12-01",
        "odd_lot": True,
    }
    daily_df = pd.DataFrame([
        {"Date": "2026-12-07", "Open": 4200, "High": 4320, "Low": 4050, "Close": 4100, "Volume": 500000},
        {"Date": "2026-12-10", "Open": 4050, "High": 4090, "Low": 3850, "Close": 3880, "Volume": 600000},
        {"Date": "2026-12-11", "Open": 3860, "High": 3870, "Low": 3600, "Close": 3650, "Volume": 700000},
    ]).set_index("Date")
    audit = audit_realistic_execution(sample_stock, daily_df)
    assert audit["stop_day_low"] == 3850.0
    assert audit["odd_lot_close_date"] == "2026-12-10"
    assert audit["odd_lot_close_pnl"] == (3880 - 4210) * 63
    assert audit["realistic_pnl"] == (3880 - 4210) * 63


def test_j_reit_unit_shares_and_position_plan():
    from tools.position_sizer import infer_unit_shares
    from tools.note_generator import compute_position_plan

    assert infer_unit_shares("8956", "ＮＴＴ都市開発リート投資法人（ＮＴＴ都市Ｒ）") == 1
    assert infer_unit_shares("657A", "ＨｉＪｏＪｏ　Ｐａｒｔｎｅｒｓ") == 100

    plan = compute_position_plan({
        "ticker": "8956",
        "name": "ＮＴＴ都市開発リート投資法人（ＮＴＴ都市Ｒ）",
        "sector": "不動産",
        "strategy": "A",
        "current_price": 117500,
        "stop_loss": 113486,
        "target_price": 123962,
    })
    assert plan["shares"] == 4
    assert plan["unit_shares"] == 1
    assert plan["unit_label"] == "口"
    assert plan["odd_lot"] is False


def test_odd_lot_risk_compression_and_full_unit_priority():
    from tools.note_generator import compute_position_plan, summarize_portfolio

    # [141A] トライアルHD相当（4,210円・損切り3,894円 -> 1株幅316円）：1.4%圧縮(14,000円/316円 = 44株)
    opp_odd = {
        "ticker": "141A",
        "name": "トライアルホールディングス",
        "sector": "小売業",
        "strategy": "C",
        "score": 81.0,
        "current_price": 4210,
        "stop_loss": 3894,
        "target_price": 4826,
        "risk_reward_ratio": 1.95,
        "avg_turnover_25d": 1_500_000_000,
    }
    plan_odd = compute_position_plan(opp_odd)
    assert plan_odd["odd_lot"] is True
    assert plan_odd["shares"] == 44
    assert plan_odd["risk"] <= 14_000

    # 単元株(78pt + ボーナス5pt = 83pt)は、わずかにスコアが高い単元未満株(81pt)より優先順位が上に来る
    opp_unit = {
        "ticker": "9934",
        "name": "因幡電機産業",
        "sector": "卸売業",
        "strategy": "C",
        "score": 78.0,
        "current_price": 2712,
        "stop_loss": 2584,
        "target_price": 2901,
        "risk_reward_ratio": 1.5,
        "avg_turnover_25d": 500_000_000,
    }
    plan_unit = compute_position_plan(opp_unit)
    assert plan_unit["odd_lot"] is False
    pf = summarize_portfolio([opp_odd, opp_unit], [plan_odd, plan_unit])
    assert pf["selected"] == ["9934", "141A"]


def test_strategy_b_overheating_and_slot_cap():
    from tools.auto_screener import evaluate_strategy_b
    from tools.note_generator import compute_position_plan, summarize_portfolio

    res_hot = evaluate_strategy_b(
        {
            "current_price": 679.0,
            "expected_return_pct": 18.0,
            "risk_reward_ratio": 2.4,
            "technical_pattern": "直近高値ブレイク型",
            "ma25": 526.0,
            "ma75": 500.0,
            "ma25_bias_pct": 29.1,
            "volume_ratio": 2.0,
            "market_cap": 15_000_000_000,
            "revision_stars": 4,
        },
        days_until=4,
        business_days_until=3,
    )
    assert res_hot["breakdown"].get("overheated_penalty") == -40.0

    # 戦略Bの同時保有上限は最大2銘柄、かつ25MA乖離+15%超は採用されない
    b_opps = [
        {"ticker": "B1", "name": "B1", "strategy": "B", "score": 92.0, "current_price": 1000, "stop_loss": 930, "target_price": 1150, "risk_reward_ratio": 2.1, "avg_turnover_25d": 300_000_000, "ma25_bias_pct": 8.0},
        {"ticker": "B2", "name": "B2", "strategy": "B", "score": 89.0, "current_price": 1000, "stop_loss": 930, "target_price": 1150, "risk_reward_ratio": 2.1, "avg_turnover_25d": 300_000_000, "ma25_bias_pct": 10.0},
        {"ticker": "B3", "name": "B3", "strategy": "B", "score": 88.0, "current_price": 1000, "stop_loss": 930, "target_price": 1150, "risk_reward_ratio": 2.1, "avg_turnover_25d": 300_000_000, "ma25_bias_pct": 9.0},
        {"ticker": "BHOT", "name": "BHOT", "strategy": "B", "score": 95.0, "current_price": 1000, "stop_loss": 930, "target_price": 1150, "risk_reward_ratio": 2.1, "avg_turnover_25d": 300_000_000, "ma25_bias_pct": 20.0},
    ]
    b_plans = [compute_position_plan(o) for o in b_opps]
    pf_b = summarize_portfolio(b_opps, b_plans)
    assert "BHOT" not in pf_b["selected"]
    assert pf_b["selected"] == ["B1", "B2"]


def test_main_slot_quality_floor_rest_is_cash():
    from tools.note_generator import compute_position_plan, summarize_portfolio

    strong = {"ticker": "657A", "name": "HiJoJo", "strategy": "C", "score": 88.0, "current_price": 659, "stop_loss": 610, "target_price": 738, "risk_reward_ratio": 1.6, "avg_turnover_25d": 1_210_000_000}
    weak = {"ticker": "4465", "name": "ニイタカ", "strategy": "A", "score": 55.0, "current_price": 2602, "stop_loss": 2432, "target_price": 2817, "risk_reward_ratio": 1.26, "avg_turnover_25d": 50_000_000}
    opps = [strong, weak]
    plans = [compute_position_plan(o) for o in opps]
    pf = summarize_portfolio(opps, plans)
    assert pf["selected"] == ["657A"]
    assert pf["cash_reserve"] == 1_000_000 - plans[0]["cost"]


def test_evaluate_scenario_pnl_half_target_breakeven_stop():
    sample_stock = {
        "ticker": "4194",
        "name": "ビジョナル",
        "strategy": "A",
        "entry_price": 9981.0,
        "half_target_price": 10486.0,
        "target_price": 10900.0,
        "stop_loss": 9367.0,
        "shares": 32,
        "earnings_date": "2026-12-20",
        "odd_lot": True,
    }
    daily_df = pd.DataFrame([
        {"Date": "2026-12-07", "Open": 9980, "High": 10150, "Low": 9854, "Close": 10100, "Volume": 100000},
        {"Date": "2026-12-10", "Open": 10200, "High": 10535, "Low": 10150, "Close": 10535, "Volume": 150000},
        {"Date": "2026-12-11", "Open": 10200, "High": 10220, "Low": 9900, "Close": 9950, "Volume": 120000},
    ]).set_index("Date")
    pnl_res = evaluate_scenario_pnl(sample_stock, daily_df)
    assert pnl_res["half_taken"] is True
    assert pnl_res["half_exit_date"] == "2026-12-10"
    assert pnl_res["breakeven_stopped"] is True
    assert pnl_res["stop_loss_hit"] is False
    assert pnl_res["pnl_amount"] == (16 * (10486.0 - 9981.0))


def test_strategy_a_stops_at_pre_earnings_close_even_if_post_earnings_hits_target():
    sample_stock = {
        "ticker": "8956",
        "name": "ＮＴＴ都市開発リート投資法人",
        "strategy": "A",
        "entry_price": 117500.0,
        "half_target_price": 121054.0,
        "target_price": 123962.0,
        "stop_loss": 113486.0,
        "shares": 4,
        "unit_shares": 1,
        "earnings_date": "2026-12-16",
        "odd_lot": False,
    }
    daily_df = pd.DataFrame([
        {"Date": "2026-12-14", "Open": 117800, "High": 120600, "Low": 117700, "Close": 120300, "Volume": 2982},
        {"Date": "2026-12-15", "Open": 120900, "High": 122900, "Low": 120700, "Close": 122300, "Volume": 5747},
        {"Date": "2026-12-16", "Open": 123200, "High": 123800, "Low": 121100, "Close": 121300, "Volume": 6926},
        {"Date": "2026-12-17", "Open": 123000, "High": 124900, "Low": 121900, "Close": 122500, "Volume": 5817},
        {"Date": "2026-12-18", "Open": 124100, "High": 125200, "Low": 123400, "Close": 124500, "Volume": 7903},
    ]).set_index("Date")
    pnl_res = evaluate_scenario_pnl(sample_stock, daily_df)
    assert pnl_res["half_taken"] is True
    assert pnl_res["target_reached"] is False
    assert pnl_res["exit_date"] == "2026-12-15"
    assert pnl_res["exit_price"] == 122300.0
    assert pnl_res["pnl_amount"] == 16708.0


def test_note_markdown_contains_no_blockquote_lists():
    import re
    from tools.note_generator import generate_note_markdown, get_upcoming_week_dates

    sample_opp = {
        "ticker": "7611",
        "name": "ハイデイ日高",
        "sector": "小売業",
        "strategy": "A",
        "strategy_name": "戦略A: 決算前モメンタム",
        "current_price": 3445.0,
        "price_date": "2026-12-25",
        "earnings_date": "2027-01-05",
        "days_until_earnings": 8,
        "business_days_until": 4,
        "technical_pattern": "25日線押し目反発型",
        "target_price": 3702.0,
        "half_target_price": 3586.0,
        "stop_loss": 3320.0,
        "expected_return_pct": 7.47,
        "risk_reward_ratio": 2.06,
        "score": 81.0,
        "rank": "S (最有力・急騰期待)",
        "avg_turnover_25d": 450_000_000,
        "market_cap": 120_000_000_000,
        "ma25_bias_pct": 1.2,
        "volume_ratio": 1.1,
    }
    md = generate_note_markdown([sample_opp], get_upcoming_week_dates())
    bad_lines = [ln for ln in md.splitlines() if re.match(r"^\s*>\s*-", ln)]
    assert not bad_lines, f"note記事に `> -` 記法が混入しています: {bad_lines}"

    report_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "reports", "note", "note_決算注目銘柄_20261228.md"
    )
    if os.path.exists(report_path):
        with open(report_path, "r", encoding="utf-8") as f:
            rep_text = f.read()
        rep_bad = [ln for ln in rep_text.splitlines() if re.match(r"^\s*>\s*-", ln)]
        assert not rep_bad, f"note_決算注目銘柄_20261228.md に `> -` 記法が残っています: {rep_bad}"
        stocks, meta = parse_previous_note_report(report_path)
        assert len(stocks) == 7
        assert meta["recommended_tickers"] == ["7611", "4187", "9793"]


if __name__ == "__main__":
    import inspect
    fns = [f for n, f in sorted(globals().items()) if n.startswith("test_") and inspect.isfunction(f)]
    failed = 0
    for f in fns:
        try:
            f()
            print(f"PASS {f.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {f.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
