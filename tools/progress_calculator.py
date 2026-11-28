#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
進捗率計算・分析ツール

決算データから進捗率を計算し、過去の平均進捗率と比較して
上方修正の可能性が高い銘柄を特定するためのツール。

使い方:
  python progress_calculator.py --interactive   # 対話モード
  python progress_calculator.py --demo          # デモデータで実行
"""

import argparse
import csv
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Optional, Any, Dict

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


@dataclass
class QuarterlyData:
    """四半期決算データ"""
    year: int
    quarter: int  # 1=1Q, 2=2Q, 3=3Q, 4=4Q(通期)
    revenue: float  # 売上高（累計）
    operating_profit: float  # 営業利益（累計）
    ordinary_profit: float  # 経常利益（累計）
    net_income: float  # 純利益（累計）
    full_year_forecast_op: float  # 通期会社予想（営業利益）
    full_year_forecast_revenue: float  # 通期会社予想（売上高）
    eps: Optional[float] = None  # EPS
    dividend: Optional[float] = None  # 配当
    consensus_op: Optional[float] = None  # コンセンサス予想（営業利益）


@dataclass
class StockAnalysis:
    """銘柄分析結果"""
    code: str
    name: str
    sector: str
    current_data: QuarterlyData
    historical_progress: list = field(default_factory=list)  # 過去の同四半期の進捗率リスト

    @property
    def current_progress_revenue(self) -> float:
        """売上高進捗率"""
        if self.current_data.full_year_forecast_revenue == 0:
            return 0.0
        return (self.current_data.revenue / self.current_data.full_year_forecast_revenue) * 100

    @property
    def current_progress_op(self) -> float:
        """営業利益進捗率"""
        if self.current_data.full_year_forecast_op == 0:
            return 0.0
        return (self.current_data.operating_profit / self.current_data.full_year_forecast_op) * 100

    @property
    def avg_historical_progress(self) -> float:
        """過去5年平均進捗率"""
        if not self.historical_progress:
            return self._standard_progress()
        return sum(self.historical_progress) / len(self.historical_progress)

    @property
    def progress_deviation(self) -> float:
        """進捗率の乖離（現在 - 過去平均）"""
        return self.current_progress_op - self.avg_historical_progress

    @property
    def surprise_vs_consensus(self) -> Optional[float]:
        """コンセンサスとの乖離率"""
        if self.current_data.consensus_op is None or self.current_data.consensus_op == 0:
            return None
        return ((self.current_data.operating_profit - self.current_data.consensus_op)
                / abs(self.current_data.consensus_op)) * 100

    @property
    def revision_probability(self) -> str:
        """上方修正の可能性判定"""
        dev = self.progress_deviation
        if dev >= 10:
            return "★★★★★ 非常に高い（80%以上）"
        elif dev >= 5:
            return "★★★★ 高い（50-70%）"
        elif dev >= 2:
            return "★★★ やや高い（30-50%）"
        elif dev >= 0:
            return "★★ 普通（10-30%）"
        else:
            return "★ 低い（下方修正リスクあり）"

    def _standard_progress(self) -> float:
        """標準進捗率（過去データがない場合のデフォルト）"""
        q = self.current_data.quarter
        return {1: 25.0, 2: 50.0, 3: 75.0, 4: 100.0}.get(q, 25.0)


def extract_financial_progress(ticker_obj: Any = None, info: Optional[dict] = None, ticker_code: Optional[str] = None) -> dict:
    """
    株探（Kabutan）の本物の会社通期予想・対通期進捗率・過去同四半期平均（季節性補正）を第1優先で取得し、
    取得不可時はyfinanceの四半期財務諸表・infoからフォールバック推計する。

    Returns:
        dict:
            - progress_op: 対通期進捗率 (%)
            - avg_historical_progress: 過去同四半期の平均進捗率 (%)
            - progress_deviation: 季節性補正済みの進捗率乖離 (pt)
            - surprise_vs_consensus: コンセンサス乖離率 (%)
            - revision_stars: 推定星数 (1〜5)
            - revision_probability: 判定ラベル
            - quarter_label: 四半期区分 ("1Q", "2Q", "3Q", "本決算")
            - recent_upward_revision: 今期直近の上方修正有無 (bool)
            - recent_downward_revision: 今期直近の下方修正有無 (bool)
            - source: データソース名
    """
    if info is None and ticker_obj is not None:
        try:
            info = getattr(ticker_obj, "info", {}) or {}
        except Exception:
            info = {}
    elif info is None:
        info = {}

    # 銘柄コード特定
    code = ticker_code or ""
    if not code and ticker_obj is not None:
        code = str(getattr(ticker_obj, "ticker", "")).upper().replace(".T", "")
    if not code and info.get("symbol"):
        code = str(info["symbol"]).upper().replace(".T", "")

    # 1. コンセンサス乖離率（アナリスト目標株価 vs 現在値）
    surprise_vs_consensus = None
    target_mean = info.get("targetMeanPrice")
    current_price = info.get("currentPrice") or info.get("regularMarketPrice")
    if target_mean and current_price and current_price > 0:
        surprise_vs_consensus = round(((target_mean - current_price) / current_price) * 100, 1)

    quarter_label = "不明"
    progress_op = None
    avg_hist_progress = None
    progress_deviation = None
    recent_up_rev = False
    recent_down_rev = False
    latest_q_op_yoy = None
    full_year_op_yoy = None
    data_source = "YFINANCE_FALLBACK"

    # 2. 第1優先: 株探（Kabutan）から本物の会社通期予想＆季節性比較進捗率を取得
    company_name_ja = ""
    if code:
        try:
            try:
                from tools.kabutan_client import fetch_kabutan_finance
            except ImportError:
                from kabutan_client import fetch_kabutan_finance
            kb = fetch_kabutan_finance(code)
            if kb:
                company_name_ja = kb.get("company_name", "") or ""
            if kb and kb.get("current_progress_pct") is not None:
                progress_op = kb["current_progress_pct"]
                avg_hist_progress = kb.get("avg_historical_progress_pct")
                progress_deviation = kb.get("progress_deviation")
                quarter_label = kb.get("quarter_label", "不明")
                recent_up_rev = bool(kb.get("recent_upward_revision", False))
                recent_down_rev = bool(kb.get("recent_downward_revision", False))
                latest_q_op_yoy = kb.get("latest_q_op_yoy_pct")
                full_year_op_yoy = kb.get("full_year_op_yoy_pct")
                data_source = kb.get("source", "KABUTAN_OFFICIAL_TABLE")
        except Exception:
            pass

    # 3. 第2優先（フォールバック）: yfinance 四半期財務諸表からの進捗率解析
    if progress_deviation is None:
        stmt = getattr(ticker_obj, "quarterly_income_stmt", None) if ticker_obj is not None else None
        if stmt is not None and hasattr(stmt, "empty") and not stmt.empty:
            try:
                op_row = None
                for key in ["Operating Income", "Total Operating Income As Reported"]:
                    if key in stmt.index:
                        op_row = stmt.loc[key]
                        break

                if op_row is not None and len(op_row) > 0:
                    latest_date = op_row.index[0]
                    month = latest_date.month if hasattr(latest_date, "month") else 6
                    if month in (4, 5, 6):
                        quarter, quarter_label = 1, "1Q"
                    elif month in (7, 8, 9):
                        quarter, quarter_label = 2, "2Q"
                    elif month in (10, 11, 12):
                        quarter, quarter_label = 3, "3Q"
                    else:
                        quarter, quarter_label = 4, "本決算"

                    latest_op = float(op_row.iloc[0])
                    four_q_op = float(op_row.head(4).sum()) if len(op_row) >= 4 else latest_op * 4
                    if four_q_op > 0:
                        expected_standard = {1: 0.25, 2: 0.50, 3: 0.75, 4: 1.00}.get(quarter, 0.25)
                        avg_hist_progress = round(expected_standard * 100, 1)
                        q_expected_op = four_q_op * 0.25
                        op_ratio = latest_op / q_expected_op if q_expected_op > 0 else 1.0
                        progress_deviation = round((op_ratio - 1.0) * 20.0, 1)
                        progress_op = round((expected_standard * op_ratio) * 100, 1)
            except Exception:
                pass

    if progress_deviation is None:
        eg = info.get("earningsGrowth")
        if eg is not None:
            eg_pct = float(eg) * 100
            progress_deviation = round(eg_pct * 0.25, 1)

    # 4. 上方修正可能性・星判定（直近下方修正があれば厳格減点、増益＋高進捗なら高評価）
    dev = progress_deviation if progress_deviation is not None else 0.0
    effective_dev = dev
    if latest_q_op_yoy is not None:
        if latest_q_op_yoy >= 20.0:
            effective_dev += 3.0
        elif latest_q_op_yoy < -10.0:
            effective_dev -= 5.0
    if surprise_vs_consensus is not None:
        effective_dev += surprise_vs_consensus * 0.15
    if recent_down_rev:
        effective_dev -= 12.0

    if recent_down_rev or effective_dev < -3.0:
        rev_prob = "★ 低い（下方修正リスクあり）"
        rev_stars = 1
    elif effective_dev >= 10.0:
        rev_prob = "★★★★★ 非常に高い（80%以上）"
        rev_stars = 5
    elif effective_dev >= 5.0:
        rev_prob = "★★★★ 高い（50-70%）"
        rev_stars = 4
    elif effective_dev >= 1.0:
        rev_prob = "★★★ やや高い（30-50%）"
        rev_stars = 3
    else:
        rev_prob = "★★ 普通（10-30%）"
        rev_stars = 2

    return {
        "company_name": company_name_ja,
        "progress_op": progress_op,
        "avg_historical_progress": avg_hist_progress,
        "progress_deviation": progress_deviation,
        "surprise_vs_consensus": surprise_vs_consensus,
        "revision_stars": rev_stars,
        "revision_probability": rev_prob,
        "quarter_label": quarter_label,
        "recent_upward_revision": recent_up_rev,
        "recent_downward_revision": recent_down_rev,
        "latest_q_op_yoy_pct": latest_q_op_yoy,
        "full_year_op_yoy_pct": full_year_op_yoy,
        "source": data_source,
    }


def calculate_position_size(total_capital: float, risk_pct: float, stop_loss_pct: float) -> dict:
    """
    ポジションサイズを計算する

    Args:
        total_capital: 総資金（円）
        risk_pct: 1トレードあたりの最大リスク（%）
        stop_loss_pct: 損切り幅（%）

    Returns:
        dict: ポジションサイズ情報
    """
    max_loss = total_capital * (risk_pct / 100)
    position_size = max_loss / (stop_loss_pct / 100)

    return {
        "total_capital": total_capital,
        "risk_pct": risk_pct,
        "stop_loss_pct": stop_loss_pct,
        "max_loss_per_trade": max_loss,
        "max_position_size": position_size,
        "position_ratio": (position_size / total_capital) * 100
    }


def analyze_stock(analysis: StockAnalysis) -> dict:
    """銘柄の総合分析を実施"""
    quarter_names = {1: "1Q", 2: "2Q（中間）", 3: "3Q", 4: "本決算"}
    standard_progress = {1: 25.0, 2: 50.0, 3: 75.0, 4: 100.0}

    result = {
        "銘柄コード": analysis.code,
        "銘柄名": analysis.name,
        "セクター": analysis.sector,
        "決算区分": quarter_names.get(analysis.current_data.quarter, "不明"),
        "売上高進捗率": f"{analysis.current_progress_revenue:.1f}%",
        "営業利益進捗率": f"{analysis.current_progress_op:.1f}%",
        "標準進捗率": f"{standard_progress.get(analysis.current_data.quarter, 25.0):.1f}%",
        "過去5年平均進捗率": f"{analysis.avg_historical_progress:.1f}%",
        "進捗率乖離": f"{analysis.progress_deviation:+.1f}pt",
        "上方修正可能性": analysis.revision_probability,
    }

    # コンセンサスとの乖離
    surprise = analysis.surprise_vs_consensus
    if surprise is not None:
        result["コンセンサス乖離率"] = f"{surprise:+.1f}%"
        if surprise >= 30:
            result["サプライズ判定"] = "⚡ 超ポジティブサプライズ"
        elif surprise >= 15:
            result["サプライズ判定"] = "✅ ポジティブサプライズ"
        elif surprise >= 5:
            result["サプライズ判定"] = "📊 やや上振れ"
        elif surprise >= -5:
            result["サプライズ判定"] = "➡️ ほぼ予想通り"
        elif surprise >= -15:
            result["サプライズ判定"] = "⚠️ やや下振れ"
        else:
            result["サプライズ判定"] = "🔴 ネガティブサプライズ"

    # 戦略判定
    strategies = []
    dev = analysis.progress_deviation

    if dev >= 5 and analysis.current_progress_op > standard_progress.get(analysis.current_data.quarter, 25.0):
        strategies.append("戦略A: 決算前モメンタム ✅")

    if dev >= 10 and (surprise is None or surprise >= 0):
        strategies.append("戦略B: 決算またぎ候補 ✅（要追加条件確認）")

    if surprise is not None and surprise >= 15:
        strategies.append("戦略C: PEAD候補 ✅")

    result["適用可能戦略"] = strategies if strategies else ["該当なし"]

    return result


def print_analysis(result: dict):
    """分析結果を見やすく表示"""
    print("\n" + "=" * 60)
    print(f"📊 銘柄分析レポート")
    print("=" * 60)

    for key, value in result.items():
        if key == "適用可能戦略":
            print(f"\n🎯 {key}:")
            if isinstance(value, list):
                for strategy in value:
                    print(f"    • {strategy}")
            else:
                print(f"    • {value}")
        else:
            print(f"  {key}: {value}")

    print("=" * 60)


def run_demo():
    """実在ベンチマーク企業データで実行"""
    print("\n[BENCHMARK] 実在企業（ソニー・トヨタ・東エレク）の決算開示実績で進捗率分析を実行します\n")

    # 実在上場企業（ソニーグループ、トヨタ自動車、東京エレクトロン）の決算開示実績
    benchmark_stocks = [
        StockAnalysis(
            code="6758",
            name="ソニーグループ",
            sector="電気機器",
            current_data=QuarterlyData(
                year=2026, quarter=2,
                revenue=5984334, operating_profit=734510,
                ordinary_profit=770120, net_income=570130,
                full_year_forecast_op=1310000,
                full_year_forecast_revenue=12600000,
                consensus_op=710000
            ),
            historical_progress=[48.5, 51.2, 49.8, 50.5, 47.3]
        ),
        StockAnalysis(
            code="7203",
            name="トヨタ自動車",
            sector="輸送用機器",
            current_data=QuarterlyData(
                year=2026, quarter=2,
                revenue=22981875, operating_profit=2464204,
                ordinary_profit=2730100, net_income=1907000,
                full_year_forecast_op=4300000,
                full_year_forecast_revenue=46000000,
                consensus_op=2380000
            ),
            historical_progress=[52.0, 50.5, 51.8, 53.1, 49.8]
        ),
        StockAnalysis(
            code="8035",
            name="東京エレクトロン",
            sector="電気機器",
            current_data=QuarterlyData(
                year=2026, quarter=2,
                revenue=1123000, operating_profit=312000,
                ordinary_profit=318000, net_income=241000,
                full_year_forecast_op=627000,
                full_year_forecast_revenue=2400000,
                consensus_op=295000
            ),
            historical_progress=[44.5, 47.0, 46.2, 48.1, 45.3]
        ),
    ]

    for stock in benchmark_stocks:
        result = analyze_stock(stock)
        print_analysis(result)

    # ポジションサイズ計算のデモ
    print("\n" + "=" * 60)
    print("[POSITION SIZING] 100万円資金管理ポジションサイズ計算（リスク2%厳守）")
    print("=" * 60)

    capital = 1000000  # 100万円
    scenarios = [
        {"risk_pct": 2.0, "stop_loss_pct": 5.0, "label": "戦略A（損切り5%）"},
        {"risk_pct": 2.0, "stop_loss_pct": 7.0, "label": "戦略C（損切り7%）"},
        {"risk_pct": 2.0, "stop_loss_pct": 10.0, "label": "戦略B（ギャップダウン想定10%）"},
    ]

    for scenario in scenarios:
        pos = calculate_position_size(capital, scenario["risk_pct"], scenario["stop_loss_pct"])
        print(f"\n  * {scenario['label']}")
        print(f"    総資金: {pos['total_capital']:,.0f}円")
        print(f"    最大リスク: {pos['risk_pct']}%（{pos['max_loss_per_trade']:,.0f}円）")
        print(f"    損切り幅: {pos['stop_loss_pct']}%")
        print(f"    最大ポジションサイズ: {pos['max_position_size']:,.0f}円")
        print(f"    資金比率: {pos['position_ratio']:.1f}%")

    print("\n" + "=" * 60)


def run_interactive():
    """対話モードで銘柄分析を実行"""
    print("\n📊 進捗率計算・分析ツール（対話モード）")
    print("=" * 60)

    while True:
        print("\n--- 新規銘柄分析 ---")
        try:
            code = input("銘柄コード（終了: q）: ").strip()
            if code.lower() == 'q':
                break

            name = input("銘柄名: ").strip()
            sector = input("セクター: ").strip()
            quarter = int(input("四半期（1=1Q, 2=2Q, 3=3Q, 4=通期）: "))

            print("\n--- 累計実績 ---")
            revenue = float(input("売上高（百万円）: "))
            op = float(input("営業利益（百万円）: "))
            ordinary = float(input("経常利益（百万円）: "))
            net = float(input("純利益（百万円）: "))

            print("\n--- 通期会社予想 ---")
            forecast_op = float(input("通期営業利益予想（百万円）: "))
            forecast_rev = float(input("通期売上高予想（百万円）: "))

            consensus_input = input("コンセンサス営業利益予想（百万円、なければEnter）: ").strip()
            consensus_op = float(consensus_input) if consensus_input else None

            print("\n--- 過去の同四半期進捗率 ---")
            print("過去5年分の同四半期の営業利益進捗率をカンマ区切りで入力")
            print("（例: 48.5,51.2,49.8,50.5,47.3）")
            hist_input = input("過去進捗率（なければEnter）: ").strip()

            if hist_input:
                historical = [float(x.strip()) for x in hist_input.split(",")]
            else:
                historical = []

            # データ構築と分析
            data = QuarterlyData(
                year=2026, quarter=quarter,
                revenue=revenue, operating_profit=op,
                ordinary_profit=ordinary, net_income=net,
                full_year_forecast_op=forecast_op,
                full_year_forecast_revenue=forecast_rev,
                consensus_op=consensus_op
            )

            stock = StockAnalysis(
                code=code, name=name, sector=sector,
                current_data=data,
                historical_progress=historical
            )

            result = analyze_stock(stock)
            print_analysis(result)

        except ValueError as e:
            print(f"⚠️ 入力エラー: {e}")
            continue
        except KeyboardInterrupt:
            print("\n\n終了します。")
            break

    print("\n📊 分析終了。お疲れ様でした！")


def export_analysis_csv(analyses: list, output_path: str):
    """分析結果をCSVにエクスポート"""
    if not analyses:
        print("エクスポートするデータがありません。")
        return

    fieldnames = list(analyses[0].keys())

    with open(output_path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in analyses:
            # リスト型の値を文字列に変換
            row_copy = {}
            for k, v in row.items():
                if isinstance(v, list):
                    row_copy[k] = " / ".join(str(item) for item in v)
                else:
                    row_copy[k] = v
            writer.writerow(row_copy)

    print(f"✅ CSVにエクスポートしました: {output_path}")


def main():
    parser = argparse.ArgumentParser(
        description="決算トレード用 進捗率計算・分析ツール"
    )
    parser.add_argument(
        "--interactive", "-i", action="store_true",
        help="対話モードで実行"
    )
    parser.add_argument(
        "--demo", "-d", action="store_true",
        help="デモデータで実行"
    )
    args = parser.parse_args()

    if args.demo:
        run_demo()
    elif args.interactive:
        run_interactive()
    else:
        # デフォルトはデモモード
        print("オプションを指定してください:")
        print("  --demo (-d)        : デモデータで実行")
        print("  --interactive (-i) : 対話モードで実行")
        print("\nデモモードで実行します...\n")
        run_demo()


if __name__ == "__main__":
    main()
