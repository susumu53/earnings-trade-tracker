#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
決算トレード特化 自動スクリーニングエンジン (auto_screener.py)

東証全銘柄から「決算日が近い銘柄」および「直近で好決算・上方修正を発表した銘柄」を抽出し、
プロトレーダーの3大戦略（戦略A: 決算前モメンタム / 戦略B: 決算またぎ上方修正 / 戦略C: 決算後PEAD）
に特化した精密スコアリングで、高期待値銘柄を自動分類・ピックアップする。

【収益強化版の重要防御フィルター】
  1. 偽ダブルボトム（下降トレンド株）および上放れ未確認スクイーズの完全排除
  2. 事前下方修正・減配・赤字転落ニュース銘柄の即時地雷ブロック
  3. 株探の会社通期予想進捗率＆過去同四半期季節性ベンチマーク比較
  4. 真の戦略C: 直近1〜7日以内に上方修正・最高益・増配を発表し、25MA上で買われている銘柄の後出しPEAD捕捉
"""

import math
import time
from datetime import datetime, date, timedelta
from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    from tools.market_data import fetch_stock_live_data, normalize_ticker, get_market_regime
    from tools.predictor import query_historical_pattern_stats
    from tools.earnings_scanner import scan_earnings_dates_bulk
    from tools.calendar_util import is_tse_trading_day, get_tse_business_days_between
except ImportError:
    from market_data import fetch_stock_live_data, normalize_ticker, get_market_regime
    from predictor import query_historical_pattern_stats
    from earnings_scanner import scan_earnings_dates_bulk
    from calendar_util import is_tse_trading_day, get_tse_business_days_between

try:
    from tools.kabutan_client import scan_recent_earnings_disclosures
except ImportError:
    try:
        from kabutan_client import scan_recent_earnings_disclosures
    except ImportError:
        scan_recent_earnings_disclosures = None


def evaluate_strategy_a(data: Dict[str, Any], days_until: int, business_days_until: Optional[int] = None) -> Dict[str, Any]:
    """
    戦略A: 決算前モメンタム型（持ち越さない・先回り）の適性スコアリング（100点満点）
    - 狙い: 決算発表の4〜14日前に仕込み、前日引けまでに利確して手仕舞う
    """
    current_price = data["current_price"]
    exp_return = data["expected_return_pct"]
    rr_ratio = data["risk_reward_ratio"]
    pattern = data["technical_pattern"]
    ma25 = data["ma25"]
    ma75 = data["ma75"]
    bias25 = data["ma25_bias_pct"]
    volume_ratio = data.get("volume_ratio", 1.0)
    half_target = data.get("half_target_price")

    if business_days_until is None:
        business_days_until = max(0, int(round(days_until * 5 / 7)))

    score = 0.0
    breakdown = {}

    # ① タイミング評価 (最大25点) - 東証の実稼働営業日ベースで判定
    if business_days_until >= 5:
        timing_score = 25.0
    elif business_days_until in (3, 4):
        timing_score = 18.0
    elif business_days_until == 2:
        timing_score = -10.0  # 前日1日しか売買できず先回り期間不足（戦略Bの領域）
    else:
        timing_score = -25.0  # 当日・発表後は戦略A対象外
    score += timing_score
    breakdown["timing"] = timing_score

    # ② 押し目・過熱感評価 (最大25点) - 25MA直上が最良（まだ上がりきっていない）
    if 0.0 <= bias25 <= 4.5:
        bias_score = 25.0  # 絶好の仕込み水準
    elif 4.5 < bias25 <= 8.0:
        bias_score = 18.0
    elif -2.0 <= bias25 < 0.0:
        bias_score = 12.0  # 25日線ごく近辺の押し目
    elif 8.0 < bias25 <= 11.5:
        bias_score = 6.0   # やや上昇ピッチ速い
    elif bias25 > 11.5:
        bias_score = -12.0  # 先食い過熱（急反落リスク大）
    else:
        bias_score = -18.0  # 下降トレンドは排除
    score += bias_score
    breakdown["ma_bias"] = bias_score

    # ③ 出来高先行性 (最大20点) - 大口の緩やかな先回り買い（1.2〜2.2倍）
    if 1.3 <= volume_ratio <= 2.2:
        vol_score = 20.0
    elif volume_ratio > 2.2:
        vol_score = 14.0
    elif 1.0 <= volume_ratio < 1.3:
        vol_score = 12.0
    elif 0.75 <= volume_ratio < 1.0:
        vol_score = 4.0
    else:
        vol_score = -6.0
    score += vol_score
    breakdown["volume"] = vol_score

    # ④ チャート形状 (最大18点) - 実証勝率1位の直近高値ブレイク・上昇押し目を優遇
    if pattern == "直近高値ブレイク型":
        tech_score = 16.0
    elif pattern in ["25日線押し目反発型", "カップウィズハンドル型"]:
        tech_score = 15.0
    elif pattern == "ボリンジャースクイーズ型":
        tech_score = 11.0
    elif pattern == "ダブルボトム反転型":
        tech_score = 8.0
    else:
        tech_score = -25.0  # 下降・様子見型は厳格排除
    if current_price >= ma25 >= ma75 and tech_score > 0:
        tech_score = min(18.0, tech_score + 3.0)
    score += tech_score
    breakdown["technical"] = tech_score

    # ⑤ リスクリワード (最大15点)
    rr_score = 0.0
    if rr_ratio >= 2.2:
        rr_score += 10.0
    elif rr_ratio >= 1.5:
        rr_score += 6.0
    if 6.0 <= exp_return <= 18.0:
        rr_score += 5.0  # 到達確率の高い現実的リターン帯
    elif exp_return > 18.0:
        rr_score += 3.0
    score += rr_score
    breakdown["risk_reward"] = rr_score

    # ⑥ 業績・進捗率評価（好進捗にボーナス、減益・下方修正履歴は厳格減点）
    rev_stars = data.get("revision_stars", 3)
    prog_dev = data.get("progress_deviation")
    prog_op = data.get("progress_op")
    fundamental_score = 0.0
    if data.get("recent_downward_revision"):
        fundamental_score = -30.0
    elif rev_stars <= 1:
        fundamental_score = -26.0
    elif rev_stars == 2:
        fundamental_score = -8.0
    elif rev_stars >= 4:
        fundamental_score = 5.0
    if prog_dev is not None and prog_dev >= 6.0:
        fundamental_score += 4.0
    score += fundamental_score
    breakdown["fundamentals"] = fundamental_score

    score = max(10.0, min(98.0, round(score, 1)))

    bias_disp = round(bias25, 1)
    vol_disp = round(volume_ratio, 1)
    if bias_disp > 11.5:
        bias_label = "先食い過熱・急反落リスク"
    elif bias_disp > 8.0:
        bias_label = "上昇ピッチやや速い"
    elif bias_disp > 4.5:
        bias_label = "上昇トレンド継続"
    elif bias_disp >= 0.0:
        bias_label = "過熱前の健全水準"
    elif bias_disp >= -2.0:
        bias_label = "25日線付近の押し目"
    else:
        bias_label = "25日線割れ・下降警戒"

    if vol_disp > 2.2:
        vol_label = "出来高急増・過熱気味"
    elif vol_disp >= 1.3:
        vol_label = "先回り買い検出"
    elif vol_disp >= 1.0:
        vol_label = "平常水準"
    else:
        vol_label = "閑散・資金流入なし"

    reasons = [
        f"決算{days_until}日後（東証{business_days_until}営業日後・先回り期間）",
        f"25MA乖離率 {bias25:+.1f}%（{bias_label}）",
        f"出来高比率 {volume_ratio:.1f}倍（{vol_label}）"
    ]
    if prog_op is not None and prog_dev is not None:
        reasons.append(f"対通期進捗率 {prog_op:.1f}% / 四半期進捗率乖離 {prog_dev:+.1f}pt")
    if pattern in ["直近高値ブレイク型", "25日線押し目反発型", "カップウィズハンドル型"]:
        reasons.append(f"優位チャート形状（{pattern}）")
    if rev_stars <= 2:
        reasons.append(f"⚠️ 業績判定 {data.get('revision_probability', '')}（減点対象）")

    half_note = f"（半分利確目安: {int(round(half_target)):,}円）" if half_target else ""
    return {
        "score": score,
        "strategy_id": "A",
        "strategy_name": "戦略A: 決算前モメンタム",
        "badge": "決算前モメンタム",
        "action_plan": f"⚡ 決算前日引けまでに必ず手仕舞い！持ち越し厳禁{half_note}",
        "reasons": reasons,
        "breakdown": breakdown
    }


def evaluate_strategy_b(data: Dict[str, Any], days_until: int, business_days_until: Optional[int] = None) -> Dict[str, Any]:
    """
    戦略B: 決算またぎ上方修正型（高進捗・上昇トレンド厳選）の適性スコアリング（100点満点）
    - 狙い: 決算直前（東証0〜2営業日前）に、会社予想対比で高進捗かつ上昇トレンドの銘柄のみを厳選してまたぐ
    - 防御: 下降トレンド株・進捗遅延株の「お祈り決算またぎ」を厳格排除
    """
    current_price = data["current_price"]
    exp_return = data["expected_return_pct"]
    rr_ratio = data["risk_reward_ratio"]
    pattern = data["technical_pattern"]
    ma25 = data["ma25"]
    ma75 = data["ma75"]
    bias25 = data["ma25_bias_pct"]
    volume_ratio = data.get("volume_ratio", 1.0)
    market_cap = data.get("market_cap", 0)
    cap_oku = market_cap / 100_000_000

    if business_days_until is None:
        business_days_until = max(0, int(round(days_until * 5 / 7)))

    score = 0.0
    breakdown = {}

    # ① タイミング評価 (最大25点) - 発表済み(days<0)は対象外、直前0〜2営業日が最良
    if days_until < 0:
        timing_score = -35.0
    elif business_days_until in (0, 1):
        timing_score = 25.0
    elif business_days_until == 2:
        timing_score = 20.0
    elif business_days_until == 3:
        timing_score = 14.0
    elif 4 <= business_days_until <= 6:
        timing_score = 6.0
    else:
        timing_score = 0.0
    score += timing_score
    breakdown["timing"] = timing_score

    # ② チャート強度 & パーフェクトオーダー (最大25点)
    # 過去0勝10敗だった未放れスクイーズや下降株の決算またぎを排除
    if pattern == "直近高値ブレイク型":
        tech_score = 20.0
    elif pattern == "カップウィズハンドル型":
        tech_score = 18.0
    elif pattern == "25日線押し目反発型":
        tech_score = 14.0
    elif pattern == "ボリンジャースクイーズ型":
        tech_score = 11.0
    elif pattern == "ダブルボトム反転型":
        tech_score = 8.0
    else:
        tech_score = -25.0

    if current_price >= ma25 >= ma75 and tech_score > 0:
        tech_score = min(25.0, tech_score + 5.0)
    if bias25 < -2.0:
        tech_score -= 18.0  # 25日線割れの弱い銘柄は決算またぎ厳禁
    elif bias25 > 15.0:
        tech_score -= 40.0  # 25日線乖離+15%超の過熱銘柄は材料出尽くし・S安リスク大のため排除
        breakdown["overheated_penalty"] = -40.0
    score += tech_score
    breakdown["technical"] = tech_score

    # ③ 爆発力・時価総額フィルター (最大20点) - 100億〜800億円の中小型株がギャップアップしやすい
    if 100 <= cap_oku <= 800:
        cap_score = 20.0
    elif 800 < cap_oku <= 2000:
        cap_score = 14.0
    elif 30 <= cap_oku < 100:
        cap_score = 12.0
    elif 2000 < cap_oku <= 5000:
        cap_score = 6.0
    elif cap_oku > 5000:
        cap_score = 0.0
    else:
        cap_score = 5.0
    score += cap_score
    breakdown["market_cap"] = cap_score

    # ④ 出来高の強さ (最大15点)
    if volume_ratio >= 1.8:
        vol_score = 15.0
    elif volume_ratio >= 1.3:
        vol_score = 11.0
    elif volume_ratio >= 0.9:
        vol_score = 6.0
    else:
        vol_score = -4.0
    score += vol_score
    breakdown["volume"] = vol_score

    # ⑤ リスクリワード評価 (最大15点) - ATR現実キャップ連動
    rr_score = 0.0
    if exp_return >= 12.0:
        rr_score += 10.0
    elif exp_return >= 6.5:
        rr_score += 7.0
    if rr_ratio >= 2.2:
        rr_score += 5.0
    elif rr_ratio >= 1.5:
        rr_score += 3.0
    score += rr_score
    breakdown["risk_reward"] = rr_score

    # ⑥ 業績成長率 & 会社通期予想に対する進捗率乖離（最重要フィルター）
    rev_stars = data.get("revision_stars", 3)
    e_growth = data.get("earnings_growth")
    prog_dev = data.get("progress_deviation")
    prog_op = data.get("progress_op")
    avg_hist_prog = data.get("avg_historical_progress")

    fundamental_score = 0.0
    if data.get("recent_downward_revision"):
        fundamental_score = -35.0
    elif rev_stars == 5:
        fundamental_score = 16.0
    elif rev_stars == 4:
        fundamental_score = 11.0
    elif rev_stars == 3:
        fundamental_score = 3.0
    elif rev_stars == 2:
        fundamental_score = -10.0  # 減益懸念株の決算またぎを抑制
    else:
        fundamental_score = -22.0  # 減益・進捗遅延株の決算またぎ厳禁

    if prog_dev is not None:
        if prog_dev >= 8.0:
            fundamental_score += 6.0
        elif prog_dev >= 3.0:
            fundamental_score += 3.0
        elif prog_dev <= -5.0:
            fundamental_score -= 10.0

    score += fundamental_score
    breakdown["fundamentals"] = fundamental_score

    score = max(10.0, min(99.0, round(score, 1)))

    reasons = [
        f"決算まであと{days_until}日（東証{business_days_until}営業日後・決算またぎ直前局面）",
        f"形状: {pattern}（上昇モメンタム確認）",
    ]
    if current_price >= ma25 >= ma75:
        reasons.append("25MA・75MAパーフェクトオーダー（上値追いの順風）")
    if 100 <= cap_oku <= 800:
        reasons.append(f"時価総額 {int(cap_oku):,}億円（S高が出やすい中小型急騰ゾーン）")
    elif cap_oku > 800:
        reasons.append(f"時価総額 {int(cap_oku):,}億円（中大型安定ゾーン）")
    if rev_stars >= 4:
        reasons.append(f"業績成長判定 {data.get('revision_probability', '')}")
    if prog_dev is not None:
        prog_prefix = f"対通期進捗率 {prog_op:.1f}%（過去平均{avg_hist_prog:.1f}%） / " if (prog_op is not None and avg_hist_prog is not None) else ""
        reasons.append(
            f"{prog_prefix}四半期進捗率乖離 {prog_dev:+.1f}pt（上方修正期待）"
            if prog_dev > 0
            else f"{prog_prefix}四半期進捗率乖離 {prog_dev:+.1f}pt（遅延懸念）"
        )
    elif e_growth is not None:
        reasons.append(f"純利益成長率 {e_growth:+.1f}%")

    return {
        "score": score,
        "strategy_id": "B",
        "strategy_name": "戦略B: 決算またぎ上方修正",
        "badge": "決算またぎ本命",
        "action_plan": f"🎯 高進捗サプライズ狙い！東証S安3%上限ロットで決算（あと{days_until}日）をまたぐ",
        "reasons": reasons,
        "breakdown": breakdown
    }


def evaluate_strategy_c(data: Dict[str, Any], days_until: int, business_days_until: Optional[int] = None) -> Dict[str, Any]:
    """
    戦略C: 決算後PEAD型（好決算・上方修正確認後の後出し順張り）の適性スコアリング（100点満点）
    - 真の戦略C: すでに好決算・上方修正・増配・最高益が発表された直後（days_until <= 0）で、
      株価が25MA上で大商いを伴い上放れている銘柄の初押し・順張りドリフトを抜く。
    """
    current_price = data["current_price"]
    pattern = data["technical_pattern"]
    ma25 = data["ma25"]
    bias25 = data["ma25_bias_pct"]
    volume_ratio = data.get("volume_ratio", 1.0)
    half_target = data.get("half_target_price")
    disclosure = data.get("post_earnings_disclosure")

    if business_days_until is None:
        business_days_until = int(round(days_until * 5 / 7))

    score = 0.0
    breakdown = {}

    is_confirmed_post = (days_until <= 0) or bool(disclosure)

    # ① タイミング評価 (最大32点) - 発表済み(0〜5営業日前)が真のPEADゴールデンゾーン！
    if days_until < 0 or disclosure:
        days_since = abs(days_until) if days_until < 0 else int(disclosure.get("days_since", 1))
        if days_since <= 3:
            timing_score = 32.0  # 発表直後1〜3日（最もPEAD初動が伸びる黄金期）
        elif days_since <= 7:
            timing_score = 26.0  # 発表後1週間以内の初押し形成期
        else:
            timing_score = 15.0
    elif business_days_until == 0:
        timing_score = 28.0  # 本日発表局面
    elif business_days_until in (1, 2):
        timing_score = 16.0  # 発表直前（発表待ち監視）
    else:
        timing_score = 4.0
    score += timing_score
    breakdown["timing"] = timing_score

    # ② 出来高急増 (最大25点) - 機関投資家・大口資金の参入確認
    if volume_ratio >= 2.0:
        vol_score = 25.0
    elif volume_ratio >= 1.5:
        vol_score = 20.0
    elif volume_ratio >= 1.2:
        vol_score = 13.0
    elif is_confirmed_post and volume_ratio >= 1.0:
        vol_score = 8.0   # 急騰翌々日の健全な出来高落ち着き（初押し）
    else:
        vol_score = 0.0
    score += vol_score
    breakdown["volume"] = vol_score

    # ③ 高値ブレイクアウト・トレンド維持 (最大25点)
    # 「好決算なのに出尽くし大陰線で25MA割れ」の銘柄を厳格に弾く
    if pattern == "直近高値ブレイク型":
        tech_score = 25.0
    elif pattern == "カップウィズハンドル型":
        tech_score = 21.0
    elif pattern == "25日線押し目反発型":
        tech_score = 18.0
    elif pattern == "ボリンジャースクイーズ型":
        tech_score = 16.0
    elif pattern == "ダブルボトム反転型":
        tech_score = 12.0
    else:
        tech_score = -30.0
    score += tech_score
    breakdown["technical"] = tech_score

    # ④ 押し目・過熱感水準 (最大18点)
    if 0.5 <= bias25 <= 8.5:
        bias_score = 18.0  # ギャップアップ過熱しすぎず順張りしやすい最良帯
    elif 8.5 < bias25 <= 14.0:
        bias_score = 11.0  # 強いブレイク中（初押し引きつけ推奨）
    elif 0.0 <= bias25 < 0.5:
        bias_score = 14.0
    elif bias25 > 14.0:
        bias_score = 2.0   # 短期過熱・押し目待ち
    else:
        bias_score = -20.0  # 25MA割れ（出尽くし売り優勢）
    score += bias_score
    breakdown["ma_bias"] = bias_score

    # ⑤ 開示サプライズ実績 & 進捗率ボーナス
    rev_stars = data.get("revision_stars", 3)
    prog_dev = data.get("progress_deviation")
    surp = data.get("surprise_pct")
    fund_score = 0.0

    if disclosure and disclosure.get("pos_tags"):
        tags = disclosure.get("pos_tags", [])
        fund_score += 12.0
        if any(k in tags for k in ("上方修正", "最高益", "一転黒字", "一転増益")):
            fund_score += 4.0
        if "増配" in tags or "復配" in tags:
            fund_score += 3.0
    elif data.get("recent_upward_revision"):
        fund_score += 10.0

    if rev_stars >= 4 or (prog_dev is not None and prog_dev >= 5.0) or (surp is not None and surp >= 15.0):
        fund_score += 8.0
    elif rev_stars <= 1 or (prog_dev is not None and prog_dev <= -5.0):
        fund_score -= 12.0

    score += fund_score
    breakdown["fundamentals"] = fund_score

    score = max(10.0, min(99.0, round(score, 1)))

    reasons = []
    if disclosure:
        d_tags = "・".join(disclosure.get("pos_tags", [])[:3]) or "好決算"
        headline_short = str(disclosure.get("headline", ""))[:48]
        reasons.append(f"適時開示確認済（{disclosure.get('date', '')} / {d_tags}）: {headline_short}")
    elif days_until < 0:
        reasons.append(f"決算発表通過済み（{abs(days_until)}日前・出尽くし売りをこなして上昇維持）")
    else:
        reasons.append(f"決算発表タイミング（東証{business_days_until}営業日後・あと{days_until}日）での急変動注目")

    reasons.append(f"出来高比率 {volume_ratio:.1f}倍（大口資金・機関投資家の流動性）")
    reasons.append(f"ブレイク形状: {pattern}")
    if prog_dev is not None and prog_dev > 0:
        reasons.append(f"進捗率超過 {prog_dev:+.1f}pt（業績サプライズによる持続的ドリフト期待）")

    half_note = f"（半分利確目安: {int(round(half_target)):,}円）" if half_target else ""
    if is_confirmed_post:
        badge = "好決算確認PEAD"
        action_plan = f"🚀 好決算・上方修正確認済！持ち越しリスクなしで初押し・順張り追随{half_note}"
    else:
        badge = "決算後PEAD"
        action_plan = f"🚀 決算後ドリフト（PEAD）！発表内容と初動陽線を確認後にエントリー{half_note}"

    return {
        "score": score,
        "strategy_id": "C",
        "strategy_name": "戦略C: 決算後PEAD",
        "badge": badge,
        "action_plan": action_plan,
        "reasons": reasons,
        "breakdown": breakdown
    }


def evaluate_stock_for_earnings_trade(
    ticker: str,
    days_until_earnings: int,
    force_refresh: bool = False,
    allow_stale: bool = False,
    market_regime: Optional[Dict[str, Any]] = None,
    earnings_date_override: Optional[str] = None,
    disclosure_info: Optional[Dict[str, Any]] = None,
    blocked_negative: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    1銘柄の決算トレード適性を3大戦略（戦略A / 戦略B / 戦略C）で総合評価
    """
    # 事前下方修正・悪材料開示が出ている銘柄はAPI取得前に即時ブロック
    if blocked_negative is not None:
        return None

    try:
        data = fetch_stock_live_data(ticker, force_refresh=force_refresh)
    except Exception:
        return None

    price_stale = bool(data.get("price_stale", False))
    if price_stale and not allow_stale:
        return None

    # 今期直近の下方修正履歴がある銘柄は地雷として完全除外（上方修正で上書きされていない場合）
    if data.get("recent_downward_revision") and not disclosure_info:
        return None

    current_price = data["current_price"]
    target_price = data["target_price"]
    half_target_price = data.get("half_target_price")
    stop_loss = data["stop_loss"]
    exp_return = data["expected_return_pct"]
    rr_ratio = data["risk_reward_ratio"]
    pattern = data["technical_pattern"]
    ma25 = data["ma25"]
    bias25 = data["ma25_bias_pct"]
    market_cap = data.get("market_cap", 0)
    volume_ratio = data.get("volume_ratio", 1.0)
    avg_turnover = data.get("avg_turnover_25d", 0)

    # 下降トレンド・様子見形状（旧「偽ダブルボトム」）は完全足切り
    if pattern == "下降・様子見型":
        return None

    if disclosure_info:
        data["post_earnings_disclosure"] = disclosure_info
        if not earnings_date_override and disclosure_info.get("date"):
            earnings_date_override = disclosure_info["date"]

    if earnings_date_override:
        data["earnings_date"] = earnings_date_override
    e_str = earnings_date_override or data.get("earnings_date")
    if not e_str and days_until_earnings is not None:
        e_str = (date.today() + timedelta(days=days_until_earnings)).strftime("%Y-%m-%d")
    if not e_str:
        return None

    if current_price is None or math.isnan(current_price) or current_price <= 0:
        return None

    # 超低位株フィルター: 200円未満は除外
    if current_price < 200:
        return None

    # 基本足切り: 想定リターン4.0%以上、リスクリワード比1.2以上
    if exp_return < 4.0 or rr_ratio < 1.2:
        return None

    # 流動性フィルター: 25日平均売買代金5,000万円未満は板薄リスクのため足切り
    if 0 < avg_turnover < 50_000_000:
        return None

    # 東証営業日数の計算（過去の発表済み日付ならマイナス営業日数）
    business_days = None
    try:
        e_date = datetime.strptime(e_str[:10], "%Y-%m-%d").date()
        today = date.today()
        if e_date >= today:
            business_days = get_tse_business_days_between(today, e_date)
        else:
            business_days = -get_tse_business_days_between(e_date, today)
    except Exception:
        business_days = int(round(days_until_earnings * 5 / 7))

    # 3大戦略それぞれのスコアを算出
    eval_a = evaluate_strategy_a(data, days_until_earnings, business_days_until=business_days)
    eval_b = evaluate_strategy_b(data, days_until_earnings, business_days_until=business_days)
    eval_c = evaluate_strategy_c(data, days_until_earnings, business_days_until=business_days)

    # 過去実績勝率のボーナス加点
    hist_stats = query_historical_pattern_stats(pattern)
    win_rate = hist_stats.get("win_rate", 60.0)
    hist_bonus = 0.0
    if win_rate >= 70.0:
        hist_bonus = 5.0
    elif win_rate >= 62.0:
        hist_bonus = 3.0
    elif win_rate < 45.0:
        hist_bonus = -8.0

    if market_regime is None:
        market_regime = get_market_regime()

    mod_a = market_regime.get("score_modifier_a", 0.0)
    mod_b = market_regime.get("score_modifier_b", 0.0)
    mod_c = market_regime.get("score_modifier_c", 0.0)

    liquidity_bonus = 0.0
    turnover_oku = avg_turnover / 100_000_000 if avg_turnover > 0 else 0.0
    if avg_turnover >= 500_000_000:
        liquidity_bonus = 3.0
    elif 0 < avg_turnover < 100_000_000:
        liquidity_bonus = -5.0

    eval_a["score"] = max(10.0, min(99.0, round(eval_a["score"] + hist_bonus + mod_a + liquidity_bonus, 1)))
    eval_b["score"] = max(10.0, min(99.0, round(eval_b["score"] + hist_bonus + mod_b + liquidity_bonus, 1)))
    eval_c["score"] = max(10.0, min(99.0, round(eval_c["score"] + hist_bonus + mod_c + liquidity_bonus, 1)))

    # 最適戦略の決定:
    # - 発表済み / 適時開示確認済み (days_until_earnings < 0 または disclosure_info あり) -> 真の戦略C専用！
    #   かつ株価が25MA以上（出尽くし売り崩れでないこと）を必須条件とする
    rev_stars = data.get("revision_stars", 3)
    if days_until_earnings < 0 or disclosure_info is not None:
        if current_price < ma25 * 0.99:
            return None
        best_eval = eval_c
    else:
        # 決算前の銘柄は、日数とファンダメンタルズに応じてAまたはBを優先（業績軟調株および25MA過熱+15%超のB選出を禁止）
        candidates = [(eval_a["score"], eval_a)]
        if rev_stars >= 3 and current_price >= ma25 * 0.99 and bias25 <= 15.0:
            candidates.append((eval_b["score"], eval_b))
        if business_days is not None and business_days <= 1:
            candidates.append((eval_c["score"], eval_c))
        candidates.sort(key=lambda x: -x[0])
        best_eval = candidates[0][1]

    best_score = best_eval["score"]
    if best_score >= 78:
        rank = "S (最有力・急騰期待)"
    elif best_score >= 65:
        rank = "A (有力・上昇トレンド)"
    elif best_score >= 50:
        rank = "B (押し目狙い)"
    else:
        rank = "C (中立)"

    extra_reasons = []
    if price_stale:
        extra_reasons.append(f"⚠️ 株価データが最新ではありません（基準日: {data.get('price_date', '不明')}）。発注前に現値を確認してください")
    if market_regime.get("warning"):
        extra_reasons.append(market_regime["warning"])
    if turnover_oku >= 5.0:
        extra_reasons.append(f"売買代金 {turnover_oku:.1f}億円/日（流動性十分・大口参入可）")
    elif 0 < turnover_oku < 1.0:
        extra_reasons.append(f"⚠️ 売買代金 {turnover_oku:.1f}億円/日（小口限定・スリッページ注意）")

    return {
        "ticker": data["ticker"],
        "name": data["name"],
        "sector": data["sector"],
        "current_price": current_price,
        "price_date": data.get("price_date", ""),
        "earnings_date": e_str,
        "days_until_earnings": days_until_earnings,
        "business_days_until": business_days,
        "technical_pattern": pattern,
        "target_price": target_price,
        "half_target_price": half_target_price,
        "stop_loss": stop_loss,
        "expected_return_pct": exp_return,
        "risk_reward_ratio": rr_ratio,
        "score": best_score,
        "rank": rank,
        "strategy": best_eval["strategy_id"],
        "strategy_name": best_eval["strategy_name"],
        "strategy_badge": best_eval["badge"],
        "trade_action": best_eval["action_plan"],
        "reasons": extra_reasons + best_eval["reasons"],
        "price_stale": price_stale,
        "market_regime": market_regime.get("label", ""),
        "avg_turnover_25d": avg_turnover,
        "strategy_scores": {
            "A": eval_a["score"],
            "B": eval_b["score"],
            "C": eval_c["score"]
        },
        "score_breakdown": best_eval["breakdown"],
        "wave_targets": data.get("wave_targets", {}),
        "ma25": ma25,
        "ma25_bias_pct": bias25,
        "hist_win_rate": win_rate,
        "market_cap": market_cap,
        "volume_ratio": volume_ratio,
        "progress_op": data.get("progress_op"),
        "avg_historical_progress": data.get("avg_historical_progress"),
        "progress_deviation": data.get("progress_deviation"),
        "disclosure_headline": disclosure_info.get("headline") if disclosure_info else None,
        "revision_probability": data.get("revision_probability", "★★★ 標準"),
        "revision_stars": rev_stars,
        "earnings_growth": data.get("earnings_growth"),
        "revenue_growth": data.get("revenue_growth"),
        "operating_margins": data.get("operating_margins")
    }


