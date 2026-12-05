#!/usr/bin/env python3
"""한경컨센서스 알리미 — 투자의견 '매수/단기매수/강력매수' + 목표주가 '상향' 리포트 감지.

데이터:
  1) 구 한경컨센서스 목록(consensus.hankyung.com/analysis/list): 날짜범위·페이지 수집, 투자의견/적정가격/증권사 제공
  2) 신 한경마켓(markets.hankyung.com SSR __NUXT__): 오늘의 리포트 보강(목표가 변동액 직접 제공)
알림: 텔레그램 / 이메일(SMTP) / 슬랙·디스코드 웹훅 / Markdown 파일
"""
from __future__ import annotations

import argparse, hashlib, json, os, re, smtplib, subprocess, sys, time
import urllib.parse, urllib.request
from datetime import date, datetime, timedelta
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE_DIR, OUT_DIR = ROOT / "state", ROOT / "out"
REPORTS_FILE, SEEN_FILE = STATE_DIR / "reports.json", STATE_DIR / "seen.json"
CONFIG_FILE = ROOT / "config.json"

LEGACY_LIST = "http://consensus.hankyung.com/analysis/list"
NEW_HOME = "https://markets.hankyung.com/consensus"
VIEW_URL = "https://markets.hankyung.com/consensus/view/{idx}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

DEFAULT_CONFIG = {
    "opinions": ["매수", "단기매수", "강력매수"],
    "only_target_up": True,
    "include_new_coverage": False,
    "market": "CO",
    "lookback_days": 1,
}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------- HTTP
def http_get(url: str, timeout: int = 25, retries: int = 3) -> str:
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            for enc in ("utf-8", "euc-kr"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET 실패: {url} ({last})")


# ---------------------------------------------------------------- parsing
def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment)).strip()


