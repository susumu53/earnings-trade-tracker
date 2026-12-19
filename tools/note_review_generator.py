# -*- coding: utf-8 -*-
"""決算トレード・サイクル予測検証システム
note事後検証＆戦略監査レポート 統合自動生成エンジン (note_review_generator.py)

前週に配信した『週刊・決算注目銘柄レポート』(reports/note/note_決算注目銘柄_YYYYMMDD.md) を対象に、
東証の実際の日足推移（yfinance照合）とベンチマーク（^N225 / 1306.T）を照合し、
1. 予測 vs 実勢パフォーマンスの客観的検証
2. 推奨ポートフォリオ（推奨枠）および全候補の精密損益計算
3. 単元未満株（S株）引け執行・寄り付きギャップダウン・ストップ安のリアル約定監査
4. 戦略A決算前手仕舞い＆戦略C（好決算飛び乗り）引き継ぎ診断
5. 毎回スクリプトを複製せず、note.com向けに最適化されたコラム＋2行カード形式（表なし）を自動生成
"""

from __future__ import annotations

import argparse
import math
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import yfinance as yf

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tools.market_data import normalize_ticker
from tools.position_sizer import infer_unit_shares, is_j_reit_or_infra


def parse_previous_note_report(file_path: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """前週のnote記事Markdownから推奨銘柄・設定値・推奨枠・補助メタ情報を自動抽出する。"""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"レポートファイルが見つかりません: {file_path}")

    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    # レポートメタデータ
    date_m = re.search(r"執筆日\*+:\s*\*+(?P<wdate>\d{4}[/-]\d{2}[/-]\d{2})", content)
    report_date = date_m.group("wdate").replace("/", "-") if date_m else ""
    if not report_date:
        fn_m = re.search(r"(\d{4})(\d{2})(\d{2})", os.path.basename(file_path))
        if fn_m:
            report_date = f"{fn_m.group(1)}-{fn_m.group(2)}-{fn_m.group(3)}"

    # 同時保有推奨枠の銘柄コード抽出
    slot_m = re.search(r"同時保有の推奨枠.*?:\s*\d+\s*銘柄\s*→\s*(?P<slots>[^\n]+)", content)
    recommended_tickers: List[str] = []
    if slot_m:
        recommended_tickers = re.findall(r"\[([0-9A-Za-z]+)\]", slot_m.group("slots"))

    stocks: List[Dict[str, Any]] = []
    pattern_section = re.compile(
        r"###\s*\d+\.\s*【(?P<strategy>[^】]+)】\[(?P<ticker>[0-9A-Za-z]+)\]\s*(?P<name>[^（\(\n]+)",
        re.MULTILINE,
    )

    matches = list(pattern_section.finditer(content))
    for i, m in enumerate(matches):
        ticker = m.group("ticker").strip()
        name = m.group("name").strip()
        strategy_str = m.group("strategy").strip()

        start_pos = m.start()
        end_pos = matches[i + 1].start() if i + 1 < len(matches) else len(content)
        sec_text = content[start_pos:end_pos]

        edate_m = re.search(r"決算発表予定日\*+:\s*\*+(?P<edate>\d{4}-\d{2}-\d{2})", sec_text)
        edate = edate_m.group("edate") if edate_m else ""

        price_m = re.search(r"現在株価\*+:\s*(?P<price>[0-9,]+)\s*円", sec_text)
        cur_price = float(price_m.group("price").replace(",", "")) if price_m else 0.0

        target_m = re.search(r"目標利確株価\*+:\s*\*+(?P<target>[0-9,]+)\s*円", sec_text)
        target = float(target_m.group("target").replace(",", "")) if target_m else cur_price * 1.1

        stop_m = re.search(r"損切りライン\*+:\s*\*+(?P<stop>[0-9,]+)\s*円", sec_text)
        stop = float(stop_m.group("stop").replace(",", "")) if stop_m else cur_price * 0.95

        shares_m = re.search(r"推奨買付(?:株数|口数)\*+:\s*\*+(?P<shares>[0-9,]+)\s*(?:株|口)", sec_text)
        shares = int(shares_m.group("shares").replace(",", "")) if shares_m else 100

        half_m = re.search(r"途中の\s*\*+(?P<half>[0-9,]+)\s*円", sec_text)
        half_target = float(half_m.group("half").replace(",", "")) if half_m else 0.0

        score_m = re.search(r"総合スコア\*+:\s*\*+(?P<score>[0-9.]+)\s*点", sec_text)
        score = float(score_m.group("score")) if score_m else 0.0

        is_reit = is_j_reit_or_infra(ticker=ticker, name=name)
        unit_shares = 1 if is_reit else 100
        odd_lot = (("単元未満株" in sec_text) or ("ミニ株" in sec_text)) and not is_reit

        strat_id = "A"
        if "またぎ" in strategy_str or "戦略B" in strategy_str:
            strat_id = "B"
        elif "PEAD" in strategy_str or "戦略C" in strategy_str or "決算後" in strategy_str:
            strat_id = "C"

        stocks.append(
            {
                "ticker": ticker,
                "name": name,
                "strategy": strat_id,
                "strategy_name": strategy_str,
                "is_recommended": ticker in recommended_tickers,
                "current_price": cur_price,
                "entry_price": cur_price,
                "target_price": target,
                "half_target_price": half_target,
                "stop_loss": stop,
                "shares": shares,
                "unit_shares": unit_shares,
                "earnings_date": edate,
                "odd_lot": odd_lot,
                "score": score,
            }
        )

    meta = {
        "report_date": report_date,
        "recommended_tickers": recommended_tickers,
    }
    return stocks, meta