def auto_screen_upcoming_opportunities(
    max_results: int = 30,
    max_universe: Optional[int] = None,
    force_refresh: bool = False,
    strategy_filter: Optional[str] = None,
    include_post_earnings_pead: bool = True,
) -> List[Dict[str, Any]]:
    """
    1) 東証全銘柄から決算日が当日〜14日後の銘柄をスキャン（事前下方修正の地雷銘柄は自動ブロック）
    2) 直近7日以内に上方修正・最高益・増配等のポジティブ適時開示を発表した銘柄を「真の戦略C（後出しPEAD）」として同時スキャン
    3) 3大戦略スコアリングで高期待値銘柄のみを厳選して返却する。
    """
    print("[screener] Phase 1: 東証全銘柄の決算日スキャン (当日から14日後) ＆ 直近適時開示スキャン...")
    earnings_hits, _ = scan_earnings_dates_bulk(
        days_min=0,
        days_max=14,
        max_tickers=max_universe,
        force_refresh=force_refresh
    )

    positive_map: Dict[str, Dict[str, Any]] = {}
    negative_map: Dict[str, Dict[str, Any]] = {}
    if scan_recent_earnings_disclosures is not None:
        try:
            disc = scan_recent_earnings_disclosures(
                max_pages=8,
                lookback_days=7,
                force_refresh=force_refresh,
            )
            positive_map = disc.get("positive", {}) or {}
            negative_map = disc.get("negative", {}) or {}
            print(
                f"[screener] 適時開示スキャン完了: 好材料・上方修正 {len(positive_map)}件 / "
                f"下方修正・悪材料ブロック対象 {len(negative_map)}件"
            )
        except Exception as e:
            print(f"[screener] 適時開示スキャン警告（フォールバック継続）: {e}")

    # 事前下方修正・悪材料が出た銘柄を決算前リストから即時除外
    filtered_hits: List[Dict[str, Any]] = []
    blocked_codes: List[str] = []
    seen_codes = set()

    for hit in earnings_hits:
        code = str(hit.get("code", "")).strip()
        if not code:
            continue
        if code in negative_map:
            blocked_codes.append(code)
            continue
        # すでに直近で上方修正を発表済みの場合は「好材料出尽くしまたぎ」を避け、真の戦略C（発表済みPEAD）として評価
        if code in positive_map:
            p_item = positive_map[code]
            filtered_hits.append({
                "code": code,
                "days_until": -max(0, int(p_item.get("days_since", 0))),
                "earnings_date": p_item.get("date") or hit.get("earnings_date"),
                "disclosure_info": p_item,
            })
        else:
            filtered_hits.append(hit)
        seen_codes.add(code)

    if blocked_codes:
        print(f"[screener] 🛡️ 地雷ブロック発動: 直近下方修正・減配の {len(blocked_codes)}銘柄 を除外 ({', '.join(blocked_codes[:8])})")

    # 真の戦略C（直近7日以内の好決算・上方修正・増配銘柄）を評価プールに追加
    if include_post_earnings_pead and positive_map and (strategy_filter in (None, "C", "c", "ALL")):
        pos_items = sorted(positive_map.values(), key=lambda x: int(x.get("days_since", 9)))
        pead_limit = 40 if max_universe is None else max(5, min(20, max_universe // 5))
        added_pead = 0
        for p_item in pos_items:
            code = str(p_item.get("code", "")).strip()
            if not code or code in seen_codes or code in negative_map:
                continue
            filtered_hits.append({
                "code": code,
                "days_until": -max(1, int(p_item.get("days_since", 1))),
                "earnings_date": p_item.get("date"),
                "disclosure_info": p_item,
            })
            seen_codes.add(code)
            added_pead += 1
            if added_pead >= pead_limit:
                break
        if added_pead > 0:
            print(f"[screener] 🚀 真の戦略C候補: 直近好決算・上方修正 {added_pead}銘柄 を後出しPEAD審査に追加")

    if not filtered_hits:
        print("[screener] 対象銘柄が見つかりませんでした。")
        return []

    market_regime = get_market_regime(force_refresh=force_refresh)
    print(f"[screener] 市場環境（地合い）: {market_regime.get('label', '中立')}")
    if market_regime.get("warning"):
        print(f"[screener] [警告] {market_regime['warning']}")

    print(f"[screener] Phase 2: 計{len(filtered_hits)}銘柄の3大戦略詳細分析開始（負け形状排除・進捗率連動）...")
    opportunities = []
    all_evaluated = []

    with ThreadPoolExecutor(max_workers=4) as executor:
        future_to_hit = {
            executor.submit(
                evaluate_stock_for_earnings_trade,
                hit["code"],
                hit["days_until"],
                force_refresh,
                False,
                market_regime,
                hit.get("earnings_date"),
                hit.get("disclosure_info"),
                negative_map.get(hit["code"]),
            ): hit
            for hit in filtered_hits
        }
        completed = 0
        for future in as_completed(future_to_hit):
            completed += 1
            try:
                res = future.result()
                if res:
                    all_evaluated.append(res)
                    min_threshold = 58.0 if res["strategy"] == "C" and res["days_until_earnings"] < 0 else 52.0
                    if res["score"] >= min_threshold:
                        if not strategy_filter or res["strategy"] == strategy_filter.upper():
                            opportunities.append(res)
            except Exception:
                continue

            if completed % 20 == 0:
                print(f"  [{completed}/{len(filtered_hits)}] 分析済み... 厳選通過: {len(opportunities)}件")

    if not opportunities and all_evaluated:
        print("[screener] 厳選基準通過が0件のため、評価スコア上位の銘柄を採用します。")
        all_evaluated.sort(key=lambda x: (-x["score"], abs(x["days_until_earnings"])))
        opportunities = [
            x for x in all_evaluated
            if not strategy_filter or x["strategy"] == strategy_filter.upper()
        ]

    # スコア順（同点なら想定リターン順）にソートしつつ、特定1戦略だけに偏りすぎないよう上位を整列
    opportunities.sort(key=lambda x: (-x["score"], -x["expected_return_pct"], abs(x["days_until_earnings"])))

    print(f"[screener] Phase 2 完了: {len(opportunities)}銘柄を抽出（上位{max_results}件を返却）")
    return opportunities[:max_results]


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    start_t = time.time()
    print("3大決算戦略スクリーナー（収益強化版）を実行中...\n")
    results = auto_screen_upcoming_opportunities(max_results=12)
    elapsed = round(time.time() - start_t, 2)
    print(f"\n{'='*70}")
    print(f"抽出結果: {len(results)} 銘柄 ({elapsed}秒)")
    print(f"{'='*70}")
    for r in results:
        print(f"[{r['strategy_badge']}] [{r['rank']}] [{r['ticker']}] {r['name']} (スコア: {r['score']})")
        print(f"   アクション: {r['trade_action']}")
        print(f"   現値: {r['current_price']}円 -> 半分利確: {r.get('half_target_price')}円 / 目標: {r['target_price']}円 (+{r['expected_return_pct']}%) | 損切り: {r['stop_loss']}円 (RR: {r['risk_reward_ratio']})")
        print(f"   決算日: {r['earnings_date']} (days={r['days_until_earnings']}) | 形状: {r['technical_pattern']}")
        print(f"   戦略別スコア: A(前モメンタム):{r['strategy_scores']['A']} | B(またぎ):{r['strategy_scores']['B']} | C(後PEAD):{r['strategy_scores']['C']}")
        print(f"   根拠: {' / '.join(r['reasons'])}")
        print("-" * 70)
