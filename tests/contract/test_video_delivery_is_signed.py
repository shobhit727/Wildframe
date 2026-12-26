"""Production video delivery cannot be created without URL signing."""

from __future__ import annotations

from pathlib import Path

TERRAFORM = Path(__file__).resolve().parents[2] / "infrastructure" / "terraform"


def _videos_distribution() -> str:
    main = (TERRAFORM / "main.tf").read_text()
    start = main.index('resource "aws_cloudfront_distribution" "videos"')
    return main[start : main.index("\nresource ", start + 1)]


def test_production_needs_the_signing_key_and_the_web_origins():
    block = _videos_distribution()
    assert "precondition" in block
    condition = block[block.index("precondition") :]
    condition = condition[: condition.index("error_message")]
    assert 'var.environment != "production"' in condition
    assert 'var.playback_public_key_pem != ""' in condition
    assert "length(var.playback_web_origins) > 0" in condition
