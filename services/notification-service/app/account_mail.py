"""The mails about an account: plain words, our look, no tracking (ADR-0032)."""

from email.message import EmailMessage
from email.utils import parseaddr
from html import escape

from app.core.settings import settings

# (subject, sentences, button label). Colours and type follow the website.
TEMPLATES: dict[str, tuple[str, tuple[str, ...], str | None]] = {
    "verify_email": (
        "Confirm your email address",
        (
            "Please confirm that this address is yours.",
            "The link works for 24 hours. If you did not create a Wildframe account, "
            "ignore this mail.",
        ),
        "Confirm address",
    ),
    "password_changed": (
        "Your password was changed",
        (
            "The password of your Wildframe account was just changed, and every device "
            "was signed out.",
            "If this was not you, reset your password now and contact us.",
        ),
        None,
    ),
}

_PAGE = """<!doctype html>
<html lang="en"><body style="margin:0;padding:32px 16px;background:#130c33;color:#ffffff;
font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;line-height:1.5">
<div style="max-width:480px;margin:0 auto">
<p style="font-size:20px;font-weight:700;margin:0 0 24px">Wildframe</p>
<h1 style="font-size:24px;margin:0 0 16px">{title}</h1>
{body}
</div></body></html>"""

_BUTTON = (
    '<p style="margin:24px 0"><a href="{link}" style="display:inline-block;padding:12px 20px;'
    'border-radius:6px;background:#ffffff;color:#0f0928;font-weight:600;text-decoration:none">'
    "{label}</a></p>\n"
    '<p style="font-size:13px;word-break:break-all">Or open this address:<br>{link}</p>'
)


def build(mail_id: str, template: str, to: str, link: str | None) -> EmailMessage:
    subject, sentences, label = TEMPLATES[template]
    if label and not link:
        raise ValueError("this mail needs a link")
    text = "\n\n".join(sentences)
    body = "".join(f"<p>{escape(sentence)}</p>\n" for sentence in sentences)
    if label and link:
        text += f"\n\n{label}: {link}"
        body += _BUTTON.format(link=escape(link, quote=True), label=escape(label))
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.SMTP_FROM
    message["To"] = to
    # Stable over retries, so a mail server can drop a second copy.
    domain = parseaddr(settings.SMTP_FROM)[1].rpartition("@")[2] or "wildframe.local"
    message["Message-ID"] = f"<{mail_id}@{domain}>"
    message.set_content(text + "\n")
    message.add_alternative(_PAGE.format(title=escape(subject), body=body), subtype="html")
    return message
