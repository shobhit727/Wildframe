"""Cost of signing one playback playlist (streaming's app/delivery.py, PR #1403).

    <venv python> benchmarks/playlist.py [checkout]     # default: this repository

Renders a two-hour film's variant playlist (6 s segments) with each signer and
reports CPU ms per playlist and per segment URL, median of 7. No network: the S3
object read is not included.
"""

import json
import os
import statistics
import sys
import time
from pathlib import Path

SEGMENTS = 1200


def main(checkout):
    service = Path(checkout) / "services" / "streaming-service"
    if not (service / "app" / "delivery.py").exists():
        print("no app/delivery.py in this checkout: nothing to measure")
        return
    sys.path[:0] = [str(service), str(Path(checkout) / "packages" / "sdk")]
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "bench")  # local presigning only
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "bench")
    from app import delivery
    from app.core.settings import settings
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    settings.CLOUDFRONT_PRIVATE_KEY = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()  # fmt: skip
    settings.CLOUDFRONT_KEY_PAIR_ID = "K-BENCH"
    settings.CLOUDFRONT_MEDIA_DOMAIN = "media.example.invalid"
    playlist = "#EXTM3U\n" + "".join(f"#EXTINF:6.0,\nseg_{i:05d}.ts\n" for i in range(SEGMENTS))
    out = {"segments": SEGMENTS}
    for signer in ("cloudfront", "s3"):
        settings.MEDIA_URL_SIGNER = signer
        expires = int(time.time()) + 3600
        delivery._rewrite(playlist, "films/x/720p", expires)  # warm the key and client caches
        times = []
        for _ in range(7):
            started = time.process_time()
            body = delivery._rewrite(playlist, "films/x/720p", expires)
            times.append((time.process_time() - started) * 1000)
        ms = statistics.median(times)
        out[signer] = {"cpu_ms_per_playlist": round(ms, 1), "cpu_ms_per_segment": round(ms / SEGMENTS, 3), "min": round(min(times), 1), "max": round(max(times), 1), "bytes": len(body)}  # fmt: skip
    out["load"] = os.getloadavg()[0]
    print(json.dumps(out, indent=1))
    if os.environ.get("BENCH_STATE"):
        Path(os.environ["BENCH_STATE"], "playlist.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1])