def resolve_review_window(report_date: str) -> Dict[str, str]:
    """レポート執筆日から検証対象週（月〜金）・基準日（前金）・取得終了日（排他的）を算出する。"""
    rep_dt = datetime.strptime(report_date, "%Y-%m-%d").date()
    # 執筆日以降の次の月曜日（執筆日自体が月曜の場合はその日を週初とする）
    days_to_monday = (0 - rep_dt.weekday()) % 7
    if days_to_monday == 0 and rep_dt.weekday() != 0:
        days_to_monday = 7
    week_start_dt = rep_dt + timedelta(days=days_to_monday)
    week_end_dt = week_start_dt + timedelta(days=4)
    base_dt = week_start_dt - timedelta(days=3)  # 直前の金曜日
    fetch_end_dt = week_end_dt + timedelta(days=2)  # yfinance end は排他的なので日曜まで指定
    return {
        "base_date": base_dt.strftime("%Y-%m-%d"),
        "week_start": week_start_dt.strftime("%Y-%m-%d"),
        "week_end": week_end_dt.strftime("%Y-%m-%d"),
        "fetch_end": fetch_end_dt.strftime("%Y-%m-%d"),
    }


def fetch_historical_daily(ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
    """yfinanceから検証対象期間（start_date以降）の日足データを取得し、最終NaN終値をfast_infoで補完する。"""
    symbol = normalize_ticker(ticker)
    t = yf.Ticker(symbol)
    try:
        df = t.history(start=start_date, end=end_date, auto_adjust=False)
        if df.empty:
            df = t.history(period="1mo", auto_adjust=False)
    except Exception:
        df = pd.DataFrame()

    if df.empty:
        return pd.DataFrame()

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.index = [d.strftime("%Y-%m-%d") for d in df.index]
    cols = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in df.columns]
    res_df = df[cols].copy()
    # 記事公開前の日付で誤って損切り判定されるのを防ぐため start_date 以降のみを残す
    res_df = res_df.loc[res_df.index >= start_date]
    if res_df.empty:
        return pd.DataFrame()

    if pd.isna(res_df["Close"].iloc[-1]):
        try:
            lp = getattr(t.fast_info, "last_price", None)
            if lp is not None and not math.isnan(float(lp)):
                res_df.loc[res_df.index[-1], "Close"] = float(lp)
        except Exception:
            pass
    return res_df


def fetch_benchmark_summary(
    symbol: str,
    label: str,
    base_date: str,
    week_end: str,
    fetch_end: str,
) -> Optional[Dict[str, Any]]:
    """指数・ETFの基準日終値から検証週末時点までの騰落率を取得（^N225金曜NaN/欠落対策込み）。"""
    try:
        t = yf.Ticker(symbol)
        base_dt = datetime.strptime(base_date, "%Y-%m-%d").date() - timedelta(days=5)
        hist = t.history(start=base_dt.strftime("%Y-%m-%d"), end=fetch_end, auto_adjust=False)
        if hist is None or hist.empty:
            return None
        hist = hist.copy()
        hist.index = [d.strftime("%Y-%m-%d") for d in hist.index]

        base_rows = hist.loc[hist.index <= base_date]["Close"].dropna()
        if base_rows.empty:
            return None
        actual_base_date = str(base_rows.index[-1])
        base_close = float(base_rows.iloc[-1])

        valid_closes = hist["Close"].dropna()
        last_idx = str(hist.index[-1])
        raw_last_close = hist["Close"].iloc[-1]

        used_fast_info = False
        if last_idx >= week_end and pd.notna(raw_last_close):
            end_price = float(raw_last_close)
            end_date = last_idx
        else:
            fast_price = getattr(t.fast_info, "last_price", None)
            if fast_price is not None and pd.notna(fast_price):
                end_price = float(fast_price)
                end_date = week_end
                used_fast_info = True
            elif not valid_closes.empty:
                end_price = float(valid_closes.iloc[-1])
                end_date = str(valid_closes.index[-1])
            else:
                return None

        chg_yen = end_price - base_close
        chg_pct = (chg_yen / base_close) * 100.0 if base_close else 0.0

        pre_end = hist.loc[hist.index < end_date]["Close"].dropna()
        last_day_yen = None
        last_day_pct = None
        if not pre_end.empty:
            prev_close = float(pre_end.iloc[-1])
            if prev_close > 0:
                last_day_yen = end_price - prev_close
                last_day_pct = (last_day_yen / prev_close) * 100.0

        return {
            "symbol": symbol,
            "label": label,
            "base_date": actual_base_date,
            "base_close": base_close,
            "end_date": end_date,
            "end_price": end_price,
            "chg_yen": chg_yen,
            "chg_pct": chg_pct,
            "last_day_yen": last_day_yen,
            "last_day_pct": last_day_pct,
            "used_fast_info": used_fast_info,
        }
    except Exception:
        return None


