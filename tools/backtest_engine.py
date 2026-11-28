#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
過去実績バックテストエンジン (backtest_engine.py)

過去2〜3年分の決算発表日と日足データを元に、当時のテクニカル・スコアリングを
時系列シミュレーションし、3大戦略（A/B/C）の勝率・期待値・プロフィットファクターを検証する。
"""

import os
import sys
import argparse
from datetime import datetime, timedelta, date
from typing import Dict, Any, List, Optional, Tuple
import pandas as pd
import yfinance as yf

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# プロジェクトルートのパス解決
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tools.calendar_util import (
    is_tse_trading_day,
    get_previous_tse_trading_day,
    get_next_tse_trading_day,
    get_tse_business_days_between
)
from tools.market_data import (
    normalize_ticker,
    calculate_atr,
    classify_revision
)
from tools.auto_screener import (
    evaluate_strategy_a,
    evaluate_strategy_b,
    evaluate_strategy_c
)


class BacktestEngine:
    """決算トレード過去実績バックテストエンジン"""

    def __init__(self, tickers: Optional[List[str]] = None, years: int = 2):
        self.tickers = tickers or ["6758.T", "7203.T", "8035.T", "9984.T"]
        self.years = years

    def fetch_historical_earnings_dates(self, ticker: str) -> List[date]:
        """yfinanceから過去の決算日リストを取得"""
        symbol = normalize_ticker(ticker)
        t = yf.Ticker(symbol)
        earnings_dates: List[date] = []
        try:
            ed_df = t.get_earnings_dates(limit=self.years * 6)
            if ed_df is not None and not ed_df.empty:
                cutoff = date.today() - timedelta(days=self.years * 365)
                today = date.today()
                for idx in ed_df.index:
                    d = idx.date() if hasattr(idx, "date") else idx
                    # 過去の決算日のみを対象（未来の予定日は除外）
                    if cutoff <= d < today:
                        earnings_dates.append(d)
        except Exception:
            pass

        # 重複排除して昇順ソート
        return sorted(list(set(earnings_dates)))

    def simulate_trade_for_earnings(
        self,
        ticker: str,
        earnings_date: date,
        df_daily: pd.DataFrame,
        strategy: str = "A",
        info: Optional[Dict[str, Any]] = None,
        ed_df: Optional[pd.DataFrame] = None
    ) -> Optional[Dict[str, Any]]:
        """
        1つの決算発表に対するトレードを時系列シミュレーション

        Args:
            ticker: 銘柄コード
            earnings_date: 決算発表日
            df_daily: 全期間日足データ (DatetimeIndex)
            strategy: 'A' (決算前), 'B' (決算またぎ), 'C' (PEAD決算後)
            info: yfinance Ticker.info (実データ)
            ed_df: yfinance get_earnings_dates (実実績サプライズ)
        """
        # 日足を日付インデックスに正規化
        df = df_daily.copy()
        df.index = pd.to_datetime(df.index).date

        # 決算日当日前後のインデックスを探索
        dates_list = list(df.index)
        if not dates_list:
            return None

        # 決算日以前の営業日
        past_dates = [d for d in dates_list if d <= earnings_date]
        if not past_dates:
            return None
        ed_idx = dates_list.index(past_dates[-1])

        # 戦略別のエントリー営業日・エグジット営業日のインデックスを決定
        if strategy == "A":
            # 決算の5〜7営業日前エントリー、決算前営業日引け手仕舞い
            if ed_idx < 10:
                return None
            entry_idx = max(0, ed_idx - 6)
            max_exit_idx = max(0, ed_idx - 1)
            if entry_idx >= max_exit_idx:
                return None
            entry_date = dates_list[entry_idx]
            entry_price = float(df.loc[entry_date, "Close"])

        elif strategy == "B":
            # 決算前日引け（または当日引け）エントリー、決算翌日引け手仕舞い
            if ed_idx < 1 or ed_idx + 1 >= len(dates_list):
                return None
            entry_idx = ed_idx
            max_exit_idx = min(len(dates_list) - 1, ed_idx + 1)
            entry_date = dates_list[entry_idx]
            entry_price = float(df.loc[entry_date, "Close"])

        elif strategy == "C":
            # 決算翌営業日寄り付きエントリー、10営業日後引け手仕舞い
            if ed_idx + 2 >= len(dates_list):
                return None
            entry_idx = ed_idx + 1
            max_exit_idx = min(len(dates_list) - 1, entry_idx + 10)
            entry_date = dates_list[entry_idx]
            entry_price = float(df.loc[entry_date, "Open"])

        else:
            return None

        # エントリー時点までの過去データ（テクニカル指標算出用: 過去60日以上）
        hist_prior = df.iloc[:entry_idx + 1]
        if len(hist_prior) < 25:
            return None

        close_series = hist_prior["Close"]
        high_series = hist_prior["High"]
        low_series = hist_prior["Low"]
        vol_series = hist_prior["Volume"]

        ma25 = float(close_series.tail(25).mean())
        ma75 = float(close_series.tail(75).mean()) if len(close_series) >= 75 else ma25
        ma25_bias = round(((entry_price - ma25) / ma25) * 100, 2)
        atr14 = calculate_atr(hist_prior, period=14, fallback_price=entry_price)

        # 出来高比率（非重複）
        if len(vol_series) >= 25:
            vol_5d = float(vol_series.tail(5).mean())
            vol_prior_20d = float(vol_series.iloc[-25:-5].mean())
            volume_ratio = round(vol_5d / vol_prior_20d, 2) if vol_prior_20d > 0 else 1.0
        else:
            volume_ratio = 1.0

        # パターン判定
        high_20d = float(high_series.tail(20).max())
        bb_std = float(close_series.tail(25).std())
        bb_upper = ma25 + (bb_std * 2.0)
        bb_lower = ma25 - (bb_std * 2.0)

        if entry_price >= high_20d * 0.98:
            pattern = "直近高値ブレイク型"
            target_price = round(min(entry_price * 1.25, entry_price + (atr14 * 3.5)), 1)
        elif (bb_upper - bb_lower) / ma25 < 0.08:
            pattern = "ボリンジャースクイーズ型"
            target_price = round(min(entry_price * 1.20, entry_price + (atr14 * 3.0)), 1)
        elif abs(entry_price - ma25) / ma25 <= 0.03 and entry_price >= ma25 * 0.98:
            pattern = "25日線押し目反発型"
            target_price = round(min(entry_price * 1.15, entry_price + (atr14 * 2.5)), 1)
        elif entry_price >= ma25 >= ma75:
            pattern = "カップウィズハンドル型"
            target_price = round(min(entry_price * 1.22, entry_price + (atr14 * 3.2)), 1)
        else:
            pattern = "ダブルボトム反転型"
            target_price = round(min(entry_price * 1.15, entry_price + (atr14 * 2.5)), 1)

        stop_loss = round(max(entry_price * 0.92, entry_price - (atr14 * 1.5)), 1)
        reward = target_price - entry_price
        risk = entry_price - stop_loss
        rr_ratio = round(reward / risk, 2) if risk > 0 else 1.5
        exp_return_pct = round((reward / entry_price) * 100, 2)

        # 実在の時価総額
        market_cap = int(info.get("marketCap", 0)) if info else 0

        # 実績サプライズ率（yfinance get_earnings_dates の実測値）
        surprise_pct = None
        if ed_df is not None and hasattr(ed_df, "iterrows") and not ed_df.empty:
            for idx, r in ed_df.iterrows():
                r_date = idx.date() if hasattr(idx, "date") else idx
                if r_date == earnings_date:
                    val = r.get("Surprise(%)")
                    if pd.notna(val):
                        surprise_pct = round(float(val), 2)
                    break

        # 実績純利益成長率
        earnings_growth = None
        if info and info.get("earningsGrowth") is not None:
            earnings_growth = round(float(info.get("earningsGrowth")) * 100, 1)

        consensus_status = "中立"
        if surprise_pct is not None:
            if surprise_pct >= 10.0:
                consensus_status = "上振れ期待"
            elif surprise_pct <= -5.0:
                consensus_status = "下振れ懸念"

        progress_deviation = round(surprise_pct * 0.4, 1) if surprise_pct is not None else None
        rev_prob, rev_stars = classify_revision(
            earnings_growth=earnings_growth,
            revenue_growth=None,
            consensus_status=consensus_status,
            progress_deviation=progress_deviation,
            surprise_pct=surprise_pct
        )

        trade_eval_data = {
            "current_price": entry_price,
            "expected_return_pct": exp_return_pct,
            "risk_reward_ratio": rr_ratio,
            "technical_pattern": pattern,
            "ma25": ma25,
            "ma75": ma75,
            "ma25_bias_pct": ma25_bias,
            "volume_ratio": volume_ratio,
            "market_cap": market_cap,
            "revision_stars": rev_stars,
            "revision_probability": rev_prob,
            "earnings_growth": earnings_growth,
            "progress_deviation": progress_deviation,
            "surprise_pct": surprise_pct
        }

        days_until = max(0, (earnings_date - entry_date).days)
        b_days_until = get_tse_business_days_between(entry_date, earnings_date)

        if strategy == "A":
            eval_res = evaluate_strategy_a(trade_eval_data, days_until, b_days_until)
        elif strategy == "B":
            eval_res = evaluate_strategy_b(trade_eval_data, days_until, b_days_until)
        else:
            eval_res = evaluate_strategy_c(trade_eval_data, days_until, b_days_until)

        score = eval_res["score"]

        # トレード実行シミュレーション（日足ループで先着判定）
        exit_date = dates_list[max_exit_idx]
        exit_price = float(df.loc[exit_date, "Close"])
        exit_reason = "TIME_EXPIRY"
        win_loss = "LOSS"

        for i in range(entry_idx + 1, max_exit_idx + 1):
            cur_d = dates_list[i]
            row = df.loc[cur_d]
            h = float(row["High"])
            l = float(row["Low"])
            c = float(row["Close"])

            hit_target = h >= target_price
            hit_stop = l <= stop_loss

            if hit_target and hit_stop:
                # 同日接触は保守的にSTOP
                exit_date = cur_d
                exit_price = stop_loss
                exit_reason = "STOP_AMBIGUOUS"
                win_loss = "LOSS"
                break
            elif hit_target:
                exit_date = cur_d
                exit_price = target_price
                exit_reason = "TARGET_HIT"
                win_loss = "WIN"
                break
            elif hit_stop:
                exit_date = cur_d
                exit_price = stop_loss
                exit_reason = "STOP_LOSS"
                win_loss = "LOSS"
                break

        # 満期手仕舞いの場合の勝敗判定
        if exit_reason == "TIME_EXPIRY":
            win_loss = "WIN" if exit_price > entry_price else "LOSS"

        pnl_pct = round(((exit_price - entry_price) / entry_price) * 100, 2)

        return {
            "ticker": ticker,
            "earnings_date": str(earnings_date),
            "strategy": strategy,
            "entry_date": str(entry_date),
            "entry_price": entry_price,
            "target_price": target_price,
            "stop_loss": stop_loss,
            "exit_date": str(exit_date),
            "exit_price": exit_price,
            "exit_reason": exit_reason,
            "win_loss": win_loss,
            "pnl_pct": pnl_pct,
            "score": score,
            "pattern": pattern
        }

    def run(self) -> Dict[str, Any]:
        """バックテストを全対象銘柄・戦略で実行"""
        all_trades: List[Dict[str, Any]] = []

        for ticker in self.tickers:
            symbol = normalize_ticker(ticker)
            t = yf.Ticker(symbol)
            try:
                df_daily = t.history(period=f"{self.years + 1}y")
                if df_daily.empty:
                    continue
            except Exception:
                continue

            ed_df = None
            info = {}
            try:
                ed_df = t.get_earnings_dates(limit=self.years * 6)
                info = getattr(t, "info", {}) or {}
            except Exception:
                pass

            ed_list = self.fetch_historical_earnings_dates(ticker)
            for ed in ed_list:
                for strat in ["A", "B", "C"]:
                    trade = self.simulate_trade_for_earnings(
                        ticker=ticker,
                        earnings_date=ed,
                        df_daily=df_daily,
                        strategy=strat,
                        info=info,
                        ed_df=ed_df
                    )
                    if trade:
                        all_trades.append(trade)

        if not all_trades:
            return {
                "total_trades": 0,
                "wins": 0,
                "losses": 0,
                "win_rate": 0.0,
                "avg_return": 0.0,
                "profit_factor": 0.0,
                "score_band_analysis": {
                    "high_score_ge_70": {"count": 0, "win_rate": 0.0, "avg_return": 0.0},
                    "low_score_lt_70": {"count": 0, "win_rate": 0.0, "avg_return": 0.0}
                },
                "strategy_summary": {},
                "trades": []
            }

        df_res = pd.DataFrame(all_trades)
        total_trades = len(df_res)
        wins = len(df_res[df_res["win_loss"] == "WIN"])
        win_rate = round((wins / total_trades) * 100, 1)
        avg_return = round(float(df_res["pnl_pct"].mean()), 2)

        # プロフィットファクター（総利益 ÷ 総損失）
        gross_profit = float(df_res[df_res["pnl_pct"] > 0]["pnl_pct"].sum())
        gross_loss = abs(float(df_res[df_res["pnl_pct"] < 0]["pnl_pct"].sum()))
        pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else 99.9

        # スコア帯別の分析（70点以上 vs 70点未満）
        high_score = df_res[df_res["score"] >= 70.0]
        low_score = df_res[df_res["score"] < 70.0]

        high_wr = round((len(high_score[high_score["win_loss"] == "WIN"]) / len(high_score) * 100), 1) if not high_score.empty else 0.0
        low_wr = round((len(low_score[low_score["win_loss"] == "WIN"]) / len(low_score) * 100), 1) if not low_score.empty else 0.0

        # 戦略別サマリー
        strat_summary = {}
        for s in ["A", "B", "C"]:
            sub = df_res[df_res["strategy"] == s]
            if not sub.empty:
                s_wins = len(sub[sub["win_loss"] == "WIN"])
                strat_summary[s] = {
                    "trades": len(sub),
                    "win_rate": round((s_wins / len(sub)) * 100, 1),
                    "avg_return": round(float(sub["pnl_pct"].mean()), 2)
                }

        return {
            "total_trades": total_trades,
            "wins": wins,
            "losses": total_trades - wins,
            "win_rate": win_rate,
            "avg_return": avg_return,
            "profit_factor": pf,
            "score_band_analysis": {
                "high_score_ge_70": {
                    "count": len(high_score),
                    "win_rate": high_wr,
                    "avg_return": round(float(high_score["pnl_pct"].mean()), 2) if not high_score.empty else 0.0
                },
                "low_score_lt_70": {
                    "count": len(low_score),
                    "win_rate": low_wr,
                    "avg_return": round(float(low_score["pnl_pct"].mean()), 2) if not low_score.empty else 0.0
                }
            },
            "strategy_summary": strat_summary,
            "trades": all_trades
        }


def main():
    parser = argparse.ArgumentParser(description="決算トレード・バックテストエンジン")
    parser.add_argument("--tickers", "-t", nargs="+", default=["6758.T", "7203.T", "8035.T"], help="検証対象銘柄コード")
    parser.add_argument("--years", "-y", type=int, default=2, help="検証年数 (デフォルト: 2年)")
    args = parser.parse_args()

    print(f"\n[START] 決算トレード・バックテスト開始（対象: {args.tickers}, 期間: 過去{args.years}年）\n" + "=" * 60)
    engine = BacktestEngine(tickers=args.tickers, years=args.years)
    res = engine.run()

    print(f"総トレード数: {res['total_trades']}件")
    print(f"全体勝率: {res['win_rate']}% (勝ち: {res.get('wins', 0)}, 負け: {res.get('losses', 0)})")
    print(f"平均リターン: {res['avg_return']:+.2f}%")
    print(f"プロフィットファクター (PF): {res['profit_factor']}")

    print("\n[ANALYSIS] スコア帯別パフォーマンス:")
    high_band = res["score_band_analysis"]["high_score_ge_70"]
    low_band = res["score_band_analysis"]["low_score_lt_70"]
    print(f"  * 高スコア (70点以上): {high_band['count']}件 | 勝率: {high_band['win_rate']}% | 平均: {high_band['avg_return']:+.2f}%")
    print(f"  * 低スコア (70点未満): {low_band['count']}件 | 勝率: {low_band['win_rate']}% | 平均: {low_band['avg_return']:+.2f}%")

    print("\n[STRATEGY] 戦略別パフォーマンス:")
    for s_id, s_stat in res.get("strategy_summary", {}).items():
        s_name = {"A": "戦略A (決算前)", "B": "戦略B (決算またぎ)", "C": "戦略C (PEAD決算後)"}.get(s_id, s_id)
        print(f"  * {s_name}: {s_stat['trades']}件 | 勝率: {s_stat['win_rate']}% | 平均: {s_stat['avg_return']:+.2f}%")

    print("=" * 60)


if __name__ == "__main__":
    main()
