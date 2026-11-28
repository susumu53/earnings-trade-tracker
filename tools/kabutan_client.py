#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
決算トレード・サイクル予測検証システム
株探（Kabutan）財務・進捗率・適時開示データ連携クライアント (kabutan_client.py)

1. 会社発表の「本物の通期業績予想」と「対通期進捗率」および「過去同四半期の平均進捗率（季節性ベンチマーク）」を取得
2. 今期の業績修正履歴（すでに上方修正済みか、下方修正があるか）を判定
3. 直近数営業日の決算速報・業績修正ニュース (?b=k) を一括スキャンし、
   - 真の戦略C（発表直後の上方修正・最高益・増配サプライズ銘柄）の発掘
   - 事前下方修正・減益転落などの地雷銘柄の即時ブロック
   を実現する。
"""

import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timedelta, date
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
FINANCE_CACHE_FILE = os.path.join(DATA_DIR, "kabutan_finance_cache.json")
DISCLOSURE_CACHE_FILE = os.path.join(DATA_DIR, "kabutan_disclosures_cache.json")

FINANCE_CACHE_TTL_HOURS = 18
DISCLOSURE_CACHE_TTL_MINUTES = 45

_CACHE_LOCK = threading.Lock()
_FINANCE_MEM_CACHE: Dict[str, Dict[str, Any]] = {}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    )
}

POSITIVE_KEYWORDS = (
    "上方修正", "最高益", "増配", "一転増益", "一転黒字", "黒字浮上",
    "大幅増益", "復配", "記念配", "上振れ", "増額"
)
NEGATIVE_KEYWORDS = (
    "下方修正", "一転減益", "一転赤字", "赤字転落", "赤字拡大",
    "無配転落", "減配", "大幅減益", "下振れ", "減額"
)


def _load_finance_cache() -> Dict[str, Dict[str, Any]]:
    global _FINANCE_MEM_CACHE
    with _CACHE_LOCK:
        if _FINANCE_MEM_CACHE:
            return _FINANCE_MEM_CACHE
        if os.path.exists(FINANCE_CACHE_FILE):
            try:
                with open(FINANCE_CACHE_FILE, "r", encoding="utf-8") as f:
                    _FINANCE_MEM_CACHE = json.load(f)
            except Exception:
                _FINANCE_MEM_CACHE = {}
        return _FINANCE_MEM_CACHE


def _save_finance_cache_entry(code: str, entry: Dict[str, Any]) -> None:
    with _CACHE_LOCK:
        cache = _FINANCE_MEM_CACHE
        cache[code] = entry
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp_path = f"{FINANCE_CACHE_FILE}.{threading.get_ident()}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, FINANCE_CACHE_FILE)
        except Exception:
            pass


def _parse_num(text: str) -> Optional[float]:
    if not text:
        return None
    s = str(text).strip().replace(",", "").replace("＋", "+").replace("－", "-").replace("▲", "-")
    if s in ("", "-", "―", "…", "赤転", "赤拡", "赤縮", "黒転", "-"):
        return None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def fetch_kabutan_finance(ticker_input: str, force_refresh: bool = False) -> Optional[Dict[str, Any]]:
    """
    株探の銘柄財務ページ (https://kabutan.jp/stock/finance?code=XXXX) から
    本物の対通期進捗率・過去同四半期平均進捗率・通期予想増減率・今期修正履歴を抽出する。
    """
    code = str(ticker_input).strip().upper().replace(".T", "")
    if not re.match(r"^[0-9A-Z]{4}$", code):
        return None

    cache = _load_finance_cache()
    if not force_refresh and code in cache:
        cached = cache[code]
        try:
            fetched_at = datetime.fromisoformat(cached.get("fetched_at", "2000-01-01"))
            if datetime.now() - fetched_at < timedelta(hours=FINANCE_CACHE_TTL_HOURS):
                return cached
        except Exception:
            pass

    url = f"https://kabutan.jp/stock/finance?code={code}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return cache.get(code)

    soup = BeautifulSoup(html, "html.parser")
    company_name = ""
    if soup.title and soup.title.string:
        m_title = re.match(r"^(.+?)【[0-9A-Z]{4}】", soup.title.string.strip())
        if m_title:
            company_name = m_title.group(1).strip()
    tables = soup.find_all("table")

    full_year_forecast_op: Optional[float] = None
    full_year_forecast_ord: Optional[float] = None
    full_year_op_yoy_pct: Optional[float] = None
    full_year_rev_yoy_pct: Optional[float] = None
    is_record_profit_forecast = False

    current_progress_pct: Optional[float] = None
    historical_same_q_progress: List[float] = []
    progress_type = ""  # "対通期" or "対上期" or "算出対通期"
    latest_q_period = ""
    latest_q_op_yoy_pct: Optional[float] = None
    latest_cum_ord: Optional[float] = None
    latest_cum_op: Optional[float] = None

    recent_upward_revision = False
    recent_downward_revision = False

    for tbl in tables:
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in tbl.find_all("tr")]
        if not rows or len(rows) < 2:
            continue
        hdr_str = " ".join(rows[0])

        # 1. 通期業績推移テーブル（決算期 / 売上高 / 営業益 / 経常益 / 最終益 / 修正1株益 / 修正1株配 / 発表日）
        if "売上高" in hdr_str and "営業益" in hdr_str and "修正 1株配" in hdr_str and full_year_forecast_ord is None:
            for idx, r in enumerate(rows[1:], 1):
                if not r:
                    continue
                label = r[0].replace("\xa0", " ")
                if "予" in label and ("連" in label or "単" in label or re.search(r"20\d{2}\.\d{2}", label)):
                    if len(r) >= 4:
                        full_year_forecast_op = _parse_num(r[2])
                        full_year_forecast_ord = _parse_num(r[3])
                    # 直後の「前期比」行があれば取得
                    if idx + 1 < len(rows) and rows[idx + 1] and "前期比" in rows[idx + 1][0]:
                        yoy_r = rows[idx + 1]
                        if len(yoy_r) >= 3:
                            full_year_rev_yoy_pct = _parse_num(yoy_r[1])
                            full_year_op_yoy_pct = _parse_num(yoy_r[2])
                    break

        # 2. 修正履歴テーブル（修正方向 ↑ / ↓）
        if "修正日" in hdr_str and "修正方向" in hdr_str:
            # 末尾の数行から直近6ヶ月以内の修正をチェック
            for r in rows[-6:]:
                if len(r) >= 6 and ("修" in r[2] or "修" in " ".join(r[:4])):
                    date_candidates = [c for c in r[:4] if re.match(r"^\d{2}/\d{2}/\d{2}$", c.strip())]
                    if date_candidates:
                        try:
                            rev_dt = datetime.strptime(date_candidates[0].strip(), "%y/%m/%d").date()
                            if (date.today() - rev_dt).days <= 180:
                                arrows = " ".join(r[3:9])
                                # 営業益・経常益・最終益に↑があるか
                                up_cnt = arrows.count("↑")
                                down_cnt = arrows.count("↓")
                                if up_cnt >= 2 and down_cnt == 0:
                                    recent_upward_revision = True
                                    recent_downward_revision = False
                                elif down_cnt >= 2:
                                    recent_downward_revision = True
                                    recent_upward_revision = False
                        except Exception:
                            pass

        # 3. 累計四半期進捗率テーブル（「対通期 進捗率」または「対上期 進捗率」）
        if "進捗率" in hdr_str and "営業益" in hdr_str:
            is_full_year_prog = "対通期" in hdr_str
            progress_type = "対通期" if is_full_year_prog else "対上期"
            data_rows = []
            for r in rows[1:]:
                if not r:
                    continue
                if "前年同期比" in r[0]:
                    if len(r) >= 3:
                        latest_q_op_yoy_pct = _parse_num(r[2])
                    continue
                if re.search(r"\d{2}\.\d{2}-\d{2}", r[0]):
                    data_rows.append(r)

            if data_rows:
                latest_r = data_rows[-1]
                latest_q_period = latest_r[0]
                latest_cum_op = _parse_num(latest_r[2]) if len(latest_r) > 2 else None
                latest_cum_ord = _parse_num(latest_r[3]) if len(latest_r) > 3 else None
                prog_col_val = _parse_num(latest_r[6]) if len(latest_r) > 6 else None

                if is_full_year_prog and prog_col_val is not None:
                    current_progress_pct = prog_col_val
                    for prev_r in data_rows[:-1]:
                        pv = _parse_num(prev_r[6]) if len(prev_r) > 6 else None
                        if pv is not None and 0 < pv < 150:
                            historical_same_q_progress.append(pv)
                elif not is_full_year_prog:
                    # 「対上期 進捗率」テーブルの場合（主に1Q決算時）：
                    # 通期会社予想（経常益または営業益）に対して本物の対通期進捗率を算出！
                    if latest_cum_ord is not None and full_year_forecast_ord and full_year_forecast_ord > 0:
                        current_progress_pct = round((latest_cum_ord / full_year_forecast_ord) * 100.0, 1)
                        progress_type = "算出対通期(1Q)"
                    elif latest_cum_op is not None and full_year_forecast_op and full_year_forecast_op > 0:
                        current_progress_pct = round((latest_cum_op / full_year_forecast_op) * 100.0, 1)
                        progress_type = "算出対通期(1Q)"
                    elif prog_col_val is not None:
                        # 上期進捗率を2で割って対通期相当に換算
                        current_progress_pct = round(prog_col_val * 0.5, 1)
                        progress_type = "対上期換算"
                        for prev_r in data_rows[:-1]:
                            pv = _parse_num(prev_r[6]) if len(prev_r) > 6 else None
                            if pv is not None and 0 < pv < 200:
                                historical_same_q_progress.append(round(pv * 0.5, 1))

    # 過去同四半期平均進捗率と季節性補正済み乖離(pt)の算出
    quarter_num = 2
    if latest_q_period:
        # 例: "26.05-07" -> 3ヶ月間なら1Q、6ヶ月間なら2Q、9ヶ月間なら3Q
        m_span = re.search(r"(\d{2})\.(\d{2})-(\d{2})", latest_q_period)
        if m_span:
            m_start = int(m_span.group(2))
            m_end = int(m_span.group(3))
            months = ((m_end - m_start) % 12) + 1
            if months <= 3:
                quarter_num = 1
            elif months <= 6:
                quarter_num = 2
            elif months <= 9:
                quarter_num = 3
            else:
                quarter_num = 4

    standard_bench = {1: 25.0, 2: 50.0, 3: 75.0, 4: 100.0}.get(quarter_num, 50.0)
    avg_hist_progress = (
        round(sum(historical_same_q_progress) / len(historical_same_q_progress), 1)
        if historical_same_q_progress
        else standard_bench
    )

    progress_deviation: Optional[float] = None
    if current_progress_pct is not None:
        progress_deviation = round(current_progress_pct - avg_hist_progress, 1)

    result = {
        "code": code,
        "company_name": company_name,
        "fetched_at": datetime.now().isoformat(),
        "quarter_num": quarter_num,
        "quarter_label": f"{quarter_num}Q" if quarter_num in (1, 2, 3) else "本決算",
        "latest_q_period": latest_q_period,
        "progress_type": progress_type,
        "current_progress_pct": current_progress_pct,
        "avg_historical_progress_pct": avg_hist_progress,
        "historical_samples": len(historical_same_q_progress),
        "progress_deviation": progress_deviation,
        "latest_q_op_yoy_pct": latest_q_op_yoy_pct,
        "full_year_forecast_op": full_year_forecast_op,
        "full_year_forecast_ord": full_year_forecast_ord,
        "full_year_op_yoy_pct": full_year_op_yoy_pct,
        "full_year_rev_yoy_pct": full_year_rev_yoy_pct,
        "recent_upward_revision": recent_upward_revision,
        "recent_downward_revision": recent_downward_revision,
        "source": "KABUTAN_OFFICIAL_TABLE",
    }

    _save_finance_cache_entry(code, result)
    return result


def scan_recent_earnings_disclosures(
    max_pages: int = 8,
    lookback_days: int = 7,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    株探の決算速報ニュース (https://kabutan.jp/news/?b=k&page=1..N) を走査し、
    直近 `lookback_days` 日以内に発表された全銘柄の決算・業績修正サプライズを分類して返す。

    Returns:
        {
            "positive": { "7434": {"code": "7434", "date": "2026-11-27", "category": "修正", "headline": "...", "tags": [...]}, ... },
            "negative": { "7279": {"code": "7279", "date": "2026-11-27", "category": "修正", "headline": "...", "tags": [...]}, ... },
            "all_count": int
        }
    """
    if not force_refresh and os.path.exists(DISCLOSURE_CACHE_FILE):
        try:
            with open(DISCLOSURE_CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
            cached_at = datetime.fromisoformat(cached.get("cached_at", "2000-01-01"))
            if datetime.now() - cached_at < timedelta(minutes=DISCLOSURE_CACHE_TTL_MINUTES):
                return cached
        except Exception:
            pass

    cutoff_date = date.today() - timedelta(days=lookback_days)
    positive_map: Dict[str, Dict[str, Any]] = {}
    negative_map: Dict[str, Dict[str, Any]] = {}
    total_parsed = 0

    for page in range(1, max_pages + 1):
        url = f"https://kabutan.jp/news/?b=k&page={page}"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=10) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
        except Exception:
            break

        soup = BeautifulSoup(html, "html.parser")
        rows = soup.select("table.s_news_list tr")
        if not rows:
            break

        reached_older = False
        for tr in rows:
            time_el = tr.find("time")
            code_el = tr.find(attrs={"data-code": True})
            link_el = tr.find("a")
            if not time_el or not code_el or not link_el:
                continue

            dt_attr = time_el.get("datetime", "")
            pub_date_str = dt_attr[:10] if len(dt_attr) >= 10 else ""
            if not pub_date_str:
                continue
            try:
                pub_date = datetime.strptime(pub_date_str, "%Y-%m-%d").date()
            except ValueError:
                continue

            if pub_date < cutoff_date:
                reached_older = True
                continue

            code = str(code_el.get("data-code", "")).strip()
            if not re.match(r"^[0-9A-Z]{4}$", code):
                continue

            ctg_text = code_el.get_text(strip=True) or "決算"
            headline = link_el.get_text(" ", strip=True)
            total_parsed += 1

            pos_hits = [kw for kw in POSITIVE_KEYWORDS if kw in headline]
            neg_hits = [kw for kw in NEGATIVE_KEYWORDS if kw in headline]

            item = {
                "code": code,
                "date": pub_date_str,
                "days_since": (date.today() - pub_date).days,
                "category": ctg_text,
                "headline": headline,
                "pos_tags": pos_hits,
                "neg_tags": neg_hits,
            }

            # ネガティブワードが含まれる場合は安全最優先でネガティブ判定（「赤字縮小」を除く）
            if neg_hits and "赤字縮小" not in headline:
                if code not in negative_map:
                    negative_map[code] = item
            elif pos_hits:
                if code not in positive_map and code not in negative_map:
                    positive_map[code] = item

        if reached_older:
            break
        time.sleep(0.12)

    payload = {
        "cached_at": datetime.now().isoformat(),
        "lookback_days": lookback_days,
        "all_count": total_parsed,
        "positive": positive_map,
        "negative": negative_map,
    }

    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp_p = f"{DISCLOSURE_CACHE_FILE}.{threading.get_ident()}.tmp"
        with open(tmp_p, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_p, DISCLOSURE_CACHE_FILE)
    except Exception:
        pass

    return payload
