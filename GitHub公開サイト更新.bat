@echo off
setlocal
chcp 65001 >nul
title GitHub Pages 公開サイト最新更新ツール

echo ==========================================================
echo   GitHub Pages 公開ダッシュボード 最新データ更新＆反映
echo ==========================================================
echo.

cd /d "%~dp0"

if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" (
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" tools\deploy_gh_pages.py
    goto end
)

py -3.10 tools\deploy_gh_pages.py
if %ERRORLEVEL% equ 0 goto end

python tools\deploy_gh_pages.py

:end
echo.
echo ==========================================================
echo   処理が完了しました。1分ほどで公開URLに反映されます。
echo ==========================================================
pause