def evaluate_scenario_pnl(stock: Dict[str, Any], daily_df: pd.DataFrame) -> Dict[str, Any]:
    """1銘柄の実績値動きに基づく時系列精密損益シミュレーション（「半値利確＋建値ストップ」標準対応）。"""
    entry_p = float(stock["entry_price"])
    target_p = float(stock["target_price"])
    half_p = float(stock.get("half_target_price") or 0.0)
    stop_p = float(stock["stop_loss"])
    shares = int(stock["shares"])
    strat = str(stock["strategy"])
    edate = str(stock.get("earnings_date", "") or "")

    if daily_df.empty:
        return {
            "target_reached": False,
            "stop_loss_hit": False,
            "half_taken": False,
            "half_exit_date": "",
            "breakeven_stopped": False,
            "exit_date": "",
            "exit_price": entry_p,
            "return_pct": 0.0,
            "pnl_amount": 0.0,
            "max_high": entry_p,
            "min_low": entry_p,
            "judgment": "データ取得不可",
            "exit_reason": "データなし",
            "settled": False,
        }

    max_high = float(daily_df["High"].max())
    min_low = float(daily_df["Low"].min())
    last_date = str(daily_df.index[-1])

    split_enabled = (half_p > entry_p) and (half_p < target_p) and (shares >= 2)
    half_shares = shares // 2 if split_enabled else 0
    rem_shares = shares - half_shares

    half_taken = False
    half_exit_date = ""
    breakeven_stopped = False
    full_stop_hit = False
    target_reached = False

    exit_price = entry_p
    exit_date = last_date
    judgment = "中立"
    exit_reason = ""
    settled = False

    # 戦略Aは決算日以降のバーを持ち越さないため、シミュレーション対象を決算前日までで打ち切る
    sim_df = daily_df.loc[daily_df.index < edate] if (strat == "A" and edate) else daily_df

    for cur_date, row in sim_df.iterrows():
        cur_date_s = str(cur_date)
        bar_high = float(row["High"])
        bar_low = float(row["Low"])

        if not half_taken:
            if bar_high >= target_p:
                exit_price = target_p
                exit_date = cur_date_s
                target_reached = True
                judgment = "◎ 目標達成利確"
                exit_reason = f"高値 {int(round(bar_high)):,}円で目標到達"
                settled = True
                break

            if bar_low <= stop_p:
                exit_price = stop_p
                exit_date = cur_date_s
                full_stop_hit = True
                judgment = "× 損切りライン到達"
                exit_reason = f"安値 {int(round(bar_low)):,}円で損切り執行"
                settled = True
                break

            if split_enabled and bar_high >= half_p:
                half_taken = True
                half_exit_date = cur_date_s
                continue
        else:
            if bar_high >= target_p:
                exit_price = target_p
                exit_date = cur_date_s
                target_reached = True
                judgment = "◎ 半値利確＋最終目標達成"
                exit_reason = f"{half_exit_date}に半値利確後、{cur_date_s}に最終目標到達"
                settled = True
                break

            if bar_low <= entry_p:
                exit_price = entry_p
                exit_date = cur_date_s
                breakeven_stopped = True
                judgment = "○ 半値利確＋残玉建値撤退"
                exit_reason = f"{half_exit_date}に半値利確後、{cur_date_s}に残玉を建値({int(round(entry_p)):,}円)撤退"
                settled = True
                break

    if not settled:
        # 戦略Aは「決算発表日が検証週内に到来する場合のみ」前営業日引けで規律手仕舞いする
        if strat == "A" and edate and edate <= last_date:
            if not sim_df.empty:
                exit_date = str(sim_df.index[-1])
                exit_price = float(sim_df["Close"].iloc[-1])
                if half_taken:
                    judgment = "○ 半値利確＋決算前日ルール手仕舞い"
                    exit_reason = f"{half_exit_date}に半値利確後、決算日({edate})前日の{exit_date}終値で残玉規律決済"
                else:
                    judgment = "△ 決算前日ルール手仕舞い"
                    exit_reason = f"決算日({edate})直前の営業日終値で規律決済"
                settled = True
            else:
                exit_date = str(daily_df.index[0])
                exit_price = float(daily_df["Close"].iloc[0])
                judgment = "△ ルール決済"
                exit_reason = "決算直前ルールにより初日終値決済"
                settled = True

        if not settled:
            exit_date = last_date
            exit_price = float(daily_df.loc[exit_date, "Close"])
            if half_taken:
                judgment = "○ 半値利確済・残玉保有中"
                exit_reason = f"{half_exit_date}に半分利確後、残玉は週末終値評価"
            elif edate and edate <= exit_date:
                judgment = "○ 決算通過・含み益巡航" if exit_price >= entry_p else "△ 決算通過・含み損保有"
                exit_reason = f"決算日({edate})通過後、週末終値評価"
            else:
                judgment = "○ 決算前含み益保有中" if exit_price >= entry_p else "△ 決算前含み損保有中"
                exit_reason = f"決算日({edate})に向け保有継続中（週末終値評価）"

    if half_taken:
        pnl_amount = round(half_shares * (half_p - entry_p) + rem_shares * (exit_price - entry_p), 1)
    else:
        pnl_amount = round((exit_price - entry_p) * shares, 1)

    total_cost = entry_p * shares
    ret_pct = round((pnl_amount / total_cost) * 100, 2) if total_cost > 0 else 0.0

    return {
        "target_reached": target_reached,
        "stop_loss_hit": full_stop_hit,
        "half_taken": half_taken,
        "half_exit_date": half_exit_date,
        "breakeven_stopped": breakeven_stopped,
        "exit_date": exit_date,
        "exit_price": exit_price,
        "return_pct": ret_pct,
        "pnl_amount": pnl_amount,
        "max_high": max_high,
        "min_low": min_low,
        "judgment": judgment,
        "exit_reason": exit_reason,
        "settled": settled,
    }


