#!/usr/bin/env python3
"""SMTP 메일 발송 공용 모듈.

네이버(smtp.naver.com), Gmail(smtp.gmail.com), 사내 SMTP 모두 지원.
 - 포트 465 → SSL 직접 연결
 - 포트 587/25 → STARTTLS
필요 환경변수: SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, MAIL_TO
선택: SMTP_FROM(발신 주소), SMTP_FROM_NAME(발신자 표시명), SMTP_SSL=true(465 강제)
"""
from __future__ import annotations

import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate


def _recipients(to=None) -> list[str]:
    if to:
        return [x.strip() for x in to if x and x.strip()]
    return [x.strip() for x in os.getenv("MAIL_TO", "").split(",") if x.strip()]


def send_mail(subject: str, html: str, text: str = "", to=None,
              from_name: str = "한경컨센서스") -> None:
    host = os.getenv("SMTP_HOST", "").strip()
    if not host:
        raise RuntimeError("SMTP_HOST 가 설정되지 않았습니다.")
    to_list = _recipients(to)
    if not to_list:
        raise RuntimeError("수신자(MAIL_TO)가 없습니다.")

    ssl_flag = os.getenv("SMTP_SSL", "").lower() in ("1", "true", "yes", "on")
    port = int(os.getenv("SMTP_PORT") or (465 if ssl_flag else 587))
    user, pw = os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
    sender = os.getenv("SMTP_FROM") or user or to_list[0]
    name = os.getenv("SMTP_FROM_NAME") or from_name

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = formataddr((name, sender))
    msg["To"] = ", ".join(to_list)
    msg["Date"] = formatdate(localtime=True)
    if text:
        msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    smtp = (smtplib.SMTP_SSL(host, port, timeout=30) if port == 465
            else smtplib.SMTP(host, port, timeout=30))
    try:
        smtp.ehlo()
        if port not in (25, 465):
            smtp.starttls()
            smtp.ehlo()
        if user:
            smtp.login(user, pw)
        smtp.sendmail(sender, to_list, msg.as_string())
    finally:
        try:
            smtp.quit()
        except Exception:  # noqa: BLE001
            pass
