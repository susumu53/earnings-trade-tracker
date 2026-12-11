#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
note記事自動生成エンジン (note_generator.py)

毎週土曜日にローカルで実行され、来週（決算約1週間前）に決算発表を迎える
注目銘柄のテクニカル分析・業績進捗・100万円資金管理シナリオをまとめた
note投稿用Markdown記事を出力します。
"""

import os
import re
import sys
import math
import subprocess
from datetime import datetime, date, timedelta
from typing import List, Dict, Any, Optional, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(BASE_DIR)

from tools.db import init_db
from tools.auto_screener import auto_screen_upcoming_opportunities
from tools.earnings_scanner import scan_earnings_dates_bulk
try:
    from tools.universe import get_stock_info
except ImportError:
    get_stock_info = None

# 英語業種の日本語フォールバック変換辞書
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
    "Utilities": "電力・ガス"
}


def get_upcoming_week_dates() -> Dict[str, Any]:
    """直近の土曜日基準、または今日基準で来週月曜〜金曜の日付範囲を計算"""
    today = date.today()
    # 次の月曜日（または今日の週の月曜日）
    days_ahead = (0 - today.weekday()) % 7
    if days_ahead == 0 and today.weekday() != 0:
        days_ahead = 7
    next_monday = today + timedelta(days=days_ahead)
    next_friday = next_monday + timedelta(days=4)

    # 決算日ターゲット: 今日から見て2日〜10日後 (来週月曜〜金曜＋前後数日)
    return {
        "today": today,
        "monday": next_monday,
        "friday": next_friday,
        "title_week": f"{next_monday.year}年{next_monday.month}月{next_monday.day}日週",
    }


def format_currency(val: Any) -> str:
    if val is None:
        return "---"
    try:
        val_f = float(val)
        if math.isnan(val_f) or val_f <= 0:
            return "---"
        return f"{int(round(val_f)):,} 円"
    except (ValueError, TypeError):
        return "---"


PORTFOLIO_CAPITAL = 1_000_000
RISK_PER_TRADE_PCT = 2.0
ODD_LOT_RISK_PER_TRADE_PCT = 1.4  # 単元未満株（S株）の引け成りスリッページ用バッファー
MAX_TOTAL_RISK_PCT = 6.0  # 同時保有ポジションの合計リスク上限（元本比）
FULL_UNIT_PRIORITY_BONUS = 5.0  # ザラ場逆指値が使える通常単元株（・1口銘柄）への優先度加点
MAX_STRATEGY_B_SLOTS = 2  # 決算またぎ（戦略B）の同時保有上限
MAX_STRATEGY_B_MA25_BIAS_PCT = 15.0  # 戦略Bで25MA乖離+15%超の過熱銘柄を除外
MIN_MAIN_SCORE = 70.0  # メイン推奨枠の最低スコア基準（「休むも相場」品質ライン）
MIN_MAIN_TURNOVER_YEN = 100_000_000  # メイン推奨枠の最低売買代金（1億円/日）
MIN_MAIN_RR = 1.5  # メイン推奨枠の最低リスクリワード比


def _safe_num(val: Any) -> float:
    try:
        f = float(val)
        return 0.0 if math.isnan(f) else f
    except (TypeError, ValueError):
        return 0.0


def compute_position_plan(o: Dict[str, Any], capital: float = PORTFOLIO_CAPITAL,
                          risk_pct: float = RISK_PER_TRADE_PCT) -> Dict[str, Any]:
    """1銘柄の推奨株数（またはJ-REIT口数）・買付代金・最大損失額を算出（2%損失ルール＋戦略Bは東証S安3%上限）"""
    from tools.position_sizer import calculate_position, infer_unit_shares

    c_p = _safe_num(o.get("current_price"))
    s_p = _safe_num(o.get("stop_loss"))
    t_p = _safe_num(o.get("target_price"))
    entry = c_p if c_p > 0 else 1000
    strat_id = _get_strategy_id(o)
    unit_shares = infer_unit_shares(
        ticker=str(o.get("ticker", "")),
        name=str(o.get("name", "")),
        market=str(o.get("market", "")),
        sector=str(o.get("sector", "")),
    )
    unit_label = "口" if unit_shares == 1 else "株"

    pos = calculate_position(
        total_capital=capital,
        risk_per_trade_pct=risk_pct,
        entry_price=entry,
        stop_loss_price=s_p if s_p > 0 else entry * 0.95,
        target_price=t_p if t_p > 0 else entry * 1.1,
        unit_shares=unit_shares,
        strategy=strat_id,
        gap_risk_cap_pct=3.0,
        odd_lot_risk_pct=ODD_LOT_RISK_PER_TRADE_PCT,
    )
    if unit_shares == 1:
        # J-REIT等は1口単位の通常取引であり単元未満株（S株）には該当しない
        shares = max(1, int(pos.shares))
        return {
            "shares": shares,
            "cost": int(round(entry * shares)),
            "risk": int(round(pos.actual_risk)),
            "odd_lot": False,
            "unit_shares": unit_shares,
            "unit_label": unit_label,
            "unit_risk": int(round(pos.actual_risk)),
            "gap_capped": bool(pos.gap_capped),
            "limit_down_risk": int(round(pos.limit_down_risk)),
        }
    if pos.risk_exceeded:
        shares = pos.odd_lot_shares
        return {
            "shares": shares,
            "cost": int(round(entry * shares)),
            "risk": int(round(pos.odd_lot_risk)),
            "odd_lot": True,
            "unit_shares": unit_shares,
            "unit_label": unit_label,
            "unit_risk": int(round(pos.actual_risk)),
            "gap_capped": bool(pos.gap_capped),
            "limit_down_risk": int(round(pos.limit_down_risk)),
        }
    return {
        "shares": pos.shares,
        "cost": int(round(pos.position_size)),
        "risk": int(round(pos.actual_risk)),
        "odd_lot": False,
        "unit_shares": unit_shares,
        "unit_label": unit_label,
        "unit_risk": int(round(pos.actual_risk)),
        "gap_capped": bool(pos.gap_capped),
        "limit_down_risk": int(round(pos.limit_down_risk)),
    }


def summarize_portfolio(opps: List[Dict[str, Any]], plans: List[Dict[str, Any]],
                        capital: float = PORTFOLIO_CAPITAL,
                        max_total_risk_pct: float = MAX_TOTAL_RISK_PCT) -> Dict[str, Any]:
    """
    推奨銘柄を全て同時保有した場合の合計代金・合計リスクを検査し、
    品質基準・戦略B上限・通常単元優先を満たす候補から「元本以内 かつ 合計リスク上限以内」の同時保有枠を選定する。
    """
    max_total_risk = capital * max_total_risk_pct / 100
    total_cost = sum(p["cost"] for p in plans)
    total_risk = sum(p["risk"] for p in plans)

    # 通常単元（ザラ場逆指値可能）を優先してランク付け
    ranked = sorted(
        zip(opps, plans),
        key=lambda x: -(_safe_num(x[0].get("score")) + (FULL_UNIT_PRIORITY_BONUS if not x[1].get("odd_lot") else 0.0)),
    )
    selected: List[str] = []
    sel_cost = 0
    sel_risk = 0
    strat_b_count = 0
    for o, p in ranked:
        strat_id = _get_strategy_id(o)
        rev_stars = o.get("revision_stars", 3)
        rev_prob = str(o.get("revision_probability", ""))
        if strat_id == "A" and (rev_stars <= 1 or "★ 警戒" in rev_prob):
            continue

        # 「休むも相場」品質ハードル（メイン推奨枠の最低条件）
        if _safe_num(o.get("score")) < MIN_MAIN_SCORE:
            continue
        if o.get("avg_turnover_25d") is not None and _safe_num(o.get("avg_turnover_25d")) < MIN_MAIN_TURNOVER_YEN:
            continue
        if o.get("risk_reward_ratio") is not None and _safe_num(o.get("risk_reward_ratio")) < MIN_MAIN_RR:
            continue

        # 戦略B（決算またぎ）の過熱銘柄排除＆同時保有上限（最大2銘柄）
        if strat_id == "B":
            bias25 = o.get("ma25_bias_pct")
            if bias25 is not None and _safe_num(bias25) > MAX_STRATEGY_B_MA25_BIAS_PCT:
                continue
            if strat_b_count >= MAX_STRATEGY_B_SLOTS:
                continue

        if sel_cost + p["cost"] <= capital and sel_risk + p["risk"] <= max_total_risk:
            selected.append(str(o.get("ticker")))
            sel_cost += p["cost"]
            sel_risk += p["risk"]
            if strat_id == "B":
                strat_b_count += 1

    cash_reserve = max(0, int(round(capital - sel_cost)))
    return {
        "capital": capital,
        "max_total_risk": max_total_risk,
        "total_cost": total_cost,
        "total_risk": total_risk,
        "over_capital": total_cost > capital,
        "over_risk": total_risk > max_total_risk,
        "selected": selected,
        "selected_cost": sel_cost,
        "selected_risk": sel_risk,
        "cash_reserve": cash_reserve,
    }

def _extract_progress_deviation(o: Dict[str, Any]) -> Optional[float]:
    """銘柄辞書から四半期進捗率乖離（pt）を抽出"""
    val = o.get("progress_deviation")
    if val is not None:
        try:
            f = float(val)
            if not math.isnan(f):
                return round(f, 1)
        except (TypeError, ValueError):
            pass

    sources = [str(o.get("revision_probability", ""))] + [str(r) for r in o.get("reasons", [])]
    for text in sources:
        m = re.search(r"進捗率(?:乖離|超過)\s*([+-]?\d+(?:\.\d+)?)pt", text)
        if m:
            return round(float(m.group(1)), 1)
    return None


def _get_strategy_id(o: Dict[str, Any]) -> str:
    sid = str(o.get("strategy", "")).strip().upper()
    if sid in ("A", "B", "C"):
        return sid
    sname = str(o.get("strategy_name", ""))
    if "またぎ" in sname or "戦略B" in sname:
        return "B"
    if "PEAD" in sname or "決算後" in sname or "戦略C" in sname:
        return "C"
    return "A"


def _describe_week_overview(sorted_opps: List[Dict[str, Any]], week_str: str) -> List[str]:
    """記事冒頭の相場観・今週の決算トレード戦略コラムを生成"""
    lines: List[str] = []
    lines.append("## 📌 今週の相場観と決算トレードの見どころ")
    lines.append("")

    if not sorted_opps:
        lines.append(
            f"今週（{week_str}）は東証全銘柄をスクリーニングした結果、想定リターンやリスクリワード比の"
            "厳格なプロ基準を満たす候補が見当たりませんでした。チャンスがない局面で無理に資金を晒さないのも、"
            "決算トレードで勝ち残るための大切な戦略です。次週以降の好機を待ちましょう。"
        )
        lines.append("")
        return lines

    count_a = sum(1 for o in sorted_opps if _get_strategy_id(o) == "A")
    count_b = sum(1 for o in sorted_opps if _get_strategy_id(o) == "B")
    count_c = sum(1 for o in sorted_opps if _get_strategy_id(o) == "C")
    regime_labels = [str(o.get("market_regime", "")).strip() for o in sorted_opps if o.get("market_regime")]
    regime_label = regime_labels[0] if regime_labels else "中立（平常地合い）"

    first_ed = sorted_opps[0].get("earnings_date", "")
    last_ed = sorted_opps[-1].get("earnings_date", "")

    regime_note = ""
    if "急落警戒" in regime_label or "調整警戒" in regime_label:
        regime_note = (
            "地合い警戒シグナルの自動発動に伴い、ギャップダウン危険の高い戦略B（決算またぎ）は自動的に抑制され、"
            "好進捗銘柄を持ち越しなしで狙う防御重視の布陣となっています。"
        )

    lines.append(
        f"決算シーズンの山場を越えた来週（**{week_str}**）は、決算日までの残り営業日数や業績の進捗状況に応じて"
        "戦い方を明確に使い分けるのが攻略の鍵になります。"
        f"現在の東京市場全体の地合いは **`{regime_label}`** と判定されており、"
        "全面強気一辺倒ではなく、個別企業のファンダメンタルズとチャート形状の優位性をシビアに選別すべき局面です。"
        f"{regime_note}"
    )
    lines.append("")

    mix_parts = []
    if count_b > 0:
        mix_parts.append(f"週前半の決算発表をまたいで上方修正サプライズを狙う**戦略B（決算またぎ）が {count_b} 銘柄**")
    if count_c > 0:
        mix_parts.append(f"決算内容と市場の初動を確認してから押し目を拾う**戦略C（決算後PEAD）が {count_c} 銘柄**")
    if count_a > 0:
        mix_parts.append(f"発表約2週間前から前日まで持ち越さずに値幅を取る**戦略A（決算前モメンタム）が {count_a} 銘柄**")

    mix_text = "、".join(mix_parts)
    date_span = f"{first_ed}〜{last_ed}" if first_ed and last_ed and first_ed != last_ed else first_ed
    upcoming_dates = [
        str(o.get("earnings_date", "")).strip()
        for o in sorted_opps
        if o.get("earnings_date") and o.get("days_until_earnings", 0) >= 0
    ]
    if count_c > 0 and any(o.get("days_until_earnings", 0) < 0 for o in sorted_opps) and upcoming_dates:
        up_span = (
            f"{upcoming_dates[0]}〜{upcoming_dates[-1]}"
            if upcoming_dates[0] != upcoming_dates[-1]
            else upcoming_dates[0]
        )
        span_label = f"直近の好決算発表済み銘柄および **{up_span}** 発表予定銘柄"
    else:
        span_label = f"対象期間（**{date_span}** 発表予定）"
    lines.append(
        f"今回のスクリーニングでは、{span_label}の中から厳しい流動性・リスクリワード基準をクリアした "
        f"**{len(sorted_opps)} 銘柄** が残りました。内訳は{mix_text}という布陣です。"
    )
    lines.append("")
    lines.append(
        "ご自身の投資スタイルや平日のザラ場確認の可否に合わせて、"
        "**⚡ 戦略A（決算前に手仕舞う安全重視型）**・**🎯 戦略B（好進捗株でサプライズを狙う攻め型）**・"
        "**🚀 戦略C（決算後のトレンド初動に乗る順張り型）**のどのシナリオがしっくりくるかを意識しながら、"
        "以下のラインナップをご覧ください。"
    )
    lines.append("")
    return lines


def _describe_portfolio_guide(
    sorted_opps: List[Dict[str, Any]],
    pf: Dict[str, Any],
) -> List[str]:
    """100万円元本ベース・同時保有枠とリスク管理のコラム解説を生成"""
    lines: List[str] = []
    lines.append("## 🧮 100万円元本での資金配分と「同時保有枠」の考え方")
    lines.append("")

    total_risk_pct = pf["total_risk"] / pf["capital"] * 100
    selected_risk_pct = pf["selected_risk"] / pf["capital"] * 100
    over_capital_yen = max(0, pf["total_cost"] - pf["capital"])

    lines.append(
        "どれだけ魅力的な銘柄が並んでも、決算トレードで退場しないための鉄則は**「1銘柄の最大損失を元本の2%（2万円）以内に抑え、"
        "同時保有ポジション全体のリスクも合計6%（6万円）以内で管理する」**ことです。"
    )
    lines.append("")

    if pf["over_capital"] and pf["over_risk"]:
        lines.append(
            f"仮に今回紹介する全 {len(sorted_opps)} 銘柄を推奨株数どおりに同時保有すると、"
            f"買付代金の合計は **{pf['total_cost']:,} 円**（元本100万円を {over_capital_yen:,} 円超過）、"
            f"最大損失の合計も **{pf['total_risk']:,} 円（元本比 {total_risk_pct:.1f}%）** に達してしまい、"
            "想定外の同時逆行が起きた際のダメージが大きくなりすぎます。"
        )
    elif pf["over_capital"]:
        lines.append(
            f"仮に今回紹介する全 {len(sorted_opps)} 銘柄を同時に保有すると、最大損失の合計は {pf['total_risk']:,} 円（元本比 {total_risk_pct:.1f}%）ながら、"
            f"買付代金の合計が **{pf['total_cost']:,} 円**（元本100万円を {over_capital_yen:,} 円超過）となり、100万円の資金枠に収まりません。"
        )
    elif pf["over_risk"]:
        lines.append(
            f"仮に今回紹介する全 {len(sorted_opps)} 銘柄を同時に保有すると、買付代金は {pf['total_cost']:,} 円で元本内に収まるものの、"
            f"最大損失の合計が **{pf['total_risk']:,} 円（元本比 {total_risk_pct:.1f}%）** となり、合計リスク上限の6%（6万円）を超過してしまいます。"
        )
    else:
        lines.append(
            f"全 {len(sorted_opps)} 銘柄を同時保有した場合でも買付代金は **{pf['total_cost']:,} 円**、"
            f"最大損失合計は **{pf['total_risk']:,} 円（元本比 {total_risk_pct:.1f}%）** と安全圏に収まっています。"
        )
    lines.append("")

    if pf["selected"]:
        name_map = {str(o["ticker"]): o["name"] for o in sorted_opps}
        sel_names = "、".join(f"[{t}] {name_map.get(t, '')}".strip() for t in pf["selected"])
        cash_reserve = pf.get("cash_reserve", max(0, int(round(pf["capital"] - pf["selected_cost"]))))
        cash_note = (
            f"無理に100万円を使い切らず、残り **{cash_reserve:,} 円** は現金温存（休むも相場）としてリスク余力を確保します。"
            if cash_reserve > 0
            else ""
        )
        lines.append(
            f"そこで、メイン枠の品質ハードル（スコア{int(MIN_MAIN_SCORE)}点以上・売買代金1億円以上・RR比{MIN_MAIN_RR}以上・戦略B最大{MAX_STRATEGY_B_SLOTS}枠）を満たし、"
            f"元本・リスク上限（合計6%以内）に美しく収まる **{sel_names}** の **{len(pf['selected'])} 銘柄を今週の「メイン同時保有枠」** に据えるのが現実的です。"
            f"この組み合わせであれば、投資資金は合計 **{pf['selected_cost']:,} 円** に収まり、万が一{len(pf['selected'])}銘柄すべてが損切りにかかっても"
            f"最大損失は **{pf['selected_risk']:,} 円（元本比 {selected_risk_pct:.1f}%）** で食い止められます。{cash_note}"
            "基準外や枠外の銘柄は、無理に追いかけず「控え候補」として監視してください。"
        )
    else:
        lines.append(
            f"今週はメイン推奨枠の品質ハードル（スコア{int(MIN_MAIN_SCORE)}点以上・売買代金1億円以上・RR比{MIN_MAIN_RR}以上）と資金・リスク上限を同時に満たす銘柄がありません。"
            "今週は100%キャッシュ温存（休むも相場）を優先しましょう。"
        )
    lines.append("")

    # 事後検証パーサー (tools/note_review_generator.py) 互換のサマリー行
    slots_str = "、".join(f"[{t}]" for t in pf["selected"]) if pf["selected"] else "該当なし"
    lines.append(f"> - **全{len(sorted_opps)}銘柄同時保有時**: 買付代金 {pf['total_cost']:,} 円 / 最大損失合計 {pf['total_risk']:,} 円（元本比 {total_risk_pct:.1f}%）")
    lines.append(f"> - **同時保有の推奨枠（スコア上位から元本・リスク上限内で選定）**: {len(pf['selected'])} 銘柄 → {slots_str}")
    lines.append(f">   - 枠内買付代金 **{pf['selected_cost']:,} 円** / 最大損失合計 **{pf['selected_risk']:,} 円（元本比 {selected_risk_pct:.1f}%）**")
    lines.append("")
    lines.append(
        "> 📌 **単元未満株（ミニ株）を使う際の実務ルール**: "
        "ネット証券の単元未満株はザラ場の指値・逆指値が使えず、「前場寄付き・後場寄付き・大引け」の成行約定になります。"
        "そのため、単元未満株でエントリーする場合は**「前日終値で損切りラインを割り込んだら、翌営業日の朝の寄付き成行で迷わず決済する」**という"
        "終値ベースの損切り規律を徹底してください。"
    )
    lines.append("")
    return lines


def _build_stock_narrative(
    idx: int,
    o: Dict[str, Any],
    plan: Dict[str, Any],
    is_selected: bool,
) -> List[str]:
    """1銘柄あたり自然な3段落コラム解説＋トレード設計メモを生成"""
    t = str(o["ticker"])
    name = o["name"]
    sector = o.get("sector", "その他")
    strat_id = _get_strategy_id(o)
    strat = o.get("strategy_name", "決算トレード")
    cur_price = o.get("current_price", 0)
    target = o.get("target_price", 0)
    stop = o.get("stop_loss", 0)
    exp_ret = o.get("expected_return_pct", 0)
    rr = o.get("risk_reward_ratio", 2.0)
    score = o.get("score", 0)
    rank = o.get("rank", "B")
    pattern = o.get("technical_pattern", "ブレイクアウト")
    edate = o.get("earnings_date", "--")
    days = o.get("days_until_earnings", 0)
    b_days = o.get("business_days_until")
    half_target = o.get("half_target_price")
    disc_headline = o.get("disclosure_headline")

    if isinstance(days, (int, float)) and days < 0:
        b_str_inline = f"発表済み・{abs(int(days))}日前"
        b_str_memo = f" / 発表済み・{abs(int(days))}日前"
        days_memo_str = f"発表済（{abs(int(days))}日前）"
        time_left_phrase = f"発表から{abs(int(days))}日経過"
    else:
        b_str_inline = f"東証{b_days}営業日後" if b_days is not None else f"{days}日後"
        b_str_memo = f" / 東証 **{b_days} 営業日後**" if b_days is not None else ""
        days_memo_str = f"あと **{days} 日**{b_str_memo}"
        time_left_phrase = f"まだ{b_days}営業日（{days}日間）" if b_days is not None else f"まだ{days}日"

    rev_stars = int(o.get("revision_stars", 3) or 3)
    prog_dev = _extract_progress_deviation(o)
    prog_op = o.get("progress_op")
    ma25_bias = o.get("ma25_bias_pct")
    avg_turnover = _safe_num(o.get("avg_turnover_25d"))
    turnover_oku = avg_turnover / 100_000_000 if avg_turnover > 0 else 0.0
    market_cap = _safe_num(o.get("market_cap"))
    cap_oku = market_cap / 100_000_000 if market_cap > 0 else 0.0
    vol_ratio = _safe_num(o.get("volume_ratio")) or 1.0
    wt = o.get("wave_targets", {}) or {}

    lines: List[str] = []
    header_target = f"{name[:-1]}・{sector}）" if str(name).endswith("）") else f"{name}（{sector}）"
    lines.append(f"### {idx}. 【{strat}】[{t}] {header_target}")
    lines.append("")

    # --- 第1段落：注目背景と業績ファンダメンタルズ ---
    if isinstance(days, (int, float)) and days < 0:
        timing_intro = f"{edate}（{b_str_inline}）に好決算・適時開示を発表した{name}は、今回の分析で総合 **{score}点（{rank}）** を獲得しました。"
    else:
        timing_intro = f"{edate}（{b_str_inline}）に決算発表を控える{name}は、今回の分析で総合 **{score}点（{rank}）** を獲得しました。"

    prog_op_note = f"（対通期進捗率 {prog_op:.1f}%）" if isinstance(prog_op, (int, float)) else ""
    if strat_id == "B":
        if rev_stars >= 4 and prog_dev is not None and prog_dev >= 15.0:
            fund_sentence = (
                f"最大の魅力は四半期進捗率が過去同四半期ペースを **{prog_dev:+.1f}pt**{prog_op_note} も上回る好調な業績モメンタムにあり、"
                "決算発表での上方修正やポジティブサプライズが十分に期待できる水準です。"
            )
        elif rev_stars >= 4 and prog_dev is not None:
            fund_sentence = (
                f"四半期進捗率の乖離が **{prog_dev:+.1f}pt**{prog_op_note} と会社計画に対して順調に推移しており、"
                "直前の売り圧力をこなして決算での好数字が見込める点が評価されました。"
            )
        elif prog_dev is not None and prog_dev >= 0:
            fund_sentence = (
                f"業績の進捗率乖離は **{prog_dev:+.1f}pt**{prog_op_note} と巡航ペースを維持しており、"
                "大きな業績悪化リスクを抑えながら短期の需給変化を狙えるポジションにあります。"
            )
        elif rev_stars >= 4:
            fund_sentence = "利益成長やアナリスト予想対比の上振れ期待が高く、好決算への思惑が働きやすい局面です。"
        else:
            fund_sentence = "業績自体は巡航圏内にあるため、ファンダメンタルズのサプライズよりも短期的なチャート形状と値幅妙味を重視したピックアップとなっています。"
    elif strat_id == "C":
        if disc_headline:
            fund_sentence = (
                f"すでに適時開示（『{disc_headline[:50]}』）で好材料が確定しており、"
                "決算またぎのギャンブルを一切負わずに、大口資金の流入が確認された後から上昇波（PEAD）に乗れるのが最大の強みです。"
            )
        elif isinstance(days, (int, float)) and days < 0:
            fund_sentence = (
                "すでに決算発表を通過して悪材料・出尽くし売りのリスクを消化しており、"
                "25日移動平均線上で堅調に買いが集まっている『後出しじゃんけん（PEAD）』の優位局面です。"
            )
        elif rev_stars >= 4 and prog_dev is not None and prog_dev > 0:
            fund_sentence = (
                f"四半期進捗率は計画を **{prog_dev:+.1f}pt**{prog_op_note} 上回る強いペースで推移していますが、"
                "今回は発表をまたいでリスクを取るのではなく、決算通過後の反応を見てから乗る『戦略C（決算後PEAD）』での待機が適しています。"
            )
        else:
            fund_sentence = "決算そのものをギャンブルでまたぐのではなく、発表後の強い資金流入を確認してから初動のトレンドに乗る戦略C向きの銘柄です。"
    else:
        if rev_stars >= 4 and prog_dev is not None and prog_dev >= 5.0:
            fund_sentence = (
                f"四半期進捗率の乖離が **{prog_dev:+.1f}pt** と非常に有望な水準にあるうえ、"
                f"決算まで{time_left_phrase}という時間的余裕が残っているため、発表に向けた期待買い（プレ決算ドリフト）を狙う戦略Aの王道パターンに当てはまります。"
            )
        elif rev_stars >= 4:
            prog_note = f"（四半期進捗乖離 {prog_dev:+.1f}pt・目標株価上振れ期待）" if prog_dev is not None else ""
            fund_sentence = (
                f"業績評価全体としては有望圏{prog_note}にあり、"
                f"決算まで{time_left_phrase}という時間的余裕が残っているため、発表に向けた期待買いを狙う戦略Aに合致しています。"
            )
        else:
            fund_sentence = (
                f"決算発表まで{time_left_phrase}の期間があり、発表直前の思惑買いに乗りつつ決算前には手仕舞う戦略Aのタイムラインに合致しています。"
            )

    lines.append(f"{timing_intro}{fund_sentence}")
    lines.append("")

    # --- 第2段落：チャート形状・需給・ターゲット ---
    pattern_comment_map = {
        "ダブルボトム反転型": "直近の下値で二度底を固めて切り返す『ダブルボトム反転型』が出現しており、調整一巡からの反発初動を捉えやすい形です。",
        "カップウィズハンドル型": "高値圏での持ち合いを経て上値を試す『カップウィズハンドル型』を形成しており、強気トレンドが継続しやすいチャートです。",
        "直近高値ブレイク型": "過去20日間の高値圏に迫る『直近高値ブレイク型』となっており、上値抵抗を突破すれば一気に買いが加速しやすい強気形状です。",
        "25日線押し目反発型": "25日移動平均線付近のサポートで下げ止まる『25日線押し目反発型』で、過熱感のない健全な位置からの再上昇が期待できます。",
        "ボリンジャースクイーズ型": "ボリンジャーバンドの幅が収縮する『スクイーズ型』にあり、エネルギーが溜まった状態から決算を機に上下どちらかに大きく放れやすい局面です。",
    }
    chart_text = pattern_comment_map.get(
        pattern,
        f"テクニカル面では『{pattern}』のチャート形状が検出されています。",
    )

    if ma25_bias is not None:
        if ma25_bias <= -10.0:
            bias_text = (
                f"25日移動平均線からの乖離率は **{ma25_bias:+.1f}%** と大きく売り込まれた位置にあり、"
                "悪材料をある程度織り込んだ状態からのリバウンド余地が大きいのが特徴です。"
            )
        elif ma25_bias < 0.0:
            bias_text = f"25日線乖離率は **{ma25_bias:+.1f}%** と過熱感のない押し目ゾーンに位置しています。"
        elif ma25_bias <= 6.0:
            bias_text = f"25日線乖離率は **{ma25_bias:+.1f}%** と無理のない範囲で上昇基調を保っています。"
        else:
            bias_text = f"25日線乖離率は **{ma25_bias:+.1f}%** とすでに買いが先行しているため、高値掴みを避けつつ引きつけて対応したい場面です。"
    else:
        bias_text = ""

    supply_parts = []
    if cap_oku > 0:
        cap_str = f"約{cap_oku / 10000:.1f}兆円" if cap_oku >= 10000 else f"約{int(round(cap_oku)):,}億円"
        if cap_oku < 100:
            supply_parts.append(f"時価総額は{cap_str}と値動きの軽い小型株")
        elif cap_oku <= 800:
            supply_parts.append(f"時価総額は{cap_str}と中小型の軽い値動きが期待できるサイズ感")
        elif cap_oku > 3000:
            supply_parts.append(f"時価総額{cap_str}の主力クラス")
        else:
            supply_parts.append(f"時価総額{cap_str}規模")
    if turnover_oku >= 10.0:
        supply_parts.append(f"1日あたりの売買代金も{turnover_oku:.1f}億円と流動性が極めて潤沢でスリッページの心配が小さい水準")
    elif turnover_oku >= 3.0:
        supply_parts.append(f"1日あたり{turnover_oku:.1f}億円の売買代金を確保しており、個人投資家の売買には十分な板の厚みがある状態")
    elif turnover_oku > 0:
        supply_parts.append(f"売買代金は1日{turnover_oku:.1f}億円程度とややコンパクトなため、成行注文の滑りには気を配りたいところ")

    supply_text = ""
    if len(supply_parts) >= 2:
        supply_text = f"また、{supply_parts[0]}で、{supply_parts[1]}です。"
    elif len(supply_parts) == 1:
        supply_text = f"また、{supply_parts[0]}です。"

    if vol_ratio >= 1.5:
        supply_text += f"さらに直近の出来高比率が{vol_ratio:.1f}倍へと膨らんでおり、決算に向けた資金流入の兆しも窺えます。"

    wave_text = ""
    n_t, v_t, e_t = wt.get("N_target"), wt.get("V_target"), wt.get("E_target")
    if n_t and v_t and e_t:
        wave_text = f"なお、直近の波動から算出した一目均衡表の理論上値メドは N計算値 {n_t:,}円・V計算値 {v_t:,}円・E計算値 {e_t:,}円となっています。"

    lines.append(f"{chart_text}{bias_text}{supply_text}{wave_text}")
    lines.append("")

    # --- 第3段落：売買シナリオ・リスク設計・資金管理 ---
    if half_target and cur_price and target and _safe_num(cur_price) > 0 and _safe_num(target) > _safe_num(cur_price):
        c_val = _safe_num(cur_price)
        t_val = _safe_num(target)
        h_val = _safe_num(half_target)
        if h_val <= c_val or h_val >= t_val:
            half_target = round((c_val + t_val) / 2.0)

    target_str = format_currency(target)
    half_str = format_currency(half_target) if half_target else ""
    stop_str = format_currency(stop)
    loss_pct_str = "---"
    if cur_price and stop and cur_price > 0:
        try:
            loss_pct_str = f"-{abs(round((cur_price - stop) / cur_price * 100, 1))}%"
        except Exception:
            pass

    half_guide = f"途中の **{half_str}** 到達時点で半分を利確して逆指値を建値へ引き上げ、" if half_target else ""
    if strat_id == "B":
        action_story = (
            f"具体的なトレードでは、{edate}の決算発表前までに仕込み、{half_guide}最終 **目標株価 {target_str}（+{exp_ret}%）** への上放れを狙います。"
            f"ただし、思惑と逆行して **損切りライン {stop_str}（{loss_pct_str}）** を明確に割り込んだ場合や、想定外の悪材料が出た場合は翌寄付きで躊躇なく撤退してください。"
            f"想定リターンに対するリスクリワード比は **1 : {rr}** と優れています。"
        )
    elif strat_id == "C":
        if isinstance(days, (int, float)) and days < 0:
            action_story = (
                f"すでに決算発表を通過しているため持ち越しギャップリスクはなく、5日線・25日線への初押しや高値更新を確認して順張りエントリーし、"
                f"{half_guide}上値メドの **{target_str}（+{exp_ret}%）** を追いかけます。"
                f"撤退基準の損切りラインは **{stop_str}（{loss_pct_str}）** に置き、リスクリワード比 **1 : {rr}** を厳守してください。"
            )
        else:
            action_story = (
                f"実践上のポイントは、**決算発表前は無理にポジションを持たず、発表後の市場の反応を見極めてから動く**ことです。"
                f"好決算を確認して上昇トレンドが明確になった押し目でエントリーし、{half_guide}上値メドの **{target_str}（+{exp_ret}%）** を追いかけます。"
                f"撤退基準の損切りラインは **{stop_str}（{loss_pct_str}）** に置き、リスクリワード比 **1 : {rr}** の計画を崩さずに立ち回ってください。"
            )
    else:
        action_story = (
            f"狙い方はシンプルで、決算期待の高まりによる発表前の上昇波を取りに行き、{half_guide}**目標株価 {target_str}（+{exp_ret}%）** への到達、"
            f"または遅くとも決算発表前日の大引けまでに必ず手仕舞います（決算持ち越しは厳禁です）。"
            f"途中で **損切りライン {stop_str}（{loss_pct_str}）** を下回った場合はルール通り撤退し、リスクリワード比 **1 : {rr}** を維持します。"
        )

    gap_cap_note = (
        f"なお、東証ストップ安1回分の窓開けを被弾しても損失が約{plan.get('limit_down_risk', 0):,}円（元本3%以内）に収まるようロット上限を自動制限しています。"
        if plan.get("gap_capped")
        else ""
    )
    unit_shares = int(plan.get("unit_shares", 100))
    unit_label = str(plan.get("unit_label") or ("口" if unit_shares == 1 else "株"))
    if unit_shares == 1:
        sizing_story = (
            f"100万円元本の2%損失ルールに当てはめると、**{plan['shares']:,} 口**（買付代金 約{plan['cost']:,}円 / 資金比率 {round(plan['cost'] / 10000, 1)}% / "
            f"最大許容リスク {plan['risk']:,}円）が適正サイズとなり、J-REITは1口単位の通常取引（ザラ場逆指値対応）でそのまま発注できます。{gap_cap_note}"
        )
    elif plan["odd_lot"]:
        sizing_story = (
            f"100万円元本・2%損失ルールで逆算すると、100株単位では最大リスクが超過するため、"
            f"急落日の大引け成り約定スリッページに備えて許容損失を{ODD_LOT_RISK_PER_TRADE_PCT:.1f}%（約1.4万円以内）へ自動圧縮した "
            f"**{plan['shares']:,} 株の単元未満株（ミニ株）**（買付代金 約{plan['cost']:,}円 / 通常損切りリスク {plan['risk']:,}円）での調整を推奨します。{gap_cap_note}"
        )
    else:
        sizing_story = (
            f"100万円元本の2%損失ルールに当てはめると、**{plan['shares']:,} 株**（買付代金 約{plan['cost']:,}円 / 資金比率 {round(plan['cost'] / 10000, 1)}% / "
            f"最大許容リスク {plan['risk']:,}円）が適正サイズとなり、通常の単元株取引でそのまま発注できます。{gap_cap_note}"
        )

    if is_selected:
        slot_story = "スコア上位かつ資金・リスク枠内に収まるため、今週の**メイン同時保有枠（優先エントリー対象）**として組み込めます。"
        slot_memo = "✅ メイン枠（同時保有推奨・資金枠内）"
    else:
        slot_story = "なお、今週のメイン同時保有枠はすでに資金・リスク上限に近いため、現時点では枠外の手仕舞い待ちで狙う**控え候補**として監視リストに入れておきましょう。"
        slot_memo = "⏸ 控え候補（資金枠外・入替待機）"

    lines.append(f"{action_story}{sizing_story}{slot_story}")
    lines.append("")

    # --- 事後検証スクリプト (tools/note_review_generator.py) 互換の4行トレード設計メモ ---
    lines.append(f"> **📌 [{t}] {name} トレード設計メモ**")
    lines.append(f"> - **決算発表予定日**: **{edate}**（{days_memo_str}） / **総合スコア**: **{score} 点**（{rank}）")
    lines.append(
        f"> - **現在株価**: {format_currency(cur_price)} ➔ **目標利確株価**: **{target_str}**（想定 **+{exp_ret}%**） / "
        f"**損切りライン**: **{stop_str}**（{loss_pct_str}・RR比 **1:{rr}**）"
    )
    if unit_shares == 1:
        lines.append(
            f"> - **推奨買付口数**: **{plan['shares']:,} {unit_label}**（1口単位・通常取引・約 {plan['cost']:,} 円 / 最大許容リスク **{plan['risk']:,} 円**）"
        )
    else:
        odd_lot_prefix = "単元未満株・ミニ株推奨・" if plan["odd_lot"] else ""
        lines.append(
            f"> - **推奨買付株数**: **{plan['shares']:,} {unit_label}**（{odd_lot_prefix}約 {plan['cost']:,} 円 / 最大許容リスク **{plan['risk']:,} 円**）"
        )
    lines.append(f"> - **ポートフォリオ位置付け**: {slot_memo}")
    lines.append("")
    lines.append("---")
    lines.append("")
    return lines


_WEEKDAY_JA = ("月", "火", "水", "木", "金", "土", "日")


def _format_earnings_date_with_weekday(o: Dict[str, Any]) -> str:
    """決算日文字列に曜日（月〜日）と残営業日数を添えて整形"""
    edate = str(o.get("earnings_date", "--") or "--")
    w_str = ""
    try:
        dt = datetime.strptime(edate[:10], "%Y-%m-%d").date()
        w_str = _WEEKDAY_JA[dt.weekday()]
    except Exception:
        pass

    b_days = o.get("business_days_until")
    days = o.get("days_until_earnings", "?")
    if isinstance(days, (int, float)) and days < 0:
        timing = f"好決算発表済・{abs(int(days))}日前"
    else:
        timing = f"東証{b_days}営業日後" if b_days is not None else f"{days}日後"
    if w_str:
        return f"{edate}（{w_str}・{timing}）"
    return f"{edate}（{timing}）"


def _build_summary_list(
    ordered_opps: List[Dict[str, Any]],
    selected_set: set,
) -> List[str]:
    """8列パイプ表の代わりに、メイン枠・控え枠別の見やすい2行リストを生成"""
    lines: List[str] = []
    lines.append(
        f"まずは今週エントリー候補となる全 {len(ordered_opps)} 銘柄の全体像です。"
        "元本100万円・リスク上限内で優先したい**「メイン推奨枠」**と、"
        "資金が空いた際に入れ替える**「監視・控え候補」**に分けて整理しています。"
    )
    lines.append("")

    main_opps = [o for o in ordered_opps if str(o["ticker"]) in selected_set]
    sub_opps = [o for o in ordered_opps if str(o["ticker"]) not in selected_set]

    def _append_group(title: str, group: List[Dict[str, Any]], start_idx: int) -> int:
        if not group:
            return start_idx
        lines.append(f"### {title}")
        lines.append("")
        idx = start_idx
        for o in group:
            t = o["ticker"]
            name = o["name"]
            score = o.get("score", 0)
            strat = o.get("strategy_name", "戦略")
            ed_disp = _format_earnings_date_with_weekday(o)
            cur_str = format_currency(o.get("current_price"))
            tgt_str = format_currency(o.get("target_price"))
            ret_str = f"+{o.get('expected_return_pct', 0)}%"
            rr_str = f"1:{o.get('risk_reward_ratio', 2.0)}"
            lines.append(f"{idx}. **[{t}] {name}**（総合 **{score}点** ｜ {strat}）  ")
            lines.append(f"   📅 決算日: {ed_disp} ｜ 💰 現在 {cur_str} ➔ 目標 {tgt_str}（**{ret_str}** / RR比 {rr_str}）")
            lines.append("")
            idx += 1
        return idx

    next_idx = _append_group("🏆 今週のメイン推奨枠（スコア上位・同時保有対象）", main_opps, 1)
    _append_group("📋 監視・控え候補（メイン枠の手仕舞い後・押し目待ち）", sub_opps, next_idx)
    return lines


def generate_note_markdown(opportunities: List[Dict[str, Any]], week_info: Dict[str, Any]) -> str:
    """note記事用の読みやすいコラム調Markdownテキストを生成（事後検証パーサー互換）"""
    today_str = week_info["today"].strftime("%Y/%m/%d")
    week_str = week_info["title_week"]

    # 銘柄名と業種名を日本語に統一・補正
    for o in opportunities:
        t_code = str(o.get("ticker", "")).strip().upper().replace(".T", "")
        if get_stock_info:
            meta = get_stock_info(t_code)
            if meta:
                if meta.get("name"):
                    o["name"] = meta["name"]
                if meta.get("sector"):
                    o["sector"] = meta["sector"]
        cur_sec = o.get("sector", "")
        if cur_sec in SECTOR_JA_MAP:
            o["sector"] = SECTOR_JA_MAP[cur_sec]

    # 決算日順、かつスコア順にソート
    sorted_opps = sorted(
        opportunities,
        key=lambda x: (x.get("days_until_earnings", 99), -x.get("score", 0))
    )

    lines: List[str] = []
    # 記事タイトル
    lines.append(f"【週刊・決算トレード分析】来週（{week_str}）決算発表！注目の決算プレトレード候補銘柄＆テクニカル戦略まとめ")
    lines.append("")
    data_dates = [o.get("price_date") for o in sorted_opps if o.get("price_date")]
    price_date_label = f"（最新株価データ基準: {data_dates[0]} 終値）" if data_dates else "（東証全銘柄データ解析）"
    lines.append(f"**執筆日**: **{today_str}** {price_date_label}")
    lines.append("")
    lines.append("---")
    lines.append("")

    # 導入コラム
    lines.extend(_describe_week_overview(sorted_opps, week_str))
    lines.append("---")
    lines.append("")

    lines.append(f"## 📊 来週の厳選注目銘柄一覧（計 {len(sorted_opps)} 銘柄）")
    lines.append("")

    if not sorted_opps:
        lines.append("※現在、来週決算で一定のスコア基準を満たす銘柄はありません。無理なエントリーは控え、次週の候補を待ちましょう。")
        lines.append("")
    else:
        # ポートフォリオ全体の資金枠計算を先に行い、一覧と詳細解説の通し番号を一致させる
        plans = [compute_position_plan(o) for o in sorted_opps]
        pf = summarize_portfolio(sorted_opps, plans)
        plan_by_ticker = {str(o["ticker"]): p for o, p in zip(sorted_opps, plans)}
        selected_set = set(pf["selected"])
        ordered_opps = (
            sorted(
                [o for o in sorted_opps if str(o["ticker"]) in selected_set],
                key=lambda x: (-_safe_num(x.get("score")), x.get("days_until_earnings", 99)),
            )
            + sorted(
                [o for o in sorted_opps if str(o["ticker"]) not in selected_set],
                key=lambda x: (-_safe_num(x.get("score")), x.get("days_until_earnings", 99)),
            )
        )

        # メイン枠・控え枠別の見やすい2行カードリスト
        lines.extend(_build_summary_list(ordered_opps, selected_set))
        lines.append("---")
        lines.append("")

        lines.extend(_describe_portfolio_guide(ordered_opps, pf))
        lines.append("---")
        lines.append("")
        lines.append("## 🔍 注目の各銘柄ストーリー ＆ 売買シナリオ解説")
        lines.append("")

        for idx, o in enumerate(ordered_opps, 1):
            t = str(o["ticker"])
            lines.extend(_build_stock_narrative(idx, o, plan_by_ticker[t], t in selected_set))

    # おわりに & 免責事項（最後の銘柄セクション判定と混ざらないよう単元未満株・ミニ株という語句はここには記載しない）
    lines.append("## 💡 今週を勝ち抜くためのトレード3原則")
    lines.append("")
    lines.append(
        "決算シーズン前後の相場は、業績期待の思惑と材料出尽くしの売りが交錯するため、事前の計画どおりに淡々と執行できるかが勝敗を分けます。"
        "エントリー前には必ず**目標利確値と損切りラインの両方を決めておき**、戦略A（決算前プレ）であれば決算前日引けまでに必ずポジションを閉じる規律を守ってください。"
        "また、日経平均やTOPIXが大きく崩れる日は好業績株でも一時的に連れ安しやすいため、地合いに違和感があればロットを落とす、あるいは見送る柔軟さも武器になります。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("### ⚠️ 免責事項 (Disclaimer)")
    lines.append(
        "本記事は、株式投資に関する情報提供およびテクニカル・決算分析の学習検証を目的として作成されたものであり、"
        "特定の銘柄の売買推奨や投資勧誘を目的としたものではありません。株式投資には元本割れを含む市場価格の変動リスクがあります。"
        "実際の投資判断および売買は、必ずご自身の責任とご判断において行っていただきますようお願い申し上げます。"
    )
    lines.append("")

    return "\n".join(lines)


def copy_to_clipboard(text: str):
    """Windowsクリップボードにテキストをコピー"""
    if sys.platform == "win32":
        try:
            p = subprocess.Popen(["clip.exe"], stdin=subprocess.PIPE, close_fds=True)
            p.communicate(input=text.encode("cp932", errors="ignore"))
            print("📋 note用記事テキストをクリップボードに自動コピーしました！（そのままnoteに貼り付け可能）")
        except Exception as e:
            print(f"[クリップボードコピー失敗] {e}")


def run_weekly_note_generation(
    target_days_min: int = 2,
    target_days_max: int = 14,
    open_file: bool = True,
    force_refresh: bool = True,
) -> str:
    print("=" * 65)
    print("  📝 週刊note記事 自動生成エンジン 起動中...")
    print(f"  決算対象範囲: {target_days_min}日後 〜 {target_days_max}日後（来週発表予定企業）")
    print("=" * 65)

    init_db()
    week_info = get_upcoming_week_dates()

    # 1. 銘柄スキャン＆スクリーニング (候補プールを広めに取得)
    print("🔍 東証全銘柄から来週決算の注目企業をスクリーニング中...")
    all_opps = auto_screen_upcoming_opportunities(max_results=60, force_refresh=force_refresh)

    # 2. 決算1週間前（target_days_min <= days <= target_days_max）＋ 真の戦略C（直近7日以内の好決算・上方修正PEAD）を抽出
    target_opps = [
        o for o in all_opps
        if (target_days_min <= o.get("days_until_earnings", 999) <= target_days_max)
        or (_get_strategy_id(o) == "C" and -7 <= o.get("days_until_earnings", 999) <= 1)
    ]

    # もし1週間前ピンポイントで少ない場合は、直近上位銘柄（0〜14日後）をフォールバックとして採用
    if len(target_opps) < 3 and all_opps:
        print(f"  ※対象日数範囲({target_days_min}〜{target_days_max}日)の該当が少ないため、直近の上位注目銘柄を採用します。")
        target_opps = all_opps[:8]
    else:
        # note記事として読みやすい厳選8〜10銘柄に調整
        target_opps = target_opps[:10]

    print(f"✅ 抽出完了: {len(target_opps)} 銘柄をnote記事にまとめます。")

    # 3. Markdownテキスト生成
    md_content = generate_note_markdown(target_opps, week_info)

    # 4. ローカル reports/note/ フォルダに出力
    reports_dir = os.path.join(BASE_DIR, "reports", "note")
    os.makedirs(reports_dir, exist_ok=True)

    today_str = week_info["today"].strftime("%Y%m%d")
    output_filename = f"note_決算注目銘柄_{today_str}.md"
    output_path = os.path.join(reports_dir, output_filename)

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(md_content)

    print(f"\n📄 note記事ファイルを保存しました:")
    print(f"   -> {output_path}")

    # 5. クリップボードにコピー
    copy_to_clipboard(md_content)

    # 6. テキストエディタ（メモ帳）で自動オープン
    if open_file and sys.platform == "win32":
        try:
            os.startfile(output_path)
            print("📝 メモ帳で記事ファイルを開きました。")
        except Exception:
            pass

    print("=" * 65)
    print("🎉 note記事の作成が完了しました！そのままnoteに投稿できます。")
    print("=" * 65)
    return output_path


if __name__ == "__main__":
    min_d = 2
    max_d = 14
    if len(sys.argv) > 1:
        min_d = int(sys.argv[1])
    if len(sys.argv) > 2:
        max_d = int(sys.argv[2])
    run_weekly_note_generation(min_d, max_d)