def audit_realistic_execution(stock: Dict[str, Any], daily_df: pd.DataFrame, sim: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """寄り付きギャップダウン・単元未満株引け執行・ストップトリガー日安値・半値目標達成を監査する。"""
    if sim is None:
        sim = evaluate_scenario_pnl(stock, daily_df)

    entry_price = float(stock["entry_price"])
    target_price = float(stock["target_price"])
    half_target = float(stock.get("half_target_price") or 0.0)
    stop_price = float(stock["stop_loss"])
    shares = int(stock["shares"])
    unit_shares = int(stock.get("unit_shares") or infer_unit_shares(ticker=str(stock.get("ticker", "")), name=str(stock.get("name", ""))))
    is_odd = bool(stock.get("odd_lot", (shares % unit_shares) != 0)) and unit_shares > 1

    if daily_df.empty:
        return {
            "is_odd_lot": is_odd,
            "last_date": "",
            "last_close": entry_price,
            "hold_pnl": 0,
            "hold_ret": 0.0,
            "week_high": entry_price,
            "week_low": entry_price,
            "stop_day_low": None,
            "gap_down_open": None,
            "odd_lot_close_date": None,
            "odd_lot_close_price": None,
            "odd_lot_close_pnl": None,
            "half_target": half_target,
            "half_target_hit_date": None,
            "realistic_pnl": int(round(sim["pnl_amount"])),
            "avoided_loss": 0,
        }

    last_date = str(daily_df.index[-1])
    last_close = float(daily_df["Close"].iloc[-1])
    hold_pnl = int(round((last_close - entry_price) * shares))
    hold_ret = round(((last_close - entry_price) / entry_price) * 100.0, 2) if entry_price > 0 else 0.0
    week_high = float(daily_df["High"].max())
    week_low = float(daily_df["Low"].min())

    stop_day_low: Optional[float] = None
    gap_down_open: Optional[float] = None
    odd_lot_close_date: Optional[str] = None
    odd_lot_close_price: Optional[float] = None
    odd_lot_close_pnl: Optional[int] = None

    for idx_dt, row in daily_df.iterrows():
        if float(row["Low"]) <= stop_price:
            stop_day_low = float(row["Low"])
            if float(row["Open"]) <= stop_price:
                gap_down_open = float(row["Open"])
            odd_lot_close_date = str(idx_dt)
            odd_lot_close_price = float(row["Close"])
            odd_lot_close_pnl = int(round((odd_lot_close_price - entry_price) * shares))
            break

    half_target_hit_date: Optional[str] = None
    if half_target > entry_price and half_target < target_price:
        for idx_dt, row in daily_df.iterrows():
            if float(row["High"]) >= half_target:
                half_target_hit_date = str(idx_dt)
                break

    rule_pnl = int(round(sim["pnl_amount"]))
    realistic_pnl = rule_pnl
    if is_odd and sim["stop_loss_hit"] and odd_lot_close_pnl is not None:
        realistic_pnl = odd_lot_close_pnl
    elif not is_odd and sim["stop_loss_hit"] and gap_down_open is not None and gap_down_open < stop_price:
        realistic_pnl = int(round((gap_down_open - entry_price) * shares))

    avoided_loss = max(0, realistic_pnl - hold_pnl)
    first_date = str(daily_df.index[0])
    first_open = float(daily_df["Open"].iloc[0])
    gap_up_above_target = first_open >= target_price

    return {
        "is_odd_lot": is_odd,
        "first_date": first_date,
        "first_open": first_open,
        "gap_up_above_target": gap_up_above_target,
        "last_date": last_date,
        "last_close": last_close,
        "hold_pnl": hold_pnl,
        "hold_ret": hold_ret,
        "week_high": week_high,
        "week_low": week_low,
        "stop_day_low": stop_day_low,
        "gap_down_open": gap_down_open,
        "odd_lot_close_date": odd_lot_close_date,
        "odd_lot_close_price": odd_lot_close_price,
        "odd_lot_close_pnl": odd_lot_close_pnl,
        "half_target": half_target,
        "half_target_hit_date": half_target_hit_date,
        "realistic_pnl": realistic_pnl,
        "avoided_loss": avoided_loss,
    }


def check_strategy_a_to_c_handoff(ticker: str, earnings_date: str, daily_df: pd.DataFrame) -> Dict[str, Any]:
    """戦略A（決算前利確）で手仕舞った銘柄が、好決算で戦略C（飛び乗り）対象となるかを判定。"""
    if daily_df.empty or not earnings_date:
        return {"triggered": False, "gap_up_pct": 0.0, "recommendation": "データなし"}

    candidate_dates = [str(d) for d in daily_df.index if str(d) >= earnings_date]
    if not candidate_dates:
        return {"triggered": False, "gap_up_pct": 0.0, "recommendation": "決算後の取引データなし（翌週発表予定）"}

    best_gap = 0.0
    best_res: Dict[str, Any] = {
        "triggered": False,
        "gap_up_pct": 0.0,
        "recommendation": "引き継ぎ条件未達（急騰・出来高急増なし）",
    }

    for post_date in candidate_dates[:2]:
        post_idx = daily_df.index.get_loc(post_date)
        if post_idx == 0:
            continue
        prev_close = float(daily_df.iloc[post_idx - 1]["Close"])
        post_open = float(daily_df.iloc[post_idx]["Open"])
        post_high = float(daily_df.iloc[post_idx]["High"])
        post_vol = float(daily_df.iloc[post_idx]["Volume"])
        prev_vol = float(daily_df.iloc[post_idx - 1]["Volume"])

        gap_pct = round(((post_open - prev_close) / prev_close) * 100, 2) if prev_close > 0 else 0.0
        vol_mult = round(post_vol / prev_vol, 2) if prev_vol > 0 else 1.0

        if gap_pct >= 3.0 and vol_mult >= 1.5:
            return {
                "triggered": True,
                "date": post_date,
                "gap_up_pct": gap_pct,
                "high_pct": round(((post_high - prev_close) / prev_close) * 100, 2),
                "volume_multiple": vol_mult,
                "recommendation": "戦略C（好決算飛び乗り）推奨シグナル点灯",
            }
        if gap_pct > best_gap:
            best_gap = gap_pct
            best_res = {
                "triggered": False,
                "date": post_date,
                "gap_up_pct": gap_pct,
                "high_pct": round(((post_high - prev_close) / prev_close) * 100, 2),
                "volume_multiple": vol_mult,
                "recommendation": "引き継ぎ条件未達",
            }

    return best_res


def find_latest_prediction_report(reports_dir: Optional[str] = None) -> str:
    """検証対象となる直近の事前予測レポート（本日より前を優先）のパスを返す。"""
    target_dir = Path(reports_dir) if reports_dir else Path(BASE_DIR) / "reports" / "note"
    files = sorted(target_dir.glob("note_決算注目銘柄_*.md"))
    if not files:
        raise FileNotFoundError(f"事前予測レポートが見つかりません: {target_dir}")

    today_tag = date.today().strftime("%Y%m%d")
    older = [f for f in files if f.stem.split("_")[-1] < today_tag]
    return str(older[-1] if older else files[-1])


def _fmt_yen(val: float | int) -> str:
    r = int(round(val))
    sign = "+" if r > 0 else ""
    return f"{sign}{r:,}円"


def _fmt_pct(val: float) -> str:
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}%"


