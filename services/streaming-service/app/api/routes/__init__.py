"""API routes for Streaming Service."""

import asyncio
import gzip
import inspect
import logging
import httpx
from typing import Annotated
from uuid import UUID

from wildframe_auth import JWTError
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_auth import JWKSUnavailableError, verify_token_with_jwks

from app.core.catalog import ensure_content_available
from app.core.database import db_manager
from app.core.settings import settings
from app.signing import DeliveryNotConfigured
from app.schemas import (
    CDNRegionCreateRequest,
    CDNRegionResponse,
    DownloadSessionCreateRequest,
    DownloadSessionResponse,
    ManifestGenerationRequest,
    PlaybackSessionCreateRequest,
    PlaybackSessionResponse,
    PlaybackStartResponse,
    PlaybackSessionUpdateRequest,
    QualityProfileCreateRequest,
    QualityProfileResponse,
    TranscodingJobCreateRequest,
    TranscodingJobResponse,
    VideoManifestResponse,
    SignedPlaybackUrlRequest,
    SignedPlaybackUrlResponse,
)
from app import delivery, entitlement
from app.services import StreamingService

router = APIRouter(prefix="/api/v1", tags=["streaming"])
logger = logging.getLogger(__name__)


# The viewer's country, for the title licence check.
ViewerCountry = Annotated[str | None, Header(alias="X-Viewer-Country")]


async def _decode_token(token: str) -> dict:
    # JWKSUnavailableError must be caught *before* JWTError: it is a JWTError
    # subclass, and it is the branch that keeps a JWKS outage (fetch failure,
    # or a body that is not a JWKS) a 503 instead of a 401. Everything else the
    # verifier rejects — bad signature, expired, wrong audience, unknown kid —
    # stays a 401.
    try:
        return await verify_token_with_jwks(
            token,
            audience=settings.JWT_AUDIENCE,
            issuer=settings.JWT_ISSUER,
            url=settings.JWT_JWKS_URL,
            expected_type="access",
        )
    except JWKSUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Token verification is unavailable",
        ) from exc
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token"
        ) from exc


