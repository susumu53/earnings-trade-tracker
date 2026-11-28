#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
東証全銘柄 実質ネットキャッシュ株（現金≧時価総額）全件スキャナー (net_cash_scanner.py)

【特徴】
  - 東証プライム・スタンダード・グロース上場内国普通株式（全約3,686社）を1回のバルククエリ（約1秒・レート制限ゼロ）で100%一括走査
  - JPX公式上場一覧（市場区分・33業種区分）と最新四半期バランスシート（現預金＋短期有価証券、有利子負債、流動資産、総負債）を厳密突合
  - 抽出定義:
      実質ネットキャッシュ ＝ (現預金 ＋ 短期有価証券) − 有利子負債 ≧ 時価総額 (ネットキャッシュ倍率 ≧ 1.00倍)
  - 除外業種:
      銀行業・証券、商品先物取引業・保険業・その他金融業（および実質金融グループ Finance セクター）

【出力先】
  1. web/data/net_cash_stocks.json    (GitHub Pages / Webアプリ組み込み用データ)
  2. reports/net_cash_stocks_all.csv  (Excel対応 UTF-8 BOM付き全件CSV)
  3. reports/net_cash_stocks_all.xlsx (全該当銘柄 ＋ 営業黒字優良キャッシュリッチ厳選シート付きExcel)