def _fmt_price(val: float) -> str:
    return f"{int(round(val)):,}円"


def _build_verdict_label(stock: Dict[str, Any], sim: Dict[str, Any], audit: Dict[str, Any]) -> str:
    if sim["target_reached"] and sim["exit_date"]:
        prefix = "半値利確＋最終目標到達" if sim.get("half_taken") else "目標到達"
        return f"{prefix}（{sim['exit_date']} {_fmt_price(sim['exit_price'])}）"
    if sim["stop_loss_hit"]:
        return f"損切り防衛（{sim['exit_date']} 逆指値 {_fmt_price(sim['exit_price'])}）"
    if sim.get("breakeven_stopped"):
        return f"半値利確＋建値撤退（{sim['exit_date']} {_fmt_price(sim['exit_price'])}）"
    if sim.get("half_taken") and "決算前日ルール" in sim["judgment"]:
        return f"半値利確＋決算前日撤退（{sim['exit_date']} 終値 {_fmt_price(sim['exit_price'])}）"
    if "決算前日ルール" in sim["judgment"]:
        return f"決算前利確・撤退（{sim['exit_date']} 終値 {_fmt_price(sim['exit_price'])}）"
    if sim.get("half_taken"):
        return f"半値利確済・残玉保有（{audit['last_date']} {_fmt_price(audit['last_close'])}）"
    if audit["half_target_hit_date"]:
        return f"半値目標到達後・週末保有（{audit['last_date']} {_fmt_price(audit['last_close'])}）"
    state = "含み益継続" if sim["pnl_amount"] > 0 else ("含み損継続" if sim["pnl_amount"] < 0 else "横ばい")
    return f"継続保有・{state}（{audit['last_date']} {_fmt_price(audit['last_close'])}）"


