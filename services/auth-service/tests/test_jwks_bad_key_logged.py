"""An unreadable signing key must be visible in the log, without the key."""

import logging

from app.security import jwks


def test_unreadable_private_key_is_logged_without_its_content(monkeypatch, caplog) -> None:
    monkeypatch.setattr(jwks, "_cached_private_pem", None)
    monkeypatch.setattr(jwks, "_cached_public_pem", None)
    monkeypatch.setattr(jwks.settings, "JWT_PRIVATE_KEY", "not-a-key", raising=False)

    with caplog.at_level(logging.WARNING, logger=jwks.__name__):
        jwks._get_private_pem()

    assert "Could not load the configured private key" in caplog.text
    assert "not-a-key" not in caplog.text
