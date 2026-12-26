"""Production Redis holds the list of logged-out tokens: it must not evict them."""

import re
from pathlib import Path

MAIN_TF = (Path(__file__).parents[2] / "infrastructure/terraform/main.tf").read_text()


def test_redis_never_evicts():
    assert re.search(r'name\s*=\s*"maxmemory-policy"\s*\n\s*value\s*=\s*"noeviction"', MAIN_TF)


def test_redis_memory_raises_an_alarm_at_70_percent():
    alarm = MAIN_TF.split('resource "aws_cloudwatch_metric_alarm" "redis_memory"')[1]
    alarm = alarm.split("\nresource ")[0]

    assert re.search(r'metric_name\s*=\s*"DatabaseMemoryUsagePercentage"', alarm)
    assert re.search(r"threshold\s*=\s*70\b", alarm)