def generate_review_markdown(
    previous_report_path: str,
    output_path: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    copy_clipboard: bool = True,
) -> str:
    """前週レポートを東証実データで完全検証し、note.com向けコラム形式Markdownを自動生成する。"""
    stocks, meta = parse_previous_note_report(previous_report_path)
    if not stocks:
        raise ValueError("前週レポートから有効な銘柄を抽出できませんでした。")

    report_date = meta.get("report_date") or date.today().strftime("%Y-%m-%d")
    win = resolve_review_window(report_date)
    if start_date:
        win["week_start"] = start_date
        s_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
        win["base_date"] = (s_dt - timedelta(days=3)).strftime("%Y-%m-%d")
    if end_date:
        win["week_end"] = end_date
        e_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
        win["fetch_end"] = (e_dt + timedelta(days=2)).strftime("%Y-%m-%d")

    nikkei = fetch_benchmark_summary("^N225", "日経平均株価", win["base_date"], win["week_end"], win["fetch_end"])
    topix = fetch_benchmark_summary("1306.T", "TOPIX連動ETF（1306）", win["base_date"], win["week_end"], win["fetch_end"])

    eval_results: List[Dict[str, Any]] = []
    for st in stocks:
        df = fetch_historical_daily(st["ticker"], start_date=win["week_start"], end_date=win["fetch_end"])
        sim = evaluate_scenario_pnl(st, df)
        audit = audit_realistic_execution(st, df, sim=sim)
        eval_results.append(
            {
                "stock": st,
                "df": df,
                "sim": sim,
                "audit": audit,
                "verdict_label": _build_verdict_label(st, sim, audit),
            }
        )

    main_items = [r for r in eval_results if r["stock"]["is_recommended"]]
    backup_items = [r for r in eval_results if not r["stock"]["is_recommended"]]

    def _agg(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        cost = sum(int(round(r["stock"]["entry_price"] * r["stock"]["shares"])) for r in items)
        rule_pnl = sum(int(round(r["sim"]["pnl_amount"])) for r in items)
        real_pnl = sum(r["audit"]["realistic_pnl"] for r in items)
        hold_pnl = sum(r["audit"]["hold_pnl"] for r in items)
        return {
            "cost": cost,
            "rule_pnl": rule_pnl,
            "rule_ret": (rule_pnl / cost * 100.0) if cost > 0 else 0.0,
            "real_pnl": real_pnl,
            "real_ret": (real_pnl / cost * 100.0) if cost > 0 else 0.0,
            "hold_pnl": hold_pnl,
        }

    main_agg = _agg(main_items)
    all_agg = _agg(eval_results)
    avoided_items = [r for r in eval_results if r["audit"]["avoided_loss"] > 0]
    total_avoided = sum(r["audit"]["avoided_loss"] for r in avoided_items)
    half_hits = [r for r in eval_results if r["audit"]["half_target_hit_date"]]
    target_hits = [r for r in eval_results if r["sim"]["target_reached"]]
    odd_risk_items = [
        r for r in eval_results if r["stock"]["odd_lot"] and r["sim"]["stop_loss_hit"] and r["audit"]["odd_lot_close_pnl"] is not None
    ]

    lines: List[str] = []
    nk_title_tag = f"日経平均{_fmt_yen(nikkei['chg_yen']).replace('円', '')}円・" if nikkei else ""
    lines.append(
        f"# 【事後検証】{win['week_start']}〜{win['week_end']} 決算注目銘柄{len(eval_results)}選の実戦成績｜"
        f"{nk_title_tag}ルール執行と資産防衛のリアル記録"
    )
    lines.append("")
    lines.append(
        f"本記事は、{report_date}に公開した事前注目レポート（全{len(eval_results)}銘柄：主力{len(main_items)}銘柄＋次点{len(backup_items)}銘柄）を、"
        f"{win['week_start']}〜{win['week_end']}の東証実データ（OHLCV）で全件検証した記録です。"
    )
    lines.append("")
    if main_items:
        lines.append(
            f"結論から言うと、主力{len(main_items)}銘柄ポートフォリオの週間トータル損益は理論ルール上で"
            f"**{_fmt_yen(main_agg['rule_pnl'])}（投資元本比 {_fmt_pct(main_agg['rule_ret'])}）**、"
            f"単元未満株の引け約定や寄り付きギャップダウンを織り込んだ現実補正ベースで"
            f"**{_fmt_yen(main_agg['real_pnl'])}（{_fmt_pct(main_agg['real_ret'])}）**となりました。"
        )
        lines.append("")

    if avoided_items:
        avoided_codes = "・".join(r["stock"]["ticker"] for r in avoided_items)
        lines.append(
            f"一方で、事前の損切り・決算前撤退ルールが機能した銘柄（{avoided_codes}）では、"
            f"週末終値まで漫然と持ち越した場合と比較して**合計{total_avoided:,}円分の追加損失を回避**できており、"
            "規律ある手仕舞いの有効性が確認できました。"
        )
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"## 今週の全体相場（{win['week_start']}〜{win['week_end']}）")
    lines.append("")
    if nikkei:
        fri_note = ""
        if nikkei["last_day_yen"] is not None and nikkei["last_day_pct"] is not None:
            fri_note = f"・最終日単日 **{_fmt_yen(nikkei['last_day_yen'])}（{_fmt_pct(nikkei['last_day_pct'])}）**"
        lines.append(
            f"・日経平均株価（^N225）：{nikkei['base_close']:,.1f}円（{nikkei['base_date']}終値） → "
            f"{nikkei['end_price']:,.1f}円（{nikkei['end_date']}参照） ／ "
            f"週間 **{_fmt_yen(nikkei['chg_yen'])}（{_fmt_pct(nikkei['chg_pct'])}）**{fri_note}"
        )
    if topix:
        lines.append(
            f"・TOPIX連動ETF（1306）：{topix['base_close']:,.1f}円（{topix['base_date']}終値） → "
            f"{topix['end_price']:,.1f}円（{topix['end_date']}終値） ／ "
            f"週間 **{_fmt_yen(topix['chg_yen'])}（{_fmt_pct(topix['chg_pct'])}）**"
        )
    if main_items:
        lines.append(
            f"・主力{len(main_items)}銘柄ポートフォリオ（ルール執行）："
            f"**{_fmt_yen(main_agg['rule_pnl'])}（{_fmt_pct(main_agg['rule_ret'])}）** ／ 投資元本 {main_agg['cost']:,}円"
        )
        lines.append(
            f"・主力{len(main_items)}銘柄（リアル約定補正）："
            f"**{_fmt_yen(main_agg['real_pnl'])}（{_fmt_pct(main_agg['real_ret'])}）**"
        )
    lines.append(
        f"・全{len(eval_results)}銘柄 仮想合計損益：**{_fmt_yen(all_agg['rule_pnl'])}（{_fmt_pct(all_agg['rule_ret'])}）** ／ 総投資換算額 {all_agg['cost']:,}円"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    def _append_card_section(title: str, intro: str, items: List[Dict[str, Any]]) -> None:
        if not items:
            return
        lines.append(f"## {title}")
        lines.append("")
        lines.append(intro)
        lines.append("")
        for r in items:
            st = r["stock"]
            au = r["audit"]
            sim = r["sim"]
            u_shares = int(st.get("unit_shares") or infer_unit_shares(ticker=st["ticker"], name=st["name"]))
            u_lbl = "口" if u_shares == 1 else "株"
            odd_tag = "1口単位・通常" if u_shares == 1 else ("単元未満" if st["odd_lot"] else "単元株")
            score_tag = f" ／ スコア {st['score']:.1f}pt" if st.get("score") else ""
            lines.append(f"・**[{st['ticker']}] {st['name']}**（{st['strategy_name']}{score_tag} ／ {st['shares']}{u_lbl}・{odd_tag}）")
            lines.append(
                f"　基準 {_fmt_price(st['entry_price'])} → 結果：**{r['verdict_label']}** ／ "
                f"週間高安 {_fmt_price(au['week_high'])}〜{_fmt_price(au['week_low'])} ／ "
                f"損益 **{_fmt_yen(sim['pnl_amount'])}（{_fmt_pct(sim['return_pct'])}）**"
            )
            lines.append("")
        lines.append("---")
        lines.append("")

    _append_card_section(
        f"主力ポートフォリオ{len(main_items)}銘柄の結果サマリー",
        "100万円予算の同時保有推奨枠として挙げた主力銘柄の実績一覧です。",
        main_items,
    )
    _append_card_section(
        f"次点監視{len(backup_items)}銘柄の結果サマリー",
        "資金枠の調整または監視対象とした控え候補の実績一覧です。",
        backup_items,
    )

    lines.append("## 今週の注目検証ポイント")
    lines.append("")
    if target_hits:
        hit_desc = "、".join(
            f"[{r['stock']['ticker']}] {r['stock']['name']}（{_fmt_yen(r['sim']['pnl_amount'])} / {_fmt_pct(r['sim']['return_pct'])}）"
            for r in target_hits
        )
        lines.append(f"### 目標利確の達成：{len(target_hits)}銘柄がシナリオ通りに上振れ")
        lines.append(f"{hit_desc} が期間中に設定した目標株価へ到達し、規律通りの利益確定となりました。")
        lines.append("")

    if avoided_items:
        def_desc = "、".join(
            f"[{r['stock']['ticker']}] {r['stock']['name']}（防衛額 +{r['audit']['avoided_loss']:,}円）"
            for r in avoided_items
        )
        lines.append("### 下値防衛の効果：機械的損切り・決算前撤退が機能")
        lines.append(
            f"{def_desc} は、逆指値や決算前日引け決済によってその後の下落（計{total_avoided:,}円相当）から資産を守り抜きました。"
        )
        lines.append("")

    if half_hits:
        half_desc = "、".join(
            f"[{r['stock']['ticker']}] {r['stock']['name']}（{r['audit']['half_target_hit_date']}に半値目標 {_fmt_price(r['audit']['half_target'])} 到達）"
            for r in half_hits
        )
        lines.append("### 半値利確の好例：分割決済ルールの有効性")
        lines.append(
            f"{half_desc} は週中に第1ターゲットを上抜けており、半分利確＋残り建値ストップの分割決済ルールが有効に機能した事例です。"
        )
        lines.append("")

    if odd_risk_items:
        odd_desc = "、".join(
            f"[{r['stock']['ticker']}] {r['stock']['name']}（理論 {_fmt_yen(r['sim']['pnl_amount'])} → 引け実行 {_fmt_yen(r['audit']['odd_lot_close_pnl'])}）"
            for r in odd_risk_items
        )
        lines.append("### 執行上の注意点：単元未満株（S株）の引け約定ズレ")
        lines.append(
            f"単元未満株はザラ場逆指値が使えないため、損切り接触日の大引け約定では {odd_desc} のように約定価格がズレる点に注意が必要です。"
        )
        lines.append("")

    if not (target_hits or avoided_items or half_hits or odd_risk_items):
        lines.append("今週は目標到達・損切り到達ともに少なく、全体として様子見・継続保有の展開となりました。")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"## 全{len(eval_results)}銘柄の個別検証")
    lines.append("")

    for idx, r in enumerate(eval_results, start=1):
        st = r["stock"]
        sim = r["sim"]
        au = r["audit"]
        group_tag = "主力" if st["is_recommended"] else "次点"
        half_txt = f" ／ 半値目標 {_fmt_price(au['half_target'])}" if au["half_target"] > 0 else ""

        lines.append(f"### {idx}. [{st['ticker']}] {st['name']}（{group_tag} ／ {st['strategy_name']}）")
        lines.append(
            f"想定レンジ：エントリー {_fmt_price(st['entry_price'])}{half_txt} ／ "
            f"最終目標 {_fmt_price(st['target_price'])} ／ 損切り {_fmt_price(st['stop_loss'])}"
        )
        lines.append(f"実測結果：**{r['verdict_label']}**（損益 {_fmt_yen(sim['pnl_amount'])} ／ {_fmt_pct(sim['return_pct'])}）")

        notes: List[str] = []
        notes.append(
            f"検証期間の週間レンジは高値 {_fmt_price(au['week_high'])}〜安値 {_fmt_price(au['week_low'])}（週末終値 {_fmt_price(au['last_close'])}）でした。"
        )
        if sim["stop_loss_hit"] and au["stop_day_low"] is not None:
            gap_note = f"（寄り付き {_fmt_price(au['gap_down_open'])} でギャップダウン開始）" if au["gap_down_open"] is not None else ""
            notes.append(
                f"{sim['exit_date']}の安値 {_fmt_price(au['stop_day_low'])} で損切りラインに到達{gap_note}し、ルール撤退となりました。"
            )
            if st["odd_lot"] and au["odd_lot_close_pnl"] is not None:
                notes.append(
                    f"なお単元未満株（{st['shares']}株）はザラ場逆指値不可のため、当日大引け（{_fmt_price(au['odd_lot_close_price'])}）決済では {_fmt_yen(au['odd_lot_close_pnl'])} となります。"
                )
        elif sim.get("breakeven_stopped"):
            notes.append(
                f"{sim['half_exit_date']}に半値目標（{_fmt_price(au['half_target'])}）で半分利確したあと建値ストップを引き上げ、{sim['exit_date']}に残玉を建値（{_fmt_price(st['entry_price'])}）で無傷撤退しました。"
            )
        elif sim["target_reached"]:
            notes.append(f"{sim['exit_date']}に上値を伸ばし、目標株価 {_fmt_price(st['target_price'])} に到達して利益確定となりました。")
            if au.get("gap_up_above_target"):
                notes.append(
                    f"なお週初（{au['first_date']}）の寄り付き時点で {_fmt_price(au['first_open'])} と目標株価（{_fmt_price(st['target_price'])}）を上回る大幅ギャップアップとなったため、週末エントリー基準の理論到達であり週明け新規の飛びつきは注意が必要です。"
                )
        elif sim.get("half_taken") and "決算前日ルール" in sim["judgment"]:
            notes.append(
                f"{sim['half_exit_date']}に半値目標（{_fmt_price(au['half_target'])}）で半分利確後、戦略Aの『決算持ち越し禁止ルール』に基づき決算日（{st['earnings_date']}）直前の {sim['exit_date']} 大引け（{_fmt_price(sim['exit_price'])}）で残玉を手仕舞いました。"
            )
        elif "決算前日ルール" in sim["judgment"]:
            notes.append(
                f"戦略Aの『決算持ち越し禁止ルール』に基づき、決算日（{st['earnings_date']}）直前の {sim['exit_date']} 大引けで手仕舞いました。"
            )
        elif sim.get("half_taken") or au["half_target_hit_date"]:
            hit_d = sim.get("half_exit_date") or au["half_target_hit_date"]
            notes.append(
                f"{hit_d}に半値目標（{_fmt_price(au['half_target'])}）で半分を利益確定し、残玉を週末終値（{_fmt_price(au['last_close'])}）で評価した合算損益です。"
            )
        else:
            notes.append(f"期間中に損切りライン（{_fmt_price(st['stop_loss'])}）には触れず、週末終値ベースで評価継続となっています。")

        if au["avoided_loss"] > 0:
            notes.append(
                f"週末終値（{_fmt_price(au['last_close'])}・持ち越し時 {_fmt_yen(au['hold_pnl'])}）と比較し、{au['avoided_loss']:,}円分の追加損失を回避しました。"
            )

        if st["strategy"] == "A" and st.get("earnings_date") and not r["df"].empty:
            handoff = check_strategy_a_to_c_handoff(st["ticker"], st["earnings_date"], r["df"])
            if handoff.get("triggered"):
                notes.append(
                    f"決算翌日（{handoff.get('date')}）にギャップ +{handoff.get('gap_up_pct')}%・出来高 {handoff.get('volume_multiple')}倍となり、戦略C（好決算飛び乗り）シグナルが点灯しました。"
                )

        lines.append("".join(notes))
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("## 運用上の総括・来週へのチェックポイント")
    lines.append("")
    lines.append("1. **機械的損切りと決算前手仕舞いの徹底**：想定と逆行した際にルール通り撤退することで、ストップ安や決算ギャップの直撃を最小限に抑えられます。")
    lines.append("2. **単元未満株の執行コスト管理**：S株を利用する場合はザラ場逆指値が使えない前提でロットを抑えるか、100株単元完結銘柄の優先度を上げるのが有効です。")
    lines.append("3. **分割利確の積極活用**：第1ターゲット（半値目標）到達時に半分を利益確定し、残玉の逆指値を建値へ引き上げることで勝率とメンタルの安定性が高まります。")
    lines.append("")
    lines.append("※本記事は過去の予測レポートと実績株価データの事後検証を目的としており、特定銘柄の売買を推奨するものではありません。投資判断はご自身の責任でお願いいたします。")

    md_content = "\n".join(lines).rstrip() + "\n"

    if copy_clipboard and sys.platform == "win32":
        try:
            p = subprocess.Popen(["clip.exe"], stdin=subprocess.PIPE, close_fds=True)
            p.communicate(input=md_content.encode("cp932", errors="ignore"))
            print("📋 note用記事テキストをクリップボードに自動コピーしました！（そのままnoteに貼り付け可能）")
        except Exception as exc:
            print(f"[クリップボードコピー失敗] {exc}")

    if output_path:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(md_content)
        print(f"📄 事後検証記事を保存しました: {output_path}")

    return md_content


