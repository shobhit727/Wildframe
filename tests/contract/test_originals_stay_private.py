"""An uploaded original is never handed to a viewer.

The virus scan cannot look inside everything a video file can carry (see
docs/adr/0018-upload-to-ready.md), and only the re-encoded picture and sound are
safe to give out. So the uploads bucket has no way out to a viewer.
"""

import ast
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
TERRAFORM = REPO / "infrastructure" / "terraform"
VALUES = yaml.safe_load((REPO / "infrastructure/helm/wildframe/values.yaml").read_text("utf-8"))
UPLOADS_BUCKET_SETTINGS = ("MEDIA_SOURCE_BUCKET", "S3_BUCKET")
MAY_REACH_UPLOADS = {"uploads-service", "media-pipeline"}


def _sources():
    for path in sorted(REPO.glob("services/*/app/**/*.py")):
        yield path.relative_to(REPO).parts[1], path, path.read_text(encoding="utf-8")


def test_the_only_signed_links_to_the_uploads_bucket_are_for_putting_a_file_in():
    signed = []
    for service, path, source in _sources():
        for node in ast.walk(ast.parse(source)):
            if not (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", "").startswith("generate_presigned")
            ):
                continue
            if path.name == "signing.py" and service == "streaming-service":
                if ast.unparse(node.func.value) == "signer":
                    # CloudFrontSigner: a link to the CDN, whose only video origin
                    # is the videos bucket (last test).
                    continue
            operation = ast.literal_eval(node.args[0])
            if operation not in ("put_object", "upload_part"):
                # A link that reads must name the bucket of packaged media.
                assert "MEDIA_BUCKET" in ast.unparse(node), f"{path}: signs {operation}"
            signed.append((service, operation))
    assert ("uploads-service", "put_object") in signed


def test_no_other_service_knows_the_uploads_bucket():
    for service, path, source in _sources():
        if service not in MAY_REACH_UPLOADS:
            assert "MEDIA_SOURCE_BUCKET" not in source, path
    for name, service in VALUES["services"].items():
        if name not in MAY_REACH_UPLOADS:
            assert not set(UPLOADS_BUCKET_SETTINGS) & set(service.get("env", {})), name


def test_packaged_media_and_originals_are_different_buckets():
    env = VALUES["services"]["media-pipeline"]["env"]
    assert env["MEDIA_BUCKET"] != env["MEDIA_SOURCE_BUCKET"]


def test_the_cdn_serves_only_the_videos_bucket():
    for path in TERRAFORM.glob("*.tf"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("domain_name") and "aws_s3_bucket." in line:
                assert "aws_s3_bucket.videos." in line or "logs" in line, f"{path}: {line}"