"""

import argparse
import csv
import json
import math
import os
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tools.universe import get_all_tse_stocks

DATA_DIR = os.path.join(BASE_DIR, "data")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")
WEB_DATA_DIR = os.path.join(BASE_DIR, "web", "data")

RAW_CACHE_PATH = os.path.join(DATA_DIR, "net_cash_raw_cache.json")
WEB_JSON_PATH = os.path.join(WEB_DATA_DIR, "net_cash_stocks.json")
WEB_CHARTS_JSON_PATH = os.path.join(WEB_DATA_DIR, "net_cash_charts.json")
CSV_OUT_PATH = os.path.join(REPORTS_DIR, "net_cash_stocks_all.csv")
XLSX_OUT_PATH = os.path.join(REPORTS_DIR, "net_cash_stocks_all.xlsx")

RAW_CACHE_TTL_HOURS = 12
TV_JAPAN_SCAN_URL = "https://scanner.tradingview.com/japan/scan"

EXCLUDED_JPX_SECTORS = {
    "銀行業",
    "証券、商品先物取引業",
    "保険業",
    "その他金融業",
}

EXCLUDED_YF_SECTORS = {
    "Financial Services",
    "Finance",
}
EXCLUDED_YF_INDUSTRIES = {
    "Banks - Regional",
    "Banks - Diversified",
    "Major Banks",
    "Regional Banks",
    "Capital Markets",
    "Investment Banks/Brokers",
    "Finance/Rental/Leasing",
    "Financial Conglomerates",
    "Insurance - Life",
    "Insurance - Property & Casualty",
    "Insurance - Diversified",
    "Insurance - Reinsurance",
    "Life/Health Insurance",
    "Property/Casualty Insurance",
    "Multi-Line Insurance",
    "Insurance Brokers",
    "Insurance Brokers/Services",
    "Credit Services",
    "Mortgage Finance",
    "Financial Data & Stock Exchanges",
    "Asset Management",
    "Investment Managers",
}

TV_SCAN_COLUMNS = [
    "name",                             # 0: 証券コード (例: "7203", "296A")
    "description",                      # 1: 銘柄名
    "close",                            # 2: 現在株価 (円)
    "market_cap_basic",                 # 3: 時価総額 (円)
    "cash_n_short_term_invest_fq",      # 4: 最新四半期 現預金＋短期有価証券
    "cash_n_short_term_invest_fy",      # 5: 通期 現預金＋短期有価証券 (フォールバック)
    "total_debt_fq",                    # 6: 最新四半期 有利子負債
    "total_debt_fy",                    # 7: 通期 有利子負債 (フォールバック)
    "total_current_assets_fq",          # 8: 最新四半期 流動資産合計
    "total_liabilities_fq",             # 9: 最新四半期 負債合計
    "enterprise_value_fq",              # 10: 企業価値 (EV)
    "price_book_fq",                    # 11: PBR (倍)
    "price_earnings_ttm",               # 12: PER (倍)
    "dividends_yield_current",          # 13: 配当利回り (%)
    "dividends_yield",                  # 14: 配当利回りフォールバック (%)
    "operating_margin_ttm",             # 15: 営業利益率 (%)
    "return_on_equity_fq",              # 16: ROE (%)
    "total_revenue_yoy_growth_ttm",     # 17: 売上成長率 (%)
    "current_ratio_fq",                 # 18: 流動比率 (倍)
    "sector",                           # 19: グローバルセクター (Finance判定用)
    "industry",                         # 20: グローバル業種詳細
    "currency",                         # 21: 取引通貨
    "fundamental_currency_code",        # 22: 財務諸表通貨
]


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def is_excluded_financial_company(
    jpx_sector: str,
    yf_sector: str = "",
    yf_industry: str = "",
) -> bool:
    """銀行・証券・保険・その他金融業（および実質金融グループ）の除外判定"""
    if str(jpx_sector or "").strip() in EXCLUDED_JPX_SECTORS:
        return True
    if str(yf_sector or "").strip() in EXCLUDED_YF_SECTORS:
        return True
    if str(yf_industry or "").strip() in EXCLUDED_YF_INDUSTRIES:
        return True
    return False


def evaluate_net_cash_metrics(
    meta: Dict[str, str],
    info: Dict[str, Any],
    fx_rates: Optional[Dict[str, float]] = None,
) -> Optional[Dict[str, Any]]:
    """
    1銘柄の財務辞書から時価総額・現預金・有利子負債・実質ネットキャッシュ・ネットネット価値を厳密計算。
    データ欠損や金融業該当の場合は None を返す。
    """
    if fx_rates is None:
        fx_rates = {"JPY": 1.0, "USD": 152.0, "EUR": 162.0, "CNY": 21.0}

    code = str(meta.get("code", "")).strip()
    name = str(meta.get("name", "")).strip() or str(info.get("longName") or info.get("shortName") or code)
    jpx_sector = str(meta.get("sector", "")).strip() or "一般"
    market_raw = str(meta.get("market", "")).strip()
    market_short = (
        "プライム" if "プライム" in market_raw
        else "スタンダード" if "スタンダード" in market_raw
        else "グロース" if "グロース" in market_raw
        else market_raw
    )

    yf_sector = str(info.get("sector") or "").strip()
    yf_industry = str(info.get("industry") or "").strip()
    if is_excluded_financial_company(jpx_sector, yf_sector, yf_industry):
        return None

    quote_cur = str(info.get("currency") or "JPY").upper()
    fin_cur = str(info.get("financialCurrency") or "JPY").upper()
    if quote_cur != "JPY":
        return None
    if fin_cur not in fx_rates:
        return None
    fx = fx_rates[fin_cur]

    mcap_raw = _safe_float(info.get("marketCap"))
    cash_raw = _safe_float(info.get("totalCash"))
    debt_raw = _safe_float(info.get("totalDebt"))
    cur_assets_raw = _safe_float(info.get("currentAssets"))
    tot_liab_raw = _safe_float(info.get("totalLiabilities"))
    cur_price = _safe_float(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))

    if mcap_raw is None or mcap_raw <= 0 or cash_raw is None or cash_raw <= 0:
        return None

    market_cap = mcap_raw
    total_cash = cash_raw * fx
    total_debt = (debt_raw * fx) if (debt_raw is not None and debt_raw > 0) else 0.0
    current_assets = (cur_assets_raw * fx) if (cur_assets_raw is not None and cur_assets_raw > 0) else None
    total_liabilities = (tot_liab_raw * fx) if (tot_liab_raw is not None and tot_liab_raw >= 0) else None

    pbr = _safe_float(info.get("priceToBook"))
    ev_raw = _safe_float(info.get("enterpriseValue"))
    net_cash = total_cash - total_debt
    net_cash_ratio = net_cash / market_cap

    # 外れ値・データ不整合ガード: NC倍率が8倍超なのにEVがプラス等
    if net_cash_ratio > 8.0 and ev_raw is not None and ev_raw > 0:
        return None

    excess_cash = net_cash - market_cap
    cash_to_mcap_ratio = total_cash / market_cap

    # グレアム流ネットネット（流動資産 − 総負債）
    graham_net_net_oku = None
    graham_net_net_ratio = None
    if current_assets is not None and total_liabilities is not None:
        g_nn = current_assets - total_liabilities
        graham_net_net_oku = round(g_nn / 1e8, 2)
        graham_net_net_ratio = round(g_nn / market_cap, 3)

    div_rate = _safe_float(info.get("dividendRate") or info.get("trailingAnnualDividendRate"))
    div_yield_raw = _safe_float(info.get("dividendYield"))
    if div_rate is not None and cur_price and cur_price > 0:
        dividend_yield_pct = round((div_rate / cur_price) * 100.0, 2)
    elif div_yield_raw is not None:
        dividend_yield_pct = round(div_yield_raw * 100.0 if div_yield_raw < 0.25 and pbr and div_yield_raw > 0 else div_yield_raw, 2)
    else:
        dividend_yield_pct = 0.0
    if dividend_yield_pct > 25.0 or dividend_yield_pct < 0:
        dividend_yield_pct = 0.0

    per = _safe_float(info.get("trailingPE") or info.get("forwardPE"))

    # operatingMargins / ROE / revenueGrowth: infoが%直値か小数かの両対応
    if "operatingMarginPctDirect" in info:
        op_margin_pct = round(info["operatingMarginPctDirect"], 1) if info["operatingMarginPctDirect"] is not None else None
    else:
        op_m = _safe_float(info.get("operatingMargins"))
        op_margin_pct = round(op_m * 100.0, 1) if op_m is not None else None

    if "roePctDirect" in info:
        roe_pct = round(info["roePctDirect"], 1) if info["roePctDirect"] is not None else None
    else:
        roe = _safe_float(info.get("returnOnEquity"))
        roe_pct = round(roe * 100.0, 1) if roe is not None else None

    if "revGrowthPctDirect" in info:
        rev_growth_pct = round(info["revGrowthPctDirect"], 1) if info["revGrowthPctDirect"] is not None else None
    else:
        rg = _safe_float(info.get("revenueGrowth"))
        rev_growth_pct = round(rg * 100.0, 1) if rg is not None else None

    cur_ratio = _safe_float(info.get("currentRatio"))
    is_profitable = bool((op_margin_pct is not None and op_margin_pct > 0) or (per is not None and per > 0))

    # 「純粋キャッシュリッチ」判定:
    # 決済代行の「預り金」や建設・SaaSの「前受金」、証券子会社の「顧客分別金」で現預金が見かけ上膨らんでいる企業は
    # 総負債が大きくPBRが1倍超（純資産＜時価総額）または純流動資産(流動資産−総負債)が大きくマイナスになる。
    # 株主帰属の純資産裏付けがある本物のキャッシュリッチ株を `is_pure_net_cash = True` として識別する。
    has_equity_backing = (pbr is not None and 0 < pbr <= 1.05)
    has_clean_liabilities = (graham_net_net_ratio is None) or (graham_net_net_ratio >= 0.5)
    is_pure_net_cash = bool(has_equity_backing and has_clean_liabilities)

    return {
        "code": code,
        "name": name,
        "market": market_short,
        "sector": jpx_sector,
        "current_price": round(cur_price, 1) if cur_price else None,
        "market_cap_oku": round(market_cap / 1e8, 2),
        "total_cash_oku": round(total_cash / 1e8, 2),
        "total_debt_oku": round(total_debt / 1e8, 2),
        "net_cash_oku": round(net_cash / 1e8, 2),
        "excess_cash_oku": round(excess_cash / 1e8, 2),
        "net_cash_ratio": round(net_cash_ratio, 3),
        "net_cash_pct": round(net_cash_ratio * 100.0, 1),
        "gross_cash_ratio": round(cash_to_mcap_ratio, 3),
        "current_assets_oku": round(current_assets / 1e8, 2) if current_assets is not None else None,
        "graham_net_net_oku": graham_net_net_oku,
        "graham_net_net_ratio": graham_net_net_ratio,
        "is_debt_free": total_debt == 0.0,
        "is_profitable": is_profitable,
        "is_pure_net_cash": is_pure_net_cash,
        "pbr": round(pbr, 2) if pbr is not None and pbr > 0 else None,
        "per": round(per, 1) if per is not None and 0 < per < 500 else None,
        "dividend_yield_pct": dividend_yield_pct,
        "operating_margins_pct": op_margin_pct,
        "roe_pct": roe_pct,
        "revenue_growth_pct": rev_growth_pct,
        "current_ratio": round(cur_ratio * 100.0, 0) if cur_ratio is not None and cur_ratio < 100 else None,
        "financial_currency": fin_cur,
    }


def fetch_bulk_tse_financials() -> List[List[Any]]:
    """東証全上場銘柄の最新四半期バランスシート・バリュエーションを一括取得（約1秒）"""
    payload = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "exchange", "operation": "equal", "right": "TSE"},
        ],
        "options": {"lang": "ja"},
        "markets": ["japan"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": TV_SCAN_COLUMNS,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 5000],
    }
    req = urllib.request.Request(
        TV_JAPAN_SCAN_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return [row.get("d", []) for row in (body.get("data") or []) if row.get("d")]


def scan_all_tse_net_cash_stocks(
    min_net_cash_ratio: float = 1.0,
    force_refresh: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    東証プライム・スタンダード・グロース全内国普通株式（金融業除外）を一括走査し、
    実質ネットキャッシュ ≧ 時価総額 (倍率 ≧ min_net_cash_ratio) の全企業を漏れなく抽出する。
    """
    t_start = time.time()
    all_tse = get_all_tse_stocks(force_refresh=False)
    tse_map = {s["code"]: s for s in all_tse}
    jpx_fin_codes = {s["code"] for s in all_tse if is_excluded_financial_company(s.get("sector", ""))}

    if not force_refresh and os.path.exists(RAW_CACHE_PATH):
        try:
            with open(RAW_CACHE_PATH, "r", encoding="utf-8") as f:
                c_obj = json.load(f)
            c_time = datetime.fromisoformat(c_obj.get("cached_at", "2000-01-01"))
            if datetime.now() - c_time < timedelta(hours=RAW_CACHE_TTL_HOURS) and c_obj.get("schema_v") == 3:
                raw_rows = c_obj.get("rows", [])
            else:
                raw_rows = []
        except Exception:
            raw_rows = []
    else:
        raw_rows = []

    if not raw_rows:
        print(f"[net_cash] 東証全上場 {len(all_tse):,} 社の最新四半期バランスシートを一括取得中...")
        raw_rows = fetch_bulk_tse_financials()
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(RAW_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump({
                "schema_v": 3,
                "cached_at": datetime.now().isoformat(),
                "rows": raw_rows,
            }, f, ensure_ascii=False)

    fx_rates = {"JPY": 1.0, "USD": 152.0, "EUR": 162.0, "CNY": 21.0, "GBP": 192.0}
    evaluated_list: List[Dict[str, Any]] = []
    excluded_fin_total = 0

    for d in raw_rows:
        if len(d) < 23:
            continue
        code = str(d[0] or "").strip().upper()
        if code not in tse_map:
            continue  # ETF/REIT/PRO Market/外国株はJPX内国普通株式マスターで厳格除外

        meta = tse_map[code]
        tv_sec = str(d[19] or "").strip()
        tv_ind = str(d[20] or "").strip()
        if code in jpx_fin_codes or is_excluded_financial_company(meta.get("sector", ""), tv_sec, tv_ind):
            excluded_fin_total += 1
            continue

        cash_val = d[4] if d[4] is not None else d[5]
        debt_val = d[6] if d[6] is not None else d[7]
        div_y = d[13] if d[13] is not None else d[14]

        info_dict = {
            "longName": d[1],
            "currentPrice": d[2],
            "marketCap": d[3],
            "totalCash": cash_val,
            "totalDebt": debt_val if debt_val is not None else 0.0,
            "currentAssets": d[8],
            "totalLiabilities": d[9],
            "enterpriseValue": d[10],
            "priceToBook": d[11],
            "trailingPE": d[12],
            "dividendYield": div_y,
            "operatingMarginPctDirect": _safe_float(d[15]),
            "roePctDirect": _safe_float(d[16]),
            "revGrowthPctDirect": _safe_float(d[17]),
            "currentRatio": d[18],
            "sector": tv_sec,
            "industry": tv_ind,
            "currency": d[21] or "JPY",
            "financialCurrency": d[22] or "JPY",
        }
        rec = evaluate_net_cash_metrics(meta, info_dict, fx_rates)
        if rec is not None:
            evaluated_list.append(rec)

    matched = [r for r in evaluated_list if r["net_cash_ratio"] >= min_net_cash_ratio]
    matched.sort(key=lambda x: (-x["net_cash_ratio"], -x["excess_cash_oku"]))

    gross_cash_ge_mcap_count = sum(1 for r in evaluated_list if r.get("gross_cash_ratio", 0) >= 1.0)
    graham_net_net_count = sum(1 for r in evaluated_list if (r.get("graham_net_net_ratio") or 0) >= 1.0)
    profitable_count = sum(1 for r in matched if r.get("is_profitable"))
    pure_net_cash_count = sum(1 for r in matched if r.get("is_pure_net_cash"))
    pure_and_profitable_count = sum(1 for r in matched if r.get("is_pure_net_cash") and r.get("is_profitable"))
    debt_free_count = sum(1 for r in matched if r.get("is_debt_free"))
    super_bargain_count = sum(1 for r in matched if r["net_cash_ratio"] >= 1.5)
    pbr_vals = [r["pbr"] for r in matched if r.get("pbr") is not None]
    median_pbr = round(statistics.median(pbr_vals), 2) if pbr_vals else None
    max_ratio = matched[0]["net_cash_ratio"] if matched else 0.0

    sector_counts: Dict[str, int] = {}
    for r in matched:
        sec = r.get("sector") or "その他"
        sector_counts[sec] = sector_counts.get(sec, 0) + 1
    top_sectors = sorted(sector_counts.items(), key=lambda x: -x[1])

    updated_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    summary = {
        "updated_at": updated_str,
        "definition": "実質ネットキャッシュ ＝ (現預金＋短期有価証券) − 有利子負債 ≧ 時価総額",
        "excluded_sectors": "銀行業・証券、商品先物取引業・保険業・その他金融業（および実質金融グループ）",
        "total_tse_ordinary": len(all_tse),
        "excluded_financial_count": excluded_fin_total,
        "valid_evaluated_count": len(evaluated_list),
        "matched_net_cash_count": len(matched),
        "pure_net_cash_count": pure_net_cash_count,
        "pure_and_profitable_count": pure_and_profitable_count,
        "gross_cash_ge_mcap_count": gross_cash_ge_mcap_count,
        "graham_net_net_count": graham_net_net_count,
        "profitable_matched_count": profitable_count,
        "debt_free_matched_count": debt_free_count,
        "super_bargain_1_5x_count": super_bargain_count,
        "max_net_cash_ratio": max_ratio,
        "median_pbr": median_pbr,
        "top_sectors": [{"sector": k, "count": v} for k, v in top_sectors],
        "elapsed_sec": round(time.time() - t_start, 2),
    }

    return {
        "updated_at": updated_str,
        "summary": summary,
        "stocks": matched,
    }


def export_net_cash_charts(stocks: List[Dict[str, Any]], chunk_size: int = 40) -> str:
    """
    実質ネットキャッシュ該当全銘柄の6ヶ月日足OHLCVデータを一括取得し、
    CORSプロキシ不要でGitHub Pages上から0msでチャート描画できる軽量JSON (web/data/net_cash_charts.json) を出力する。
    形式: { "7034": [["2026-06-01", 250.0, 260.0, 248.0, 255.0, 12000], ...], ... }
    """
    import yfinance as yf

    os.makedirs(WEB_DATA_DIR, exist_ok=True)
    codes = [str(r["code"]).strip() for r in stocks if r.get("code")]
    charts_map: Dict[str, List[List[Any]]] = {}

    if not codes:
        with open(WEB_CHARTS_JSON_PATH, "w", encoding="utf-8") as f:
            json.dump(charts_map, f, ensure_ascii=False, separators=(",", ":"))
        return WEB_CHARTS_JSON_PATH

    print(f"[net_cash] 該当 {len(codes)} 社の6ヶ月日足チャートデータを一括事前キャッシュ中...")
    for i in range(0, len(codes), chunk_size):
        batch_codes = codes[i:i + chunk_size]
        syms = [f"{c}.T" for c in batch_codes]
        try:
            df = yf.download(
                syms,
                period="6mo",
                interval="1d",
                group_by="ticker",
                progress=False,
                threads=True,
            )
        except Exception as e:
            print(f"  [警告] チャートバッチ取得エラー ({i}〜): {e}")
            continue

        if df is None or df.empty:
            continue

        is_multi = hasattr(df.columns, "levels") and len(df.columns.levels) >= 2
        for c in batch_codes:
            sym = f"{c}.T"
            try:
                sub = df[sym] if is_multi else df
                sub = sub.dropna(subset=["Close"])
                if sub.empty:
                    continue
                candles: List[List[Any]] = []
                for idx_dt, row in sub.iterrows():
                    cl = _safe_float(row.get("Close"))
                    if cl is None or cl <= 0:
                        continue
                    op = _safe_float(row.get("Open")) or cl
                    hi = _safe_float(row.get("High")) or cl
                    lo = _safe_float(row.get("Low")) or cl
                    vo = _safe_float(row.get("Volume")) or 0.0
                    d_str = idx_dt.strftime("%Y-%m-%d") if hasattr(idx_dt, "strftime") else str(idx_dt)[:10]
                    candles.append([
                        d_str,
                        round(op, 1),
                        round(hi, 1),
                        round(lo, 1),
                        round(cl, 1),
                        int(round(vo)),
                    ])
                if candles:
                    charts_map[c] = candles
            except Exception:
                continue

    with open(WEB_CHARTS_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(charts_map, f, ensure_ascii=False, separators=(",", ":"))
    size_kb = os.path.getsize(WEB_CHARTS_JSON_PATH) / 1024.0
    print(f"[net_cash] チャートキャッシュ出力完了: {len(charts_map)}/{len(codes)} 社 ({size_kb:.1f} KB)")
    return WEB_CHARTS_JSON_PATH


def export_net_cash_outputs(result: Dict[str, Any], include_charts: bool = True) -> Dict[str, str]:
    """Web公開用JSON（一覧＋日足チャート）、Excel用UTF-8 BOM付きCSV、3シート構成Excelを一括出力"""
    os.makedirs(WEB_DATA_DIR, exist_ok=True)
    os.makedirs(REPORTS_DIR, exist_ok=True)

    with open(WEB_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    stocks = result.get("stocks", [])
    charts_path = WEB_CHARTS_JSON_PATH
    if include_charts:
        charts_path = export_net_cash_charts(stocks)
    headers_ja = [
        ("順位", lambda i, r: i),
        ("コード", lambda i, r: r["code"]),
        ("銘柄名", lambda i, r: r["name"]),
        ("市場", lambda i, r: r["market"]),
        ("業種", lambda i, r: r["sector"]),
        ("現在株価(円)", lambda i, r: r["current_price"]),
        ("時価総額(億円)", lambda i, r: r["market_cap_oku"]),
        ("現預金等(億円)", lambda i, r: r["total_cash_oku"]),
        ("有利子負債(億円)", lambda i, r: r["total_debt_oku"]),
        ("実質ネットキャッシュ(億円)", lambda i, r: r["net_cash_oku"]),
        ("時価総額超過キャッシュ(億円)", lambda i, r: r["excess_cash_oku"]),
        ("ネットキャッシュ倍率(倍)", lambda i, r: r["net_cash_ratio"]),
        ("ネットキャッシュ比率(%)", lambda i, r: r["net_cash_pct"]),
        ("流動資産合計(億円)", lambda i, r: r.get("current_assets_oku")),
        ("グレアム純流動資産_流動資産引総負債(億円)", lambda i, r: r.get("graham_net_net_oku")),
        ("キャッシュ質判定", lambda i, r: "純粋自己資金NC" if r.get("is_pure_net_cash") else "預り金・前受金等注意(PBR>1/総負債大)"),
        ("無借金", lambda i, r: "無借金" if r["is_debt_free"] else ""),
        ("損益状態", lambda i, r: "黒字" if r["is_profitable"] else "赤字/減益注意"),
        ("PBR(倍)", lambda i, r: r["pbr"]),
        ("PER(倍)", lambda i, r: r["per"]),
        ("配当利回り(%)", lambda i, r: r["dividend_yield_pct"]),
        ("営業利益率(%)", lambda i, r: r["operating_margins_pct"]),
        ("ROE(%)", lambda i, r: r["roe_pct"]),
        ("売上成長率(%)", lambda i, r: r["revenue_growth_pct"]),
    ]

    with open(CSV_OUT_PATH, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([h[0] for h in headers_ja])
        for idx, r in enumerate(stocks, 1):
            writer.writerow([h[1](idx, r) for h in headers_ja])

    rows_all = [{h[0]: h[1](idx, r) for h in headers_ja} for idx, r in enumerate(stocks, 1)]
    profitable_stocks = [r for r in stocks if r.get("is_pure_net_cash") and r.get("is_profitable")]
    rows_prof = [{h[0]: h[1](idx, r) for h in headers_ja} for idx, r in enumerate(profitable_stocks, 1)]

    df_all = pd.DataFrame(rows_all)
    df_prof = pd.DataFrame(rows_prof)
    summary_obj = result.get("summary", {})
    df_sum = pd.DataFrame([
        {"項目": "スキャン更新日時", "値": summary_obj.get("updated_at")},
        {"項目": "抽出定義", "値": summary_obj.get("definition")},
        {"項目": "除外セクター", "値": summary_obj.get("excluded_sectors")},
        {"項目": "東証内国普通株式 総数", "値": summary_obj.get("total_tse_ordinary")},
        {"項目": "除外した金融関連銘柄数", "値": summary_obj.get("excluded_financial_count")},
        {"項目": "有効バランスシート全件検証社数", "値": summary_obj.get("valid_evaluated_count")},
        {"項目": "実質ネットキャッシュ≧時価総額 該当社数", "値": summary_obj.get("matched_net_cash_count")},
        {"項目": "うち営業黒字企業数（バリュートラップ除外）", "値": summary_obj.get("profitable_matched_count")},
        {"項目": "うち完全無借金企業数", "値": summary_obj.get("debt_free_matched_count")},
        {"項目": "うち超割安（NC倍率≧1.5倍）企業数", "値": summary_obj.get("super_bargain_1_5x_count")},
        {"項目": "（参考）負債控除前の単純 現預金≧時価総額 社数", "値": summary_obj.get("gross_cash_ge_mcap_count")},
        {"項目": "（参考）グレアム流 流動資産−総負債≧時価総額 社数", "値": summary_obj.get("graham_net_net_count")},
        {"項目": "該当企業の中央値PBR（倍）", "値": summary_obj.get("median_pbr")},
    ])

    with pd.ExcelWriter(XLSX_OUT_PATH, engine="openpyxl") as writer:
        df_all.to_excel(writer, index=False, sheet_name="全該当銘柄_NC1倍以上")
        df_prof.to_excel(writer, index=False, sheet_name="厳選_営業黒字キャッシュリッチ")
        df_sum.to_excel(writer, index=False, sheet_name="スキャン統計サマリー")

    return {
        "web_json": WEB_JSON_PATH,
        "web_charts_json": charts_path,
        "csv": CSV_OUT_PATH,
        "xlsx": XLSX_OUT_PATH,
    }


def main():
    parser = argparse.ArgumentParser(description="東証全銘柄 実質ネットキャッシュ株（現金≧時価総額）スキャナー")
    parser.add_argument("--refresh", action="store_true", help="キャッシュを無視して東証全銘柄を再取得する")
    parser.add_argument("--min-ratio", type=float, default=1.0, help="抽出する最小ネットキャッシュ倍率（デフォルト: 1.0）")
    parser.add_argument("--deploy", action="store_true", help="スキャン完了後にGitHub Pages (gh-pages) へ自動反映する")
    args = parser.parse_args()

    res = scan_all_tse_net_cash_stocks(
        min_net_cash_ratio=args.min_ratio,
        force_refresh=args.refresh,
    )
    paths = export_net_cash_outputs(res)
    s = res["summary"]

    print("\n" + "=" * 74)
    print(f"💰 東証全銘柄『実質ネットキャッシュ ≧ 時価総額』全件調査完了 ({s['updated_at']})")
    print("=" * 74)
    print(f"  東証内国普通株式 総数          : {s['total_tse_ordinary']:,} 社")
    print(f"  金融業除外                     : {s['excluded_financial_count']:,} 社")
    print(f"  有効バランスシート全件検証社数 : {s['valid_evaluated_count']:,} 社 (処理時間: {s['elapsed_sec']}秒)")
    print(f"  ----------------------------------------------------------------------")
    print(f"  ✅ 実質ネットキャッシュ≧時価総額 (NC≧1.0倍): {s['matched_net_cash_count']:,} 社")
    print(f"     ├─ うち営業黒字の優良企業               : {s['profitable_matched_count']:,} 社")
    print(f"     ├─ うち完全無借金企業                   : {s['debt_free_matched_count']:,} 社")
    print(f"     └─ うちNC倍率1.5倍以上の超キャッシュ株  : {s['super_bargain_1_5x_count']:,} 社")
    print(f"  （参考）負債控除前の単純『現預金≧時価総額』: {s['gross_cash_ge_mcap_count']:,} 社")
    print(f"  （参考）グレアム流『流動資産−総負債≧時価総額』: {s['graham_net_net_count']:,} 社")
    print("=" * 74)
    print(f"  📄 Web JSON : {paths['web_json']}")
    print(f"  📊 CSV一覧  : {paths['csv']}")
    print(f"  📗 Excel帳票: {paths['xlsx']}")
    print("=" * 74)

    if res["stocks"]:
        print("\n🏆 実質ネットキャッシュ倍率 トップ25銘柄:")
        for i, r in enumerate(res["stocks"][:25], 1):
            prof_mark = "黒字" if r["is_profitable"] else "赤字注意"
            pbr_s = f"{r['pbr']}倍" if r["pbr"] is not None else "--"
            print(
                f"  {i:>2}. [{r['code']}] {r['name']} ({r['market']}/{r['sector']}) | "
                f"NC倍率: {r['net_cash_ratio']:.2f}倍 | 時価総額: {r['market_cap_oku']:.1f}億 vs 実質NC: {r['net_cash_oku']:.1f}億 "
                f"(現預金{r['total_cash_oku']:.1f}億 - 負債{r['total_debt_oku']:.1f}億) | PBR:{pbr_s} | 配当:{r['dividend_yield_pct']}% | {prof_mark}"
            )

    if args.deploy:
        from tools.deploy_gh_pages import deploy_to_gh_pages
        deploy_to_gh_pages(skip_export=True)


if __name__ == "__main__":
    main()