def parse_legacy(html: str) -> list[dict]:
    """구 한경컨센서스 목록 테이블 파싱."""
    start, end = html.find("<tbody>"), html.find("</tbody>")
    if start < 0 or end < 0:
        return []
    rows: list[dict] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html[start:end], re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if len(tds) < 6:
            continue
        day = _text(tds[0])
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
            continue
        anchor = re.search(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', tds[1], re.S)
        if not anchor:
            continue
        href, title = anchor.group(1), _text(anchor.group(2))
        idx_m = re.search(r"report_idx=(\d+)", href)
        price_raw = _text(tds[2]).replace(",", "")
        target = int(price_raw) if price_raw.isdigit() and int(price_raw) > 0 else None
        code_m = re.search(r"business_code=([0-9A-Z]{5,7})", tr) or re.search(
            r"\(([0-9A-Z]{5,7})\)", title)
        code = code_m.group(1) if code_m else ""
        name = ""
        nm = re.match(r"^(.+?)\s*\(([0-9A-Z]{5,7})\)", title)
        if nm:
            name = nm.group(1).strip()
        rows.append({
            "date": day, "code": code, "name": name, "title": title,
            "broker": _text(tds[5]), "analyst": _text(tds[4]),
            "opinion": _text(tds[3]), "target": target, "change": None,
            "idx": idx_m.group(1) if idx_m else "", "source": "legacy",
        })
    return rows


def fetch_legacy(start: date, end: date, market: str = "CO", max_pages: int = 30) -> list[dict]:
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        url = (f"{LEGACY_LIST}?sdate={start:%Y-%m-%d}&edate={end:%Y-%m-%d}"
               f"&report_type={market}&pagenum=100&now_page={page}")
        rows = parse_legacy(http_get(url))
        if not rows:
            break
        fresh = [r for r in rows if _uid(r) not in {_uid(x) for x in out}]
        if not fresh:
            break
        out.extend(fresh)
        log(f"  legacy {start}~{end} p{page}: +{len(fresh)} (누계 {len(out)})")
        if len(rows) < 100:
            break
    return out


def fetch_new_site() -> list[dict]:
    """신 한경마켓 SSR 데이터(오늘의 리포트/주간 톱) 보강."""
    parser = ROOT / "parse_nuxt.js"
    if not parser.exists():
        return []
    try:
        import tempfile
        html = http_get(NEW_HOME, timeout=25)
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as fh:
            fh.write(html)
            tmp = fh.name
        raw = subprocess.run(["node", str(parser), tmp], capture_output=True,
                             text=True, timeout=90).stdout.strip()
        os.unlink(tmp)
        items = json.loads(raw or "[]")
    except Exception as exc:  # noqa: BLE001
        log(f"  (신규 사이트 보강 건너뜀: {exc})")
        return []

    out = []
    for it in items:
        def num(v):
            try:
                n = int(str(v).replace(",", ""))
                return n if n > 0 else None
            except (TypeError, ValueError):
                return None
        target, old_target = num(it.get("target")), num(it.get("old_target"))
        # 목표가 변동액은 직전 목표가가 있을 때만 신뢰한다 (사이트 값이 목표가와 같은 오류가 있음)
        change = (target - old_target) if (target and old_target) else None
        out.append({
            "date": it.get("date"), "code": (it.get("code") or "").strip(),
            "name": it.get("name") or "", "title": (it.get("title") or "").strip(),
            "broker": it.get("broker") or "", "analyst": it.get("analyst") or "",
            "opinion": it.get("opinion") or "", "target": target,
            "old_target": old_target, "change": change,
            "idx": str(it.get("idx") or ""), "source": "markets",
        })
    return out


# ---------------------------------------------------------------- model
OPINION_ALIASES = {
    "매수": "매수", "buy": "매수",
    "강력매수": "강력매수", "strongbuy": "강력매수", "적극매수": "강력매수", "적극매수(강력매수)": "강력매수",
    "단기매수": "단기매수", "tradingbuy": "단기매수", "단기매수(트레이딩)": "단기매수",
}


def norm_opinion(raw: str) -> str:
    key = re.sub(r"[\s·\.\-_/()]", "", (raw or "")).lower()
    return OPINION_ALIASES.get(key, (raw or "").strip())


def _uid(rep: dict) -> str:
    digest = hashlib.md5((rep.get("title") or "").encode("utf-8")).hexdigest()[:8]
    return f"{rep.get('date')}|{rep.get('code') or rep.get('name')}|{rep.get('broker')}|{digest}"


def _target(rep: dict):
    return rep.get("target") if isinstance(rep.get("target"), int) else None


def previous_report(rep: dict, history: dict) -> dict | None:
    best = None
    for other in history.values():
        if other.get("code") != rep.get("code") or not rep.get("code"):
            continue
        if other.get("broker") != rep.get("broker"):
            continue
        if other.get("date", "") >= rep.get("date", ""):
            continue
        if _target(other) is None:
            continue
        if best is None or other["date"] > best["date"]:
            best = other
    return best


def classify(rep: dict, history: dict) -> dict:
    """목표주가 방향 판정: UP / FLAT / DOWN / NEW(비교대상 없음)."""
    change = rep.get("change")
    old_target = rep.get("old_target") or None
    prev = previous_report(rep, history)
    prev_target = _target(prev) if prev else None
    prev_date = prev["date"] if prev else None
    target = _target(rep)

    if old_target and target:                 # 신규 사이트가 직전 목표가를 직접 제공
        delta = target - old_target
        prev_target = old_target
    elif change is not None:
        delta = change
    elif prev_target and target:              # 이력(같은 증권사·같은 종목)과 비교
        delta = target - prev_target
    else:
        return {"direction": "NEW", "delta": None, "prev_target": None, "prev_date": None}

    direction = "UP" if delta > 0 else ("DOWN" if delta < 0 else "FLAT")
    return {"direction": direction, "delta": delta,
            "prev_target": prev_target, "prev_date": prev_date}


# ---------------------------------------------------------------- state
def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def store_reports(history: dict, reports: list[dict]) -> int:
    added = 0
    for rep in reports:
        if not rep.get("date"):
            continue
        uid = _uid(rep)
        old = history.get(uid)
        if old is None:
            history[uid] = rep
            added += 1
        elif rep.get("change") is not None and old.get("change") is None:
            history[uid] = {**old, "change": rep["change"], "source": rep.get("source")}
    return added


# ---------------------------------------------------------------- rendering
def fmt_price(v) -> str:
    return f"{v:,}원" if isinstance(v, int) and v > 0 else "-"


def render_markdown(signals: list[dict], day: date) -> str:
    lines = [f"# 한경컨센서스 알림 — {day:%Y-%m-%d}", ""]
    if not signals:
        lines.append("조건에 해당하는 리포트가 없습니다.")
        return "\n".join(lines) + "\n"
    lines += [f"**총 {len(signals)}건** · 투자의견 매수/단기매수/강력매수 + 목표주가 상향", ""]
    for s in signals:
        r, c = s["report"], s["calc"]
        lines.append(f"### {r['name'] or r['code']} ({r['code']}) — {r['broker']}")
        lines.append(f"- 투자의견: **{norm_opinion(r['opinion'])}**")
        tgt = fmt_price(_target(r))
        if c["delta"]:
            lines.append(f"- 목표주가: **{tgt}** (▲{c['delta']:,}원, 직전 {fmt_price(c['prev_target'])})")
        else:
            lines.append(f"- 목표주가: **{tgt}**")
        lines.append(f"- 리포트: {r['title']}")
        if r.get("analyst"):
            lines.append(f"- 애널리스트: {r['analyst']}")
        lines.append(f"- 게시일: {r['date']}")
        if r.get("idx"):
            lines.append(f"- 링크: {VIEW_URL.format(idx=r['idx'])}")
        lines.append("")
    return "\n".join(lines)


def render_telegram(signals: list[dict], day: date) -> str:
    def esc(s):
        return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    head = f"📈 <b>한경컨센서스 알림</b> ({day:%m/%d}) — {len(signals)}건\n\n"
    body = []
    for s in signals:
        r, c = s["report"], s["calc"]
        body.append(
            f"• <b>{esc(r['name'] or r['code'])}</b> ({esc(r['code'])}) · {esc(norm_opinion(r['opinion']))}\n"
            f"  목표가 {esc(fmt_price(_target(r)))}"
            + (f" (▲{c['delta']:,})" if c["delta"] else "") + "\n"
            f"  {esc(r['broker'])} · {esc(r['date'])}\n"
            + (f"  <a href=\"{VIEW_URL.format(idx=r['idx'])}\">리포트 보기</a>\n" if r.get("idx") else "")
        )
    return head + "\n".join(body)


# ---------------------------------------------------------------- notify
def notify_telegram(text: str) -> bool:
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    data = urllib.parse.urlencode({
        "chat_id": chat, "text": text[:4000], "parse_mode": "HTML",
        "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=30) as resp:
        ok = resp.status == 200
    log(f"  텔레그램 전송 {'성공' if ok else '실패'}")
    return ok


def notify_email(subject: str, markdown: str) -> bool:
    host = os.getenv("SMTP_HOST")
    to = [x.strip() for x in os.getenv("MAIL_TO", "").split(",") if x.strip()]
    if not host or not to:
        return False
    html = ("<pre style='font:14px/1.6 -apple-system,Malgun Gothic,sans-serif;white-space:pre-wrap'>"
            + markdown.replace("&", "&amp;").replace("<", "&lt;") + "</pre>")
    from mailer import send_mail
    send_mail(subject, html, markdown, to=to, from_name="한경컨센서스 알리미")
    log(f"  이메일 전송 성공 → {', '.join(to)}")
    return True


def notify_webhook(url: str, text: str, kind: str) -> bool:
    payload = {"text": text} if kind == "slack" else {"content": text[:1900]}
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        ok = resp.status in (200, 204)
    log(f"  {kind} 웹훅 전송 {'성공' if ok else '실패'}")
    return ok


def dispatch(signals: list[dict], day: date, markdown: str) -> None:
    slack, discord = os.getenv("SLACK_WEBHOOK_URL"), os.getenv("DISCORD_WEBHOOK_URL")
    try:
        notify_telegram(render_telegram(signals, day))
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 텔레그램 오류: {exc}")
    try:
        notify_email(f"[한경컨센서스] 목표주가 상향 {len(signals)}건 ({day:%m/%d})", markdown)
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 이메일 오류: {exc}")
    if slack:
        try:
            notify_webhook(slack, render_telegram(signals, day), "slack")
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 슬랙 오류: {exc}")
    if discord:
        try:
            notify_webhook(discord, render_telegram(signals, day), "discord")
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 디스코드 오류: {exc}")


# ---------------------------------------------------------------- main
def month_ranges(start: date, end: date):
    cur = start
    while cur <= end:
        nxt = (cur.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        yield cur, min(nxt, end)
        cur = min(nxt, end) + timedelta(days=1)


def collect(start: date, end: date, cfg: dict, with_new_site: bool = True) -> list[dict]:
    reports: list[dict] = []
    for s, e in month_ranges(start, end):
        reports.extend(fetch_legacy(s, e, cfg.get("market", "CO")))
    if with_new_site:
        extra = fetch_new_site()
        if extra:
            log(f"  신규 사이트 {len(extra)}건 보강")
            reports.extend(extra)
    # 중복 제거(신규 사이트 우선: 목표가 변동액 보유)
    merged: dict[str, dict] = {}
    for rep in sorted(reports, key=lambda r: 0 if r.get("change") is not None else 1):
        merged.setdefault(_uid(rep), rep)
    return list(merged.values())


def main() -> int:
    ap = argparse.ArgumentParser(description="한경컨센서스 목표주가 상향 알리미")
    ap.add_argument("--date", help="기준일 (YYYY-MM-DD, 기본: 오늘)")
    ap.add_argument("--days", type=int, default=None, help="최근 N일 범위")
    ap.add_argument("--from", dest="start", help="시작일")
    ap.add_argument("--to", dest="end", help="종료일")
    ap.add_argument("--seed-months", type=int, default=0, help="과거 N개월 이력 시드")
    ap.add_argument("--preview", action="store_true", help="알림 전송·읽음 처리 없이 출력만")
    ap.add_argument("--no-notify", action="store_true", help="채널 알림 전송 생략(파일만)")
    ap.add_argument("--no-new-site", action="store_true", help="신규 사이트 보강 생략")
    args = ap.parse_args()

    cfg = {**DEFAULT_CONFIG, **load_json(CONFIG_FILE, {})}
    today = date.today()
    if args.date:
        today = date.fromisoformat(args.date)
    if args.start and args.end:
        start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    else:
        span = args.days or cfg.get("lookback_days", 1)
        start, end = today - timedelta(days=span - 1), today

    history = load_json(REPORTS_FILE, {})
    seen = set(load_json(SEEN_FILE, []))
    log(f"기준 {start} ~ {end} (이력 {len(history)}건)")

    # 1) 이력 시드
    if args.seed_months:
        seed_start = today - timedelta(days=30 * args.seed_months)
        log(f"시드 수집 {seed_start} ~ {today - timedelta(days=1)}")
        seeded = collect(seed_start, today - timedelta(days=1), cfg, with_new_site=False)
        added = store_reports(history, seeded)
        save_json(REPORTS_FILE, history)
        log(f"시드 완료: {added}건 추가")

    # 2) 대상 기간 수집
    reports = collect(start, end, cfg, with_new_site=not args.no_new_site)
    log(f"수집 {len(reports)}건")

    # 3) 방향 판정 (비교는 과거 이력만 사용)
    allowed = {norm_opinion(o) for o in cfg.get("opinions", DEFAULT_CONFIG["opinions"])}
    signals, new_cov = [], []
    for rep in sorted(reports, key=lambda r: r.get("date", "")):
        calc = classify(rep, history)
        norm = norm_opinion(rep.get("opinion", ""))
        if norm not in allowed:
            continue
        if calc["direction"] == "UP":
            signals.append({"report": rep, "calc": calc})
        elif calc["direction"] == "NEW" and cfg.get("include_new_coverage"):
            new_cov.append({"report": rep, "calc": calc})

    store_reports(history, reports)
    save_json(REPORTS_FILE, history)

    fresh = [s for s in signals if _uid(s["report"]) not in seen]
    log(f"조건 충족 {len(signals)}건 / 미알림 {len(fresh)}건")

    markdown = render_markdown(fresh or signals, end)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"alert-{end:%Y-%m-%d}.md").write_text(markdown, encoding="utf-8")
    save_json(OUT_DIR / "latest.json", {"generated": datetime.now().isoformat(timespec="seconds"),
                                        "signals": [{"report": s["report"], "calc": s["calc"]} for s in fresh]})

    print("\n" + markdown)
    if fresh and not args.preview and not args.no_notify:
        dispatch(fresh, end, markdown)
    if fresh and not args.preview:
        save_json(SEEN_FILE, sorted(seen | {_uid(s["report"]) for s in fresh}))
    return 1 if fresh else 0


if __name__ == "__main__":
    sys.exit(main())
