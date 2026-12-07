#!/usr/bin/env python3
"""한경컨센서스 주간 다이제스트 — 매주 1회 메일/파일로 발송.

monitor.py 의 수집·판정 로직을 재사용해 '투자의견 매수계열 + 목표주가 상향'만 표로 만든다.
사용:
  python3 weekly.py --days 7 --preview          # 최근 7일 HTML 생성(발송 없음)
  python3 weekly.py --days 7 --send             # SMTP 환경변수로 발송
  python3 weekly.py --week --send                # 이번 주 월~일
"""
from __future__ import annotations

import argparse, os, smtplib, sys
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate
from pathlib import Path

from monitor import (CONFIG_FILE, OUT_DIR, REPORTS_FILE, SEEN_FILE, classify,
                     collect, load_json, log, norm_opinion, save_json,
                     store_reports, _target, _uid, DEFAULT_CONFIG)

WEEKLY_STATE = Path(__file__).resolve().parent / "state" / "weekly.json"


def build_rows(start: date, end: date, cfg: dict) -> tuple[list[dict], int]:
    history = load_json(REPORTS_FILE, {})
    reports = collect(start, end, cfg)
    allowed = {norm_opinion(o) for o in cfg.get("opinions", DEFAULT_CONFIG["opinions"])}
    rows = []
    for rep in sorted(reports, key=lambda r: (r.get("date", ""), r.get("name", ""))):
        calc = classify(rep, history)
        if norm_opinion(rep.get("opinion", "")) not in allowed:
            continue
        if calc["direction"] != "UP":
            continue
        rows.append({"report": rep, "calc": calc})
    store_reports(history, reports)
    save_json(REPORTS_FILE, history)
    return rows, len(reports)


