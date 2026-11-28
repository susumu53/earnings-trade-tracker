#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
実質ネットキャッシュ株 note記事 自動生成エンジン (note_net_cash_generator.py)

web/data/net_cash_stocks.json を読み込み（存在しない場合は自動スキャン）、
スマホでも読みやすいコラム＋2行カード形式（Markdownパイプ表ゼロ）の
note記事を reports/note/note_実質ネットキャッシュ株_YYYYMMDD.md に保存し、
Windowsクリップボードへ自動コピーする。
"""

import json
import os
import subprocess
import sys
from datetime import date
from typing import Any, Dict, List, Optional

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

WEB_JSON_PATH = os.path.join(BASE_DIR, "web", "data", "net_cash_stocks.json")
REPORTS_NOTE_DIR = os.path.join(BASE_DIR, "reports", "note")
DASHBOARD_URL = "https://susumu53.github.io/earnings-trade-tracker/"


def _fmt_num(val: Optional[float], suffix: str = "", decimals: int = 1, signed: bool = False) -> str:
    if val is None:
        return "--"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return "--"
    fmt = f"{{:{'+' if signed else ''},.{decimals}f}}"
    return fmt.format(f) + suffix


def _format_stock_card(idx: int, r: Dict[str, Any]) -> List[str]:
    """2行見やすいカード形式（パイプ表不使用）"""
    code = r["code"]
    name = r["name"]
    market = r.get("market", "")
    sector = r.get("sector", "")
    ratio = _fmt_num(r.get("net_cash_ratio"), "倍", 2)
    mcap = _fmt_num(r.get("market_cap_oku"), "億円", 1)
    nc = _fmt_num(r.get("net_cash_oku"), "億円", 1)
    excess = _fmt_num(r.get("excess_cash_oku"), "億円", 1, signed=True)
    cash = _fmt_num(r.get("total_cash_oku"), "億", 1)
    debt = _fmt_num(r.get("total_debt_oku"), "億", 1)
    pbr = _fmt_num(r.get("pbr"), "倍", 2)
    div = _fmt_num(r.get("dividend_yield_pct"), "%", 2)
    opm = _fmt_num(r.get("operating_margins_pct"), "%", 1, signed=True)
    cur_p = f"{int(round(r['current_price'])):,}円" if r.get("current_price") else "--"
    debt_tag = " ｜ 💎無借金" if r.get("is_debt_free") else ""

    return [
        f"{idx}. **[{code}] {name}**（{market}・{sector} ｜ 現値 {cur_p}）  ",
        (
            f"   💰 **NC倍率 {ratio}** ｜ 時価総額 {mcap} ➔ 実質NC **{nc}**（超過 {excess}｜現預金{cash}−負債{debt}）  "
        ),
        (
            f"   📊 PBR **{pbr}** ｜ 配当 **{div}** ｜ 営業利益率 {opm}{debt_tag}"
        ),
        "",
    ]


def _build_top_highlight(r: Dict[str, Any]) -> str:
    code = r["code"]
    name = r["name"]
    mcap = _fmt_num(r.get("market_cap_oku"), "億円", 1)
    nc = _fmt_num(r.get("net_cash_oku"), "億円", 1)
    excess = _fmt_num(r.get("excess_cash_oku"), "億円", 1)
    ratio = _fmt_num(r.get("net_cash_ratio"), "倍", 2)
    pbr = r.get("pbr")
    div = r.get("dividend_yield_pct") or 0.0
    opm = r.get("operating_margins_pct")
    roe = r.get("roe_pct")

    parts = [
        f"**[{code}] {name}** は時価総額 **{mcap}** に対して実質ネットキャッシュが **{nc}**（NC倍率 **{ratio}**）あり、"
        f"理論上は買収して借金を全額返済しても **{excess}** の現金が手元に残る計算です。"
    ]
    detail = []
    if pbr is not None:
        detail.append(f"PBRは {pbr:.2f}倍")
    if div >= 2.0:
        detail.append(f"配当利回りも {div:.2f}% を確保")
    if opm is not None:
        if opm >= 10.0:
            detail.append(f"本業の営業利益率も +{opm:.1f}% と高収益")
        elif opm > 0:
            detail.append(f"営業利益率は +{opm:.1f}% で黒字を維持")
        else:
            detail.append(f"営業利益率は {opm:.1f}% とやや軟調な一方、純利益（PERベース）およびROE {roe:.1f}% で黒字圏を保っています" if roe is not None else f"足元の営業利益率は {opm:.1f}% ですが経常・純利益面で黒字を確保しています")
    if r.get("is_debt_free"):
        detail.append("有利子負債ゼロの完全無借金経営")

    if detail:
        parts.append("、".join(detail) + "。")
    return "".join(parts)


def generate_net_cash_note_markdown(payload: Dict[str, Any], today: Optional[date] = None) -> str:
    today = today or date.today()
    today_str = today.strftime("%Y/%m/%d")
    s = payload.get("summary", {})
    stocks: List[Dict[str, Any]] = payload.get("stocks", [])

    total_tse = int(s.get("total_tse_ordinary", 0))
    excluded_fin = int(s.get("excluded_financial_count", 0))
    valid_eval = int(s.get("valid_evaluated_count", 0))
    matched_cnt = int(s.get("matched_net_cash_count", len(stocks)))
    pure_prof = [r for r in stocks if r.get("is_pure_net_cash") and r.get("is_profitable")]
    pure_prof.sort(key=lambda x: (-float(x.get("net_cash_ratio") or 0), -float(x.get("excess_cash_oku") or 0)))

    high_div_pure = sorted(
        [r for r in pure_prof if (r.get("dividend_yield_pct") or 0.0) >= 3.0],
        key=lambda x: (-float(x.get("dividend_yield_pct") or 0), -float(x.get("net_cash_ratio") or 0)),
    )
    deposit_warn = [r for r in stocks if not r.get("is_pure_net_cash")]
    deficit_stocks = [r for r in stocks if not r.get("is_profitable")]

    debt_free_cnt = int(s.get("debt_free_matched_count", 0))
    super_cnt = int(s.get("super_bargain_1_5x_count", 0))
    median_pbr = _fmt_num(s.get("median_pbr"), "倍", 2)
    gross_cnt = int(s.get("gross_cash_ge_mcap_count", 0))
    graham_cnt = int(s.get("graham_net_net_count", 0))
    data_updated = s.get("updated_at", today_str)
    top_sectors = s.get("top_sectors", [])[:5]
    sec_summary = "、".join(f"{it['sector']}（{it['count']}社）" for it in top_sectors)

    lines: List[str] = []
    # タイトル（1行目）
    lines.append(
        f"【東証全{total_tse:,}社調査】借金を全額返しても「時価総額以上の現金」が残る実質ネットキャッシュ株{matched_cnt}社＆厳選{len(pure_prof)}社まとめ"
    )
    lines.append("")
    lines.append(f"**執筆日**: **{today_str}** （全件スキャン基準日時: {data_updated}）")
    lines.append(f"**インタラクティブWeb検索＆チャート閲覧**: {DASHBOARD_URL} （「💰 実質ネットキャッシュ株」タブ）")
    lines.append("")
    lines.append("---")
    lines.append("")

    # 1. 全体像
    lines.append("## 📌 実質ネットキャッシュ株とは？ 東証全社スキャンで見えた全体像")
    lines.append("")
    lines.append(
        "日本株の中には、会社が保有する現金や換金性の高い有価証券から借金をすべて差し引いても、"
        "その金額が会社の市場価格（時価総額）を上回っている、いわば**「お財布の中身より安い値段で売られている会社」**が少数ながら存在します。"
    )
    lines.append("")
    lines.append(
        f"今回は、東証プライム・スタンダード・グロースに上場する全内国普通株式 **{total_tse:,}社** を対象に、"
        f"顧客預金や分別信託で現金が見かけ上大きく見える金融セクター（銀行・証券・保険・その他金融業など **{excluded_fin:,}社**）を除外した "
        f"**{valid_eval:,}社** の最新四半期バランスシートをすべて突合しました。"
        "抽出基準は、より実態に即した **`実質ネットキャッシュ ＝ (現預金＋短期有価証券) − 有利子負債 ≧ 時価総額`**（NC倍率 1.00倍以上）です。"
    )
    lines.append("")
    lines.append("> **📊 東証全上場企業スキャン結果サマリー**")
    lines.append(f"> - **実質ネットキャッシュ ≧ 時価総額（NC倍率1.00倍以上）**: **{matched_cnt} 社**")
    lines.append(f"> - **👑 うち「純粋自己資金（預り金・前受金ノイズ除外）× 営業黒字」厳選**: **{len(pure_prof)} 社**")
    lines.append(f"> - **💎 うち完全無借金企業（有利子負債ゼロ）**: **{debt_free_cnt} 社** ／ **🏆 NC倍率1.5倍以上**: **{super_cnt} 社**")
    lines.append(f"> - **該当{matched_cnt}社の中央値PBR**: **{median_pbr}**")
    lines.append(f"> - **（参考）負債控除前の単純「現預金≧時価総額」**: {gross_cnt} 社 ／ **グレアム流「流動資産−総負債≧時価総額」**: {graham_cnt} 社")
    lines.append("")
    if sec_summary:
        lines.append(
            f"業種別の分布を見ると、**{sec_summary}** などが上位を占めています。"
            "大規模な設備投資が不要で利益剰余金がキャッシュとして積み上がりやすいIT・サービス業と、"
            "堅実経営を続ける中小型の卸売・建設・製造業が中心です。"
        )
        lines.append("")
    lines.append("---")
    lines.append("")

    # 2. 見かけのネットキャッシュ株 2つの罠
    lines.append("## ⚠️ 初心者が必ずハマる「見かけのネットキャッシュ株」2つの罠")
    lines.append("")
    lines.append(
        f"今回のスキャンで抽出された **{matched_cnt}社** をそのままランキング上位から買い付けるのは危険です。"
        "スクリーニング結果を実務目線で精査すると、次の2種類の「見かけ上のキャッシュリッチ株」が紛れ込んでいることが分かります。"
    )
    lines.append("")
    lines.append(f"### 罠①：決済「預り金」や建設・契約「前受金」で現金が膨らむ企業（{len(deposit_warn)}社）")
    lines.append(
        "もっとも注意が必要なのが、借入金（有利子負債）ではないものの「将来顧客や取引先に支払う義務のあるお金」が"
        "現預金に含まれているケースです。たとえば決済代行会社の「加盟店への預り金」、証券・FXグループの顧客分別金、"
        "プラント建設や冠婚葬祭互助会の「前受金・契約負債」などがこれにあたります。"
    )
    lines.append("")
    lines.append(
        "こうした企業は有利子負債だけを引くとNC倍率が極めて高く見えますが、総負債も大きいため「PBRが1倍超」だったり、"
        "流動資産から総負債を引いたグレアム流純流動資産がマイナスになっていたりします。今回のデータでも以下が代表例です。"
    )
    lines.append("")
    for r in deposit_warn[:5]:
        gnn = _fmt_num(r.get("graham_net_net_oku"), "億円", 1)
        pbr_s = _fmt_num(r.get("pbr"), "倍", 2)
        lines.append(
            f"- **[{r['code']}] {r['name']}**（{r['sector']}）：NC倍率 **{r['net_cash_ratio']:.2f}倍** だが PBR {pbr_s} ／ 流動資産−総負債 {gnn}"
        )
    lines.append("")
    lines.append(
        "もちろん本業が好調な優良企業もありますが、「自由に株主還元へ回せる現金が時価総額以上ある」と誤認しないよう注意が必要です。"
    )
    lines.append("")
    lines.append(f"### 罠②：本業が赤字で現金を取り崩している企業（{len(deficit_stocks)}社）")
    lines.append(
        "今は時価総額以上の現金を持っていても、毎期赤字を垂れ流してキャッシュが減少している企業（いわゆるバリュートラップ）は、"
        "時間の経過とともに割安性が薄れていきます。"
    )
    lines.append("")
    lines.append(
        f"そこで本記事では、全{matched_cnt}社から「罠①（預り金・総負債過多）」と「罠②（赤字）」を自動で取り除いた "
        f"**『👑 純粋自己資金NC × 黒字』の厳選 {len(pure_prof)}社** を主軸にご紹介します。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # 3. TOP10
    top10 = pure_prof[:10]
    lines.append("## 👑 厳選①：純粋自己資金ネットキャッシュ倍率 トップ10（超割安キャッシュリッチ枠）")
    lines.append("")
    lines.append(
        "純資産の裏付け（PBR 1.05倍以下・総負債の過剰膨張なし）と黒字基調の両方を満たす全45社の中から、"
        "時価総額に対する実質ネットキャッシュ倍率が高い上位10社をランキング形式でまとめました。"
    )
    lines.append("")
    for idx, r in enumerate(top10, 1):
        lines.extend(_format_stock_card(idx, r))

    lines.append("### 🔎 上位5社の注目ポイント解説")
    lines.append("")
    for r in top10[:5]:
        lines.append(f"- {_build_top_highlight(r)}")
    lines.append("")
    lines.append("---")
    lines.append("")

    # 4. 高配当枠
    lines.append(f"## 🎁 厳選②：配当をもらいながら待つ！「純粋自己資金 × 黒字 × 配当3.0%以上」（全{len(high_div_pure)}社）")
    lines.append("")
    lines.append(
        "割安株投資の弱点は「市場に評価されるまで時間がかかることがある」点ですが、"
        "**配当利回り3%〜6%台の現金還元を受けながら待てる銘柄**を選べば、株価停滞中のインカムが強力な防波堤になります。"
        f"純粋キャッシュリッチ厳選45社のうち、配当利回り3.0%以上を満たす全 **{len(high_div_pure)}社** は以下のとおりです。"
    )
    lines.append("")
    for idx, r in enumerate(high_div_pure, 1):
        lines.extend(_format_stock_card(idx, r))

    lines.append(
        "中でも無借金かつ高配当の **[4644] イマジニア**・**[3668] コロプラ**・**[2385] 総医研ホールディングス** や、"
        "PBR 0.3倍台かつ高配当の **[7841] 遠藤製作所**・**[7297] カーメイト**・**[4839] ＷＯＷＯＷ**・**[7399] ナンシン** などは、"
        "東証の資本コスト・PBR1倍割れ是正要請による増配・自社株買いカタリストが働きやすいゾーンに位置しています。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # 5. 残りの純粋自己資金×黒字銘柄（45社完全網羅）
    shown_codes = {r["code"] for r in top10} | {r["code"] for r in high_div_pure}
    remaining_pure = [r for r in pure_prof if r["code"] not in shown_codes]
    if remaining_pure:
        lines.append(f"## 📋 その他の「純粋自己資金 × 黒字」ネットキャッシュ株（残り{len(remaining_pure)}社・全{len(pure_prof)}社完全網羅）")
        lines.append("")
        lines.append(
            "上記のトップ10および高配当3%以上リストに含まれないものの、同じく「預り金ノイズなし・黒字・実質ネットキャッシュ≧時価総額」を満たす残り全銘柄です。"
        )
        lines.append("")
        for idx, r in enumerate(remaining_pure, 1):
            lines.extend(_format_stock_card(idx, r))

    lines.append(
        f"> 🌐 **全{matched_cnt}社のリアルタイム検索・チャート確認・CSVダウンロードはこちら**  \n"
        f"> 今回ご紹介した45社に加えて「預り金確認枠（21社）」や「赤字企業（12社）」も含めた全{matched_cnt}社の詳細データは、"
        f"公開ダッシュボード（{DASHBOARD_URL}）の **「💰 実質ネットキャッシュ株」タブ** から確認できます。"
        "業種絞り込みや銘柄クリックでの6ヶ月日足チャート確認、ワンクリックCSV出力にも対応しています。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # 6. 実戦3ルール
    lines.append("## 💡 実質ネットキャッシュ株で失敗しないための実戦3ルール")
    lines.append("")
    lines.append(
        "1. **決算で現金が増えているか確認する**  \n"
        "   同じキャッシュリッチ株でも、毎年黒字で現金がさらに積み上がっている企業と、停滞している企業では数年後の株価に大きな差が出ます。Webサイトの銘柄分析画面や四半期決算で営業利益とキャッシュ推移を確認しましょう。"
    )
    lines.append(
        "2. **1銘柄に集中せず、複数銘柄・異業種へ分散する**  \n"
        "   中小型の割安株はきっかけ（自社株買い・増配・MBO・好決算など）が訪れるタイミングが銘柄によってまちまちです。資金を1社に一点集中させず、高配当枠や業種の異なる数社に分散させることで待ち時間のストレスとリスクを抑えられます。"
    )
    lines.append(
        "3. **「落ちるナイフ」ではなく日足チャートが下げ止まってから拾う**  \n"
        "   財務がどれだけ安全でも、業績悪化直後の急落トレンド中は短期資金の売りが出やすくなります。Webアプリの銘柄名クリックで開く日足チャートで、25日移動平均線や下値支持線で下げ止まりを確認してからエントリーするのが有効です。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # 免責事項
    lines.append("### ⚠️ 免責事項 (Disclaimer)")
    lines.append(
        "本記事は、東証上場企業の公開財務情報および市場データに基づくスクリーニング結果の共有と投資学習・情報整理を目的として作成したものであり、"
        "特定銘柄の売買推奨や投資助言・勧誘を目的としたものではありません。決算速報の反映タイムラグ、株式分割、特別配当・一時的な資金移動、"
        "また預り金や契約負債等の会計科目により実態の手元余剰資金は変動する場合があります。"
        "実際の投資判断および売買執行にあたっては、必ず有価証券報告書・決算短信等の一次情報をご確認のうえ、ご自身の責任と判断において行っていただきますようお願い申し上げます。"
    )
    lines.append("")

    return "\n".join(lines)


def copy_to_clipboard(text: str) -> None:
    if sys.platform == "win32":
        try:
            p = subprocess.Popen(["clip.exe"], stdin=subprocess.PIPE, close_fds=True)
            p.communicate(input=text.encode("cp932", errors="ignore"))
            print("📋 実質ネットキャッシュ株note記事をクリップボードに自動コピーしました！")
        except Exception as e:
            print(f"[クリップボードコピー失敗] {e}")


def run_net_cash_note_generation(open_file: bool = False) -> str:
    if os.path.exists(WEB_JSON_PATH):
        with open(WEB_JSON_PATH, "r", encoding="utf-8") as f:
            payload = json.load(f)
    else:
        from tools.net_cash_scanner import scan_all_tse_net_cash_stocks, export_net_cash_outputs
        payload = scan_all_tse_net_cash_stocks()
        export_net_cash_outputs(payload)

    today = date.today()
    md = generate_net_cash_note_markdown(payload, today=today)

    os.makedirs(REPORTS_NOTE_DIR, exist_ok=True)
    out_path = os.path.join(REPORTS_NOTE_DIR, f"note_実質ネットキャッシュ株_{today.strftime('%Y%m%d')}.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(md)

    print(f"📄 note記事を保存しました: {out_path}")
    copy_to_clipboard(md)

    if open_file and sys.platform == "win32":
        try:
            os.startfile(out_path)
        except Exception:
            pass

    return out_path


if __name__ == "__main__":
    run_net_cash_note_generation(open_file=False)
