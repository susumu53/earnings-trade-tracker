#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
決算トレード特化 自動スクリーニングエンジン (auto_screener.py)

東証全銘柄から「決算日が近い銘柄」を抽出し、
プロトレーダーの3大戦略（戦略A: 決算前モメンタム / 戦略B: 決算またぎ上方修正 / 戦略C: 決算後PEAD）
に特化した精密スコアリングで、値上がり期待銘柄を自動分類・ピックアップする。

【3大戦略の定義】
  ⚡ 戦略A: 決算前モメンタム型（Pre-Earnings Drift）
     - 決算7〜14日前に仕込み、決算発表直前に利確して手仕舞う。持ち越しリスクゼロ。
  🎯 戦略B: 決算またぎ上方修正型（Surprise & S高狙い）
     - 決算直前（0〜3日前）に仕込み、サプライズ上方修正による翌日のS高や大ギャップアップを狙う。
  🚀 戦略C: 決算後PEAD型（Post-Earnings Announcement Drift）
     - 決算発表直後（0〜3日以内）の大商い・ブレイクアウト銘柄に乗り、数週間のドリフトを抜く。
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


def evaluate_strategy_a(data: Dict[str, Any], days_until: int, business_days_until: Optional[int] = None) -> Dict[str, Any]:
    """
    戦略A: 決算前モメンタム型（持ち越さない・先回り）の適性スコアリング（100点満点）
    - 狙い: 決算発表の7〜14日前に仕込み、前日引けまでに利確して手仕舞う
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

    # ① タイミング評価 (最大25点) - 東証の実稼働営業日ベースで判定
    # 決算前日引けまでに手仕舞うため、仕込み可能な実営業日 = business_days_until - 1日
    if business_days_until >= 5:
        timing_score = 25.0
    elif business_days_until in (3, 4):
        timing_score = 18.0
    elif business_days_until == 2:
        timing_score = 5.0  # 前日1日しか売買できず先回り期間不足
    elif business_days_until <= 1:
        timing_score = 0.0  # 当日は戦略Aの仕込み対象外
    else:
        timing_score = 8.0
    score += timing_score
    breakdown["timing"] = timing_score

    # ② 押し目・過熱感評価 (最大25点) - 25MA直上が最良（まだ上がりきっていない）
    if 0.0 <= bias25 <= 4.0:
        bias_score = 25.0  # 絶好の仕込み水準
    elif 4.0 < bias25 <= 8.0:
        bias_score = 18.0
    elif -3.0 <= bias25 < 0.0:
        bias_score = 15.0  # 25日線押し目
    elif 8.0 < bias25 <= 12.0:
        bias_score = 8.0   # やや上昇ピッチ速い
    elif bias25 > 12.0:
        bias_score = -10.0 # 先食い過熱（急反落リスク大）
    else:
        bias_score = -5.0  # 下降トレンド
    score += bias_score
    breakdown["ma_bias"] = bias_score

    # ③ 出来高先行性 (最大20点) - 大口の緩やかな先回り買い（1.2〜2.0倍）
    if 1.3 <= volume_ratio <= 2.2:
        vol_score = 20.0  # 先回り買いの絶好サイン
    elif volume_ratio > 2.2:
        vol_score = 14.0  # すでに出来高過熱気味
    elif 1.0 <= volume_ratio < 1.3:
        vol_score = 12.0
    elif 0.7 <= volume_ratio < 1.0:
        vol_score = 5.0
    else:
        vol_score = -5.0  # 閑散
    score += vol_score
    breakdown["volume"] = vol_score

    # ④ チャート形状 (最大15点)
    if pattern in ["25日線押し目反発型", "カップウィズハンドル型"]:
        tech_score = 15.0
    elif pattern == "直近高値ブレイク型":
        tech_score = 12.0
    elif pattern == "ボリンジャースクイーズ型":
        tech_score = 10.0
    else:
        tech_score = 5.0
    if current_price >= ma25 >= ma75:
        tech_score = min(15.0, tech_score + 3.0)
    score += tech_score
    breakdown["technical"] = tech_score

    # ⑤ リスクリワード (最大15点)
    rr_score = 0.0
    if rr_ratio >= 2.5:
        rr_score += 10.0
    elif rr_ratio >= 1.5:
        rr_score += 6.0
    if 8.0 <= exp_return <= 20.0:
        rr_score += 5.0  # 手堅い上昇余地
    elif exp_return > 20.0:
        rr_score += 3.0
    score += rr_score
    breakdown["risk_reward"] = rr_score

    # ⑥ 業績フィルター（ペナルティのみ）
    # 減益企業は決算前の先回り買いが入りにくく、決算前に失望売りが出やすいため減点する
    rev_stars = data.get("revision_stars", 3)
    if rev_stars <= 1:
        fundamental_score = -15.0
    elif rev_stars == 2:
        fundamental_score = -5.0
    else:
        fundamental_score = 0.0
    score += fundamental_score
    breakdown["fundamentals"] = fundamental_score

    score = max(10.0, min(98.0, round(score, 1)))

    # 根拠ラベル（表示値＝小数1桁丸めで判定し、表示と文言の矛盾を防ぐ）
    bias_disp = round(bias25, 1)
    vol_disp = round(volume_ratio, 1)
    if bias_disp > 12.0:
        bias_label = "先食い過熱・急反落リスク"
    elif bias_disp > 8.0:
        bias_label = "上昇ピッチやや速い"
    elif bias_disp > 4.0:
        bias_label = "上昇トレンド継続"
    elif bias_disp >= 0.0:
        bias_label = "過熱前の健全水準"
    elif bias_disp >= -3.0:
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
    if business_days_until <= 2:
        reasons.append(f"⚠️ 先回り可能な東証営業日が残り{max(0, business_days_until - 1)}日と短いため注意")
    if pattern in ["25日線押し目反発型", "カップウィズハンドル型"]:
        reasons.append(f"反発支持形状（{pattern}）")
    if rev_stars <= 2:
        reasons.append(f"⚠️ 業績判定 {data.get('revision_probability', '')}（減点対象）")

    return {
        "score": score,
        "strategy_id": "A",
        "strategy_name": "戦略A: 決算前モメンタム",
        "badge": "決算前モメンタム",
        "action_plan": f"⚡ 決算前日までに利確！決算発表（あと{days_until}日）は持ち越さない",
        "reasons": reasons,
        "breakdown": breakdown
    }


def evaluate_strategy_b(data: Dict[str, Any], days_until: int, business_days_until: Optional[int] = None) -> Dict[str, Any]:
    """
    戦略B: 決算またぎ上方修正型（ストップ高・サプライズ狙い）の適性スコアリング（100点満点）
    - 狙い: 決算直前（東証1〜2営業日前）に仕込み、好決算・上方修正で翌日のストップ高を狙う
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

    # ① タイミング評価 (最大25点) - 東証の実稼働営業日ベースで判定（直前1〜2営業日が最良）
    if business_days_until in (0, 1):
        timing_score = 25.0  # 直前仕込み局面（翌日または当日またぎ）
    elif business_days_until == 2:
        timing_score = 20.0  # 絶好の仕込みタイミング
    elif business_days_until == 3:
        timing_score = 14.0
    elif 4 <= business_days_until <= 6:
        timing_score = 8.0
    else:
        timing_score = 3.0   # 7営業日以上前はまたぎ仕込みとしては早すぎる
    score += timing_score
    breakdown["timing"] = timing_score

    # ② チャート強度 & パーフェクトオーダー (最大25点) - 強い上放れ形状
    tech_score = 0.0
    if pattern == "直近高値ブレイク型":
        tech_score = 20.0
    elif pattern == "カップウィズハンドル型":
        tech_score = 18.0
    elif pattern == "ボリンジャースクイーズ型":
        tech_score = 15.0
    else:
        tech_score = 8.0
    if current_price >= ma25 >= ma75:
        tech_score = min(25.0, tech_score + 5.0)  # トレンドの完全一致
    score += tech_score
    breakdown["technical"] = tech_score

    # ③ 爆発力・時価総額フィルター (最大20点) - 100億〜800億円の中小型株がストップ高しやすい
    if 100 <= cap_oku <= 800:
        cap_score = 20.0   # S高本命ゾーン（中小型・値動き軽い）
    elif 800 < cap_oku <= 2000:
        cap_score = 14.0   # 中型株
    elif 30 <= cap_oku < 100:
        cap_score = 12.0   # 小型株
    elif 2000 < cap_oku <= 5000:
        cap_score = 6.0    # 大型株（S高しにくい）
    elif cap_oku > 5000:
        cap_score = 0.0    # 超大型株
    else:
        cap_score = 5.0    # 不明/超小型
    score += cap_score
    breakdown["market_cap"] = cap_score

    # ④ 出来高の強さ (最大15点) - 大口の本格買い（非重複出来高比率）
    if volume_ratio >= 1.8:
        vol_score = 15.0
    elif volume_ratio >= 1.3:
        vol_score = 11.0
    elif volume_ratio >= 0.9:
        vol_score = 6.0
    else:
        vol_score = -3.0
    score += vol_score
    breakdown["volume"] = vol_score

    # ⑤ 一撃リターン期待値 (最大15点) - +15%以上の大相場余地
    rr_score = 0.0
    if exp_return >= 20.0:
        rr_score += 10.0
    elif exp_return >= 12.0:
        rr_score += 6.0
    if rr_ratio >= 2.5:
        rr_score += 5.0
    elif rr_ratio >= 1.5:
        rr_score += 3.0
    score += rr_score
    breakdown["risk_reward"] = rr_score

    # ⑥ 業績成長率 & 上方修正期待度（progress_calculator連動）
    rev_stars = data.get("revision_stars", 3)
    e_growth = data.get("earnings_growth")
    prog_dev = data.get("progress_deviation")
    surp = data.get("surprise_pct")

    fundamental_score = 0.0
    if rev_stars == 5:
        fundamental_score = 15.0  # 業績成長最有力
    elif rev_stars == 4:
        fundamental_score = 10.0  # 好業績期待
    elif rev_stars == 3:
        fundamental_score = 4.0
    elif rev_stars == 2:
        fundamental_score = 0.0
    elif rev_stars <= 1:
        fundamental_score = -15.0 # 減益下方修正リスク（決算またぎ厳禁ペナルティ）

    # 進捗率大幅超過またはコンセンサス上振れの追加ボーナス/ペナルティ
    if prog_dev is not None:
        if prog_dev >= 8.0:
            fundamental_score += 5.0
        elif prog_dev <= -5.0:
            fundamental_score -= 5.0

    score += fundamental_score
    breakdown["fundamentals"] = fundamental_score

    score = max(10.0, min(99.0, round(score, 1)))

    reasons = [
        f"決算まであと{days_until}日（東証{business_days_until}営業日後・決算またぎ直前局面）",
        f"形状: {pattern}（強い上昇モメンタム）",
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
        reasons.append(f"四半期進捗率乖離 {prog_dev:+.1f}pt（上方修正期待）" if prog_dev > 0 else f"四半期進捗率乖離 {prog_dev:+.1f}pt（遅延懸念）")
    elif e_growth is not None:
        reasons.append(f"純利益成長率 {e_growth:+.1f}%")

    return {
        "score": score,
        "strategy_id": "B",
        "strategy_name": "戦略B: 決算またぎ上方修正",
        "badge": "決算またぎ本命",
        "action_plan": f"🎯 上方修正ストップ高狙い！決算発表（あと{days_until}日・東証{business_days_until}営業日）をまたいで勝負",
        "reasons": reasons,
        "breakdown": breakdown
    }


def evaluate_strategy_c(data: Dict[str, Any], days_until: int, business_days_until: Optional[int] = None) -> Dict[str, Any]:
    """
    戦略C: 決算後PEAD型（発表後ドリフト・安全追随）の適性スコアリング（100点満点）
    - 狙い: 決算発表直後（0〜3営業日以内）に好決算＋大出来高で急騰した銘柄の初押しや追随を狙う
    """
    current_price = data["current_price"]
    exp_return = data["expected_return_pct"]
    rr_ratio = data["risk_reward_ratio"]
    pattern = data["technical_pattern"]
    ma25 = data["ma25"]
    bias25 = data["ma25_bias_pct"]
    volume_ratio = data.get("volume_ratio", 1.0)
    market_cap = data.get("market_cap", 0)
    cap_oku = market_cap / 100_000_000

    if business_days_until is None:
        business_days_until = max(0, int(round(days_until * 5 / 7)))

    score = 0.0
    breakdown = {}

    # ① タイミング評価 (最大30点) - 当日〜2営業日後が最良（発表直後の反応狙い）
    if business_days_until == 0:
        timing_score = 30.0  # 本日決算発表局面！即座にリアクション追随
    elif business_days_until in (1, 2):
        timing_score = 22.0  # 発表直後の初押し転換
    elif business_days_until in (3, 4):
        timing_score = 14.0
    else:
        timing_score = 5.0
    score += timing_score
    breakdown["timing"] = timing_score

    # ② 出来高急増 (最大25点) - 発表前後の大商い（非重複出来高比率で機関参入を検出）
    if volume_ratio >= 2.0:
        vol_score = 25.0  # 機関投資家の猛烈な買い増し
    elif volume_ratio >= 1.5:
        vol_score = 20.0
    elif volume_ratio >= 1.2:
        vol_score = 12.0
    else:
        vol_score = 0.0
    score += vol_score
    breakdown["volume"] = vol_score

    # ③ 高値ブレイクアウト (最大25点)
    tech_score = 0.0
    if pattern == "直近高値ブレイク型":
        tech_score = 25.0
    elif pattern == "カップウィズハンドル型":
        tech_score = 20.0
    elif pattern == "ボリンジャースクイーズ型":
        tech_score = 15.0
    else:
        tech_score = 8.0
    score += tech_score
    breakdown["technical"] = tech_score

    # ④ 押し目水準 (最大20点) - 乖離が大きすぎない健全な押し目
    if 1.0 <= bias25 <= 7.0:
        bias_score = 20.0
    elif 7.0 < bias25 <= 12.0:
        bias_score = 12.0
    elif bias25 > 12.0:
        bias_score = 2.0  # やや過熱
    else:
        bias_score = 10.0
    score += bias_score
    breakdown["ma_bias"] = bias_score

    # ⑤ ファンダメンタル・進捗率サプライズ加点（P1-2: PEADドリフトの持続性）
    rev_stars = data.get("revision_stars", 3)
    prog_dev = data.get("progress_deviation")
    surp = data.get("surprise_pct")
    fund_score = 0.0
    if rev_stars >= 4 or (prog_dev is not None and prog_dev >= 5.0) or (surp is not None and surp >= 15.0):
        fund_score = 8.0
    elif rev_stars <= 1 or (prog_dev is not None and prog_dev <= -5.0):
        fund_score = -10.0
    score += fund_score
    breakdown["fundamentals"] = fund_score

    score = max(10.0, min(98.0, round(score, 1)))

    reasons = [
        f"決算発表タイミング（東証{business_days_until}営業日後・あと{days_until}日）での急変動注目",
        f"出来高比率 {volume_ratio:.1f}倍（大口資金・機関投資家の流動性）",
        f"ブレイク形状: {pattern}"
    ]
    if prog_dev is not None and prog_dev > 0:
        reasons.append(f"進捗率超過 {prog_dev:+.1f}pt（業績サプライズによる持続的ドリフト期待）")

    return {
        "score": score,
        "strategy_id": "C",
        "strategy_name": "戦略C: 決算後PEAD",
        "badge": "決算後PEAD",
        "action_plan": f"🚀 決算後ドリフト（PEAD）！発表内容確認後の初押しエントリー",
        "reasons": reasons,
        "breakdown": breakdown
    }


def evaluate_stock_for_earnings_trade(
    ticker: str,
    days_until_earnings: int,
    force_refresh: bool = False,
    allow_stale: bool = False,
    market_regime: Optional[Dict[str, Any]] = None,
    earnings_date_override: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    1銘柄の決算トレード適性を3大戦略（戦略A / 戦略B / 戦略C）で総合評価

    Args:
        force_refresh: Trueなら株価キャッシュを無視して再取得
        allow_stale: Falseなら「最新の確定済み東証営業日」より古い株価の銘柄は評価対象外
        market_regime: 東証全体の地合い辞書（省略時は内部で自動取得）
        earnings_date_override: JPX公式スケジュール等で判明している決算予定日（YYYY-MM-DD）
    """
    try:
        data = fetch_stock_live_data(ticker, force_refresh=force_refresh)
    except Exception:
        return None

    price_stale = bool(data.get("price_stale", False))
    if price_stale and not allow_stale:
        return None

    current_price = data["current_price"]
    target_price = data["target_price"]
    stop_loss = data["stop_loss"]
    exp_return = data["expected_return_pct"]
    rr_ratio = data["risk_reward_ratio"]
    pattern = data["technical_pattern"]
    ma25 = data["ma25"]
    ma75 = data["ma75"]
    bias25 = data["ma25_bias_pct"]
    market_cap = data.get("market_cap", 0)
    volume_ratio = data.get("volume_ratio", 1.0)
    avg_turnover = data.get("avg_turnover_25d", 0)

    if earnings_date_override:
        data["earnings_date"] = earnings_date_override
    e_str = earnings_date_override or data.get("earnings_date")
    if not e_str and days_until_earnings is not None:
        e_str = (date.today() + timedelta(days=days_until_earnings)).strftime("%Y-%m-%d")
    if not e_str:
        return None

    # 株価の妥当性チェック
    if current_price is None or math.isnan(current_price) or current_price <= 0:
        return None

    # 超低位株フィルター: 200円未満の銘柄は1ティック比率過大でATR・損切り計算が歪むため除外
    if current_price < 200:
        return None

    # 基本足切り: 想定リターン4.0%以上、リスクリワード比1.2以上 (プロ基準)
    if exp_return < 4.0 or rr_ratio < 1.2:
        return None

    # 流動性フィルター: 25日平均売買代金が5000万円未満は原則足切り（板薄・約定困難リスク排除）
    if 0 < avg_turnover < 50_000_000:
        return None

    # 東証営業日数の計算（決算発表日までの実営業日数）
    business_days = None
    try:
        e_date = datetime.strptime(e_str[:10], "%Y-%m-%d").date()
        today = date.today()
        business_days = get_tse_business_days_between(today, e_date)
    except Exception:
        business_days = max(0, int(round(days_until_earnings * 5 / 7)))

    # 3大戦略それぞれのスコアを算出（東証営業日ベース）
    eval_a = evaluate_strategy_a(data, days_until_earnings, business_days_until=business_days)
    eval_b = evaluate_strategy_b(data, days_until_earnings, business_days_until=business_days)
    eval_c = evaluate_strategy_c(data, days_until_earnings, business_days_until=business_days)

    # 過去実績勝率のボーナス加点
    hist_stats = query_historical_pattern_stats(pattern)
    win_rate = hist_stats.get("win_rate", 60.0)
    hist_bonus = 0.0
    if win_rate >= 75.0:
        hist_bonus = 5.0
    elif win_rate >= 65.0:
        hist_bonus = 3.0
    elif win_rate < 45.0:
        hist_bonus = -5.0

    # 地合いフィルター（マーケットレジーム補正）
    if market_regime is None:
        market_regime = get_market_regime()

    mod_a = market_regime.get("score_modifier_a", 0.0)
    mod_b = market_regime.get("score_modifier_b", 0.0)
    mod_c = market_regime.get("score_modifier_c", 0.0)

    # 流動性ボーナス/ペナルティ（5億円以上+3pt、1億円未満-5pt）
    liquidity_bonus = 0.0
    turnover_oku = avg_turnover / 100_000_000 if avg_turnover > 0 else 0.0
    if avg_turnover >= 500_000_000:
        liquidity_bonus = 3.0
    elif 0 < avg_turnover < 100_000_000:
        liquidity_bonus = -5.0

    eval_a["score"] = max(10.0, min(99.0, round(eval_a["score"] + hist_bonus + mod_a + liquidity_bonus, 1)))
    eval_b["score"] = max(10.0, min(99.0, round(eval_b["score"] + hist_bonus + mod_b + liquidity_bonus, 1)))
    eval_c["score"] = max(10.0, min(99.0, round(eval_c["score"] + hist_bonus + mod_c + liquidity_bonus, 1)))

    # 最適戦略（プライマリ戦略）を決定
    # 日数に基づく自然な優先度付け（7〜14日後はA優先、0〜2日後はBまたはC優先）
    scores = [
        (eval_a["score"], eval_a),
        (eval_b["score"], eval_b),
        (eval_c["score"], eval_c)
    ]
    scores.sort(key=lambda x: -x[0])
    best_eval = scores[0][1]

    # ランク判定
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
        "stop_loss": stop_loss,
        "expected_return_pct": exp_return,
        "risk_reward_ratio": rr_ratio,
        "score": best_score,
        "rank": rank,
        # 戦略情報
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
        "revision_probability": data.get("revision_probability", "★★★ 標準"),
        "revision_stars": data.get("revision_stars", 3),
        "earnings_growth": data.get("earnings_growth"),
        "revenue_growth": data.get("revenue_growth"),
        "operating_margins": data.get("operating_margins")
    }


def auto_screen_upcoming_opportunities(
    max_results: int = 30,
    max_universe: Optional[int] = None,
    force_refresh: bool = False,
    strategy_filter: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    東証全銘柄から決算日が当日から14日後の銘柄を抽出し、
    3大決算戦略スコアリングで値上がり期待銘柄をピックアップする。

    Args:
        max_results: 返却する最大銘柄数
        max_universe: テスト用：チェックする最大銘柄数
        force_refresh: キャッシュを無視して再スキャン
        strategy_filter: 'A', 'B', 'C'（Noneなら全戦略）
    """
    print("[screener] Phase 1: 東証全銘柄の決算日スキャン (当日から14日後)...")
    earnings_hits, scan_stats = scan_earnings_dates_bulk(
        days_min=0,
        days_max=14,
        max_tickers=max_universe,
        force_refresh=force_refresh
    )

    if not earnings_hits:
        print("[screener] 決算日が当日から14日後の銘柄が見つかりませんでした。")
        return []

    print(f"[screener] Phase 1 完了: {len(earnings_hits)}銘柄が決算当日から14日後")
    
    # 東証全体の地合い（マーケットレジーム）を取得
    market_regime = get_market_regime(force_refresh=force_refresh)
    print(f"[screener] 市場環境（地合い）: {market_regime.get('label', '中立')}")
    if market_regime.get("warning"):
        print(f"[screener] [警告] {market_regime['warning']}")

    print(f"[screener] Phase 2: {len(earnings_hits)}銘柄の3大戦略詳細分析開始（流動性・地合い連動）...")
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
                hit.get("earnings_date")
            ): hit
            for hit in earnings_hits
        }
        completed = 0
        for future in as_completed(future_to_hit):
            completed += 1
            try:
                res = future.result()
                if res:
                    all_evaluated.append(res)
                    if res["score"] >= 50.0:
                        if not strategy_filter or res["strategy"] == strategy_filter.upper():
                            opportunities.append(res)
            except Exception:
                continue

            if completed % 20 == 0:
                print(f"  [{completed}/{len(earnings_hits)}] 分析済み... 候補: {len(opportunities)}件")

    # もしスコア50以上が0件の場合は、全評価済み銘柄から上位をフォールバックとして採用
    if not opportunities and all_evaluated:
        print("[screener] スコア50点以上が0件のため、評価スコア上位の銘柄を採用します。")
        all_evaluated.sort(key=lambda x: (-x["score"], x["days_until_earnings"]))
        opportunities = [
            x for x in all_evaluated
            if not strategy_filter or x["strategy"] == strategy_filter.upper()
        ]

    # APIレート制限等で0件の場合は、市場データキャッシュからフォールバック
    # ※決算日スキャンで「決算が0〜14日後」と確認できた銘柄のみを対象とする
    #   （決算日不明の銘柄を仮の日数で採点するとタイミング評価が不正確になるため）
    if not opportunities:
        from tools.market_data import _load_market_cache
        c_data = _load_market_cache()
        if c_data:
            hit_map = {h["code"]: h["days_until"] for h in earnings_hits}
            hit_date_map = {h["code"]: h.get("earnings_date") for h in earnings_hits}
            fallback_codes = [code for code in c_data.keys() if code in hit_map]
            print(f"[screener] 外部API制限検知: キャッシュ内の決算対象{len(fallback_codes)}銘柄からフォールバック抽出します（株価鮮度警告付き）。")
            for code in fallback_codes:
                res = evaluate_stock_for_earnings_trade(
                    code,
                    hit_map[code],
                    allow_stale=True,
                    market_regime=market_regime,
                    earnings_date_override=hit_date_map.get(code)
                )
                if res and res["score"] >= 50.0:
                    if not strategy_filter or res["strategy"] == strategy_filter.upper():
                        opportunities.append(res)

    # スコア順にソート
    opportunities.sort(key=lambda x: (-x["score"], x["days_until_earnings"], -x["expected_return_pct"]))

    print(f"[screener] Phase 2 完了: {len(opportunities)}銘柄を抽出（上位{max_results}件を返却）")
    return opportunities[:max_results]


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    start_t = time.time()
    print("3大決算戦略スクリーナーを実行中...\n")
    results = auto_screen_upcoming_opportunities(max_results=10)
    elapsed = round(time.time() - start_t, 2)
    print(f"\n{'='*70}")
    print(f"抽出結果: {len(results)} 銘柄 ({elapsed}秒)")
    print(f"{'='*70}")
    for r in results:
        print(f"[{r['strategy_badge']}] [{r['rank']}] [{r['ticker']}] {r['name']} (スコア: {r['score']})")
        print(f"   アクション: {r['trade_action']}")
        print(f"   現値: {r['current_price']}円 -> 目標: {r['target_price']}円 (+{r['expected_return_pct']}%) | 損切り: {r['stop_loss']}円 (RR: {r['risk_reward_ratio']})")
        print(f"   決算予定: {r['earnings_date']} (あと{r['days_until_earnings']}日) | 形状: {r['technical_pattern']}")
        print(f"   戦略別スコア: A(前モメンタム):{r['strategy_scores']['A']} | B(またぎ):{r['strategy_scores']['B']} | C(後PEAD):{r['strategy_scores']['C']}")
        print(f"   根拠: {' / '.join(r['reasons'])}")
        print("-" * 70)
