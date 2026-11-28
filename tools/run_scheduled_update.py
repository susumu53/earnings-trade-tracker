#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
バックグラウンド定時自動更新ランナー (run_scheduled_update.py)

Windowsタスクスケジューラ (pythonw.exe) から平日朝夕に自動起動され、
1. 決算注目銘柄・自動実績検証データ (dashboard_data.json / tse_master.json) の更新
2. 東証全銘柄・実質ネットキャッシュ株 (net_cash_stocks.json / CSV / Excel) の再スキャン
3. GitHub Pages (origin/gh-pages) へのサイレント自動デプロイ
を実行し、結果を data/auto_update.log に記録する。
"""

import argparse
import os
import sys
import traceback
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

LOG_PATH = os.path.join(BASE_DIR, "data", "auto_update.log")
MAX_LOG_BYTES = 512 * 1024
KEEP_LOG_BYTES = 200 * 1024


def _trim_log_if_needed(log_path: str) -> None:
    """ログファイルが 512 KB を超えたら末尾 200 KB のみを保持して肥大化を防ぐ"""
    if not os.path.exists(log_path):
        return
    try:
        size = os.path.getsize(log_path)
        if size <= MAX_LOG_BYTES:
            return
        with open(log_path, "rb") as f:
            f.seek(max(0, size - KEEP_LOG_BYTES))
            tail = f.read()
        # UTF-8 境界が途中で切れた場合は最初の改行以降を残す
        nl = tail.find(b"\n")
        if nl != -1:
            tail = tail[nl + 1:]
        with open(log_path, "wb") as f:
            f.write(tail)
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="GitHub Pages 定時自動更新ランナー")
    parser.add_argument("--skip-export", action="store_true", help="決算ダッシュボード再エクスポートをスキップ")
    parser.add_argument("--no-net-cash", action="store_true", help="実質ネットキャッシュ株スキャンをスキップ")
    args = parser.parse_args()

    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    _trim_log_if_needed(LOG_PATH)

    orig_stdout, orig_stderr = sys.stdout, sys.stderr
    exit_code = 0

    with open(LOG_PATH, "a", encoding="utf-8", buffering=1) as log_f:
        sys.stdout = log_f
        sys.stderr = log_f
        try:
            ts_start = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"\n=== Scheduled Auto-Update Started: {ts_start} ===")
            print(f"Flags: skip_export={args.skip_export}, refresh_net_cash={not args.no_net_cash}")

            from tools.deploy_gh_pages import deploy_to_gh_pages
            deploy_to_gh_pages(
                skip_export=args.skip_export,
                refresh_net_cash=(not args.no_net_cash),
            )

            ts_end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"=== Completed OK: {ts_end} ===")
        except Exception:
            traceback.print_exc()
            ts_err = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"=== Failed: {ts_err} ===")
            exit_code = 1
        finally:
            log_f.flush()
            sys.stdout = orig_stdout
            sys.stderr = orig_stderr

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
