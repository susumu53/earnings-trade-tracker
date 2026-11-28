#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
市場データAPI連携モジュール (market_data.py)

yfinanceおよび公開市場データソースから日本株（TSE）の
リアルタイム株価、決算予定日、テクニカル指標、波動計算、決算後1週間値動きを自動取得
"""

import os
import json
import math
from datetime import datetime, timedelta, date
from typing import Dict, Any, Optional, List, Tuple
import pandas as pd
import yfinance as yf

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_FILE = os.path.join(DATA_DIR, "market_data_cache.json")
_MEM_CACHE: Dict[str, Dict[str, Any]] = {}

def _load_market_cache() -> Dict[str, Dict[str, Any]]:
    global _MEM_CACHE
    if _MEM_CACHE:
        return _MEM_CACHE
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                _MEM_CACHE = json.load(f)
        except Exception:
            _MEM_CACHE = {}
    return _MEM_CACHE

def _save_market_cache(ticker: str, data: Dict[str, Any]):
    global _MEM_CACHE
    _MEM_CACHE[ticker] = data
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp_file = CACHE_FILE + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(_MEM_CACHE, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, CACHE_FILE)
    except Exception:
        pass

try:
    from tools.universe import get_stock_info
except ImportError:
    try:
        from universe import get_stock_info
    except ImportError:
        get_stock_info = None

try:
    from tools.calendar_util import is_price_date_fresh
except ImportError:
    from calendar_util import is_price_date_fresh


def normalize_ticker(ticker: str) -> str:
    """銘柄コードを日本株シンボル (XXXX.T) に正規化"""
    ticker_clean = str(ticker).strip().upper()
    if ticker_clean.isdigit():
        return f"{ticker_clean}.T"
    if not ticker_clean.endswith(".T") and ticker_clean[:-1].isdigit():
        # 例: 6501A などの対応
        return f"{ticker_clean}.T"
    return ticker_clean

def calculate_atr(df: pd.DataFrame, period: int = 14, fallback_price: float = 1000.0) -> float:
    """日足DataFrame（High, Low, Close）からATR（Average True Range）を計算"""
    if df is None or df.empty or len(df) < 2:
        return max(1.0, round(float(fallback_price * 0.03), 1))
    try:
        high = df["High"]
        low = df["Low"]
        close = df["Close"]
        tr1 = high - low
        tr2 = (high - close.shift(1)).abs()
        tr3 = (low - close.shift(1)).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        if len(tr) >= period:
            atr = float(tr.tail(period).mean())
        else:
            atr = float(tr.mean())
        return max(1.0, round(atr, 1))
    except Exception:
        return max(1.0, round(float(fallback_price * 0.03), 1))


def classify_revision(
    earnings_growth: Optional[float],
    revenue_growth: Optional[float],
    consensus_status: str = "中立",
    progress_deviation: Optional[float] = None,
    surprise_pct: Optional[float] = None,
) -> Tuple[str, int]:
    """
    業績モメンタム・上方修正期待度を★1〜★5で判定する。
    四半期進捗率乖離 (progress_deviation) やコンセンサス乖離 (surprise_pct) が
    利用可能な場合はそれを優先し、ない場合は前年比純利益成長率 (earnings_growth) で判定する。

    Returns:
        (ラベル文字列, 星の数)
    """
    # 1. 進捗率乖離またはコンセンサスサプライズがある場合（P1-2: progress_calculator連動）
    if progress_deviation is not None:
        if progress_deviation >= 10.0 or (surprise_pct is not None and surprise_pct >= 25.0):
            return f"★★★★★ 非常に有望 (進捗率乖離{progress_deviation:+.1f}pt・大幅上振れ期待)", 5
        if progress_deviation >= 5.0 or (surprise_pct is not None and surprise_pct >= 12.0):
            return f"★★★★ 有望 (進捗率乖離{progress_deviation:+.1f}pt・好調ペース)", 4
        if progress_deviation >= 0.0:
            return f"★★★ 標準 (進捗率乖離{progress_deviation:+.1f}pt・巡航ペース)", 3
        if progress_deviation >= -5.0:
            return f"★★ 注意 (進捗率乖離{progress_deviation:+.1f}pt・やや遅れ気味)", 2
        return f"★ 警戒 (進捗率乖離{progress_deviation:+.1f}pt・下方修正リスク)", 1

    # 2. 進捗率データがない場合は従来の前年比純利益成長率で判定
    if earnings_growth is not None:
        strong_revenue = revenue_growth is not None and revenue_growth >= 10.0
        if earnings_growth >= 30.0:
            return "★★★★★ 非常に有望 (利益成長+30%超)", 5
        if earnings_growth >= 15.0:
            return "★★★★ 有望 (利益成長+15%超)", 4
        if earnings_growth >= 5.0:
            return "★★★ 標準 (巡航増益ペース)", 3
        if earnings_growth >= 0.0:
            if strong_revenue:
                return "★★★ 標準 (増収だが利益は伸び悩み)", 3
            return "★★ 注意 (増益モメンタム鈍化)", 2
        return "★ 警戒 (減益・下方修正リスク)", 1

    # 3. 業績データなしの場合はアナリスト目標株価コンセンサスから推計
    if consensus_status == "上振れ期待" or (surprise_pct is not None and surprise_pct >= 10.0):
        return "★★★★ 有望 (目標株価上振れ期待)", 4
    if consensus_status == "下振れ懸念" or (surprise_pct is not None and surprise_pct < -5.0):
        return "★ 警戒 (目標株価下振れ懸念)", 1
    return "★★★ 標準 (データ巡航)", 3


_MARKET_REGIME_CACHE: Dict[str, Any] = {}


def get_market_regime(force_refresh: bool = False) -> Dict[str, Any]:
    """
    東証市場全体の地合い（マーケットレジーム）を TOPIX ETF (1306.T) から自動判定する。

    判定基準:
    - 25MA以上 かつ 25MA傾き上向き → 強気相場（BULL: +5pt、全戦略積極）
    - 25MA付近（±1.5%以内） → 中立・揉み合い（NEUTRAL: 0pt）
    - 25MA未満（下落トレンド） → 調整警戒（BEAR: 戦略Bに-10pt、戦略Aに-5pt）
    - 直近前日比 -2.0% 以下 → 急落ショック（PANIC: 戦略B原則見送り、全体-15pt）
    """
    global _MARKET_REGIME_CACHE
    if not force_refresh and _MARKET_REGIME_CACHE:
        return _MARKET_REGIME_CACHE

    default_regime = {
        "status": "neutral",
        "label": "中立（市場データ平常）",
        "score_modifier_a": 0.0,
        "score_modifier_b": 0.0,
        "score_modifier_c": 0.0,
        "strategy_b_allowed": True,
        "topix_price": 0.0,
        "topix_bias25": 0.0,
        "topix_daily_chg_pct": 0.0,
        "warning": ""
    }

    try:
        t = yf.Ticker("1306.T")
        hist = t.history(period="3mo")
        if hist.empty or len(hist) < 25:
            # 日経平均でフォールバック
            t = yf.Ticker("^N225")
            hist = t.history(period="3mo")

        if hist.empty or len(hist) < 25:
            return default_regime

        close = hist["Close"]
        cur = float(close.iloc[-1])
        prev = float(close.iloc[-2])
        ma25 = float(close.rolling(window=25).mean().iloc[-1])

        daily_chg_pct = round(((cur - prev) / prev) * 100, 2)
        bias25 = round(((cur - ma25) / ma25) * 100, 2)

        # 判定
        if daily_chg_pct <= -2.0:
            regime = {
                "status": "panic",
                "label": f"[急落警戒] 市場急落ショック警戒 (前日比 {daily_chg_pct:+.1f}%)",
                "score_modifier_a": -8.0,
                "score_modifier_b": -20.0,
                "score_modifier_c": -5.0,
                "strategy_b_allowed": False,
                "topix_price": round(cur, 1),
                "topix_bias25": bias25,
                "topix_daily_chg_pct": daily_chg_pct,
                "warning": "[注意] 地合い急落日のため決算またぎ（戦略B）は原則見送りを推奨"
            }
        elif bias25 < -2.0:
            regime = {
                "status": "bear",
                "label": f"[調整警戒] 調整警戒局面 (25MA乖離 {bias25:+.1f}%)",
                "score_modifier_a": -4.0,
                "score_modifier_b": -10.0,
                "score_modifier_c": -2.0,
                "strategy_b_allowed": True,
                "topix_price": round(cur, 1),
                "topix_bias25": bias25,
                "topix_daily_chg_pct": daily_chg_pct,
                "warning": "[注意] 市場全体が調整局面のため、決算またぎの連れ安リスクに注意"
            }
        elif bias25 >= 1.0:
            regime = {
                "status": "bull",
                "label": f"[強気相場] 上昇トレンド追い風 (25MA乖離 {bias25:+.1f}%)",
                "score_modifier_a": +4.0,
                "score_modifier_b": +5.0,
                "score_modifier_c": +4.0,
                "strategy_b_allowed": True,
                "topix_price": round(cur, 1),
                "topix_bias25": bias25,
                "topix_daily_chg_pct": daily_chg_pct,
                "warning": ""
            }
        else:
            regime = {
                "status": "neutral",
                "label": f"[中立揉合] 揉み合い・中立相場 (25MA乖離 {bias25:+.1f}%)",
                "score_modifier_a": 0.0,
                "score_modifier_b": 0.0,
                "score_modifier_c": 0.0,
                "strategy_b_allowed": True,
                "topix_price": round(cur, 1),
                "topix_bias25": bias25,
                "topix_daily_chg_pct": daily_chg_pct,
                "warning": ""
            }

        _MARKET_REGIME_CACHE = regime
        return regime
    except Exception:
        return default_regime


def fetch_stock_live_data(ticker_input: str, force_refresh: bool = False) -> Dict[str, Any]:
    """
    銘柄コードから市場の実データを自動取得し、テクニカル分析・波動計算・目標値を自動生成
    （レートリミット時やエラー時はキャッシュからフォールバック）
    """
    symbol = normalize_ticker(ticker_input)
    ticker_code = ticker_input.strip().upper().replace(".T", "")
    cache = _load_market_cache()

    if not force_refresh and ticker_code in cache:
        # キャッシュは「株価基準日が最新の確定済み東証営業日」の場合のみ再利用する
        cached_entry = cache[ticker_code]
        if (cached_entry.get("current_price") and cached_entry.get("target_price")
                and is_price_date_fresh(cached_entry.get("price_date"))):
            cached_entry["price_stale"] = False
            return cached_entry

    def _stale_fallback() -> Optional[Dict[str, Any]]:
        """API失敗時のキャッシュ返却（鮮度不足なら price_stale=True を付与）"""
        if ticker_code in cache:
            entry = dict(cache[ticker_code])
            entry["price_stale"] = not is_price_date_fresh(entry.get("price_date"))
            return entry
        return None

    try:
        t = yf.Ticker(symbol)

        # 1. 銘柄基本情報
        info = {}
        try:
            info = t.info or {}
        except Exception:
            pass

        # 日本語会社名・業種名を優先取得
        stock_meta = get_stock_info(ticker_code) if get_stock_info else None
        if stock_meta and stock_meta.get("name"):
            name = stock_meta["name"]
        else:
            name = info.get("longName") or info.get("shortName") or ticker_input

        if stock_meta and stock_meta.get("sector"):
            sector = stock_meta["sector"]
        else:
            sector = info.get("sector") or info.get("industry") or "一般"

        # 2. 直近株価と日足データ (過去6ヶ月)
        hist = t.history(period="6mo")
        if hist.empty:
            fb = _stale_fallback()
            if fb:
                return fb
            raise ValueError(f"銘柄コード {symbol} の株価データを取得できませんでした。コードを確認してください。")
        hist = hist.dropna(subset=["Close"])
        if hist.empty:
            fb = _stale_fallback()
            if fb:
                return fb
            raise ValueError(f"銘柄コード {symbol} の有効な株価データが取得できませんでした。")

        # 現在株価とデータ基準日
        current_price = round(float(hist["Close"].iloc[-1]), 1)
        price_date = hist.index[-1].strftime("%Y-%m-%d")
    except Exception as e:
        fb = _stale_fallback()
        if fb:
            return fb
        raise e

    # 3. テクニカル指標計算 (25MA, 75MA, ボリンジャーバンド, 直近高値・安値, ATR)
    close_series = hist["Close"]
    high_series = hist["High"]
    low_series = hist["Low"]
    volume_series = hist["Volume"]

    ma25 = round(float(close_series.rolling(window=25).mean().iloc[-1]), 1) if len(close_series) >= 25 else current_price
    ma75 = round(float(close_series.rolling(window=75).mean().iloc[-1]), 1) if len(close_series) >= 75 else ma25
    ma25_bias = round(((current_price - ma25) / ma25) * 100, 2)

    # ボリンジャーバンド (25日, ±2σ)
    std25 = float(close_series.rolling(window=25).std().iloc[-1]) if len(close_series) >= 25 else 0
    bb_upper = round(ma25 + (std25 * 2), 1)
    bb_lower = round(ma25 - (std25 * 2), 1)

    # 過去20日間の最高値・最安値
    high_20d = round(float(high_series.tail(20).max()), 1)
    low_20d = round(float(low_series.tail(20).min()), 1)

    # ATR (14日: Average True Range) の精密算出
    atr14 = calculate_atr(hist, period=14, fallback_price=current_price)
    atr_pct = round((atr14 / current_price) * 100, 2)

    # 4. チャート波動（安値A、高値B、押し目C）のスイング自動検出
    # 直近30日の極値から自動推計
    low_a = round(float(low_series.tail(30).min()), 1)
    # A以降の最高値B
    sub_df = hist.tail(30)
    idx_a = sub_df["Low"].idxmin()
    after_a = sub_df.loc[idx_a:]
    high_b = round(float(after_a["High"].max()), 1) if not after_a.empty else high_20d
    # B以降の安値C（現在株価に近い押し目）
    idx_b = after_a["High"].idxmax() if not after_a.empty else idx_a
    after_b = sub_df.loc[idx_b:]
    pull_c = round(float(after_b["Low"].min()), 1) if len(after_b) > 1 else current_price

    # 波動計算ターゲット (N, V, E)
    if high_b > low_a and pull_c <= high_b:
        wave_n = round(pull_c + (high_b - low_a), 1)
        wave_v = round(high_b + (high_b - pull_c), 1)
        wave_e = round(high_b + (high_b - low_a), 1)
    else:
        wave_n = round(current_price * 1.15, 1)
        wave_v = round(current_price * 1.20, 1)
        wave_e = round(current_price * 1.25, 1)

    # 5. テクニカル形状パターンの厳格判定（負けパターン＝下落ナイフの偽ダブルボトム＆未放れスクイーズを排除）
    ma5 = round(float(close_series.rolling(window=5).mean().iloc[-1]), 1) if len(close_series) >= 5 else current_price
    ma25_prev5 = float(close_series.rolling(window=25).mean().iloc[-6]) if len(close_series) >= 30 else ma25
    ma25_rising = ma25 >= (ma25_prev5 * 0.997)
    high_10d = round(float(high_series.tail(10).max()), 1)

    if len(volume_series) >= 25:
        _v5 = float(volume_series.tail(5).mean())
        _vp20 = float(volume_series.iloc[-25:-5].mean())
        pre_vol_ratio = (_v5 / _vp20) if _vp20 > 0 else 1.0
    else:
        pre_vol_ratio = 1.0

    if current_price >= high_20d * 0.98 and current_price >= ma25:
        technical_pattern = "直近高値ブレイク型"
    elif ma25 > 0 and (bb_upper - bb_lower) / ma25 < 0.09 and current_price > ma25 and current_price >= high_10d * 0.99 and pre_vol_ratio >= 1.2:
        technical_pattern = "ボリンジャースクイーズ型"
    elif ma25 > 0 and abs(current_price - ma25) / ma25 <= 0.035 and current_price >= ma25 * 0.985 and ma25_rising and current_price >= ma5 * 0.995:
        technical_pattern = "25日線押し目反発型"
    elif current_price >= ma25 >= ma75 and ma25_rising:
        technical_pattern = "カップウィズハンドル型"
    elif current_price >= ma5 and current_price >= low_20d * 1.035 and current_price >= high_10d * 0.96 and ma25_bias >= -8.0:
        technical_pattern = "ダブルボトム反転型"
    else:
        # 25MA下向き下落トレンドや方向感のないレンジは「下降・様子見型」とし、無理なエントリー対象から除外する
        technical_pattern = "下降・様子見型"

    # 目標株価と損切りラインの自動推奨（TIME期限切れ多発を防ぎ、1〜2週間で到達可能な現実的利確幅へ最適化）
    if technical_pattern == "直近高値ブレイク型":
        raw_target = wave_v
    elif technical_pattern == "カップウィズハンドル型":
        raw_target = wave_e
    else:
        raw_target = wave_n

    max_realistic_target = round(min(current_price * 1.18, current_price + (atr14 * 3.2)), 1)
    recommended_target = round(min(raw_target, max_realistic_target), 1)
    if recommended_target <= current_price * 1.04:
        recommended_target = round(min(current_price * 1.12, current_price + max(atr14 * 2.2, current_price * 0.055)), 1)

    # 分割利確（半分利確＋建値ストップ移動）用の第1目標値
    half_target_price = round(current_price + max(atr14 * 1.6, (recommended_target - current_price) * 0.55), 1)

    # 損切りライン: 直近押し目または25MA下、ATR×1.3のノイズ耐性を確保しつつ -7.5% を下限キャップとする
    candidate_stop = round(min(pull_c * 0.975, ma25 * 0.975), 1)
    min_stop_distance = round(current_price - (atr14 * 1.3), 1)
    recommended_stop = round(min(candidate_stop, min_stop_distance), 1)

    max_stop_level = round(current_price * 0.925, 1)
    recommended_stop = max(recommended_stop, max_stop_level)
    if recommended_stop >= current_price:
        recommended_stop = round(current_price * 0.955, 1)

    # 6. 次回決算予定日の取得
    earnings_date_str = ""
    try:
        cal = getattr(t, "calendar", None)
        if cal and "Earnings Date" in cal:
            e_dates = cal["Earnings Date"]
            if e_dates and len(e_dates) > 0:
                ed = e_dates[0]
                if isinstance(ed, (datetime, date)):
                    earnings_date_str = ed.strftime("%Y-%m-%d")
                elif isinstance(ed, str):
                    earnings_date_str = ed.split("T")[0]
    except Exception:
        pass

    # 7. 業績・コンセンサス情報
    trailing_pe = round(float(info.get("trailingPE", 0.0)), 1) if info.get("trailingPE") else 0.0
    forward_pe = round(float(info.get("forwardPE", 0.0)), 1) if info.get("forwardPE") else 0.0
    target_mean_price = round(float(info.get("targetMeanPrice", 0.0)), 1) if info.get("targetMeanPrice") else 0.0

    # 8. 時価総額（円）
    market_cap = int(info.get("marketCap", 0)) if info.get("marketCap") else 0

    # 9. 出来高比率（P2-2: 直近5日平均 / その手前の20日平均の非重複比較）
    if len(volume_series) >= 25:
        vol_5d_avg = float(volume_series.tail(5).mean())
        vol_prior_20d = float(volume_series.iloc[-25:-5].mean())
        volume_ratio = round(vol_5d_avg / vol_prior_20d, 2) if vol_prior_20d > 0 else 1.0
    elif len(volume_series) >= 10:
        vol_5d_avg = float(volume_series.tail(5).mean())
        vol_prior = float(volume_series.iloc[:-5].mean())
        volume_ratio = round(vol_5d_avg / vol_prior, 2) if vol_prior > 0 else 1.0
    else:
        volume_ratio = 1.0

    # 9-2. 流動性：25日平均売買代金（円）= 終値 × 出来高 の25日平均
    turnover_window = min(25, len(close_series))
    try:
        avg_turnover_25d = int(float((close_series.tail(turnover_window) * volume_series.tail(turnover_window)).mean()))
    except Exception:
        avg_turnover_25d = 0

    consensus_status = "中立"
    if target_mean_price > current_price * 1.1:
        consensus_status = "上振れ期待"
    elif target_mean_price > 0 and target_mean_price < current_price:
        consensus_status = "下振れ懸念"

    # 10. 業績成長率 & 進捗率・コンセンサス乖離（P1-2: progress_calculator連動）
    earnings_growth = round(float(info.get("earningsGrowth", 0.0)) * 100, 1) if info.get("earningsGrowth") is not None else None
    revenue_growth = round(float(info.get("revenueGrowth", 0.0)) * 100, 1) if info.get("revenueGrowth") is not None else None
    operating_margins = round(float(info.get("operatingMargins", 0.0)) * 100, 1) if info.get("operatingMargins") is not None else None

    # コンセンサス目標株価との乖離率（%）
    surprise_pct = None
    if target_mean_price > 0 and current_price > 0:
        surprise_pct = round(((target_mean_price - current_price) / current_price) * 100, 1)

    # 四半期進捗率および進捗乖離の抽出（株探の会社通期予想＆季節性ベンチマーク優先）
    progress_info = {}
    progress_deviation = None
    try:
        try:
            from tools.progress_calculator import extract_financial_progress
        except ImportError:
            from progress_calculator import extract_financial_progress
        progress_info = extract_financial_progress(ticker_obj=t, info=info, ticker_code=ticker_code)
        progress_deviation = progress_info.get("progress_deviation")
        if progress_info.get("company_name") and all(ord(ch) < 128 for ch in str(name)):
            name = progress_info["company_name"]
    except Exception:
        pass

    # 業績モメンタム・上方修正期待度の推計判定（★〜★★★★★）
    if progress_info.get("recent_downward_revision"):
        revision_prob, revision_stars = "★ 警戒（今期下方修正履歴あり・見送り推奨）", 1
    else:
        revision_prob, revision_stars = classify_revision(
            earnings_growth=earnings_growth,
            revenue_growth=revenue_growth,
            consensus_status=consensus_status,
            progress_deviation=progress_deviation,
            surprise_pct=surprise_pct
        )

    # 想定リターン & リスクリワード
    reward = recommended_target - current_price
    risk = current_price - recommended_stop
    exp_return_pct = round((reward / current_price) * 100, 2)
    rr_ratio = round(reward / risk, 2) if risk > 0 else 99.9

    result = {
        "ticker": ticker_input.strip().upper().replace(".T", ""),
        "symbol": symbol,
        "name": name,
        "sector": sector,
        "current_price": current_price,
        "price_date": price_date,
        "earnings_date": earnings_date_str,
        "technical_pattern": technical_pattern,
        "ma25": ma25,
        "ma75": ma75,
        "ma25_bias_pct": ma25_bias,
        "bb_upper": bb_upper,
        "bb_lower": bb_lower,
        "wave_a": low_a,
        "wave_b": high_b,
        "wave_c": pull_c,
        "wave_targets": {
            "N_target": wave_n,
            "V_target": wave_v,
            "E_target": wave_e
        },
        "target_price": recommended_target,
        "half_target_price": half_target_price,
        "stop_loss": recommended_stop,
        "expected_return_pct": exp_return_pct,
        "risk_reward_ratio": rr_ratio,
        "trailing_pe": trailing_pe,
        "forward_pe": forward_pe,
        "consensus_status": consensus_status,
        "market_cap": market_cap,
        "volume_ratio": volume_ratio,
        "avg_turnover_25d": avg_turnover_25d,
        "atr14": atr14,
        "atr_pct": atr_pct,
        "price_stale": not is_price_date_fresh(price_date),
        "earnings_growth": earnings_growth,
        "revenue_growth": revenue_growth,
        "operating_margins": operating_margins,
        "progress_op": progress_info.get("progress_op"),
        "avg_historical_progress": progress_info.get("avg_historical_progress"),
        "progress_deviation": progress_deviation,
        "recent_upward_revision": bool(progress_info.get("recent_upward_revision", False)),
        "recent_downward_revision": bool(progress_info.get("recent_downward_revision", False)),
        "latest_q_op_yoy_pct": progress_info.get("latest_q_op_yoy_pct"),
        "full_year_op_yoy_pct": progress_info.get("full_year_op_yoy_pct"),
        "surprise_pct": surprise_pct,
        "progress_info": progress_info,
        "revision_probability": revision_prob,
        "revision_stars": revision_stars
    }
    _save_market_cache(ticker_code, result)
    return result


def fetch_stock_chart_data(ticker_input: str, period: str = "6mo") -> Dict[str, Any]:
    """
    チャート描画用の詳細日足ローソク足、移動平均線、ボリンジャーバンド、出来高、RSIを生成
    """
    symbol = normalize_ticker(ticker_input)
    t = yf.Ticker(symbol)

    hist = t.history(period=period)
    if hist.empty:
        raise ValueError(f"{symbol} の日足データを取得できませんでした。")

    # 基本情報の取得
    live_meta = fetch_stock_live_data(ticker_input)

    # タイムゾーンを統一して文字列化
    hist.index = hist.index.tz_localize(None)

    # 1. 移動平均線の計算
    hist["MA25"] = hist["Close"].rolling(window=25).mean()
    hist["MA75"] = hist["Close"].rolling(window=75).mean()

    # 2. ボリンジャーバンド (25日, ±2σ)
    std25 = hist["Close"].rolling(window=25).std()
    hist["BB_Upper"] = hist["MA25"] + (std25 * 2)
    hist["BB_Lower"] = hist["MA25"] - (std25 * 2)

    # 3. RSI (14日)
    delta = hist["Close"].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
    rs = gain / loss
    hist["RSI14"] = 100 - (100 / (1 + rs))

    # 出来高移動平均 (25日)
    hist["VolMA25"] = hist["Volume"].rolling(window=25).mean()

    candles = []
    for dt, row in hist.iterrows():
        date_str = dt.strftime("%Y-%m-%d")
        c = float(row["Close"])
        o = float(row["Open"])
        h = float(row["High"])
        l = float(row["Low"])
        v = int(row["Volume"])

        ma25_val = round(float(row["MA25"]), 1) if pd.notna(row["MA25"]) else None
        ma75_val = round(float(row["MA75"]), 1) if pd.notna(row["MA75"]) else None
        bbu_val = round(float(row["BB_Upper"]), 1) if pd.notna(row["BB_Upper"]) else None
        bbl_val = round(float(row["BB_Lower"]), 1) if pd.notna(row["BB_Lower"]) else None
        rsi_val = round(float(row["RSI14"]), 1) if pd.notna(row["RSI14"]) else None
        vol_ma = int(row["VolMA25"]) if pd.notna(row["VolMA25"]) else None

        candles.append({
            "date": date_str,
            "open": round(o, 1),
            "high": round(h, 1),
            "low": round(l, 1),
            "close": round(c, 1),
            "volume": v,
            "ma25": ma25_val,
            "ma75": ma75_val,
            "bb_upper": bbu_val,
            "bb_lower": bbl_val,
            "rsi": rsi_val,
            "vol_ma25": vol_ma
        })

    # 最新値におけるテクニカル根拠の診断
    latest_candle = candles[-1]
    cur_rsi = latest_candle["rsi"] or 50.0
    cur_vol = latest_candle["volume"]
    cur_vol_ma = latest_candle["vol_ma25"] or 1
    vol_ratio = round((cur_vol / cur_vol_ma), 2) if cur_vol_ma > 0 else 1.0

    technical_diagnosis = []
    # トレンド判定
    if live_meta["current_price"] >= live_meta["ma25"]:
        if live_meta["ma25"] >= live_meta["ma75"]:
            technical_diagnosis.append("【上昇トレンド】株価 ≧ 25MA ≧ 75MA（パーフェクトオーダー形成中）")
        else:
            technical_diagnosis.append("【底打ち反転】25日移動平均線を上抜け、上昇軌道へ転換中")
    else:
        technical_diagnosis.append("【調整局面】25日線下での自律反発・底値固めを監視")

    # 乖離率
    bias = live_meta["ma25_bias_pct"]
    if 0 <= bias <= 5.0:
        technical_diagnosis.append(f"【押し目妙味】25日線乖離率 {bias}%（過熱感が全くなく最も買いやすい水準）")
    elif bias > 10.0:
        technical_diagnosis.append(f"【過熱警戒】25日線乖離率 {bias}%（上昇ピッチ急、押し目を待つのが無難）")

    # ボリンジャーバンド
    if latest_candle["bb_upper"] and live_meta["current_price"] >= latest_candle["bb_upper"] * 0.98:
        technical_diagnosis.append("【バンドウォーク】ボリンジャー+2σに沿った力強い上昇トレンド突入")

    # RSI
    if cur_rsi >= 70:
        technical_diagnosis.append(f"【モメンタム強】RSI(14)は {cur_rsi}（買い圧力優勢）")
    elif cur_rsi <= 35:
        technical_diagnosis.append(f"【売られすぎ反転】RSI(14)は {cur_rsi}（リバウンド圏）")
    else:
        technical_diagnosis.append(f"【中立ゾーン】RSI(14)は {cur_rsi}（上値余地十分）")

    # 出来高
    if vol_ratio >= 1.5:
        technical_diagnosis.append(f"【出来高急増】直近出来高は25日平均の {vol_ratio}倍（大口資金・思惑買い流入）")

    return {
        "ticker": live_meta["ticker"],
        "name": live_meta["name"],
        "current_price": live_meta["current_price"],
        "target_price": live_meta["target_price"],
        "stop_loss": live_meta["stop_loss"],
        "earnings_date": live_meta["earnings_date"],
        "technical_pattern": live_meta["technical_pattern"],
        "expected_return_pct": live_meta["expected_return_pct"],
        "risk_reward_ratio": live_meta["risk_reward_ratio"],
        "wave_targets": live_meta["wave_targets"],
        "wave_points": {
            "a": live_meta["wave_a"],
            "b": live_meta["wave_b"],
            "c": live_meta["wave_c"]
        },
        "technical_diagnosis": technical_diagnosis,
        "candles": candles
    }



def fetch_post_earnings_result(ticker_input: str, earnings_date_str: str) -> Dict[str, Any]:
    """
    決算発表日以降の実績日足データを自動取得し、
    翌日寄付値、1週間高値、安値、終値、最大上昇率、確定損益を実データから自動計算
    """
    symbol = normalize_ticker(ticker_input)
    t = yf.Ticker(symbol)

    try:
        e_date = datetime.strptime(earnings_date_str, "%Y-%m-%d")
    except ValueError:
        raise ValueError("決算日フォーマットは YYYY-MM-DD である必要があります。")

    # 決算日の前営業日〜決算後2週間分の日足を取得
    start_date = (e_date - timedelta(days=5)).strftime("%Y-%m-%d")
    end_date = (e_date + timedelta(days=20)).strftime("%Y-%m-%d")

    hist = t.history(start=start_date, end=end_date)
    if hist.empty:
        raise ValueError(f"{symbol} の期間データが取得できませんでした。")

    # タイムゾーンを除去して日付ベースでフィルタ
    hist.index = hist.index.tz_localize(None)
    e_date_ts = pd.Timestamp(e_date)

    # 決算日以降の営業日
    post_df = hist[hist.index >= e_date_ts]
    if post_df.empty or len(post_df) < 2:
        # 決算当日のみ、または未発表の場合
        raise ValueError(f"決算日 {earnings_date_str} 以降の取引データがまだ十分蓄積されていません（決算翌日以降に実行してください）。")

    # 決算発表が取引時間後と仮定し、翌営業日をpost_day_1とする
    # もし決算日のデータがpost_dfの第1行にあれば、第2行が翌日寄付き
    if post_df.index[0].date() == e_date.date():
        post_window = post_df.iloc[1:6]  # 翌日から5営業日（約1週間）
        if post_window.empty:
            raise ValueError("決算翌日の取引データがまだありません。")
        post_open_price = round(float(post_window["Open"].iloc[0]), 1)
    else:
        post_window = post_df.iloc[:5]
        post_open_price = round(float(post_window["Open"].iloc[0]), 1)

    week_high_price = round(float(post_window["High"].max()), 1)
    week_low_price = round(float(post_window["Low"].min()), 1)
    week_close_price = round(float(post_window["Close"].iloc[-1]), 1)

    return {
        "ticker": ticker_input.strip().upper().replace(".T", ""),
        "earnings_actual_date": earnings_date_str,
        "post_open_price": post_open_price,
        "week_high_price": week_high_price,
        "week_low_price": week_low_price,
        "week_close_price": week_close_price,
        "trading_days_counted": len(post_window)
    }



def scan_upcoming_earnings(days_ahead_min: int = 7, days_ahead_max: int = 25) -> List[Dict[str, Any]]:
    """
    決算予定日が近い銘柄を自動スクリーニング
    （earnings_scanner.py への委譲ラッパー。後方互換性のために維持）
    """
    try:
        from tools.earnings_scanner import scan_earnings_dates_bulk
    except ImportError:
        from earnings_scanner import scan_earnings_dates_bulk

    earnings_results, _ = scan_earnings_dates_bulk(
        days_min=days_ahead_min,
        days_max=days_ahead_max
    )

    matched_stocks = []
    for er in earnings_results:
        try:
            data = fetch_stock_live_data(er["code"])
            data["days_until_earnings"] = er["days_until"]
            matched_stocks.append(data)
        except Exception:
            continue

    matched_stocks.sort(key=lambda x: x.get("days_until_earnings", 999))
    return matched_stocks


if __name__ == "__main__":
    print("Testing live market data fetch for 6501 (Hitachi)...")
    res = fetch_stock_live_data("6501")
    for k, v in res.items():
        print(f"  {k}: {v}")
