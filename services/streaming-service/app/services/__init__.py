"""
Service layer for Streaming Service business logic.
"""

import hashlib
import hmac
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException, status

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import (
    CDNRegionRepository,
    DownloadSessionRepository,
    MediaAssetRepository,
    PlaybackSessionRepository,
    QualityProfileRepository,
    TranscodingJobRepository,
    VideoManifestRepository,
)
from app import delivery
from app.core.settings import settings
from app.models import PlaybackSessionStatus
from app.schemas import (
    CDNRegionCreateRequest,
    DownloadSessionCreateRequest,
    ManifestGenerationRequest,
    PlaybackSessionCreateRequest,
    PlaybackSessionUpdateRequest,
    QualityProfileCreateRequest,
    SignedPlaybackUrlRequest,
    TranscodingJobCreateRequest,
)

logger = logging.getLogger(__name__)


def _signed_url_message(session_id: UUID, episode_id: UUID, expires_unix: int) -> bytes:
    """Build the canonical signed-URL HMAC message.

    Signing (``generate_signed_url``) and verification (``verify_signed_url``)
    used to construct this message independently. Two copies of one contract is
    how a field ends up in one and not the other, and nothing noticed: every
    test re-implemented the message a third time, so the two functions had never
    met. Both now go through this constructor.
    """
    return f"{session_id}|{episode_id}|{expires_unix}".encode()


def _sign(message: bytes) -> str:
    """Sign a canonical signed-URL message with the configured secret."""
    secret = settings.PLAYBACK_URL_SIGNING_SECRET.encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


