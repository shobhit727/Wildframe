"""
API routes for Content Service.
Provides REST endpoints for content management operations.
"""

from typing import Annotated
from uuid import UUID

import httpx
from wildframe_auth import JWTError
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_auth import JWKSUnavailableError, verify_token_with_jwks

from app.core.database import db_manager
from app.core.licensing import country_code
from app.core.settings import settings
from app.models import ContentStatus
from app.schemas import (
    TitleVersionResponse,
    CastMemberCreateRequest,
    CastMemberResponse,
    ContentCreateRequest,
    ContentListResponse,
    ContentPublishRequest,
    ContentRatingCreateRequest,
    ContentRatingResponse,
    ContentRecommendationCreateRequest,
    ContentRecommendationResponse,
    ContentResponse,
    ContentUpdateRequest,
    EpisodeAvailabilityRequest,
    EpisodeCreateRequest,
    EpisodeResponse,
    EpisodeUpdateRequest,
    GenreCreateRequest,
    GenreResponse,
    SeasonCreateRequest,
    SeasonResponse,
    SeasonUpdateRequest,
)
from app.services import ContentService
from app.services.media import ApprovalRefused, NotPlayable, approve_version

router = APIRouter(prefix="/api/v1", tags=["content"])


async def get_content_service(
    session: Annotated[AsyncSession, Depends(db_manager.get_session)],
) -> ContentService:
    """Dependency injection for ContentService."""
    return ContentService(session)


async def get_current_user(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> UUID:
    """Extract and verify current user from JWT token.

    Identity is read from the verified JWT ``sub`` claim, never from a
    caller-supplied query parameter.
    """
    user_id, role, _arv = await _require_identity(authorization)
    return user_id


async def get_admin_identity(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> str:
    """Admin-only dependency for privileged catalog mutations (#51).

    Catalog writes (genres, content, seasons, episodes, recommendations,
    cast, publish) must never be reachable by unauthenticated or non-admin
    callers, regardless of how the network boundary is configured.
    """
    user_id, role, arv = await _require_identity(authorization, with_role=True)
    if role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required",
        )
    if arv != settings.ADMIN_ROLE_VERSION:
        # #81/#101: role revocation is immediate — a token minted before
        # ADMIN_ROLE_VERSION was bumped must not retain admin access.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required",
        )
    return str(user_id)


