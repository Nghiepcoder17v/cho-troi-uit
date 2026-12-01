import os
import smtplib
from email.message import EmailMessage
from typing import Protocol
from urllib.parse import quote


class EmailSender(Protocol):
    def send_verification_email(self, recipient: str, token: str, purpose: str) -> None:
        ...


class EmailDeliveryError(Exception):
    pass


class SmtpEmailSender:
    def __init__(self) -> None:
        self.host = os.getenv("SMTP_HOST", "").strip()
        try:
            self.port = int(os.getenv("SMTP_PORT", "587"))
        except ValueError:
            self.port = 0
        self.username = os.getenv("SMTP_USERNAME", "")
        self.password = os.getenv("SMTP_PASSWORD", "")
        self.sender = os.getenv("SMTP_FROM", "").strip()
        self.frontend_url = os.getenv("FRONTEND_BASE_URL", "").rstrip("/")

    def send_verification_email(self, recipient: str, token: str, purpose: str) -> None:
        if (
            not self.host
            or not self.sender
            or not self.frontend_url
            or not 1 <= self.port <= 65535
        ):
            raise EmailDeliveryError("Email delivery is not configured")

        link = f"{self.frontend_url}/verify-email?token={quote(token, safe='')}"
        if purpose == "change":
            subject = "Xác minh địa chỉ email mới - Chợ Trời UIT"
            intro = "Xác minh địa chỉ email mới của bạn bằng liên kết sau:"
        else:
            subject = "Xác minh email UIT - Chợ Trời UIT"
            intro = "Xác minh địa chỉ email UIT của bạn bằng liên kết sau:"

        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = self.sender
        message["To"] = recipient
        message.set_content(
            f"{intro}\n\n{link}\n\nLiên kết có hiệu lực trong thời gian giới hạn và chỉ dùng một lần."
        )

        try:
            with smtplib.SMTP(self.host, self.port, timeout=10) as smtp:
                smtp.starttls()
                if self.username:
                    smtp.login(self.username, self.password)
                smtp.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            raise EmailDeliveryError("Email delivery failed") from exc


def get_email_sender() -> EmailSender:
    return SmtpEmailSender()
