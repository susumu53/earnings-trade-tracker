@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   💰 東証全銘柄「実質ネットキャッシュ株（現金≧時価総額）」
echo      最新フルスキャン ＆ Excel出力 ＆ GitHub公開サイト更新
echo ============================================================
echo.
py -3.10 tools\net_cash_scanner.py --refresh --deploy
echo.
echo 完了しました！Excelファイルは reports\net_cash_stocks_all.xlsx に保存されています。
pause
