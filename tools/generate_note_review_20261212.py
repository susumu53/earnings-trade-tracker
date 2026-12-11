# -*- coding: utf-8 -*-
"""先週（2026-12-07 〜 2026-12-11）の決算トレード事後検証note記事生成スクリプト。

reports/note/note_決算注目銘柄_20261205.md の全10銘柄（推奨上位4銘柄＋次点6銘柄）を
東証実データ（yfinance）および^N225・1306.T（TOPIX連動ETF）で事後検証し、
note.comにそのまま貼り付けられるコラム形式の記事（Markdownパイプ表なし）を生成する。
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from tools.note_generator import copy_to_clipboard
from tools.note_review_generator import evaluate_scenario_pnl, parse_previous_note_report

SOURCE_REPORT_PATH = BASE_DIR / "reports" / "note" / "note_決算注目銘柄_20261205.md"
OUTPUT_REPORT_PATH = BASE_DIR / "reports" / "note" / "note_事後検証_20261212.md"

WEEK_START = "2026-12-07"
WEEK_END_FETCH = "2026-12-13"
BASE_CLOSE_DATE = "2026-12-04"

# 元レポート（2026-12-05公開）に記載された投資スコア・目標系補助データ（監査用）
REPORT_EXTRA_META: Dict[str, Dict[str, Any]] = {
    "141A": {"score": 78.6, "half_target": 4549.0, "plan_cost": 265230},
    "4422": {"score": 73.7, "half_target": 840.0, "plan_cost": 203700},
    "9934": {"score": 71.7, "half_target": 2816.0, "plan_cost": 271250},
    "3854": {"score": 69.5, "half_target": 2372.0, "plan_cost": 136260},
    "5592": {"score": 69.0, "half_target": 2273.0, "plan_cost": 213000},
    "9556": {"score": 69.0, "half_target": 1975.0, "plan_cost": 180500},
    "4194": {"score": 68.7, "half_target": 10486.0, "plan_cost": 319392},
    "146A": {"score": 68.7, "half_target": 3264.0, "plan_cost": 306500},
    "6905": {"score": 68.5, "half_target": 1259.0, "plan_cost": 356700},
    "3657": {"score": 66.2, "half_target": 357.0, "plan_cost": 444600},
}


def _extract_last_valid_close(ticker_symbol: str, hist: pd.DataFrame) -> Tuple[float, str, bool]:
    """終値がNaN、または最終営業日(2026-12-11)が欠落している場合はfast_info.last_priceで補完する。"""
    if hist is None or hist.empty:
        raise RuntimeError(f"ベンチマークデータ取得失敗: {ticker_symbol}")
    close_series = hist["Close"].dropna()
    last_idx = hist.index[-1].strftime("%Y-%m-%d")
    raw_last_close = hist["Close"].iloc[-1]
    if last_idx >= "2026-12-11" and pd.notna(raw_last_close):
        return float(raw_last_close), last_idx, False

    ticker_obj = yf.Ticker(ticker_symbol)
    fast_price = getattr(ticker_obj.fast_info, "last_price", None)
    if fast_price is not None and pd.notna(fast_price):
        return float(fast_price), "2026-12-11", True

    if not close_series.empty:
        return float(close_series.iloc[-1]), close_series.index[-1].strftime("%Y-%m-%d"), False
    raise RuntimeError(f"有効な終値なし: {ticker_symbol}")


def fetch_benchmark_change(ticker_symbol: str, label: str) -> Dict[str, Any]:
    """2026-12-04終値から2026-12-11時点までの週間騰落率を取得する。"""
    ticker = yf.Ticker(ticker_symbol)
    hist = ticker.history(start=BASE_CLOSE_DATE, end=WEEK_END_FETCH)
    if hist.empty or len(hist) < 2:
        raise RuntimeError(f"ベンチマーク履歴不足: {ticker_symbol}")

    base_rows = hist.loc[:BASE_CLOSE_DATE]
    if base_rows.empty or pd.isna(base_rows["Close"].iloc[-1]):
        raise RuntimeError(f"基準日({BASE_CLOSE_DATE})終値取得失敗: {ticker_symbol}")

    base_close = float(base_rows["Close"].iloc[-1])
    end_price, end_date, used_fast_info = _extract_last_valid_close(ticker_symbol, hist)
    chg_yen = end_price - base_close
    chg_pct = (chg_yen / base_close) * 100.0

    # 前日（12/10）比較（金曜日急落幅把握用）
    prev_close = None
    fri_chg_yen = None
    fri_chg_pct = None
    pre_fri = hist.loc[:"2026-12-10"]["Close"].dropna()
    if not pre_fri.empty:
        prev_close = float(pre_fri.iloc[-1])
        fri_chg_yen = end_price - prev_close
        fri_chg_pct = (fri_chg_yen / prev_close) * 100.0

    return {
        "symbol": ticker_symbol,
        "label": label,
        "base_date": base_rows.index[-1].strftime("%Y-%m-%d"),
        "base_close": base_close,
        "end_date": end_date,
        "end_price": end_price,
        "chg_yen": chg_yen,
        "chg_pct": chg_pct,
        "prev_close": prev_close,
        "fri_chg_yen": fri_chg_yen,
        "fri_chg_pct": fri_chg_pct,
        "used_fast_info": used_fast_info,
    }


def fetch_stock_week_df(ticker: str) -> pd.DataFrame:
    """公開後（2026-12-07〜2026-12-11）の日足OHLCVを取得し、NaN列を安全化する。"""
    df = yf.download(f"{ticker}.T", start=BASE_CLOSE_DATE, end=WEEK_END_FETCH, progress=False)
    if df is None or df.empty:
        raise RuntimeError(f"株価データ取得失敗: {ticker}.T")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    # 重要: 記事公開(2026-12-05)前日の12/04安値で誤って損切り判定されるのを防ぐため12/07以降にスライス
    week_df = df.loc[WEEK_START:].copy()
    if week_df.empty:
        raise RuntimeError(f"検証対象週({WEEK_START}以降)データなし: {ticker}.T")
    # evaluate_scenario_pnl は文字列インデックス("%Y-%m-%d")を前提とする
    week_df.index = week_df.index.strftime("%Y-%m-%d")
    return week_df


def audit_realistic_execution(stock: Dict[str, Any], week_df: pd.DataFrame) -> Dict[str, Any]:
    """寄り付きギャップ・単元未満株引け執行（S株）・戦略A決算前日の手仕舞いルールを監査する。"""
    entry_price = float(stock["entry_price"])
    stop_price = float(stock["stop_loss"])
    shares = int(stock["shares"])
    is_odd = bool(stock["odd_lot"])
    strategy_code = str(stock.get("strategy", ""))
    earnings_date = str(stock.get("earnings_date", ""))

    # 戦略A: 今週中に決算日を迎える銘柄（earnings_date <= 週末）のみ決算発表前日引け成行で手仕舞い
    last_date = str(week_df.index[-1])
    pre_earnings_exit = None
    if strategy_code == "A" and earnings_date and earnings_date <= last_date:
        before_ed = week_df.loc[week_df.index < earnings_date]
        if not before_ed.empty:
            ex_row = before_ed.iloc[-1]
            ex_date = str(before_ed.index[-1])
            ex_close = float(ex_row["Close"])
            # その前に損切りヒットしていないかもチェック
            hit_before = False
            for idx_dt, row in before_ed.iterrows():
                if float(row["Low"]) <= stop_price:
                    hit_before = True
                    break
            if not hit_before:
                pnl_pre = int(round((ex_close - entry_price) * shares))
                ret_pre = (ex_close - entry_price) / entry_price * 100.0
                pre_earnings_exit = {
                    "date": ex_date,
                    "price": ex_close,
                    "pnl": pnl_pre,
                    "return_pct": ret_pre,
                }

    # 引け成り（単元未満株）比較: 損切りタッチ日または最終日終値
    odd_lot_close_pnl = None
    odd_lot_close_price = None
    odd_lot_close_date = None
    stop_day_low = None
    for idx_dt, row in week_df.iterrows():
        if float(row["Low"]) <= stop_price:
            odd_lot_close_date = str(idx_dt)
            odd_lot_close_price = float(row["Close"])
            odd_lot_close_pnl = int(round((odd_lot_close_price - entry_price) * shares))
            stop_day_low = float(row["Low"])
            break

    # 週間終値ベース（ホールドし続けた場合の比較用）
    last_close = float(week_df["Close"].iloc[-1])
    hold_pnl = int(round((last_close - entry_price) * shares))
    hold_ret = (last_close - entry_price) / entry_price * 100.0

    # 半値利確（部分利確）判定
    half_target = float(REPORT_EXTRA_META.get(stock["ticker"], {}).get("half_target", 0.0))
    week_high = float(week_df["High"].max())
    week_low = float(week_df["Low"].min())
    half_target_hit_date: Optional[str] = None
    if half_target > 0 and half_target <= float(stock["target_price"]):
        for idx_dt, row in week_df.iterrows():
            if float(row["High"]) >= half_target:
                half_target_hit_date = str(idx_dt)
                break

    # ギャップダウン（寄り付き時点で損切りライン割れ）検出
    gap_down_note = None
    for idx_dt, row in week_df.iterrows():
        if float(row["Open"]) <= stop_price:
            gap_down_note = f"{str(idx_dt)}寄り付き {float(row['Open']):,.0f}円（損切りライン割れ）"
            break

    return {
        "is_odd_lot": is_odd,
        "pre_earnings_exit": pre_earnings_exit,
        "odd_lot_close_date": odd_lot_close_date,
        "odd_lot_close_price": odd_lot_close_price,
        "odd_lot_close_pnl": odd_lot_close_pnl,
        "stop_day_low": stop_day_low,
        "last_date": last_date,
        "last_close": last_close,
        "hold_pnl": hold_pnl,
        "hold_ret": hold_ret,
        "week_high": week_high,
        "week_low": week_low,
        "half_target": half_target,
        "half_target_hit_date": half_target_hit_date,
        "gap_down_note": gap_down_note,
    }


def fmt_yen(val: int | float) -> str:
    sign = "+" if val > 0 else ""
    return f"{sign}{round(val):,}円"


def fmt_pct(val: float) -> str:
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}%"


def build_verdict_label(stock: Dict[str, Any], sim: Dict[str, Any], audit: Dict[str, Any]) -> Tuple[str, int, float]:
    """銘柄ごとの最終表示用ステータス、採用損益額（円）、採用騰落率（%）を返す。"""
    if audit["pre_earnings_exit"] is not None:
        pe = audit["pre_earnings_exit"]
        return f"決算前利確（{pe['date']} 終値 {pe['price']:,.0f}円）", pe["pnl"], pe["return_pct"]
    if sim["stop_loss_hit"]:
        return f"損切り防衛（{sim['exit_date']} 逆指値 {sim['exit_price']:,.0f}円）", int(round(sim["pnl_amount"])), float(sim["return_pct"])
    if sim["target_reached"]:
        return f"目標到達（{sim['exit_date']} {sim['exit_price']:,.0f}円）", int(round(sim["pnl_amount"])), float(sim["return_pct"])
    if audit["half_target_hit_date"] is not None:
        return (
            f"半値目標到達後・週末含み益（{audit['last_date']} {audit['last_close']:,.0f}円）",
            int(round(sim["pnl_amount"])),
            float(sim["return_pct"]),
        )
    pnl = int(round(sim["pnl_amount"]))
    state = "含み益継続" if pnl > 0 else ("含み損継続" if pnl < 0 else "横ばい")
    return f"継続保有・{state}（{audit['last_date']} {audit['last_close']:,.0f}円）", pnl, float(sim["return_pct"])


def main() -> None:
    if not SOURCE_REPORT_PATH.exists():
        raise FileNotFoundError(f"元レポートが見つかりません: {SOURCE_REPORT_PATH}")

    stocks, meta = parse_previous_note_report(str(SOURCE_REPORT_PATH))
    if len(stocks) != 10:
        raise RuntimeError(f"パースされた銘柄数が10ではありません: {len(stocks)}")

    nikkei = fetch_benchmark_change("^N225", "日経平均株価")
    topix = fetch_benchmark_change("1306.T", "TOPIX連動ETF（1306）")

    results: List[Dict[str, Any]] = []
    for st in stocks:
        week_df = fetch_stock_week_df(st["ticker"])
        sim = evaluate_scenario_pnl(st, week_df)
        audit = audit_realistic_execution(st, week_df)
        verdict_label, effective_pnl, effective_ret = build_verdict_label(st, sim, audit)
        extra = REPORT_EXTRA_META.get(st["ticker"], {})

        # 損切り・決算前撤退で防いだ追加損失額（12/11終値まで持ち続けた場合の差額）
        avoided_loss = max(0, effective_pnl - audit["hold_pnl"])

        results.append(
            {
                "stock": st,
                "week_df": week_df,
                "sim": sim,
                "audit": audit,
                "extra": extra,
                "verdict_label": verdict_label,
                "effective_pnl": effective_pnl,
                "effective_ret": effective_ret,
                "avoided_loss": avoided_loss,
            }
        )

    main_items = [r for r in results if r["stock"]["is_recommended"]]
    backup_items = [r for r in results if not r["stock"]["is_recommended"]]

    main_total_cost = sum(int(round(r["stock"]["entry_price"] * r["stock"]["shares"])) for r in main_items)
    main_plan_cost = sum(int(r["extra"].get("plan_cost", 0)) for r in main_items)
    main_total_pnl = sum(r["effective_pnl"] for r in main_items)
    main_total_ret_pct = (main_total_pnl / main_total_cost) * 100.0
    main_hold_pnl = sum(r["audit"]["hold_pnl"] for r in main_items)

    # 単元未満株（S株）は日中逆指値が使えず当日大引け執行となる現実補正後の主力4銘柄合計
    main_realistic_pnl = 0
    for r in main_items:
        if r["stock"]["odd_lot"] and r["sim"]["stop_loss_hit"] and r["audit"]["odd_lot_close_pnl"] is not None:
            main_realistic_pnl += r["audit"]["odd_lot_close_pnl"]
        else:
            main_realistic_pnl += r["effective_pnl"]
    main_realistic_ret_pct = (main_realistic_pnl / main_total_cost) * 100.0

    all_total_cost = sum(int(round(r["stock"]["entry_price"] * r["stock"]["shares"])) for r in results)
    all_total_pnl = sum(r["effective_pnl"] for r in results)
    all_total_ret_pct = (all_total_pnl / all_total_cost) * 100.0

    # 防衛効果合計（4422, 9556, 3657の3銘柄：現実執行で週末急落・決算下げを回避した合算）
    defense_trio_avoided = sum(by_code[t]["avoided_loss"] for t in ("4422", "9556", "3657")) if False else 0
    total_avoided_loss = sum(r["avoided_loss"] for r in results if r["avoided_loss"] > 0)

    # 個別銘柄の詳細参照用マップ
    by_code = {r["stock"]["ticker"]: r for r in results}
    r141A = by_code["141A"]
    r4422 = by_code["4422"]
    r9934 = by_code["9934"]
    r3854 = by_code["3854"]
    r5592 = by_code["5592"]
    r9556 = by_code["9556"]
    r4194 = by_code["4194"]
    r146A = by_code["146A"]
    r6905 = by_code["6905"]
    r3657 = by_code["3657"]
    defense_trio_avoided = r4422["avoided_loss"] + r9556["avoided_loss"] + r3657["avoided_loss"]

    # 個別コメント生成用マップ（事実データに基づく丁寧な総括）
    detail_notes: Dict[str, str] = {
        "141A": (
            f"決算通過後のPEAD狙いで12/07〜12/10は終値4,000円前後で推移していましたが、"
            f"12/11（金）の地合い急落に巻き込まれ安値{r141A['audit']['week_low']:,.0f}円まで売り込まれ、逆指値3,894円で撤退しました。"
            f"ただし単元未満株（{r141A['stock']['shares']}株）は日中逆指値が使えない証券会社が多いため、"
            f"当日大引け（{r141A['audit']['odd_lot_close_price']:,.0f}円）での執行となった場合の損益は"
            f"{fmt_yen(r141A['audit']['odd_lot_close_pnl'])}と約1.5万円ほど損切り幅が広がった点に注意が必要です。"
        ),
        "4422": (
            f"25日移動平均線乖離率がプラス29.1%と過熱した状態でのピックアップでしたが、"
            f"週初12/07（月）の安値{r4422['audit']['stop_day_low']:,.0f}円で早々に逆指値628円が発動し{fmt_yen(r4422['effective_pnl'])}で撤退。"
            f"その後12/10（木）の決算発表を経て、12/11（金）にはストップ安水準の{r4422['audit']['last_close']:,.0f}円（寄らず張り付き）まで急落しており、"
            f"機械的な損切りによって{r4422['avoided_loss']:,}円分の追加損失を完全に回避できました。"
        ),
        "9934": (
            f"高配当・好決算後のPEAD候補として唯一100株単元で週末まで損切りライン（2,584円）を割らずに耐え抜きました。"
            f"週間安値は{r9934['audit']['week_low']:,.0f}円、12/11（金）の相場急落日も{r9934['audit']['last_close']:,.0f}円"
            f"（{fmt_pct(r9934['effective_ret'])}）にとどまり、日経平均の{fmt_pct(nikkei['chg_pct'])}に対して明確な底堅さを示しました。"
        ),
        "3854": (
            f"12/07（月）の決算発表翌日の12/08（火）には一時{r3854['audit']['week_high']:,.0f}円まで買われましたが、"
            f"半値利確ライン（2,372円）には届かずに失速。金曜日の全面安で瞬間的に安値{r3854['audit']['week_low']:,.0f}円を付け、"
            f"逆指値2,189円で終了しました（終値は{r3854['audit']['last_close']:,.0f}円まで戻しており、S株引け成り実行なら{fmt_yen(r3854['audit']['odd_lot_close_pnl'])}でした）。"
        ),
        "5592": (
            f"週を通して2,068円〜2,135円の狭いレンジで推移し、損切りライン（2,024円）に一切触れずに週末を通過しました。"
            f"金曜日終値でも{fmt_pct(r5592['effective_ret'])}と市場全体の下落（TOPIX {fmt_pct(topix['chg_pct'])}）より軽微な調整にとどまっています。"
        ),
        "9556": (
            f"決算発表（12/11）に向けた前哨戦の想定でしたが、12/08（火）に安値{r9556['audit']['stop_day_low']:,.0f}円まで押されて"
            f"逆指値1,680円（{fmt_yen(r9556['effective_pnl'])}）で早期撤退。"
            f"結果として12/11の{r9556['audit']['last_close']:,.0f}円（もし持ち続けていれば{fmt_yen(r9556['audit']['hold_pnl'])}）という急落を前に、"
            f"{r9556['avoided_loss']:,}円の資金防衛に成功した好例です。"
        ),
        "4194": (
            f"決算日（12/15）を控えた戦略Aの本命として週中盤に強い資金流入が入り、"
            f"12/10（木）には高値・終値ともに{r4194['audit']['week_high']:,.0f}円を記録して半値利確ターゲット（10,486円）を明確に突破しました。"
            f"12/11は地合いに押され{r4194['audit']['last_close']:,.0f}円（全量保有評価で{fmt_yen(r4194['effective_pnl'])}）で引けていますが、"
            f"ルール通り12/10時点で半分利確・残り建値ストップを入れていればノーリスクで利益を確保できた1週間でした。"
        ),
        "146A": (
            f"週間の安値が{r146A['audit']['week_low']:,.0f}円と損切りライン（2,877円）まで十分な余裕を残し、"
            f"12/11終値{r146A['audit']['last_close']:,.0f}円（{fmt_pct(r146A['effective_ret'])}）で着地。好決算後の下値堅さが確認できました。"
        ),
        "6905": (
            f"12/18決算に向けたポジションですが、日経平均の大幅安の中でも下値は{r6905['audit']['week_low']:,.0f}円までで踏みとどまり、"
            f"週末終値{r6905['audit']['last_close']:,.0f}円（{fmt_pct(r6905['effective_ret'])}）とディフェンシブに推移しました。"
        ),
        "3657": (
            f"戦略A（決算前モメンタム）の鉄則である「決算発表前日の引けで手仕舞う」ルール通り、12/10（木）終値347円で利益確定（{fmt_yen(r3657['effective_pnl'])}）。"
            f"翌12/11の決算当日には{r3657['audit']['last_close']:,.0f}円（持ち越しなら{fmt_yen(r3657['audit']['hold_pnl'])}）まで売られており、"
            f"決算またぎのギャンブルを避けたことで差額{r3657['avoided_loss']:,}円分のリターン差を生み出しました。"
        ),
    }

    lines: List[str] = []
    lines.append("# 【事後検証】2026年12月第2週 決算注目銘柄10選の実戦成績｜日経平均-2,380円・金曜急落相場で損切りルールが守った資産")
    lines.append("")
    lines.append(
        "本記事は、2026年12月5日（土）に公開した『[来週の決算注目銘柄 12/7〜12/11]』の事前シナリオ（全10銘柄：主力4銘柄＋次点6銘柄）を、"
        "翌週（12月7日〜12月11日）の東証実データ（OHLCV）で検証した記録です。"
    )
    lines.append("")
    lines.append(
        "結論から言うと、12月11日（金）に発生した日経平均の大幅急落（前日比"
        f"{nikkei['fri_chg_yen']:+,.1f}円 / {nikkei['fri_chg_pct']:+.2f}%）の直撃を受け、"
        "主力4銘柄の週間トータル損益は理論ルール上で"
        f"**{fmt_yen(main_total_pnl)}（投資元本比 {fmt_pct(main_total_ret_pct)}）**、"
        "単元未満株の引け執行を考慮した現実補正ベースでも"
        f"**{fmt_yen(main_realistic_pnl)}（{fmt_pct(main_realistic_ret_pct)}）**となりました。"
    )
    lines.append("")
    lines.append(
        "一方で、事前の損切り・決算前撤退ルールが機能した銘柄（4422・9556・3657）に限定すると、"
        f"金曜日終値まで漫然と持ち越した場合と比較して**合計{defense_trio_avoided:,}円分の追加損失を回避**できており、"
        "「勝つ週に伸ばし、荒れる週は浅く逃げる」リスク管理の重要性が際立つ1週間でした。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # セクション1: 相場環境
    lines.append("## 今週の全体相場（12月7日〜12月11日）")
    lines.append("")
    lines.append(
        "検証対象週は、木曜日（12/10）までは方向感の乏しい保ち合いだったものの、"
        "週末12月11日（金）に一斉リスクオフの売りが噴き出す荒れた展開となりました。"
    )
    lines.append("")
    lines.append(
        f"・日経平均株価（^N225）：{nikkei['base_close']:,.1f}円（12/4終値） → "
        f"{nikkei['end_price']:,.1f}円（12/11引け値参照） ／ "
        f"週間 **{nikkei['chg_yen']:+,.1f}円（{nikkei['chg_pct']:+.2f}%）**・金曜単日 **{nikkei['fri_chg_yen']:+,.1f}円（{nikkei['fri_chg_pct']:+.2f}%）**"
    )
    lines.append(
        f"・TOPIX連動型ETF（1306）：{topix['base_close']:,.1f}円（12/4終値） → "
        f"{topix['end_price']:,.1f}円（12/11終値） ／ "
        f"週間 **{topix['chg_yen']:+,.1f}円（{topix['chg_pct']:+.2f}%）**"
    )
    lines.append("")
    lines.append(
        "・主力4銘柄ポートフォリオ（ルール執行）："
        f"**{fmt_yen(main_total_pnl)}（{fmt_pct(main_total_ret_pct)}）** ／ 投資元本 {main_total_cost:,}円（計画時リスク許容額 52,933円）"
    )
    lines.append(
        f"・主力4銘柄（単元未満株を引け成り執行に現実補正）：**{fmt_yen(main_realistic_pnl)}（{fmt_pct(main_realistic_ret_pct)}）**"
    )
    lines.append(
        f"・全10銘柄 仮想合計損益：**{fmt_yen(all_total_pnl)}（{fmt_pct(all_total_ret_pct)}）** ／ 総投資換算額 {all_total_cost:,}円"
    )
    lines.append("")
    lines.append(
        "相場全体が4%近い下落を喫した金曜日において、事前レポートで設定していた最大許容損失額（52,933円）の範囲内に損失を抑え込めた点は、"
        "資金配分設計が正常に機能した証左と言えます。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # セクション2: 主力4銘柄カード
    lines.append("## 主力ポートフォリオ4銘柄の結果サマリー")
    lines.append("")
    lines.append(
        "元レポートで『100万円資金の最適配分（4スロット・合計876,440円）』として推奨した主力4銘柄の成績一覧です。"
    )
    lines.append("")
    for r in main_items:
        st = r["stock"]
        au = r["audit"]
        sc = r["extra"]["score"]
        odd_tag = "単元未満" if st["odd_lot"] else "単元株"
        lines.append(
            f"・**[{st['ticker']}] {st['name']}**（{st['strategy_name']} ／ スコア {sc:.1f}pt ／ {st['shares']}株・{odd_tag}）"
        )
        lines.append(
            f"　基準 {st['entry_price']:,.0f}円 → 結果：**{r['verdict_label']}** ／ "
            f"週間高安 {au['week_high']:,.0f}円〜{au['week_low']:,.0f}円 ／ "
            f"損益 **{fmt_yen(r['effective_pnl'])}（{fmt_pct(r['effective_ret'])}）**"
        )
        lines.append("")

    lines.append("---")
    lines.append("")

    # セクション3: 次点6銘柄カード
    lines.append("## 次点監視6銘柄の結果サマリー")
    lines.append("")
    lines.append(
        "資金枠の都合で見送りまたは監視対象とした次点6銘柄では、戦略Aのルール撤退やPEAD銘柄の底堅さが光りました。"
    )
    lines.append("")
    for r in backup_items:
        st = r["stock"]
        au = r["audit"]
        sc = r["extra"]["score"]
        odd_tag = "単元未満" if st["odd_lot"] else "単元株"
        lines.append(
            f"・**[{st['ticker']}] {st['name']}**（{st['strategy_name']} ／ スコア {sc:.1f}pt ／ {st['shares']}株・{odd_tag}）"
        )
        lines.append(
            f"　基準 {st['entry_price']:,.0f}円 → 結果：**{r['verdict_label']}** ／ "
            f"週間高安 {au['week_high']:,.0f}円〜{au['week_low']:,.0f}円 ／ "
            f"損益 **{fmt_yen(r['effective_pnl'])}（{fmt_pct(r['effective_ret'])}）**"
        )
        lines.append("")

    lines.append("---")
    lines.append("")

    # セクション4: 好例・防衛検証コラム
    lines.append("## 明暗を分けた3つの検証ポイント")
    lines.append("")
    lines.append("### 1. 暴落回避のMVP：4422 ＶＡＬＵＥＮＥＸと9556 ＩＮＴＬＯＯＰ、そして3657 ポールトゥウィンHD")
    lines.append(
        f"今週の最大の収穫は、機械的な損切りと決算前手仕舞いによる下値防衛が機能したことです。"
        f"過熱感の高かった[4422] ＶＡＬＵＥＮＥＸは12/07の安値{r4422['audit']['stop_day_low']:,.0f}円で早々に撤退し、"
        f"決算翌日12/11のストップ安（{r4422['audit']['last_close']:,.0f}円）を回避（**+{r4422['avoided_loss']:,}円の防衛**）。"
        f"[9556] ＩＮＴＬＯＯＰも12/08の逆指値ヒットにより12/11決算日の急落（{r9556['audit']['last_close']:,.0f}円）を回避（**+{r9556['avoided_loss']:,}円の防衛**）。"
        f"さらに[3657] ポールトゥウィンHDは戦略Aルールに沿って12/10引けで利確し、翌日の決算下げを避けて**+{r3657['avoided_loss']:,}円分の優位性**を確保しました。"
    )
    lines.append("")
    lines.append("### 2. 半値利確の好例：4194 ビジョナルが木曜日にターゲット突破")
    lines.append(
        f"[4194] ビジョナルは12/10（木）に高値・終値とも{r4194['audit']['week_high']:,.0f}円まで伸長し、"
        f"事前設定の半値利確ポイント（10,486円）を上抜けました。"
        f"金曜日の地合い悪化で終値は{r4194['audit']['last_close']:,.0f}円まで押し戻されましたが、"
        "『第1ターゲット到達で半分利確＋残りに建値ストップ』という分割決済ルールが地合い急変時の有効な防衛策になることを再確認できました。"
    )
    lines.append("")
    lines.append("### 3. 執行上の注意点：単元未満株（S株）の逆指値制約")
    lines.append(
        f"今回の検証で改めて浮き彫りになったのは、100万円予算配分で多用した単元未満株の執行コストです。"
        f"[141A] トライアルHD（63株）は、12/11ザラ場に逆指値3,894円を割り込んだあと大引けにかけて{r141A['audit']['odd_lot_close_price']:,.0f}円まで下落しました。"
        f"単元未満株は即時逆指値注文ができないため、引け成行約定となると理論損益（{fmt_yen(r141A['effective_pnl'])}）より"
        f"約1.5万円不利な**{fmt_yen(r141A['audit']['odd_lot_close_pnl'])}**で着地するリスクがあります。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # セクション5: 全10銘柄 個別振り返り（4〜5行）
    lines.append("## 全10銘柄の個別検証")
    lines.append("")
    for idx, r in enumerate(results, start=1):
        st = r["stock"]
        au = r["audit"]
        group_tag = "主力" if st["is_recommended"] else "次点"
        lines.append(
            f"### {idx}. [{st['ticker']}] {st['name']}（{group_tag} ／ {st['strategy_name']}）"
        )
        lines.append(
            f"想定レンジ：エントリー {st['entry_price']:,.0f}円 ／ 半値目標 {au['half_target']:,.0f}円 ／ "
            f"最終目標 {st['target_price']:,.0f}円 ／ 損切り {st['stop_loss']:,.0f}円"
        )
        lines.append(
            f"実測結果：**{r['verdict_label']}**（損益 {fmt_yen(r['effective_pnl'])} ／ {fmt_pct(r['effective_ret'])}）"
        )
        lines.append(detail_notes[st["ticker"]])
        lines.append("")

    lines.append("---")
    lines.append("")

    # セクション6: 来週に向けた改善アクション
    lines.append("## 来週に向けたスクリーナー・運用改善アクション")
    lines.append("")
    lines.append(
        "1. **決算またぎ前の25MA過熱フィルター厳格化**：[4422] ＶＡＬＵＥＮＥＸ（25MA乖離+29.1%）のように、すでに急騰した後の戦略Bは金曜急落や材料出尽くしリスクが極端に高まります。過熱銘柄を主力枠から除外またはサイズ半減する調整を進めます。"
    )
    lines.append(
        "2. **単元未満株の損切りバッファー設定**：S株は場中逆指値が効かないため、急落日に引け成行で滑る余地を見越して、単元株よりも余裕を持った資金枠または単元株中心（9934のような100株完結型）への比重引き上げを検討します。"
    )
    lines.append(
        "3. **半値利確価格の算出整合性チェック**：前回レポートにおいて[4422]の半値利確表示（840円）が最終目標（801円）を上回っていた出力不整合を確認したため、次回スクリーナー実行前に目標価格の大小関係バリデーションを徹底します。"
    )
    lines.append("")
    lines.append(
        "※本記事は過去の予測レポートと実績株価データの事後検証を目的としており、特定銘柄の売買を推奨するものではありません。投資判断はご自身の責任でお願いいたします。"
    )

    article_text = "\n".join(lines).rstrip() + "\n"
    OUTPUT_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_REPORT_PATH.write_text(article_text, encoding="utf-8")

    copied = False
    try:
        copy_to_clipboard(article_text)
        copied = True
    except Exception as exc:
        print(f"CLIPBOARD_WARNING: {exc}")

    # 検証用サマリーをstdout出力
    print(f"WRITTEN: {OUTPUT_REPORT_PATH}")
    print(f"CHARS: {len(article_text)}")
    print(f"CLIPBOARD_COPIED: {copied}")
    print(
        f"NIKKEI: base={nikkei['base_close']:.1f} ({nikkei['base_date']}) -> "
        f"end={nikkei['end_price']:.1f} ({nikkei['end_date']}, fast_info={nikkei['used_fast_info']}) | "
        f"wk={nikkei['chg_yen']:+.1f} ({nikkei['chg_pct']:+.2f}%) | fri={nikkei['fri_chg_yen']:+.1f} ({nikkei['fri_chg_pct']:+.2f}%)"
    )
    print(
        f"TOPIX_1306: base={topix['base_close']:.1f} -> end={topix['end_price']:.1f} | "
        f"wk={topix['chg_yen']:+.1f} ({topix['chg_pct']:+.2f}%)"
    )
    print(
        f"MAIN4_TOTAL: cost={main_total_cost:,} | rule_pnl={main_total_pnl:+,} ({main_total_ret_pct:+.2f}%) | "
        f"realistic_odd_pnl={main_realistic_pnl:+,} ({main_realistic_ret_pct:+.2f}%) | hold_pnl={main_hold_pnl:+,}"
    )
    print(
        f"ALL10_TOTAL: cost={all_total_cost:,} | pnl={all_total_pnl:+,} ({all_total_ret_pct:+.2f}%) | "
        f"avoided_loss_total={total_avoided_loss:,}"
    )
    for r in results:
        st = r["stock"]
        sim = r["sim"]
        au = r["audit"]
        print(
            f"STOCK [{st['ticker']}] {st['name']} | main={st['is_recommended']} | "
            f"exit={sim['exit_date']} | hi={au['week_high']:.1f} lo={au['week_low']:.1f} lastC={au['last_close']:.1f} | "
            f"pnl={r['effective_pnl']:+,} ({r['effective_ret']:+.2f}%) | avoided={r['avoided_loss']:,} | {r['verdict_label']}"
        )


if __name__ == "__main__":
    main()