async def get_optional_viewer(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> tuple[UUID | None, bool]:
    """(user_id, is_admin) of the caller, or (None, False) when anonymous.

    Public catalog reads stay open to anonymous callers. An absent or invalid
    token is treated as anonymous, never as an error, so it can only ever see
    published content.
    """
    if not authorization:
        return None, False
    try:
        user_id, role, arv = await _require_identity(authorization, with_role=True)
    except HTTPException:
        return None, False
    return user_id, role == "admin" and arv == settings.ADMIN_ROLE_VERSION


# X-Viewer-Country from another service that needs every title (indexing,
# pricing, ownership checks). This relies on the country gate (#1399) being live:
# it drops any client copy of the header and only ever sets two letters. Until
# then a client can send this value, so enforcement must stay off.
WHOLE_CATALOGUE = "*"


async def get_licence_country(
    viewer: Annotated[tuple[UUID | None, bool], Depends(get_optional_viewer)],
    x_viewer_country: Annotated[str | None, Header()] = None,
) -> str | None:
    """The country to filter the catalogue for, or None to show everything.

    A missing or malformed country is "", which only GLOBAL licences cover.
    """
    if viewer[1] or not settings.TITLE_LICENCE_ENFORCEMENT:
        return None
    if x_viewer_country == WHOLE_CATALOGUE:
        return None
    return country_code(x_viewer_country)


async def get_trending_country(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_viewer_country: Annotated[str | None, Header()] = None,
) -> str | None:
    """``get_licence_country``, asking who the viewer is only when it matters."""
    if not settings.TITLE_LICENCE_ENFORCEMENT:
        return None
    viewer = await get_optional_viewer(authorization)
    return await get_licence_country(viewer, x_viewer_country)


def _may_view(content, viewer: tuple[UUID | None, bool]) -> bool:
    """Published: everyone. Draft: admin or creator. Removed (archived): admin only."""
    user_id, is_admin = viewer
    if is_admin or content.status == ContentStatus.PUBLISHED:
        return True
    is_creator = user_id is not None and content.creator_id == user_id
    return is_creator and content.status != ContentStatus.ARCHIVED


async def _visible_here(
    service: ContentService,
    content,
    viewer: tuple[UUID | None, bool],
    country: str | None,
) -> bool:
    """``_may_view``, and licensed in ``country`` unless the viewer made the title."""
    if not _may_view(content, viewer):
        return False
    if country is None or (viewer[0] is not None and content.creator_id == viewer[0]):
        return True
    return await service.is_licensed(content.id, country)


async def require_visible_content(
    content_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
    viewer: Annotated[tuple[UUID | None, bool], Depends(get_optional_viewer)],
    country: Annotated[str | None, Depends(get_licence_country)],
) -> None:
    """Seasons, episodes, cast and ratings are only as visible as their title."""
    removed = not viewer[1] and await service.is_hidden(content_id)
    content = None if removed else await service.get_content(content_id)
    if content is None or not await _visible_here(service, content, viewer, country):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not found")


async def _enforce_auth_version(authorization: str, payload: dict) -> None:
    """Check the token's auth version against the current one from auth-service. Answers 401 when
    auth-service cannot be reached or the version does not match."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(
                f"{settings.AUTH_SERVICE_URL}/api/v1/auth/me",
                headers={"Authorization": authorization},
            )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        data = resp.json()
    except Exception:
        return
    current_av = None
    if isinstance(data, dict):
        current_av = data.get("auth_version")
        if current_av is None:
            current_av = data.get("authVersion")
        if current_av is None:
            current_av = data.get("av")
        if current_av is None and "user" in data and isinstance(data["user"], dict):
            current_av = data["user"].get("auth_version")
        if current_av is None and "user" in data and isinstance(data["user"], dict):
            current_av = data["user"].get("av")
    if current_av is not None:
        try:
            if int(payload.get("av", 0)) != int(current_av):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid or expired token",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        except (ValueError, TypeError):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
                headers={"WWW-Authenticate": "Bearer"},
            )


async def _decode_token(token: str) -> dict:
    """Verify an access token against auth-service's published JWKS.

    This boundary used to hand-roll its own symmetric HMAC decode, making
    content-service a shared-secret verifier (#941): ``JWT_SECRET_KEY`` is a
    committed development value and ``DEV_ENVIRONMENTS`` exempts it from the
    production validator, so a forged HS256 token carrying any ``sub`` and
    ``role: "admin"`` reached the admin-only catalog mutations. The HS256 path
    is deleted rather than rotated -- rotating would keep the service on one
    symmetric key and reject genuine RS256 tokens.

    Token-type separation (#221) is delegated to the shared verifier via
    ``expected_type="access"``: a refresh token shares the audience but is not
    accepted here.
    """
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
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def _require_identity(
    authorization: str | None, *, with_role: bool = False
) -> tuple[UUID, str | None, int]:
    """Read the caller's user id and roles from a Bearer token; 401 if the token is missing, invalid
    or out of date."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = await _decode_token(authorization.removeprefix("Bearer "))
    await _enforce_auth_version(authorization, payload)
    sub = payload.get("sub")
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing subject claim",
        )
    user_id = UUID(sub)
    arv = int(payload.get("arv") or 0)
    if with_role:
        return user_id, str(payload.get("role") or "user"), arv
    return user_id, None, arv


# Genre endpoints


@router.post(
    "/genres",
    response_model=GenreResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(get_admin_identity)],
)
async def create_genre(
    request: GenreCreateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Create a new genre."""
    try:
        return await service.create_genre(request)
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Genre with this name or slug already exists",
        )


@router.get("/genres", response_model=list[GenreResponse])
async def list_genres(
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """List all genres."""
    return await service.list_genres()


@router.get("/genres/{genre_id}", response_model=GenreResponse)
async def get_genre(
    genre_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Get genre by ID."""
    genre = await service.get_genre(genre_id)
    if not genre:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Genre not found")
    return genre


@router.put(
    "/genres/{genre_id}",
    response_model=GenreResponse,
    dependencies=[Depends(get_admin_identity)],
)
async def update_genre(
    genre_id: UUID,
    request: GenreCreateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Update genre."""
    genre = await service.update_genre(genre_id, request)
    if not genre:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Genre not found")
    return genre


@router.delete(
    "/genres/{genre_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(get_admin_identity)],
)
async def delete_genre(
    genre_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Delete genre."""
    success = await service.delete_genre(genre_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Genre not found")


# Content endpoints


@router.post(
    "/content",
    response_model=ContentResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(get_admin_identity)],
)
async def create_content(
    request: ContentCreateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Create new content."""
    return await service.create_content(request)


@router.get("/content", response_model=list[ContentListResponse])
async def list_content(
    service: Annotated[ContentService, Depends(get_content_service)],
    viewer: Annotated[tuple[UUID | None, bool], Depends(get_optional_viewer)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    content_type: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    genre_id: Annotated[UUID | None, Query()] = None,
    country: Annotated[str | None, Depends(get_licence_country)] = None,
):
    """List content with pagination and filters.

    Only admins may list unpublished titles (any ``status``, or none for all
    statuses). Everyone else, anonymous included, is forced to ``published``
    whatever ``status`` they pass, so drafts cannot be enumerated.
    """
    _, is_admin = viewer
    if not is_admin:
        status = ContentStatus.PUBLISHED.value
    licensed_in = {} if country is None else {"country": country}
    return await service.list_content(
        page, page_size, content_type, status, genre_id, **licensed_in
    )


@router.get("/content/trending", response_model=list[ContentListResponse])
async def list_trending(
    service: Annotated[ContentService, Depends(get_content_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    country: Annotated[str | None, Depends(get_trending_country)] = None,
):
    """List the most popular published content, ranked by audience score and votes.

    Declared before /content/{content_id} so the popularity ranking is
    available to downstream services (recommendations fallback) instead of
    treating "first page of the catalog" as the global popularity order.
    """
    licensed_in = {} if country is None else {"country": country}
    return await service.get_trending_content(limit, **licensed_in)


@router.get("/content/{content_id}", response_model=ContentResponse)
async def get_content(
    content_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
    viewer: Annotated[tuple[UUID | None, bool], Depends(get_optional_viewer)],
    country: Annotated[str | None, Depends(get_licence_country)] = None,
):
    """Get content by ID.

    Soft-deleted titles are always 404 (service layer). Drafts are visible only
    to admins and to the title's creator, everyone else gets 404 so a draft's
    existence is not disclosed. Removed (archived) titles are admin-only: the
    creator does not see them either.
    """
    content = await service.get_content(content_id)
    if not content or not await _visible_here(service, content, viewer, country):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not found")
    return content


@router.put(
    "/content/{content_id}",
    response_model=ContentResponse,
    dependencies=[Depends(get_admin_identity)],
)
async def update_content(
    content_id: UUID,
    request: ContentUpdateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Update content."""
    content = await service.update_content(content_id, request)
    if not content:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not found")
    return content


@router.delete(
    "/content/{content_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(get_admin_identity)],
)
async def delete_content(
    content_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Delete content."""
    success = await service.delete_content(content_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not found")


@router.post(
    "/content/{content_id}/publish",
    response_model=ContentResponse,
    dependencies=[Depends(get_admin_identity)],
)
async def publish_content(
    content_id: UUID,
    request: ContentPublishRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Publish content."""
    try:
        content = await service.publish_content(content_id, request)
    except NotPlayable as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if not content:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not found")
    return content


# Season endpoints


@router.post(
    "/content/{content_id}/seasons",
    response_model=SeasonResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(get_admin_identity)],
)
async def create_season(
    content_id: UUID,
    request: SeasonCreateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Create a new season."""
    return await service.create_season(content_id, request)


@router.get(
    "/content/{content_id}/seasons",
    response_model=list[SeasonResponse],
    dependencies=[Depends(require_visible_content)],
)
async def list_seasons(
    content_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """List seasons for content."""
    return await service.list_seasons(content_id)


@router.get(
    "/content/{content_id}/seasons/{season_id}",
    response_model=SeasonResponse,
    dependencies=[Depends(require_visible_content)],
)
async def get_season(
    content_id: UUID,
    season_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Get season by ID."""
    season = await service.get_season(content_id, season_id)
    if not season:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found")
    return season


@router.put(
    "/content/{content_id}/seasons/{season_id}",
    response_model=SeasonResponse,
    dependencies=[Depends(get_admin_identity)],
)
async def update_season(
    content_id: UUID,
    season_id: UUID,
    request: SeasonUpdateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Update season."""
    season = await service.update_season(content_id, season_id, request)
    if not season:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found")
    return season


@router.delete(
    "/content/{content_id}/seasons/{season_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(get_admin_identity)],
)
async def delete_season(
    content_id: UUID,
    season_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Delete season."""
    success = await service.delete_season(content_id, season_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found")


# Episode endpoints


@router.post(
    "/content/{content_id}/seasons/{season_id}/episodes",
    response_model=EpisodeResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(get_admin_identity)],
)
async def create_episode(
    content_id: UUID,
    season_id: UUID,
    request: EpisodeCreateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Create a new episode."""
    episode = await service.create_episode(content_id, season_id, request)
    if not episode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found")
    return episode


@router.get(
    "/content/{content_id}/seasons/{season_id}/episodes",
    response_model=list[EpisodeResponse],
    dependencies=[Depends(require_visible_content)],
)
async def list_episodes(
    content_id: UUID,
    season_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """List episodes for season."""
    return await service.list_episodes(content_id, season_id)


@router.get(
    "/content/{content_id}/seasons/{season_id}/episodes/{episode_id}",
    response_model=EpisodeResponse,
    dependencies=[Depends(require_visible_content)],
)
async def get_episode(
    content_id: UUID,
    season_id: UUID,
    episode_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Get episode by ID."""
    episode = await service.get_episode(content_id, season_id, episode_id)
    if not episode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Episode not found")
    return episode


@router.put(
    "/content/{content_id}/seasons/{season_id}/episodes/{episode_id}",
    response_model=EpisodeResponse,
    dependencies=[Depends(get_admin_identity)],
)
async def update_episode(
    content_id: UUID,
    season_id: UUID,
    episode_id: UUID,
    request: EpisodeUpdateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Update episode."""
    episode = await service.update_episode(content_id, season_id, episode_id, request)
    if not episode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Episode not found")
    return episode


@router.delete(
    "/content/{content_id}/seasons/{season_id}/episodes/{episode_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(get_admin_identity)],
)
async def delete_episode(
    content_id: UUID,
    season_id: UUID,
    episode_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Delete episode."""
    success = await service.delete_episode(content_id, season_id, episode_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Episode not found")


@router.put(
    "/episodes/{episode_id}/availability",
    response_model=EpisodeResponse,
    dependencies=[Depends(get_admin_identity)],
)
async def set_episode_availability(
    episode_id: UUID,
    request: EpisodeAvailabilityRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Hide or show one episode by id (admin-only; used by admin "removed")."""
    episode = await service.set_episode_availability(episode_id, request.is_available)
    if not episode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Episode not found")
    return episode


@router.get("/episodes/{episode_id}/playable", status_code=status.HTTP_204_NO_CONTENT)
async def check_episode_playable(
    episode_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
    content_id: Annotated[UUID | None, Query()] = None,
):
    """204 when the asset may be played, 404 when removed or not published.

    Called by streaming before every playback, manifest, resume and token path.
    Anonymous on purpose: a removed episode is unplayable for everyone.
    """
    if not await service.is_playable(episode_id, content_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not available")


# Rating endpoints


@router.post(
    "/content/{content_id}/ratings",
    response_model=ContentRatingResponse,
    status_code=status.HTTP_201_CREATED,
)
async def rate_content(
    content_id: UUID,
    request: ContentRatingCreateRequest,
    user_id: Annotated[UUID, Depends(get_current_user)],
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Rate content."""
    return await service.rate_content(content_id, user_id, request)


@router.get(
    "/content/{content_id}/ratings",
    response_model=list[ContentRatingResponse],
    dependencies=[Depends(require_visible_content)],
)
async def list_ratings(
    content_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """List ratings for content."""
    return await service.list_ratings(content_id)


# Recommendation endpoints


@router.post(
    "/content/{content_id}/recommendations",
    response_model=ContentRecommendationResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(get_admin_identity)],
)
async def add_recommendation(
    content_id: UUID,
    request: ContentRecommendationCreateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Add recommendation for content."""
    return await service.add_recommendation(content_id, request)


@router.get(
    "/content/{content_id}/recommendations",
    response_model=list[ContentRecommendationResponse],
    dependencies=[Depends(require_visible_content)],
)
async def list_recommendations(
    content_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """List recommendations for content."""
    return await service.list_recommendations(content_id)


# Cast endpoints


@router.post(
    "/content/{content_id}/cast",
    response_model=CastMemberResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(get_admin_identity)],
)
async def add_cast_member(
    content_id: UUID,
    request: CastMemberCreateRequest,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """Add cast member to content."""
    return await service.add_cast_member(content_id, request)


@router.get(
    "/content/{content_id}/cast",
    response_model=list[CastMemberResponse],
    dependencies=[Depends(require_visible_content)],
)
async def list_cast(
    content_id: UUID,
    service: Annotated[ContentService, Depends(get_content_service)],
):
    """List cast for content."""
    return await service.list_cast(content_id)


@router.post(
    "/reindex",
    status_code=status.HTTP_501_NOT_IMPLEMENTED,
    dependencies=[Depends(get_admin_identity)],
)
async def start_reindex() -> None:
    """Catalog reindex is not implemented here (#116, #1138).

    The real reindex is search-service ``POST /api/v1/search/reindex``
    (admin-only, lock-protected). This route is admin-only and refuses
    honestly: no job is created or retained, so the caller is never handed a
    job id for work that will not happen.
    """
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail=(
            "Catalog reindex is not implemented here; "
            "use search-service POST /api/v1/search/reindex"
        ),
    )


@router.post("/title-versions/{upload_id}/approve", response_model=TitleVersionResponse)
async def approve_title_version(
    upload_id: UUID,
    admin_id: Annotated[str, Depends(get_admin_identity)],
    session: Annotated[AsyncSession, Depends(db_manager.get_session)],
):
    """Make one processed upload the version viewers play (admin-only).

    Until then a new or replaced file is not playable, and the previous
    approved version keeps playing.
    """
    try:
        return await approve_version(session, upload_id, UUID(admin_id))
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ApprovalRefused as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
