"""HTML and text layout for alert emails.

Email apps ignore most stylesheets, so this uses tables and inline styles.
"""
import html
import re
from zoneinfo import ZoneInfo

from django.utils import timezone

NAVY, MUTED, LINE, RED = "#041531", "#5b6474", "#e2e6ee", "#a32d12"
SECTIONS = (
    ("urgent", "Closing within 7 days"),
    ("open", "Later deadlines"),
    ("none", "No deadline given"),
)


def _agency(name):
    """'A, DEPARTMENT OF.B.OFFICE' -> 'DEPARTMENT OF A' and 'OFFICE'."""
    parts = [p.strip() for p in re.split(r"\.(?=[A-Z0-9]{2})", name or "") if p.strip()]
    if not parts:
        return "Agency not listed", ""
    parts = [re.sub(r"^(.*), (DEPARTMENT OF(?: THE)?)$", r"\2 \1", p) for p in parts]
    return parts[0], parts[-1] if parts[-1] != parts[0] else ""


def _link(notice):
    # Treat source URLs as untrusted even though ingestion also validates them.
    link = notice.ui_link or ""
    if link.startswith("https://"):
        host = link.split("/", 3)[2].lower()
        if host == "sam.gov" or host.endswith(".sam.gov"):
            return link
    return "https://sam.gov/search/"


def _deadline(notice, tz):
    if notice.source_deadline_label:
        return notice.source_deadline_label
    if not notice.response_deadline:
        return "Not provided"
    local = timezone.localtime(notice.response_deadline, tz)
    return f"{local:%a} {local.day} {local:%b %Y, %H:%M %Z}"


def _card(match, tz):
    notice = match.notice
    e = html.escape
    left = match.soonest.time_left
    colour = RED if left["state"] == "urgent" else NAVY
    figure = "–" if left["state"] == "none" else left["figure"]
    top, office = _agency(notice.agency_name)
    number = notice.solicitation_number or "No solicitation number"
    link = _link(notice)
    earlier = (
        f'<div style="margin-top:6px;font-size:14px;color:{RED}"><strong>Another notice closes sooner:</strong> {e(_deadline(match.soonest, tz))}</div>'
        if match.soonest is not notice else ""
    )
    others = "".join(
        f'<div style="margin-top:6px;font-size:13px;color:{MUTED}">Also posted: '
        f'<a href="{e(_link(o.notice))}" style="color:{NAVY}">another notice</a>, '
        f'deadline {e(_deadline(o.notice, tz))}</div>'
        for o in getattr(match, "others", [])
    )
    return (
        f'<tr data-listing="1"><td width="58" valign="top" style="padding:16px 12px 16px 0;border-bottom:1px solid {LINE};text-align:center;color:{colour}">'
        f'<div style="font-size:26px;font-weight:700;line-height:1.1">{e(figure)}</div>'
        f'<div style="font-size:11px">{e(left["label"])}</div></td>'
        f'<td valign="top" style="padding:16px 0;border-bottom:1px solid {LINE}">'
        f'<a href="{e(link)}" style="font-size:16px;font-weight:700;line-height:1.35;color:{NAVY};text-decoration:none">{e(notice.title or "Untitled opportunity")}</a>'
        f'<div style="margin-top:6px;font-size:13px;color:{MUTED}">{e(top)}'
        f'{"<br>" + e(office) if office else ""}<br>{e(number)}</div>'
        f'<div style="margin-top:6px;font-size:14px;color:{colour}"><strong>Due:</strong> {e(_deadline(notice, tz))}</div>'
        f'{earlier}{others}'
        f'<div style="margin-top:10px"><a href="{e(link)}" style="display:inline-block;padding:8px 14px;border:1px solid {NAVY};border-radius:4px;font-size:13px;font-weight:700;color:{NAVY};text-decoration:none">View on SAM.gov</a></div>'
        f'</td></tr>'
    )


def _text(match, tz):
    notice = match.notice
    lines = [
        f"- {notice.title or 'Untitled opportunity'}",
        f"  {notice.agency_name or 'Agency not listed'} | {notice.solicitation_number or 'No solicitation number'}",
        f"  Deadline: {_deadline(notice, tz)}",
        f"  {_link(notice)}",
    ]
    lines += [
        f"  Also posted: {_link(o.notice)} (deadline {_deadline(o.notice, tz)})"
        for o in getattr(match, "others", [])
    ]
    return "\n".join(lines)


def build_rows(listings, tz: ZoneInfo, now):
    """Group listings by how soon they close, keeping their order within each."""
    cards, text = [], []
    for state, label in SECTIONS:
        group = [m for m in listings if m.soonest.time_left["state"] == state]
        if not group:
            continue
        colour = RED if state == "urgent" else NAVY
        cards.append(
            f'<tr><td colspan="2" style="padding:22px 0 6px;border-bottom:2px solid {colour};font-size:15px;font-weight:700;color:{colour}">{label}</td></tr>'
        )
        cards += [_card(m, tz) for m in group]
        text.append(label.upper())
        text += [_text(m, tz) for m in group]
    return "".join(cards), text


def render_email(heading, profile_name, summary, rows, more_html, unsubscribe_html):
    e = html.escape
    return (
        '<div style="background:#f3f5f9;padding:16px 8px;font-family:Arial,Helvetica,sans-serif">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;margin:0 auto;background:#ffffff">'
        f'<tr><td style="background:{NAVY};padding:18px 20px;color:#ffffff;font-size:22px;font-weight:700">Brassfern</td></tr>'
        f'<tr><td style="padding:20px 20px 24px;color:{NAVY}">'
        f'<div style="font-size:20px;font-weight:700">{e(profile_name)}</div>'
        f'<div style="margin-top:4px;font-size:14px;color:{MUTED}">{e(heading + " ") if heading else ""}{e(summary)}.</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows}</table>'
        f'{more_html}'
        f'<p style="font-size:13px;color:{MUTED}">Check each deadline on SAM.gov before you submit.</p>'
        f'{unsubscribe_html}</td></tr></table></div>'
    )