async def _enforce_auth_version(authorization: str, payload: dict) -> None:
    token_av = payload.get("av")
    if type(token_av) is not int:
        raise HTTPException(status_code=401, detail="Invalid token payload")
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(
                f"{settings.AUTH_SERVICE_URL}/api/v1/auth/me",
                headers={"Authorization": authorization},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Auth service unavailable",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired token") from exc
    if response.status_code >= 500:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Auth service unavailable",
        )
    if response.status_code != 200:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    try:
        current_av = response.json()["auth_version"]
    except (KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid token payload") from exc
    if type(current_av) is not int:
        raise HTTPException(status_code=401, detail="Invalid token payload")
    if token_av != current_av:
        raise HTTPException(status_code=401, detail="Invalid or expired token")


async def get_current_user_id(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> UUID:
    """Resolve the authenticated user id from the JWT sub claim."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
        )
    token = authorization.removeprefix("Bearer ")
    payload = await _decode_token(token)
    await _enforce_auth_version(authorization, payload)
    sub = payload.get("sub") or payload.get("user_id")
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token subject"
        )
    try:
        return UUID(sub)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token subject"
        )


async def require_admin(
    current_user: Annotated[UUID, Depends(get_current_user_id)],
    authorization: Annotated[str, Header(alias="Authorization")],
) -> UUID:
    """Require a verified, current administrator role for operational mutations."""
    payload = await _decode_token(authorization.removeprefix("Bearer "))
    # `arv` must be *present and an integer*. Defaulting it to 0 (or coercing it
    # with int()) meant a token carrying only `role: "admin"` was treated as the
    # current admin version whenever ADMIN_ROLE_VERSION was 0 -- the default --
    # and reached POST /manifests, /transcoding-jobs, /quality-profiles and
    # /cdn-regions. An absent claim is no evidence the role has not been
    # revoked, so it fails closed. `type(...) is int` rather than isinstance, so
    # `True` cannot pass as 1.
    role_version = payload.get("arv")
    # `arv` must be *present and an integer*. Defaulting it to 0 (or coercing it
    # with int()) meant a token carrying only `role: "admin"` was treated as the
    # current admin version whenever ADMIN_ROLE_VERSION was 0 -- the default --
    # and reached POST /manifests, /transcoding-jobs, /quality-profiles and
    # /cdn-regions. An absent claim is no evidence the role has not been
    # revoked, so it fails closed. `type(...) is int` rather than isinstance, so
    # `True` cannot pass as 1.
    is_admin = payload.get("role") == "admin"
    has_current_role_version = (
        type(role_version) is int and role_version == settings.ADMIN_ROLE_VERSION
    )
    if not (is_admin and has_current_role_version):
        raise HTTPException(status_code=403, detail="Administrator privileges required")
    return current_user


async def get_current_user_id_or_none(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> UUID | None:
    """Resolve the user id when a bearer token is present; otherwise None.

    Used by signed-URL endpoints (#489, #491) where possession of a valid
    signature + session id is the credential, so a missing/invalid bearer
    token must not block the signed path. Honors dependency overrides so
    route tests can inject a user without minting a token.
    """
    override = request.app.dependency_overrides.get(get_current_user_id)
    if override is not None:
        try:
            result = override()
            value = await result if inspect.isawaitable(result) else result
            return value if value is None or isinstance(value, UUID) else None
        except HTTPException:
            return None
    try:
        return await get_current_user_id(authorization)
    except HTTPException:
        return None


async def require_self(
    jwt_user_id: Annotated[UUID, Depends(get_current_user_id)],
    request: Request,
) -> UUID:
    """Ensure the path user_id matches the authenticated user."""
    path_user_id = request.path_params.get("user_id")
    if path_user_id is None or str(path_user_id) == str(jwt_user_id):
        return jwt_user_id
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You can only access your own data",
    )


async def get_streaming_service(
    session: Annotated[AsyncSession, Depends(db_manager.get_session)],
) -> StreamingService:
    """Dependency injection for StreamingService."""
    return StreamingService(session)


# Playback session endpoints


@router.post(
    "/playback-sessions",
    response_model=PlaybackStartResponse,
    status_code=status.HTTP_201_CREATED,
)
async def start_playback(
    request: PlaybackSessionCreateRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
    country: ViewerCountry = None,
):
    """Start a new playback session."""
    if request.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only start sessions for your own account",
        )
    await ensure_content_available(request.content_id, request.episode_id)
    granted = await entitlement.require_play(
        current_user, request.content_id, request.episode_id, country
    )
    session = await service.start_playback_session(request)
    response = PlaybackSessionResponse.model_validate(session)
    return PlaybackStartResponse(
        **response.model_dump(), playback_url=await service.playback_url(response, granted.job_id)
    )


@router.get("/playback-sessions/{session_id}", response_model=PlaybackSessionResponse)
async def get_playback_session(
    session_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
):
    """Get playback session (owner only)."""
    session = await service.get_playback_session(session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if session.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only access your own sessions",
        )
    return session


@router.get("/users/{user_id}/playback-sessions", response_model=list[PlaybackSessionResponse])
async def get_user_playback_sessions(
    user_id: Annotated[UUID, Depends(require_self)],
    service: Annotated[StreamingService, Depends(get_streaming_service)],
):
    """Get active playback sessions for user."""
    return await service.get_active_sessions(user_id)


@router.patch("/playback-sessions/{session_id}", response_model=PlaybackSessionResponse)
async def update_playback_session(
    session_id: UUID,
    request: PlaybackSessionUpdateRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
    country: ViewerCountry = None,
):
    """Update playback session (owner only)."""
    session = await service.get_playback_session(session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if session.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only access your own sessions",
        )
    # Resume, pause and progress all keep playback going; only ending it is always allowed.
    if request.status not in ("completed", "interrupted"):
        await ensure_content_available(session.content_id, session.episode_id)
        await entitlement.require_play(
            current_user, session.content_id, session.episode_id, country
        )
    return await service.update_playback_session(session_id, request)


@router.post("/playback-sessions/{session_id}/end", status_code=status.HTTP_204_NO_CONTENT)
async def end_playback_session(
    session_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
):
    """End playback session (owner only)."""
    session = await service.get_playback_session(session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if session.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only access your own sessions",
        )
    await service.end_playback_session(session_id)


# Playlists of the stored media


@router.get("/playback/{session_id}/{expires}/{signature}/{name}")
async def get_playlist(
    session_id: UUID,
    expires: int,
    signature: str,
    name: str,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    country: ViewerCountry = None,
    accept_encoding: Annotated[str, Header()] = "",
):
    """A playlist with signed segment URLs, for the holder of a playback grant."""
    if not delivery.grant_is_valid(session_id, expires, signature):
        raise HTTPException(status_code=403, detail="Invalid or expired playback URL")
    if not delivery.is_playlist_name(name):
        raise HTTPException(status_code=404, detail="Playlist not found")
    if not await service.check_session_valid_for_playback(session_id, None):
        raise HTTPException(status_code=403, detail="Session expired or revoked")
    session = await service.get_playback_session(session_id)
    await ensure_content_available(session.content_id, session.episode_id)
    granted = await entitlement.require_play(
        session.user_id, session.content_id, session.episode_id, country
    )
    if granted.ends_at:  # nothing signed may outlive the licence
        expires = min(expires, int(granted.ends_at.timestamp()))
    asset = await service.media_asset(session, granted.job_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Playlist not found")
    try:
        playlist = await delivery.render_playlist(asset.hls_master_key, name, expires)
    except DeliveryNotConfigured as exc:
        raise HTTPException(status_code=503, detail="Media delivery is not configured") from exc
    except Exception as exc:
        logger.exception("could not serve playlist %s of job %s", name, asset.job_id)
        raise HTTPException(status_code=502, detail="The media could not be read") from exc
    headers = {"Cache-Control": "private, no-store", "Vary": "Accept-Encoding"}
    content = playlist.encode()
    if "gzip" in accept_encoding.lower():  # every segment line repeats the signature
        headers["Content-Encoding"] = "gzip"
        content = await asyncio.to_thread(gzip.compress, content, 6)
    return Response(content=content, media_type="application/vnd.apple.mpegurl", headers=headers)


# Video manifest endpoints


@router.post(
    "/manifests", response_model=VideoManifestResponse, status_code=status.HTTP_201_CREATED
)
async def generate_manifest(
    request: ManifestGenerationRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(require_admin)],
):
    """Generate video manifest for streaming (requires authentication)."""
    return await service.generate_manifest(request)


@router.get("/manifests/{manifest_id}", response_model=VideoManifestResponse)
async def get_manifest(
    manifest_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
    country: ViewerCountry = None,
):
    """Get manifest by ID (requires authentication)."""
    manifest = await service.get_manifest(manifest_id)
    if not manifest:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Manifest not found")
    await ensure_content_available(manifest.content_id, manifest.episode_id)
    await entitlement.require_play(current_user, manifest.content_id, manifest.episode_id, country)
    await service.require_manifest_session(current_user, manifest.episode_id, manifest.content_id)
    return JSONResponse(
        content=VideoManifestResponse.model_validate(manifest).model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/episodes/{episode_id}/manifest", response_model=VideoManifestResponse)
async def get_episode_manifest(
    episode_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID | None, Depends(get_current_user_id_or_none)] = None,
    protocol: str = Query(default="hls", pattern="^(hls|dash|smooth_streaming)$"),
    # Signed URL params for token-scoped access (#489, #491)
    session_id: UUID | None = Query(default=None),
    signature: str | None = Query(default=None),
    expires: int | None = Query(default=None),
    country: ViewerCountry = None,
):
    """Get manifest for episode and protocol (requires authentication or signed URL)."""
    # If signed URL params provided, verify them
    if session_id and signature and expires:
        if not service.verify_signed_url(session_id, episode_id, signature, expires):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid or expired signed URL",
            )
        # Verify session is valid for playback (user binding via session)
        if not await service.check_session_valid_for_playback(session_id, current_user, episode_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Session expired or revoked",
            )
    else:
        if current_user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid authorization header",
            )

    manifest = await service.get_manifest_for_episode(episode_id, protocol)
    if not manifest:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Manifest not found")
    await ensure_content_available(manifest.content_id, episode_id)
    if not (session_id and signature and expires):
        # The unsigned branch above already rejected an anonymous caller; the
        # explicit guard keeps the non-optional user_id contract visible.
        assert current_user is not None, "unauthenticated manifest access"
        await service.require_manifest_session(current_user, episode_id, manifest.content_id)
    viewer = current_user
    if viewer is None:
        # Only the signed-URL branch gets here without a user; it has a session.
        assert session_id is not None
        viewer = (await service.get_playback_session(session_id)).user_id
    await entitlement.require_play(viewer, manifest.content_id, episode_id, country)
    # Authorized media must not be cached by shared intermediaries: a cached
    # copy would keep serving after session revocation until CDN TTL expires
    # (#528/#526). Private + no-store keeps CDNs and browsers honest.
    return JSONResponse(
        content=VideoManifestResponse.model_validate(manifest).model_dump(mode="json"),
        headers={"Cache-Control": "private, no-store"},
    )


# Transcoding job endpoints


@router.post(
    "/transcoding-jobs", response_model=TranscodingJobResponse, status_code=status.HTTP_201_CREATED
)
async def create_transcoding_job(
    request: TranscodingJobCreateRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(require_admin)],
):
    """Create a transcoding job."""
    return await service.create_transcoding_job(request)


@router.get("/transcoding-jobs/pending", response_model=list[TranscodingJobResponse])
async def get_pending_jobs(
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(require_admin)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
):
    """Get pending transcoding jobs (administrators only: operational queue data)."""
    return await service.get_pending_jobs(limit)


@router.get("/transcoding-jobs/{job_id}", response_model=TranscodingJobResponse)
async def get_transcoding_job(
    job_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(require_admin)],
):
    """Get transcoding job (administrators only: exposes source paths and errors)."""
    job = await service.get_transcoding_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job


@router.patch("/transcoding-jobs/{job_id}/progress")
async def update_transcoding_progress(
    job_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    progress_percent: Annotated[int, Query(ge=0, le=100)],
    current_user: Annotated[UUID, Depends(require_admin)],
    error_message: Annotated[str | None, Query()] = None,
):
    """Update transcoding progress."""
    job = await service.update_transcoding_progress(job_id, progress_percent, error_message)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job


# Quality profile endpoints


@router.post(
    "/quality-profiles", response_model=QualityProfileResponse, status_code=status.HTTP_201_CREATED
)
async def create_quality_profile(
    request: QualityProfileCreateRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(require_admin)],
):
    """Create quality profile."""
    return await service.create_quality_profile(request)


@router.get("/quality-profiles/{profile_id}", response_model=QualityProfileResponse)
async def get_quality_profile(
    profile_id: UUID, service: Annotated[StreamingService, Depends(get_streaming_service)]
):
    """Get quality profile."""
    profile = await service.get_quality_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")
    return profile


@router.get("/quality-profiles", response_model=list[QualityProfileResponse])
async def list_quality_profiles_for_bandwidth(
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    bandwidth_kbps: Annotated[int, Query(ge=100)],
):
    """Get quality profiles for bandwidth."""
    return await service.get_quality_profiles_for_bandwidth(bandwidth_kbps)


# CDN region endpoints


@router.post("/cdn-regions", response_model=CDNRegionResponse, status_code=status.HTTP_201_CREATED)
async def create_cdn_region(
    request: CDNRegionCreateRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(require_admin)],
):
    """Create CDN region."""
    return await service.create_cdn_region(request)


@router.get("/cdn-regions/{region_id}", response_model=CDNRegionResponse)
async def get_cdn_region(
    region_id: UUID, service: Annotated[StreamingService, Depends(get_streaming_service)]
):
    """Get CDN region."""
    region = await service.get_cdn_region(region_id)
    if not region:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Region not found")
    return region


@router.get("/cdn-regions", response_model=list[CDNRegionResponse])
async def list_cdn_regions(service: Annotated[StreamingService, Depends(get_streaming_service)]):
    """List all CDN regions."""
    return await service.get_all_cdn_regions()


# Download session endpoints


@router.post(
    "/download-sessions",
    response_model=DownloadSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_download(
    request: DownloadSessionCreateRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
    country: ViewerCountry = None,
):
    """Create download session."""
    if request.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only create downloads for your own account",
        )
    await ensure_content_available(None, request.episode_id)
    await entitlement.require_play(current_user, None, request.episode_id, country)
    return await service.create_download_session(request)


@router.get("/download-sessions/{download_id}", response_model=DownloadSessionResponse)
async def get_download(
    download_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
):
    """Get download session (owner only)."""
    download = await service.get_download_session(download_id)
    if not download:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Download not found")
    if download.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only access your own downloads",
        )
    return download


@router.get("/users/{user_id}/downloads", response_model=list[DownloadSessionResponse])
async def get_user_downloads(
    user_id: Annotated[UUID, Depends(require_self)],
    service: Annotated[StreamingService, Depends(get_streaming_service)],
):
    """Get downloads for user."""
    return await service.get_user_downloads(user_id)


@router.patch("/download-sessions/{download_id}/progress")
async def update_download_progress(
    download_id: UUID,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
    bytes_downloaded: Annotated[int, Query(ge=0)],
):
    """Update download progress (owner only)."""
    download = await service.get_download_session(download_id)
    if not download:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Download not found")
    if download.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only access your own downloads",
        )
    return await service.update_download_progress(download_id, bytes_downloaded)


# Signed playback URL endpoints (#489, #491)


@router.post(
    "/playback-sessions/signed-url",
    response_model=SignedPlaybackUrlResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_signed_playback_url(
    request: SignedPlaybackUrlRequest,
    service: Annotated[StreamingService, Depends(get_streaming_service)],
    current_user: Annotated[UUID, Depends(get_current_user_id)],
    country: ViewerCountry = None,
):
    """Generate HMAC-signed playback URL for manifest access."""
    # Verify the session belongs to the current user
    session = await service.get_playback_session(request.session_id)
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    if session.user_id != current_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only generate signed URLs for your own sessions",
        )
    if not await service.check_session_valid_for_playback(request.session_id, current_user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Session is not active",
        )

    if session.content_id != request.content_id or session.episode_id is None:
        raise HTTPException(status_code=409, detail="Session does not match the requested asset")
    await ensure_content_available(session.content_id, session.episode_id)
    await entitlement.require_play(current_user, session.content_id, session.episode_id, country)
    signed_url, expires_at = service.generate_signed_url(request, session.episode_id)
    return SignedPlaybackUrlResponse(
        signed_url=signed_url,
        expires_at=expires_at,
        session_id=request.session_id,
        content_id=request.content_id,
    )
