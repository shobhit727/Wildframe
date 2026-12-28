"""A service that checks the Host header must accept the names used in the cluster.

Other services call it by its service name; probes and scrapes use the pod's
address. Refusing them keeps the pod from ever becoming ready.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_every_host_check_accepts_the_cluster_names():
    checked = []
    for main in sorted((ROOT / "services").glob("*/app/main.py")):
        source = main.read_text()
        if "TrustedHostMiddleware," not in source or 'allowed_hosts=["*"]' in source:
            continue
        checked.append(main.parts[-3])
        assert "*_cluster_hosts()" in source, main
    assert checked == ["auth-service", "user-service"]