def esc(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def won(v) -> str:
    return f"{v:,}원" if isinstance(v, int) and v > 0 else "-"


def delta_text(delta, prev) -> str:
    """변동액 + 변동률 표기: ▲5,000 (+4.0%)"""
    if not delta:
        return "신규"
    txt = f"▲{delta:,}"
    if prev:
        txt += f" (+{delta / prev * 100:.1f}%)"
    return txt


def render_html(rows: list[dict], start: date, end: date, total: int) -> str:
    trs = []
    for r in rows:
        rep, calc = r["report"], r["calc"]
        link = (f"https://markets.hankyung.com/consensus/view/{rep['idx']}"
                if rep.get("idx") else "")
        name = esc(rep.get("name") or rep.get("code"))
        target = won(_target(rep))
        delta = delta_text(calc.get("delta"), calc.get("prev_target"))
        prev = won(calc.get("prev_target")) if calc.get("prev_target") else "-"
        trs.append(f"""
        <tr>
          <td style="padding:10px 8px;border-bottom:1px solid #eef1f5;color:#64748b;font-size:12px;white-space:nowrap">{esc(rep['date'])}</td>
          <td style="padding:10px 8px;border-bottom:1px solid #eef1f5;font-weight:600;color:#0f172a;font-size:13px">
            {'<a href="'+link+'" style="color:#0f172a;text-decoration:none">' if link else ''}{name}{'</a>' if link else ''}
            <span style="color:#94a3b8;font-weight:400;font-size:11px"> {esc(rep.get('code',''))}</span>
          </td>
          <td style="padding:10px 8px;border-bottom:1px solid #eef1f5;color:#475569;font-size:12px">{esc(rep['broker'])}</td>
          <td style="padding:10px 8px;border-bottom:1px solid #eef1f5;font-size:12px">
            <span style="background:#eef7ff;color:#0b62d0;border-radius:4px;padding:2px 7px;font-weight:600">{esc(norm_opinion(rep['opinion']))}</span>
          </td>
          <td style="padding:10px 8px;border-bottom:1px solid #eef1f5;text-align:right;font-weight:600;color:#0f172a;font-size:12px;white-space:nowrap">{target}</td>
          <td style="padding:10px 8px;border-bottom:1px solid #eef1f5;text-align:right;font-size:12px;white-space:nowrap">
            <span style="color:#d92d20;font-weight:600">{delta}</span>
            <div style="color:#94a3b8;font-size:11px">직전 {prev}</div>
          </td>
        </tr>""")

    body = "".join(trs) if trs else (
        '<tr><td colspan="6" style="padding:28px;text-align:center;color:#64748b;font-size:13px">'
        '이번 주에는 조건(매수·단기매수·강력매수 + 목표주가 상향)에 해당하는 리포트가 없습니다.</td></tr>')

    return f"""<!DOCTYPE html>
<html lang="ko"><body style="margin:0;padding:24px;background:#f6f8fb;font-family:-apple-system,'Malgun Gothic','Apple SD Gothic Neo',sans-serif">
<div style="max-width:760px;margin:0 auto;background:#fff;border:1px solid #e6ebf2;border-radius:12px;overflow:hidden">
  <div style="padding:22px 24px;border-bottom:1px solid #eef1f5">
    <div style="font-size:11px;letter-spacing:.08em;color:#0b62d0;font-weight:700">HANKYUNG CONSENSUS WEEKLY</div>
    <div style="font-size:20px;font-weight:700;color:#0f172a;margin-top:6px">목표주가 상향 리포트 주간 요약</div>
    <div style="font-size:13px;color:#64748b;margin-top:6px">{start:%Y.%m.%d} ~ {end:%Y.%m.%d} · 수집 {total}건 중 <b style="color:#0f172a">{len(rows)}건</b> 해당</div>
  </div>
  <table style="width:100%;border-collapse:collapse">
    <thead><tr style="background:#fafbfd">
      <th style="padding:9px 8px;text-align:left;font-size:11px;color:#94a3b8;font-weight:600">게시일</th>
      <th style="padding:9px 8px;text-align:left;font-size:11px;color:#94a3b8;font-weight:600">종목</th>
      <th style="padding:9px 8px;text-align:left;font-size:11px;color:#94a3b8;font-weight:600">증권사</th>
      <th style="padding:9px 8px;text-align:left;font-size:11px;color:#94a3b8;font-weight:600">투자의견</th>
      <th style="padding:9px 8px;text-align:right;font-size:11px;color:#94a3b8;font-weight:600">목표주가</th>
      <th style="padding:9px 8px;text-align:right;font-size:11px;color:#94a3b8;font-weight:600">변동</th>
    </tr></thead>
    <tbody>{body}</tbody>
  </table>
  <div style="padding:16px 24px;background:#fafbfd;border-top:1px solid #eef1f5;font-size:11px;color:#94a3b8;line-height:1.7">
    기준: 투자의견 매수·단기매수·강력매수 이면서 목표주가가 직전 대비 상향된 기업 리포트 (한경컨센서스).<br>
    종목명을 클릭하면 한경컨센서스 리포트 페이지로 이동합니다. 투자 판단의 참고자료이며 정보 지연·오류 가능성이 있습니다.<br>
    자동 발송 · {datetime.now():%Y-%m-%d %H:%M}
  </div>
</div></body></html>"""


def send_smtp(subject: str, html: str, text: str) -> bool:
    host = os.getenv("SMTP_HOST")
    to = [x.strip() for x in os.getenv("MAIL_TO", "").split(",") if x.strip()]
    if not host or not to:
        log("SMTP 환경변수(SMTP_HOST, MAIL_TO)가 없어 파일로만 저장합니다.")
        return False
    from mailer import send_mail
    send_mail(subject, html, text, to=to, from_name="한경컨센서스 주간리포트")
    log(f"메일 발송 완료 → {', '.join(to)}")
    return True


def render_text(rows: list[dict], start: date, end: date) -> str:
    lines = [f"한경컨센서스 주간 리포트 ({start:%Y-%m-%d} ~ {end:%Y-%m-%d})", ""]
    if not rows:
        lines.append("조건에 해당하는 리포트가 없습니다.")
    for r in rows:
        rep, calc = r["report"], r["calc"]
        dtxt = ""
        if calc.get("delta"):
            dtxt = f" (▲{calc['delta']:,}"
            if calc.get("prev_target"):
                dtxt += f" / +{calc['delta'] / calc['prev_target'] * 100:.1f}%"
            dtxt += ")"
        lines.append(f"{rep['date']} | {rep.get('name') or rep.get('code')}({rep.get('code','')}) | "
                     f"{rep['broker']} | {norm_opinion(rep['opinion'])} | {won(_target(rep))}{dtxt}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="한경컨센서스 주간 다이제스트")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--week", action="store_true", help="이번 주 월요일~오늘")
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--to-mail", default=os.getenv("MAIL_TO", ""))
    args = ap.parse_args()

    cfg = {**DEFAULT_CONFIG, **load_json(CONFIG_FILE, {})}
    today = date.today()
    if args.start and args.end:
        start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    elif args.week:
        start, end = today - timedelta(days=today.weekday()), today
    else:
        start, end = today - timedelta(days=args.days - 1), today

    log(f"주간 범위 {start} ~ {end}")
    rows, total = build_rows(start, end, cfg)
    log(f"수집 {total}건 / 조건 충족 {len(rows)}건")

    html = render_html(rows, start, end, total)
    text = render_text(rows, start, end)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"weekly-{end:%Y-%m-%d}.html"
    out.write_text(html, encoding="utf-8")
    log(f"저장: {out}")

    if args.send:
        subject = f"[한경컨센서스] 주간 목표주가 상향 {len(rows)}건 ({start:%m/%d}~{end:%m/%d})"
        if args.to_mail:
            os.environ["MAIL_TO"] = args.to_mail
        send_smtp(subject, html, text)
    if args.preview:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
