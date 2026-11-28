#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GitHub Pages (gh-pagesブランチ) ワンクリック自動更新＆デプロイスクリプト
1. export_dashboard.py を実行して最新データ・チャート・自動検証結果を生成
2. 一時worktree経由で ./web を gh-pages ブランチへコミット＆Push
"""

import glob
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

from tools.export_dashboard import export_dashboard_data


def resolve_git_exe() -> str:
    found = shutil.which("git")
    if found:
        return found
    candidates = [
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files\Git\bin\git.exe",
        r"C:\Program Files (x86)\Git\cmd\git.exe",
    ]
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        candidates.append(os.path.join(local_app, "Programs", "Git", "cmd", "git.exe"))
        candidates.extend(sorted(glob.glob(os.path.join(local_app, "GitHubDesktop", "app-*", "resources", "app", "git", "cmd", "git.exe")), reverse=True))
    for c in candidates:
        if os.path.exists(c):
            return c
    return "git"


GIT_EXE = resolve_git_exe()
_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def run_git(args, cwd=BASE_DIR):
    res = subprocess.run(
        [GIT_EXE] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_SUBPROCESS_FLAGS,
    )
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed:\n{res.stderr}")
    return res.stdout.strip()


def deploy_to_gh_pages(skip_export: bool = False, refresh_net_cash: bool = False):
    if not skip_export:
        export_dashboard_data()

    net_cash_json = os.path.join(BASE_DIR, "web", "data", "net_cash_stocks.json")
    if refresh_net_cash or not os.path.exists(net_cash_json):
        from tools.net_cash_scanner import scan_all_tse_net_cash_stocks, export_net_cash_outputs
        nc_res = scan_all_tse_net_cash_stocks(force_refresh=refresh_net_cash)
        export_net_cash_outputs(nc_res)

    web_dir = os.path.join(BASE_DIR, "web")
    wt_dir = os.path.join(tempfile.gettempdir(), "ett_gh_pages_deploy")
    if os.path.exists(wt_dir):
        subprocess.run(
            [GIT_EXE, "worktree", "remove", "--force", wt_dir],
            cwd=BASE_DIR,
            capture_output=True,
            creationflags=_SUBPROCESS_FLAGS,
        )
        shutil.rmtree(wt_dir, ignore_errors=True)

    print("\n🚀 GitHub Pages (gh-pagesブランチ) へデプロイ中...")
    run_git(["fetch", "origin", "gh-pages"])
    run_git(["branch", "-f", "gh-pages", "origin/gh-pages"])
    run_git(["worktree", "add", wt_dir, "gh-pages"])

    try:
        for item in os.listdir(web_dir):
            src = os.path.join(web_dir, item)
            dst = os.path.join(wt_dir, item)
            if os.path.isdir(src):
                if os.path.exists(dst):
                    shutil.rmtree(dst)
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)

        run_git(["add", "-A"], cwd=wt_dir)
        status = run_git(["status", "--porcelain"], cwd=wt_dir)
        if not status:
            print("ℹ️ 変更差分はありません（すでに最新です）。")
            return

        ts = datetime.now().strftime("%Y-%m-%d %H:%M")
        run_git(["commit", "-m", f"chore(pages): update dashboard data ({ts})"], cwd=wt_dir)
        run_git(["push", "origin", "gh-pages"], cwd=wt_dir)
        print("✅ GitHub Pages の更新が完了しました！")
        print("   URL: https://susumu53.github.io/earnings-trade-tracker/")
    finally:
        subprocess.run(
            [GIT_EXE, "worktree", "remove", "--force", wt_dir],
            cwd=BASE_DIR,
            capture_output=True,
            creationflags=_SUBPROCESS_FLAGS,
        )
        shutil.rmtree(wt_dir, ignore_errors=True)


if __name__ == "__main__":
    deploy_to_gh_pages(
        skip_export=("--skip-export" in sys.argv),
        refresh_net_cash=("--refresh-net-cash" in sys.argv),
    )