def main() -> None:
    parser = argparse.ArgumentParser(description="決算トレード 事後検証note記事 統合生成エンジン")
    parser.add_argument("--report", default="", help="検証元の事前予測note記事パス（省略時は直近ファイルを自動検出）")
    parser.add_argument("--output", default="", help="出力先Markdownファイルパス（省略時は reports/note/note_事後検証_YYYYMMDD.md）")
    parser.add_argument("--start", default="", help="検証開始日 YYYY-MM-DD（省略時は元レポート日付から自動算出）")
    parser.add_argument("--end", default="", help="検証終了日 YYYY-MM-DD（省略時は元レポート日付から自動算出）")
    parser.add_argument("--no-clipboard", action="store_true", help="クリップボードへの自動コピーを無効化する")
    args = parser.parse_args()

    rep_path = args.report or find_latest_prediction_report()
    out_path = args.output
    if not out_path:
        out_path = os.path.join(BASE_DIR, "reports", "note", f"note_事後検証_{date.today().strftime('%Y%m%d')}.md")

    generate_review_markdown(
        previous_report_path=rep_path,
        output_path=out_path,
        start_date=args.start or None,
        end_date=args.end or None,
        copy_clipboard=not args.no_clipboard,
    )


if __name__ == "__main__":
    main()
