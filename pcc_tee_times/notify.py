"""Email notifications for booking status updates."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage


class EmailNotifier:
    """Sends status emails via Gmail SMTP, or just logs to stdout in test mode."""

    def __init__(self, address: str | None, password: str | None, enabled: bool) -> None:
        self.address = address
        self.enabled = enabled and bool(address) and bool(password)
        self._server: smtplib.SMTP | None = None
        if self.enabled:
            self._server = smtplib.SMTP("smtp.gmail.com", 587)
            self._server.ehlo()
            self._server.starttls()
            self._server.ehlo()
            self._server.login(address, password)

    def send(self, subject: str, message: str) -> None:
        if not self.enabled:
            print(f"[notify skipped, test mode] {subject}: {message}")
            return
        msg = EmailMessage()
        msg["From"] = self.address
        msg["To"] = self.address
        msg["Subject"] = subject
        msg.set_content(message)
        self._server.send_message(msg)

    def close(self) -> None:
        if self._server is not None:
            self._server.quit()
            self._server = None