class StreamingService:
    """Service for video streaming operations."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.playback_repo = PlaybackSessionRepository(session)
        self.manifest_repo = VideoManifestRepository(session)
        self.transcoding_repo = TranscodingJobRepository(session)
        self.quality_repo = QualityProfileRepository(session)
        self.cdn_repo = CDNRegionRepository(session)
        self.download_repo = DownloadSessionRepository(session)

    # Playback session operations

    async def start_playback_session(self, request: PlaybackSessionCreateRequest):
        """Start a new playback session with concurrency enforcement (#281, #490)."""
        try:
            # Atomic check: count active sessions with row lock
            active_count = await self.playback_repo.count_active_sessions_locked(request.user_id)
            if active_count >= settings.MAX_ACTIVE_SESSIONS:
                # Newest-device-wins (#490): end the OLDEST active session so a
                # crashed/closed client can never permanently lock the user out.
                # The advisory lock above keeps this race-free.
                oldest = await self.playback_repo.get_oldest_active(request.user_id)
                if oldest is None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Maximum concurrent sessions ({settings.MAX_ACTIVE_SESSIONS}) reached",
                    )
                await self.playback_repo.mark_completed(UUID(str(oldest.id)))

            # Also enforce max_concurrent_streams from subscription tier if available
            # This would come from user-service; for now we use the global setting

            session = await self.playback_repo.create(
                user_id=request.user_id,
                content_id=request.content_id,
                episode_id=request.episode_id,
                device_id=request.device_id,
                protocol=request.protocol,
                resolution=request.resolution,
                bitrate_kbps=request.bitrate_kbps,
                total_duration_seconds=0,
            )
            await self.playback_repo.commit()
            return session
        except HTTPException:
            await self.playback_repo.rollback()
            raise
        except Exception as e:
            await self.playback_repo.rollback()
            logger.error(f"Failed to start playback session: {e}")
            raise

    async def media_asset(self, session, job_id: UUID | None):
        """The stored media of ``job_id``, if it is this session's film or episode."""
        if job_id is None:
            return None
        asset = await MediaAssetRepository(self.session).get(job_id)
        if asset is None or (asset.content_id, asset.episode_id) != (
            session.content_id,
            session.episode_id,
        ):
            return None
        return asset

    async def playback_url(self, session, job_id: UUID | None) -> str | None:
        """Where the player fetches the playlist, if the title has stored media."""
        if await self.media_asset(session, job_id) is None:
            return None
        return delivery.playback_path(session.id)

    async def get_playback_session(self, session_id: UUID):
        """Get playback session by ID."""
        return await self.playback_repo.get_by_id(session_id)

    async def get_active_sessions(self, user_id: UUID):
        """Get active sessions for user."""
        return await self.playback_repo.get_active_sessions(user_id)

    async def update_playback_session(
        self, session_id: UUID, request: PlaybackSessionUpdateRequest
    ):
        """Update playback session."""
        try:
            session = await self.playback_repo.get_by_id(session_id)
            if session is None:
                return None
            active_count = await self.playback_repo.count_active_sessions_locked(session.user_id)
            await self.session.refresh(session)
            update_data = request.model_dump(exclude_unset=True)
            terminal = {PlaybackSessionStatus.COMPLETED, PlaybackSessionStatus.INTERRUPTED}
            if session.status in terminal:
                if request.status is not None and request.status != session.status:
                    raise HTTPException(status_code=409, detail="Session has ended")
                await self.playback_repo.commit()
                return session
            if request.status == PlaybackSessionStatus.ACTIVE and session.status != request.status:
                if active_count >= settings.MAX_ACTIVE_SESSIONS:
                    raise HTTPException(
                        status_code=409, detail="Maximum concurrent sessions reached"
                    )
            if request.status in terminal:
                update_data["ended_at"] = datetime.now(UTC).replace(tzinfo=None)
            session = await self.playback_repo.update(session_id, **update_data)
            await self.playback_repo.commit()
            return session
        except Exception as e:
            await self.playback_repo.rollback()
            logger.error(f"Failed to update playback session: {e}")
            raise

    async def end_playback_session(self, session_id: UUID):
        """End playback session."""
        try:
            session = await self.playback_repo.mark_completed(session_id)
            await self.playback_repo.commit()
            return session
        except Exception as e:
            await self.playback_repo.rollback()
            logger.error(f"Failed to end playback session: {e}")
            raise

    # Signed playback URL operations (#489, #491)

    def generate_signed_url(
        self, request: SignedPlaybackUrlRequest, episode_id: UUID
    ) -> tuple[str, datetime]:
        """Generate HMAC-signed playback URL.

        Signature = HMAC(secret, session_id|episode_id|expiry), via
        ``_signed_url_message`` — the same constructor ``verify_signed_url``
        uses.
        """
        ttl = request.ttl_seconds or settings.PLAYBACK_URL_TTL_SECONDS
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
        expires_unix = int(expires_at.timestamp())

        signature = _sign(_signed_url_message(request.session_id, episode_id, expires_unix))

        # Build signed URL with query params
        signed_url = (
            f"/api/v1/episodes/{episode_id}/manifest"
            f"?session_id={request.session_id}"
            f"&signature={signature}"
            f"&expires={expires_unix}"
        )
        return signed_url, expires_at

    def verify_signed_url(
        self, session_id: UUID, episode_id: UUID, signature: str, expires: int
    ) -> bool:
        """Verify HMAC-signed playback URL.

        Checks:
        1. Signature matches HMAC(secret, session_id|episode_id|expiry), built by
           the same ``_signed_url_message`` constructor ``generate_signed_url``
           signs with, so the two cannot drift apart
        2. Expiry not in the past

        Session status/expiry is enforced separately by
        check_session_valid_for_playback, which binds the session to the same
        episode and, when a bearer token is present, to its owner.
        """
        # Check expiry
        if datetime.now(UTC).timestamp() > expires:
            return False

        # Verify signature
        expected_signature = _sign(_signed_url_message(session_id, episode_id, expires))

        return hmac.compare_digest(signature, expected_signature)

    async def check_session_valid_for_playback(
        self, session_id: UUID, user_id: UUID | None, episode_id: UUID | None = None
    ) -> bool:
        """Check if session is valid for playback (not expired, not revoked).

        Implements expiry/revocation checks at playback time (#76, #147, #194, #219, #251).
        ``user_id`` may be None on the signed-URL path (#489, #491): the signature
        proves possession of the session, so only status/expiry are enforced.
        """
        session = await self.playback_repo.get_by_id(session_id)
        if not session:
            return False
        if user_id is not None and session.user_id != user_id:
            return False
        if episode_id is not None and session.episode_id != episode_id:
            return False
        if session.status != PlaybackSessionStatus.ACTIVE:
            return False
        # Check expiry
        if session.expires_at and datetime.now(UTC).replace(tzinfo=None) > session.expires_at:
            return False
        return True

    async def require_manifest_session(
        self, user_id: UUID, episode_id: UUID, content_id: UUID
    ) -> None:
        """Apply session revocation and asset binding to bearer manifest access."""
        for session in await self.playback_repo.get_active_sessions(user_id):
            if session.episode_id == episode_id and session.content_id == content_id:
                if await self.check_session_valid_for_playback(session.id, user_id, episode_id):
                    return
        raise HTTPException(status_code=403, detail="An active session for this asset is required")

    async def generate_manifest(self, request: ManifestGenerationRequest):
        """Generate video manifest for streaming."""
        try:
            # Check if manifest already exists
            existing = await self.manifest_repo.get_by_episode_and_protocol(
                request.episode_id, request.protocol
            )
            if existing:
                return existing

            # Generate manifest content (simplified)
            manifest_content = self._generate_manifest_content(request)
            manifest_url = f"/manifests/{request.episode_id}/{request.protocol}.m3u8"

            manifest = await self.manifest_repo.create(
                episode_id=request.episode_id,
                content_id=request.content_id,
                protocol=request.protocol,
                manifest_url=manifest_url,
                manifest_content=manifest_content,
                variants=request.variants,
                available_bitrates=[5000, 2500, 1000],
            )
            await self.manifest_repo.commit()
            return manifest
        except Exception as e:
            await self.manifest_repo.rollback()
            logger.error(f"Failed to generate manifest: {e}")
            raise

    def _generate_manifest_content(self, request: ManifestGenerationRequest) -> str:
        """Generate M3U8/MPD manifest content."""
        if request.protocol == "hls":
            return """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:10
#EXTINF:10.0,
segment-001.ts
#EXT-X-ENDLIST
"""
        return ""  # Simplified

    async def get_manifest(self, manifest_id: UUID):
        """Get manifest by ID."""
        return await self.manifest_repo.get_by_id(manifest_id)

    async def get_manifest_for_episode(self, episode_id: UUID, protocol: str):
        """Get manifest for episode and protocol."""
        return await self.manifest_repo.get_by_episode_and_protocol(episode_id, protocol)

    # Transcoding operations

    async def create_transcoding_job(self, request: TranscodingJobCreateRequest):
        """Create a new transcoding job."""
        try:
            job = await self.transcoding_repo.create(
                episode_id=request.episode_id,
                content_id=request.content_id,
                input_file_path=request.input_file_path,
                target_resolutions=request.target_resolutions,
                target_bitrates=request.target_bitrates,
                priority=request.priority,
            )
            await self.transcoding_repo.commit()
            return job
        except Exception as e:
            await self.transcoding_repo.rollback()
            logger.error(f"Failed to create transcoding job: {e}")
            raise

    async def get_transcoding_job(self, job_id: UUID):
        """Get transcoding job by ID."""
        return await self.transcoding_repo.get_by_id(job_id)

    async def get_pending_jobs(self, limit: int = 10):
        """Get pending transcoding jobs."""
        return await self.transcoding_repo.get_pending_jobs(limit)

    async def update_transcoding_progress(
        self, job_id: UUID, progress_percent: int, error_message: str | None = None
    ):
        """Update transcoding job progress."""
        try:
            job = await self.transcoding_repo.update(
                job_id, progress_percent=progress_percent, error_message=error_message
            )
            await self.transcoding_repo.commit()
            return job
        except Exception as e:
            await self.transcoding_repo.rollback()
            logger.error(f"Failed to update transcoding job: {e}")
            raise

    async def complete_transcoding_job(self, job_id: UUID, output_paths: dict):
        """Mark transcoding job as completed."""
        try:
            job = await self.transcoding_repo.update(
                job_id,
                status="completed",
                progress_percent=100,
                completed_at=datetime.now(UTC).replace(tzinfo=None),
                output_paths=output_paths,
            )
            await self.transcoding_repo.commit()
            return job
        except Exception as e:
            await self.transcoding_repo.rollback()
            logger.error(f"Failed to complete transcoding job: {e}")
            raise

    # Quality profile operations

    async def create_quality_profile(self, request: QualityProfileCreateRequest):
        """Create a new quality profile."""
        try:
            profile = await self.quality_repo.create(
                name=request.name,
                resolution=request.resolution,
                bitrate_kbps=request.bitrate_kbps,
                min_bandwidth_kbps=request.min_bandwidth_kbps,
                max_bandwidth_kbps=request.max_bandwidth_kbps,
                description=request.description,
                fps=request.fps,
                video_codec=request.video_codec,
                audio_codec=request.audio_codec,
                audio_bitrate_kbps=request.audio_bitrate_kbps,
                supported_devices=request.supported_devices,
            )
            await self.quality_repo.commit()
            return profile
        except Exception as e:
            await self.quality_repo.rollback()
            logger.error(f"Failed to create quality profile: {e}")
            raise

    async def get_quality_profile(self, profile_id: UUID):
        """Get quality profile by ID."""
        return await self.quality_repo.get_by_id(profile_id)

    async def get_quality_profiles_for_bandwidth(self, bandwidth_kbps: int):
        """Get quality profiles suitable for given bandwidth."""
        all_profiles = await self.quality_repo.get_all_active()
        return [
            p
            for p in all_profiles
            if p.min_bandwidth_kbps <= bandwidth_kbps <= p.max_bandwidth_kbps
        ]

    # CDN region operations

    async def create_cdn_region(self, request: CDNRegionCreateRequest):
        """Create a new CDN region."""
        try:
            region = await self.cdn_repo.create(
                region_code=request.region_code,
                region_name=request.region_name,
                country=request.country,
                cdn_provider=request.cdn_provider,
                bandwidth_capacity_gbps=request.bandwidth_capacity_gbps,
                latitude=request.latitude,
                longitude=request.longitude,
                max_concurrent_streams=request.max_concurrent_streams,
            )
            await self.cdn_repo.commit()
            return region
        except Exception as e:
            await self.cdn_repo.rollback()
            logger.error(f"Failed to create CDN region: {e}")
            raise

    async def get_cdn_region(self, region_id: UUID):
        """Get CDN region by ID."""
        return await self.cdn_repo.get_by_id(region_id)

    async def get_all_cdn_regions(self):
        """Get all active CDN regions."""
        return await self.cdn_repo.get_all_active()

    # Download operations

    async def create_download_session(self, request: DownloadSessionCreateRequest):
        """Create a new download session."""
        try:
            download = await self.download_repo.create(
                user_id=request.user_id,
                episode_id=request.episode_id,
                device_id=request.device_id,
                resolution=request.resolution,
                total_bytes=0,  # Would be set from file size
            )
            await self.download_repo.commit()
            return download
        except Exception as e:
            await self.download_repo.rollback()
            logger.error(f"Failed to create download session: {e}")
            raise

    async def get_download_session(self, download_id: UUID):
        """Get download session by ID."""
        return await self.download_repo.get_by_id(download_id)

    async def get_user_downloads(self, user_id: UUID):
        """Get all downloads for user."""
        return await self.download_repo.get_user_downloads(user_id)

    async def update_download_progress(self, download_id: UUID, bytes_downloaded: int):
        """Update download progress."""
        try:
            download = await self.download_repo.get_by_id(download_id)
            if not download:
                return None

            progress_percent = (
                int((bytes_downloaded / download.total_bytes) * 100)
                if download.total_bytes > 0
                else 0
            )
            download = await self.download_repo.update(
                download_id, bytes_downloaded=bytes_downloaded, progress_percent=progress_percent
            )
            await self.download_repo.commit()
            return download
        except Exception as e:
            await self.download_repo.rollback()
            logger.error(f"Failed to update download progress: {e}")
            raise
