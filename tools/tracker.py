#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
決算後結果トラッカー・シミュレーション検証エンジン (tracker.py)

【P0精度改善対応】
- P0-3: 戦略別検証ウィンドウ（戦略Aは決算前日引け手仕舞い、戦略Bは決算翌日手仕舞い、戦略Cは決算後ドリフト）
- P0-4: 日足時系列シミュレーション（目標・損切りの先着判定、同日両接触は保守的に損切り判定）
- P0-5: 翌営業日寄付値（Open）での約定エントリーによるリアル運用検証
"""

from datetime import datetime, timedelta, date
from typing import Dict, Any, Optional, List
import pandas as pd
import yfinance as yf

try:
    from tools.db import add_or_update_result, get_prediction_by_id, get_connection
    from tools.market_data import normalize_ticker
    from tools.calendar_util import is_tse_trading_day, get_next_tse_trading_day, get_previous_tse_trading_day
except ImportError:
    from db import add_or_update_result, get_prediction_by_id, get_connection
    from market_data import normalize_ticker
    from calendar_util import is_tse_trading_day, get_next_tse_trading_day, get_previous_tse_trading_day


def fetch_historical_daily(ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
    """指定期間の日足OHLCVデータを取得し、日付昇順でインデックス化したDataFrameを返す"""
    symbol = normalize_ticker(ticker)
    t = yf.Ticker(symbol)
    try:
        df = t.history(start=start_date, end=end_date, auto_adjust=False)
        if df.empty:
            df = t.history(period="3mo", auto_adjust=False)
    except Exception:
        df = pd.DataFrame()

    if not df.empty:
        df.index = [d.strftime("%Y-%m-%d") for d in df.index]
        df = df.sort_index()
        return df[["Open", "High", "Low", "Close", "Volume"]]
    return pd.DataFrame()


def simulate_strategy_execution(
    ticker: str,
    pick_date: str,
    earnings_date: str,
    target_price: float,
    stop_loss: float,
    strategy: str = "A",
    current_price: Optional[float] = None,
    daily_df: Optional[pd.DataFrame] = None
) -> Dict[str, Any]:
    """
    日足データを時系列に1日ずつ追跡し、戦略に即したエントリー・利確・損切り・手仕舞いをシミュレーションする。

    Args:
        ticker: 銘柄コード
        pick_date: スクリーニング・予測推奨日 (YYYY-MM-DD)
        earnings_date: 決算発表予定日 (YYYY-MM-DD)
        target_price: 目標株価
        stop_loss: 損切りライン
        strategy: 戦略ID ('A', 'B', 'C')
        current_price: 予測時点終値（フォールバック用）
        daily_df: 事前取得済みの日足DataFrame（省略時はyfinanceで取得）

    Returns:
        シミュレーション結果辞書
    """
    strat = (strategy or "A").upper()

    if daily_df is None or daily_df.empty:
        try:
            p_dt = datetime.strptime(str(pick_date)[:10], "%Y-%m-%d").date()
        except Exception:
            p_dt = date.today() - timedelta(days=30)
        try:
            e_dt = datetime.strptime(str(earnings_date)[:10], "%Y-%m-%d").date()
        except Exception:
            e_dt = p_dt + timedelta(days=14)

        fetch_start = (p_dt - timedelta(days=7)).strftime("%Y-%m-%d")
        fetch_end = (max(e_dt, date.today()) + timedelta(days=20)).strftime("%Y-%m-%d")
        daily_df = fetch_historical_daily(ticker, fetch_start, fetch_end)

    if daily_df.empty:
        raise ValueError(f"銘柄 {ticker} の検証用日足データを取得できませんでした。")

    all_dates = list(daily_df.index)

    # 1. エントリー日の決定 (P0-5)
    # pick_date の翌営業日以降で最初に存在する日付
    entry_dates = [d for d in all_dates if d > str(pick_date)[:10]]
    if not entry_dates:
        # まだエントリー日に達していない
        return {
            "status": "pending_entry",
            "message": f"エントリー日（{pick_date}の翌営業日）の取引データが未到来です。",
            "entry_date": None,
            "entry_price": current_price,
            "win_loss": "PENDING"
        }

    entry_date = entry_dates[0]
    entry_price = float(daily_df.loc[entry_date, "Open"])
    if entry_price <= 0 and current_price:
        entry_price = float(current_price)

    # 2. 戦略別検証ウィンドウの決定 (P0-3)
    e_date_str = str(earnings_date)[:10]

    if strat == "A":
        # 戦略A: 決算前日引けまでに手仕舞う。決算は絶対にまたがない。
        # entry_date <= d < earnings_date
        window_dates = [d for d in all_dates if entry_date <= d < e_date_str]
    elif strat == "B":
        # 戦略B: 決算またぎ。決算発表直後（翌営業日引け）まで保有。
        # entry_date <= d <= post_earnings_date
        post_dates = [d for d in all_dates if d >= e_date_str]
        cutoff_date = post_dates[1] if len(post_dates) >= 2 else (post_dates[0] if post_dates else all_dates[-1])
        window_dates = [d for d in all_dates if entry_date <= d <= cutoff_date]
    elif strat == "C":
        # 戦略C: 決算後PEAD。決算後から最大10営業日
        c_dates = [d for d in all_dates if d >= entry_date]
        window_dates = c_dates[:10]
    else:
        # デフォルト互換: 決算後5営業日まで
        post_dates = [d for d in all_dates if d >= e_date_str]
        cutoff_date = post_dates[min(4, len(post_dates) - 1)] if post_dates else all_dates[-1]
        window_dates = [d for d in all_dates if entry_date <= d <= cutoff_date]

    if not window_dates:
        # ウィンドウが空（例: pick_dateが決算当日以降で戦略Aなど）
        window_dates = [entry_date]

    # 3. 日足時系列ループ＆先着判定 (P0-4)
    exit_date = window_dates[-1]
    exit_price = float(daily_df.loc[window_dates[-1], "Close"])
    exit_reason = "TIME"  # TARGET, TARGET_GAP, STOP, STOP_GAP, STOP_AMBIGUOUS, TIME
    target_hit = 0
    stop_hit = 0

    window_highs = []
    window_lows = []

    for d in window_dates:
        row = daily_df.loc[d]
        op = float(row["Open"])
        hi = float(row["High"])
        lo = float(row["Low"])
        cl = float(row["Close"])
        window_highs.append(hi)
        window_lows.append(lo)

        # a) 寄付きギャップ判定
        if op <= stop_loss:
            exit_date = d
            exit_price = op
            exit_reason = "STOP_GAP"
            stop_hit = 1
            break
        elif op >= target_price:
            exit_date = d
            exit_price = op
            exit_reason = "TARGET_GAP"
            target_hit = 1
            break

        # b) ザラ場接触判定
        d_hit_stop = lo <= stop_loss
        d_hit_target = hi >= target_price

        if d_hit_stop and d_hit_target:
            # 同日中に両方接触：保守的リスク管理ルールにより損切り優先
            exit_date = d
            exit_price = stop_loss
            exit_reason = "STOP_AMBIGUOUS"
            stop_hit = 1
            break
        elif d_hit_stop:
            exit_date = d
            exit_price = stop_loss
            exit_reason = "STOP"
            stop_hit = 1
            break
        elif d_hit_target:
            exit_date = d
            exit_price = target_price
            exit_reason = "TARGET"
            target_hit = 1
            break

    # 4. パフォーマンス計算
    max_high = max(window_highs) if window_highs else exit_price
    min_low = min(window_lows) if window_lows else exit_price

    max_gain_pct = round(((max_high - entry_price) / entry_price) * 100, 2) if entry_price > 0 else 0.0
    actual_return_pct = round(((exit_price - entry_price) / entry_price) * 100, 2) if entry_price > 0 else 0.0

    # 勝敗判定
    if exit_reason in ("TARGET", "TARGET_GAP"):
        win_loss = "WIN"
    elif exit_reason in ("STOP", "STOP_GAP", "STOP_AMBIGUOUS"):
        win_loss = "LOSS"
    else:
        # TIME手仕舞い
        if actual_return_pct >= 3.0:
            win_loss = "WIN"
        elif actual_return_pct <= -2.5:
            win_loss = "LOSS"
        else:
            win_loss = "DRAW"

    # 目標達成率
    exp_diff = target_price - entry_price
    if exp_diff > 0:
        act_diff = exit_price - entry_price
        target_achievement_pct = round((act_diff / exp_diff) * 100, 1)
    else:
        target_achievement_pct = 100.0 if win_loss == "WIN" else 0.0

    # 決算翌日の寄り付き値（参考互換値）
    post_e_dates = [d for d in all_dates if d >= e_date_str]
    post_open_price = float(daily_df.loc[post_e_dates[0], "Open"]) if post_e_dates else entry_price

    return {
        "status": "completed",
        "ticker": ticker,
        "strategy": strat,
        "entry_date": entry_date,
        "entry_price": round(entry_price, 1),
        "exit_date": exit_date,
        "exit_price": round(exit_price, 1),
        "exit_reason": exit_reason,
        "target_price": target_price,
        "stop_loss": stop_loss,
        "max_high_price": round(max_high, 1),
        "min_low_price": round(min_low, 1),
        "max_gain_pct": max_gain_pct,
        "actual_return_pct": actual_return_pct,
        "target_hit": target_hit,
        "stop_hit": stop_hit,
        "target_achievement_pct": target_achievement_pct,
        "win_loss": win_loss,
        "post_open_price": round(post_open_price, 1),
        "trading_days_counted": len(window_dates)
    }


def evaluate_and_record_result(
    prediction_id: int,
    earnings_actual_date: str,
    post_open_price: float,
    week_high_price: float,
    week_low_price: float,
    week_close_price: float,
    earnings_result_type: str,
    review_notes: str = "",
    strategy: Optional[str] = None,
    entry_date: Optional[str] = None,
    entry_price: Optional[float] = None,
    exit_date: Optional[str] = None,
    exit_price: Optional[float] = None,
    exit_reason: Optional[str] = None
) -> Dict[str, Any]:
    """
    検証結果を評価・集計してデータベースに保存（既存引数＋新シミュレーション項目を両立）
    """
    pred = get_prediction_by_id(prediction_id)
    if not pred:
        raise ValueError(f"Prediction ID {prediction_id} が見つかりません。")

    base_entry = entry_price if entry_price is not None else float(pred["current_price"])
    target_price = float(pred["target_price"])
    stop_loss = float(pred["stop_loss"])

    # もし exit_price / exit_reason が渡されていればその精緻値を優先、なければ従来の集計
    if exit_price is not None and exit_reason:
        actual_return_pct = round(((exit_price - base_entry) / base_entry) * 100, 2) if base_entry > 0 else 0.0
        max_gain_pct = round(((week_high_price - base_entry) / base_entry) * 100, 2) if base_entry > 0 else 0.0
        gap_open_pct = round(((post_open_price - base_entry) / base_entry) * 100, 2) if base_entry > 0 else 0.0

        target_hit = 1 if exit_reason in ("TARGET", "TARGET_GAP") or week_high_price >= target_price else 0
        stop_hit = 1 if exit_reason in ("STOP", "STOP_GAP", "STOP_AMBIGUOUS") or week_low_price <= stop_loss else 0

        if exit_reason in ("TARGET", "TARGET_GAP"):
            win_loss = "WIN"
        elif exit_reason in ("STOP", "STOP_GAP", "STOP_AMBIGUOUS"):
            win_loss = "LOSS"
        else:
            if actual_return_pct >= 3.0:
                win_loss = "WIN"
            elif actual_return_pct <= -2.5:
                win_loss = "LOSS"
            else:
                win_loss = "DRAW"
    else:
        # 従来型フォールバック（手動入力など）
        max_gain_pct = round(((week_high_price - base_entry) / base_entry) * 100, 2)
        actual_return_pct = round(((week_close_price - base_entry) / base_entry) * 100, 2)
        gap_open_pct = round(((post_open_price - base_entry) / base_entry) * 100, 2)

        target_hit = 1 if week_high_price >= target_price else 0
        stop_hit = 1 if week_low_price <= stop_loss else 0

        if target_hit == 1 and stop_hit == 0:
            win_loss = "WIN"
        elif stop_hit == 1 or actual_return_pct <= -4.0:
            win_loss = "LOSS"
        else:
            win_loss = "DRAW"

    strat = strategy or pred.get("strategy") or "A"

    result_data = {
        "prediction_id": prediction_id,
        "earnings_actual_date": earnings_actual_date,
        "post_open_price": post_open_price,
        "week_high_price": week_high_price,
        "week_low_price": week_low_price,
        "week_close_price": week_close_price,
        "max_gain_pct": max_gain_pct,
        "actual_return_pct": actual_return_pct,
        "target_hit": target_hit,
        "stop_hit": stop_hit,
        "earnings_result_type": earnings_result_type,
        "win_loss": win_loss,
        "review_notes": review_notes,
        "strategy": strat,
        "entry_date": entry_date or pred.get("pick_date", ""),
        "entry_price": base_entry,
        "exit_date": exit_date or earnings_actual_date,
        "exit_price": exit_price if exit_price is not None else week_close_price,
        "exit_reason": exit_reason or ("TARGET" if target_hit else ("STOP" if stop_hit else "TIME"))
    }

    res_id = add_or_update_result(result_data)

    return {
        "result_id": res_id,
        "prediction_id": prediction_id,
        "ticker": pred["ticker"],
        "name": pred["name"],
        "strategy": strat,
        "entry_date": result_data["entry_date"],
        "entry_price": base_entry,
        "exit_date": result_data["exit_date"],
        "exit_price": result_data["exit_price"],
        "exit_reason": result_data["exit_reason"],
        "target_price": target_price,
        "gap_open_pct": gap_open_pct,
        "max_gain_pct": max_gain_pct,
        "actual_return_pct": actual_return_pct,
        "target_hit": bool(target_hit),
        "stop_hit": bool(stop_hit),
        "win_loss": win_loss,
        "earnings_result_type": earnings_result_type,
        "review_notes": review_notes
    }


def auto_evaluate_prediction(prediction_id: int, review_notes: str = "") -> Dict[str, Any]:
    """
    prediction_id の予測データから、日足データを自動取得・時系列シミュレーションを行い
    DBに結果を永続化するワンストップ関数。
    """
    pred = get_prediction_by_id(prediction_id)
    if not pred:
        raise ValueError(f"Prediction ID {prediction_id} が見つかりません。")

    sim = simulate_strategy_execution(
        ticker=pred["ticker"],
        pick_date=pred["pick_date"],
        earnings_date=pred["earnings_date"],
        target_price=float(pred["target_price"]),
        stop_loss=float(pred["stop_loss"]),
        strategy=pred.get("strategy") or "A",
        current_price=float(pred["current_price"])
    )

    if sim.get("status") == "pending_entry":
        return sim

    return evaluate_and_record_result(
        prediction_id=prediction_id,
        earnings_actual_date=pred["earnings_date"],
        post_open_price=sim["post_open_price"],
        week_high_price=sim["max_high_price"],
        week_low_price=sim["min_low_price"],
        week_close_price=sim["exit_price"],
        earnings_result_type="自動シミュレーション検証",
        review_notes=review_notes or f"理由: {sim['exit_reason']} (決済日: {sim['exit_date']})",
        strategy=sim["strategy"],
        entry_date=sim["entry_date"],
        entry_price=sim["entry_price"],
        exit_date=sim["exit_date"],
        exit_price=sim["exit_price"],
        exit_reason=sim["exit_reason"]
    )


if __name__ == "__main__":
    print("Tracker module loaded successfully.")

