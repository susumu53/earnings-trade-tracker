#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
GitHub Pages用 静的ダッシュボードデータ出力スクリプト (export_dashboard.py)

GitHub Actionsまたはローカルで実行され、最新の市場データ・スクリーニング結果・
自動検証済みの監視レコード・チャートデータ・東証全銘柄マスター辞書を
静的JSONファイル (web/data/dashboard_data.json, web/data/tse_master.json) として生成します。
"""

import os
import sys
import json
from datetime import datetime, timezone, timedelta, date
from typing import Dict, Any, List, Set, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

from tools.db import (
    init_db,
    get_all_records,
    add_prediction,
    add_or_update_result,
)
from tools.auto_screener import auto_screen_upcoming_opportunities
from tools.earnings_scanner import scan_earnings_dates_bulk
from tools.analyzer import generate_season_analysis, generate_markdown_report
from tools.market_data import fetch_stock_chart_data
from tools.predictor import TECHNICAL_PATTERNS
from tools.tracker import auto_evaluate_prediction
from tools.universe import get_stock_info, get_all_tse_stocks

SECTOR_JA_MAP = {
    "Consumer Cyclical": "一般消費財・小売",
    "Consumer Defensive": "生活必需品・小売",
    "Technology": "情報通信・IT",
    "Communication Services": "サービス・通信",
    "Healthcare": "医薬品・ヘルスケア",
    "Industrials": "機械・製造・産業",
    "Financial Services": "金融・保険",
    "Basic Materials": "素材・化学",
    "Real Estate": "不動産",
    "Energy": "エネルギー・資源",
    "Utilities": "電力・ガス",
}


def _normalize_ja_meta(ticker: str, name: str, sector: str) -> Tuple[str, str]:
    info = get_stock_info(ticker) if get_stock_info else None
    ja_name = (info.get("name") if info else None) or name or ticker
    ja_sec = (info.get("sector") if info else None) or sector or "一般"
    if ja_sec in SECTOR_JA_MAP:
        ja_sec = SECTOR_JA_MAP[ja_sec]
    return ja_name, ja_sec


def _restore_records_from_previous_json(prev_json_path: str) -> int:
    """
    GitHub Actions等のクリーン環境でDBが空の場合、前回デプロイ済みの
    dashboard_data.json から予測・検証レコードをSQLiteへ復元する。
    """
    if not os.path.exists(prev_json_path):
        return 0
    existing = get_all_records()
    if existing:
        return 0

    try:
        with open(prev_json_path, "r", encoding="utf-8") as f:
            prev_data = json.load(f)
    except Exception as e:
        print(f"  [警告] 前回JSON読み込みスキップ: {e}")
        return 0

    prev_records = prev_data.get("records") or []
    seen_keys: Set[str] = set()
    restored = 0

    # 古い順に登録してID順序を自然に保つ
    for r in reversed(prev_records):
        ticker = str(r.get("ticker", "")).strip().upper().replace(".T", "")
        edate = str(r.get("earnings_date", "")).strip()[:10]
        if not ticker or not edate:
            continue
        dedup_key = f"{ticker}_{edate}"
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        ja_name, ja_sec = _normalize_ja_meta(ticker, r.get("name", ""), r.get("sector", ""))
        pred_id = add_prediction({
            "season_id": r.get("season_id") or "2026Q3",
            "ticker": ticker,
            "name": ja_name,
            "sector": ja_sec,
            "pick_date": r.get("pick_date") or edate,
            "earnings_date": edate,
            "current_price": float(r.get("current_price") or 1000.0),
            "target_price": float(r.get("target_price") or 1100.0),
            "stop_loss": float(r.get("stop_loss") or 950.0),
            "expected_return_pct": float(r.get("expected_return_pct") or 0.0),
            "risk_reward_ratio": float(r.get("risk_reward_ratio") or 1.5),
            "technical_pattern": r.get("technical_pattern") or "直近高値ブレイク型",
            "progress_rate": float(r.get("progress_rate") or 0.0),
            "consensus_status": r.get("consensus_status") or "中立",
            "notes": r.get("notes") or "",
            "status": "pending",
            "strategy": r.get("strategy") or "A",
        })

        if r.get("status") == "completed" and r.get("win_loss"):
            add_or_update_result({
                "prediction_id": pred_id,
                "earnings_actual_date": r.get("earnings_actual_date") or edate,
                "post_open_price": float(r.get("post_open_price") or r.get("current_price") or 0.0),
                "week_high_price": float(r.get("week_high_price") or r.get("current_price") or 0.0),
                "week_low_price": float(r.get("week_low_price") or r.get("current_price") or 0.0),
                "week_close_price": float(r.get("week_close_price") or r.get("current_price") or 0.0),
                "max_gain_pct": float(r.get("max_gain_pct") or 0.0),
                "actual_return_pct": float(r.get("actual_return_pct") or 0.0),
                "target_hit": bool(r.get("target_hit")),
                "stop_hit": bool(r.get("stop_hit")),
                "earnings_result_type": r.get("earnings_result_type") or "",
                "win_loss": r.get("win_loss"),
                "review_notes": r.get("review_notes") or "",
                "strategy": r.get("strategy") or "A",
                "entry_date": r.get("entry_date"),
                "entry_price": r.get("entry_price"),
                "exit_date": r.get("exit_date"),
                "exit_price": r.get("exit_price"),
                "exit_reason": r.get("exit_reason") or "",
            })
        restored += 1

    print(f"  -> 前回JSONから {restored} 件のレコードをDBに復元しました。")
    return restored


def _auto_verify_passed_predictions(today_jst: date) -> int:
    """決算日を通過して検証可能になったpendingレコードを自動検証する"""
    records = get_all_records()
    verified_count = 0
    for r in records:
        if r.get("status") != "pending":
            continue
        ed_str = str(r.get("earnings_date", ""))[:10]
        if not ed_str:
            continue
        try:
            ed_date = datetime.strptime(ed_str, "%Y-%m-%d").date()
        except ValueError:
            continue

        strat = (r.get("strategy") or "A").upper()
        # 戦略Aは決算当日以降、戦略B/Cは決算から2日以上経過後に自動検証
        ready = (today_jst >= ed_date) if strat == "A" else ((today_jst - ed_date).days >= 2)
        if not ready:
            continue

        try:
            res = auto_evaluate_prediction(int(r["pred_id"]))
            if res and res.get("win_loss") in ("WIN", "LOSS", "DRAW"):
                verified_count += 1
        except Exception as e:
            print(f"  [自動検証スキップ] {r.get('ticker')} ({ed_str}): {e}")

    if verified_count > 0:
        print(f"  -> 決算通過済み {verified_count} 件の予測レコードを自動検証(WIN/LOSS)しました。")
    return verified_count


def _auto_seed_top_opportunities(opportunities: List[Dict[str, Any]], today_str: str) -> int:
    """スコア上位の注目銘柄を監視リストへ自動追加（重複防止付き）"""
    existing = get_all_records()
    existing_keys = {f"{r['ticker']}_{str(r['earnings_date'])[:10]}" for r in existing}
    added = 0

    for opp in opportunities[:10]:
        if float(opp.get("score", 0)) < 60.0:
            continue
        ticker = str(opp.get("ticker", "")).strip()
        edate = str(opp.get("earnings_date", ""))[:10]
        if not ticker or not edate:
            continue
        key = f"{ticker}_{edate}"
        if key in existing_keys:
            continue

        ja_name, ja_sec = _normalize_ja_meta(ticker, opp.get("name", ""), opp.get("sector", ""))
        add_prediction({
            "season_id": "2026Q3",
            "ticker": ticker,
            "name": ja_name,
            "sector": ja_sec,
            "pick_date": today_str,
            "earnings_date": edate,
            "current_price": float(opp["current_price"]),
            "target_price": float(opp["target_price"]),
            "stop_loss": float(opp["stop_loss"]),
            "expected_return_pct": float(opp.get("expected_return_pct", 0.0)),
            "risk_reward_ratio": float(opp.get("risk_reward_ratio", 1.5)),
            "technical_pattern": opp.get("technical_pattern", "直近高値ブレイク型"),
            "progress_rate": 0.0,
            "consensus_status": "上振れ期待" if int(opp.get("revision_stars", 3) or 3) >= 4 else "中立",
            "notes": f"【{opp.get('strategy_name', '自動スクリーナー')}】{opp.get('trade_action', '')} (スコア: {opp.get('score')}pt)",
            "status": "pending",
            "strategy": opp.get("strategy") or "A",
        })
        existing_keys.add(key)
        added += 1

    if added > 0:
        print(f"  -> 新規注目銘柄 {added} 件を監視リストへ自動登録しました。")
    return added


def _export_tse_master(web_data_dir: str, earnings_hits: List[Dict[str, Any]]) -> str:
    """
    ブラウザ単体で任意の東証4桁銘柄コードを検索した際、日本語社名・業種・決算予定日を
    即座に解決するための軽量マスター辞書 (web/data/tse_master.json) を出力する。
    形式: { "7203": ["トヨタ自動車", "輸送用機器", "2026-11-05"], ... }
    """
    ed_map = {str(h["code"]): str(h["earnings_date"])[:10] for h in (earnings_hits or []) if h.get("code") and h.get("earnings_date")}
    stocks = get_all_tse_stocks()
    master: Dict[str, List[str]] = {}
    for s in stocks:
        code = str(s.get("code", "")).strip()
        if not code:
            continue
        master[code] = [
            s.get("name", code),
            s.get("sector", "一般"),
            ed_map.get(code, ""),
        ]

    master_path = os.path.join(web_data_dir, "tse_master.json")
    with open(master_path, "w", encoding="utf-8") as f:
        json.dump(master, f, ensure_ascii=False, separators=(",", ":"))
    print(f"📚 東証全銘柄マスター出力完了: {len(master)} 銘柄 ({os.path.getsize(master_path) / 1024:.1f} KB)")
    return master_path


def export_dashboard_data(output_path: str = None) -> str:
    print("=" * 60)
    print("  📊 決算トレード 静的ダッシュボードデータ エクスポート開始")
    print("=" * 60)

    if output_path is None:
        web_data_dir = os.path.join(BASE_DIR, "web", "data")
        os.makedirs(web_data_dir, exist_ok=True)
        output_path = os.path.join(web_data_dir, "dashboard_data.json")
    else:
        web_data_dir = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(web_data_dir, exist_ok=True)

    # 1. DB初期化 & クリーン環境時は前回JSONからレコード引継ぎ
    init_db()
    _restore_records_from_previous_json(output_path)

    # 2. 日本時間 (JST) の取得
    jst = timezone(timedelta(hours=9))
    now_dt = datetime.now(jst)
    now_jst = now_dt.strftime("%Y-%m-%d %H:%M:%S (JST)")
    today_jst = now_dt.date()
    today_str = today_jst.strftime("%Y-%m-%d")

    # 3. 3大戦略スクリーニング実行 (当日から14日以内)
    print("🔍 決算直前銘柄スクリーニング中...")
    try:
        opportunities = auto_screen_upcoming_opportunities(max_results=40, force_refresh=True)
        for opp in opportunities:
            ja_name, ja_sec = _normalize_ja_meta(opp["ticker"], opp.get("name", ""), opp.get("sector", ""))
            opp["name"] = ja_name
            opp["sector"] = ja_sec
        print(f"  -> 抽出銘柄数: {len(opportunities)} 件")
    except Exception as e:
        print(f"  [警告] スクリーニング中にエラー: {e}")
        opportunities = []

    # 4. 決算スキャン統計 & 東証マスター出力
    print("📅 決算スケジュール統計取得中...")
    try:
        all_hits_30d, _ = scan_earnings_dates_bulk(days_min=0, days_max=30)
        _, scan_stats = scan_earnings_dates_bulk(days_min=0, days_max=14)
    except Exception as e:
        print(f"  [警告] スキャン統計取得エラー: {e}")
        all_hits_30d = []
        scan_stats = {"total_scanned": "東証全銘柄", "matched": 0}

    try:
        _export_tse_master(web_data_dir, all_hits_30d)
    except Exception as e:
        print(f"  [警告] 東証マスター出力スキップ: {e}")

    # 5. 決算通過済みレコードの自動検証 & 上位注目銘柄の自動追加
    print("⚙️ 監視リストの自動実績検証・更新中...")
    _auto_verify_passed_predictions(today_jst)
    _auto_seed_top_opportunities(opportunities, today_str)

    # 6. 登録済みレコード（日本語名正規化・重複整理）・分析レポート取得
    raw_records = get_all_records()
    dedup_records: List[Dict[str, Any]] = []
    seen_rec_keys: Set[str] = set()
    # completed を優先しつつ (ticker, earnings_date) 重複を整理
    sorted_raw = sorted(
        raw_records,
        key=lambda x: (0 if x.get("status") == "completed" else 1, -int(x.get("pred_id") or 0)),
    )
    for r in sorted_raw:
        t_code = str(r.get("ticker", "")).strip()
        e_str = str(r.get("earnings_date", ""))[:10]
        rk = f"{t_code}_{e_str}"
        if rk in seen_rec_keys:
            continue
        seen_rec_keys.add(rk)
        ja_name, ja_sec = _normalize_ja_meta(t_code, r.get("name", ""), r.get("sector", ""))
        r["name"] = ja_name
        r["sector"] = ja_sec
        dedup_records.append(r)

    # 決算日の新しい順に整列
    dedup_records.sort(key=lambda x: (str(x.get("earnings_date", "")), -int(x.get("pred_id") or 0)), reverse=True)

    analysis = generate_season_analysis()
    markdown_report = generate_markdown_report()

    # 7. チャートデータの事前キャッシュ (スクリーニング銘柄 + 監視リスト銘柄)
    chart_cache: Dict[str, Any] = {}
    print("📈 注目銘柄＆監視リスト銘柄のチャートデータを事前取得中...")
    target_chart_tickers: List[str] = []
    for opp in opportunities[:40]:
        t = opp.get("ticker")
        if t and t not in target_chart_tickers:
            target_chart_tickers.append(t)
    for rec in dedup_records[:35]:
        t = rec.get("ticker")
        if t and t not in target_chart_tickers:
            target_chart_tickers.append(t)

    for ticker in target_chart_tickers:
        try:
            c_data = fetch_stock_chart_data(ticker, period="6mo")
            if c_data.get("candles"):
                ja_name, _ = _normalize_ja_meta(ticker, c_data.get("name", ""), "")
                c_data["name"] = ja_name
                chart_cache[ticker] = c_data
                print(f"  - {ticker} ({ja_name}): {len(c_data['candles'])} 日分キャッシュ完了")
        except Exception as e:
            print(f"  - {ticker}: チャート取得スキップ ({e})")

    # 8. 全体データ構造の構築
    export_payload = {
        "status": "success",
        "updated_at": now_jst,
        "is_static": True,
        "scan_stats": scan_stats,
        "opportunities": opportunities,
        "records": dedup_records,
        "analysis": analysis,
        "markdown_report": markdown_report,
        "technical_patterns": TECHNICAL_PATTERNS,
        "charts": chart_cache,
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(export_payload, f, ensure_ascii=False, indent=2)

    print(f"\n✅ エクスポート完了: {output_path}")
    print(f"   監視レコード数: {len(dedup_records)} 件 (うち検証完了: {sum(1 for r in dedup_records if r.get('status') == 'completed')} 件)")
    print(f"   データサイズ: {os.path.getsize(output_path) / 1024:.1f} KB")
    print("=" * 60)
    return output_path


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else None
    export_dashboard_data(out)
