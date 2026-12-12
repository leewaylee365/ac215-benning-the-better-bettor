"""Compose service-owned routers and shared application lifecycle."""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from enum import Enum

from fastapi import FastAPI, HTTPException, Request, status

from market_intelligence.domain.game_replay import (
    GameReplayRepository,
)
from market_intelligence.domain.gameday import (
    GamedayRepository,
    GamedaySqlRepository,
)
from market_intelligence.services.core.accounts import install_subscriber_routes
from market_intelligence.services.core.content_storage import ContentStorage
from market_intelligence.services.core.contracts import (
    DocumentProcessor,
    SubmissionRepository,
    TaskEnqueuer,
)
from market_intelligence.services.core.deletion import (
    DeletionService,
)
from market_intelligence.services.core.pipeline_observability import (
    PipelineRepository,
)
from market_intelligence.services.core.processor import (
    ProcessingService,
)
from market_intelligence.services.core.qa import QuestionAnsweringService
from market_intelligence.services.core.rag_engine import RagEngine
from market_intelligence.services.core.repository import NewsRepository
from market_intelligence.services.core.source_evaluation import SourceEvaluationService
from market_intelligence.services.core.task_queue import CloudTaskQueue
from market_intelligence.shared.auth import (
    TokenVerifier,
    verify_google_id_token,
)
from market_intelligence.shared.config import Settings
from market_intelligence.shared.database import Database
from market_intelligence.shared.gemini_client import create_gemini_client
from market_intelligence.shared.subscribers import (
    SubscriberRepository,
    SubscriberStore,
    require_subscriber,
)

logger = logging.getLogger(__name__)


class ServiceProfile(str, Enum):
    MONOLITH = "monolith"
    CORE = "core"
    GAMETIME = "gametime"
    GAMEPLAN = "gameplan"
    GAMEHUT = "gamehut"
    PLAYERINTEL = "playerintel"


def create_app(
    *,
    service: ServiceProfile | str = ServiceProfile.MONOLITH,
    settings: Settings | None = None,
    repository: SubmissionRepository | None = None,
    task_enqueuer: TaskEnqueuer | None = None,
    processor: DocumentProcessor | None = None,
    deletion_service: DeletionService | None = None,
    qa_service: QuestionAnsweringService | None = None,
    source_evaluator: SourceEvaluationService | None = None,
    content_storage: ContentStorage | None = None,
    pipeline_repository: PipelineRepository | None = None,
    gameday_repository: GamedayRepository | None = None,
    game_replay_repository: GameReplayRepository | None = None,
    gameplan_repository=None,
    betting_agent_repository=None,
    subscriber_repository: SubscriberStore | None = None,
    playerintel_repository=None,
    askmike_service=None,
    playerintel_rag_repository=None,
    token_verifier: TokenVerifier = verify_google_id_token,
) -> FastAPI:
    profile = ServiceProfile(service)
    serves_core = profile in {ServiceProfile.MONOLITH, ServiceProfile.CORE}
    runtime_settings = settings or Settings.from_env()
    create_cloud_processor = repository is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        try:
            if profile == ServiceProfile.PLAYERINTEL:
                runtime_settings.validate_database()
            elif not serves_core:
                runtime_settings.validate_interactive()
            if serves_core and app.state.repository is None:
                runtime_settings.validate_submission()
                database = Database(runtime_settings)
                app.state.database = database
                app.state.repository = NewsRepository(database)
            if serves_core and app.state.task_enqueuer is None:
                app.state.task_enqueuer = CloudTaskQueue(runtime_settings)
            if serves_core and app.state.processor is None and create_cloud_processor:
                runtime_settings.validate_processing()
                storage = app.state.content_storage or ContentStorage(
                    runtime_settings.content_bucket
                )
                rag_project, rag_region = _rag_scope(
                    runtime_settings.rag_corpus_resource_name
                )
                rag_engine = RagEngine(project_id=rag_project, region=rag_region)
                gemini_client = create_gemini_client(runtime_settings)
                app.state.processor = ProcessingService(
                    settings=runtime_settings,
                    repository=app.state.repository,
                    content_storage=storage,
                    rag_engine=rag_engine,
                    gemini_client=gemini_client,
                )
                app.state.content_storage = storage
                app.state.qa_service = QuestionAnsweringService(
                    rag_engine=rag_engine,
                    repository=app.state.repository,
                    gemini_client=gemini_client,
                    model_name=runtime_settings.gemini_model,
                    corpus_name=runtime_settings.rag_corpus_resource_name,
                )
                app.state.source_evaluator = SourceEvaluationService(
                    repository=app.state.repository,
                    gemini_client=gemini_client,
                    model_name=runtime_settings.gemini_model,
                )
                if app.state.deletion_service is None:
                    app.state.deletion_service = DeletionService(
                        repository=app.state.repository,
                        content_storage=storage,
                        rag_engine=rag_engine,
                    )
            yield
        finally:
            chat_client = getattr(app.state, "askmike_client", None)
            if chat_client is not None:
                chat_client.close()
            database: Database | None = app.state.database
            if database is not None:
                database.close()
            gameday_database: Database | None = app.state.gameday_database
            if gameday_database is not None and gameday_database is not database:
                gameday_database.close()

    app = FastAPI(
        title="Better Bettor Market Intelligence",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.service_profile = profile
    app.state.settings = runtime_settings
    app.state.token_verifier = token_verifier
    app.state.repository = repository
    app.state.task_enqueuer = task_enqueuer
    app.state.processor = processor
    app.state.deletion_service = deletion_service
    app.state.qa_service = qa_service
    app.state.source_evaluator = source_evaluator
    app.state.content_storage = content_storage
    app.state.database = None
    app.state.gameday_database = None
    app.state.pipeline_repository = pipeline_repository
    app.state.gameday_repository = gameday_repository
    app.state.game_replay_repository = game_replay_repository
    app.state.gameplan_repository = gameplan_repository
    app.state.betting_agent_repository = betting_agent_repository
    app.state.subscriber_repository = subscriber_repository
    app.state.playerintel_repository = playerintel_repository
    app.state.askmike_service = askmike_service
    app.state.playerintel_rag_repository = playerintel_rag_repository
    app.state.askmike_client = None

    def primary_database() -> Database:
        if app.state.database is None:
            app.state.database = Database(runtime_settings)
        return app.state.database

    def subscriber_store():
        if app.state.subscriber_repository is None:
            app.state.subscriber_repository = SubscriberRepository(primary_database())
        return app.state.subscriber_repository

    if profile == ServiceProfile.PLAYERINTEL:
        from market_intelligence.services.playerintel.repository import (
            PlayerintelRepository,
        )
        from market_intelligence.services.playerintel.routes import (
            install_routes as install_playerintel,
        )

        def playerintel_store():
            if app.state.playerintel_repository is None:
                app.state.playerintel_repository = PlayerintelRepository(
                    primary_database()
                )
            return app.state.playerintel_repository

        install_playerintel(app, playerintel_store)

    app.state.subscriber_store = subscriber_store
    if serves_core:
        install_subscriber_routes(app, subscriber_store)

    from market_intelligence.domain.plans import GameplanRepository
    from market_intelligence.services.core.betting_agent import (
        BettingAgentRepository,
    )
    from market_intelligence.services.core.betting_agent import (
        install_routes as install_betting_agent_routes,
    )

    def gameplan_store():
        if app.state.gameplan_repository is None:
            app.state.gameplan_repository = GameplanRepository(primary_database())
        return app.state.gameplan_repository

    plan_installers = []
    if profile in {ServiceProfile.MONOLITH, ServiceProfile.GAMEPLAN}:
        from market_intelligence.services.gameplan.routes import (
            install_routes as install_gameplan,
        )

        plan_installers.append(install_gameplan)
    if profile in {ServiceProfile.MONOLITH, ServiceProfile.GAMEHUT}:
        from market_intelligence.services.gamehut.routes import (
            install_routes as install_gamehut,
        )

        plan_installers.append(install_gamehut)
    for install_plan_routes in plan_installers:
        install_plan_routes(app, gameplan_store)
        install_plan_routes(
            app,
            gameplan_store,
            prefix="/api/v1/subscribers/gameplan",
            authorize=require_subscriber,
        )

    def betting_agent_store():
        if app.state.betting_agent_repository is None:
            database = app.state.database
            if database is None:
                database = Database(runtime_settings)
                app.state.database = database
            app.state.betting_agent_repository = BettingAgentRepository(database)
        return app.state.betting_agent_repository

    if serves_core:
        install_betting_agent_routes(app, betting_agent_store, gameplan_store)

    @app.middleware("http")
    async def private_pipeline_responses(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-MI-Service"] = profile.value
        if request.url.path.startswith(
            (
                "/api/v1/subscribers/",
                "/api/v1/pipelines/",
                "/api/v1/gameday/",
                "/api/v1/gamereplay/",
                "/api/v1/gameplan/",
                "/api/v1/betting-agent/",
                "/api/v1/playerintel/",
            )
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    def gameday_database() -> Database:
        if not (
            runtime_settings.gameday_database_user
            or runtime_settings.gameday_database_url
        ):
            return primary_database()
        if app.state.gameday_database is None:
            app.state.gameday_database = Database(
                replace(
                    runtime_settings,
                    database_user=(
                        runtime_settings.gameday_database_user
                        or runtime_settings.database_user
                    ),
                    database_url=runtime_settings.gameday_database_url,
                )
            )
        return app.state.gameday_database

    def gameday_store() -> GamedayRepository:
        if app.state.gameday_repository is None:
            app.state.gameday_repository = GamedaySqlRepository(gameday_database())
        return app.state.gameday_repository

    if profile == ServiceProfile.PLAYERINTEL:
        from market_intelligence.services.playerintel.askmike import (
            AskMikeService, install_routes as install_askmike, rag_scope,
        )
        from market_intelligence.services.playerintel.rag_repository import PlayerintelRagRepository
        chat_lock = threading.Lock()

        def rag_repository():
            if app.state.playerintel_rag_repository is None:
                app.state.playerintel_rag_repository = PlayerintelRagRepository(primary_database())
            return app.state.playerintel_rag_repository

        def chat_service():
            with chat_lock:
                if app.state.askmike_service is None:
                    project, region = rag_scope(runtime_settings)
                    if not runtime_settings.gemini_model:
                        raise ValueError("GEMINI_MODEL is required for askDilzafer.")
                    rag = RagEngine(project_id=project, region=region)
                    repository = rag_repository()
                    client = create_gemini_client(runtime_settings)
                    app.state.askmike_client = client
                    app.state.askmike_service = AskMikeService(
                        rag_engine=rag, repository=repository, gemini_client=client,
                        model_name=runtime_settings.gemini_model,
                        corpus_name=runtime_settings.playerintel_rag_corpus,
                    )
            return app.state.askmike_service

        install_askmike(app, gameday_store=gameday_store, chat_service=chat_service, budget_store=rag_repository)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", include_in_schema=False)
    def ready() -> dict[str, str]:
        try:
            databases = [primary_database()]
            if profile in {
                ServiceProfile.MONOLITH,
                ServiceProfile.CORE,
                ServiceProfile.GAMETIME,
            } and (
                runtime_settings.gameday_database_url
                or runtime_settings.gameday_database_user
            ):
                databases.append(gameday_database())
            for database in dict.fromkeys(databases):
                with database.connection() as connection:
                    cursor = connection.cursor()
                    try:
                        cursor.execute("SELECT 1")
                        cursor.fetchone()
                        if profile == ServiceProfile.PLAYERINTEL:
                            cursor.execute(
                                """SELECT s.signal_id,a.source_url
                                   FROM market_intel.playerintel_signals s
                                   JOIN market_intel.playerintel_articles a USING (article_id)
                                   LIMIT 0"""
                            )
                    finally:
                        cursor.close()
                        connection.rollback()
        except Exception:
            logger.warning("Market intelligence database readiness check failed")
            raise HTTPException(503, "Database is temporarily unavailable.") from None
        return {"status": "ready"}

    if profile == ServiceProfile.PLAYERINTEL:
        @app.get("/ready/askdilzafer", include_in_schema=False)
        def chat_ready() -> dict[str, str]:
            try:
                rag_scope(runtime_settings)
                if not all((runtime_settings.oauth_client_id, runtime_settings.project_id,
                            runtime_settings.region, runtime_settings.gemini_model,
                            runtime_settings.rag_corpus_resource_name)):
                    raise ValueError("askDilzafer configuration is incomplete")
                with primary_database().connection() as connection:
                    cursor = connection.cursor()
                    try:
                        cursor.execute(
                            """SELECT a.subscriber_id, a.created_at
                               FROM market_intel.subscriber_accounts a
                               JOIN market_intel.subscriber_invitations i ON i.email = a.invitation_email
                               WHERE a.google_subject = %s AND i.active IS TRUE LIMIT 0""",
                            ("readiness-check",),
                        )
                        cursor.execute("SELECT signal_id, corpus_name, source_uri, rag_file_name FROM market_intel.playerintel_rag_files LIMIT 0")
                        cursor.execute(
                            """SELECT has_table_privilege(current_user, 'market_intel.askmike_usage', 'SELECT'),
                                      has_table_privilege(current_user, 'market_intel.askmike_usage', 'INSERT'),
                                      has_table_privilege(current_user, 'market_intel.askmike_usage', 'UPDATE')"""
                        )
                        if not all(cursor.fetchone()):
                            raise ValueError("askDilzafer budget grants are incomplete")
                    finally:
                        cursor.close()
                        connection.rollback()
                gameday_store().list_upcoming(as_of=datetime.now(timezone.utc), limit=1, offset=0)
            except Exception:
                logger.warning("askDilzafer readiness check failed", exc_info=True)
                raise HTTPException(503, "askDilzafer configuration or database access is unavailable.") from None
            return {"status": "ready"}

    @app.get("/api/v1/config")
    def public_config() -> dict[str, str]:
        if not runtime_settings.oauth_client_id:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The analyst sign-in client is not configured.",
            )
        return {"oauth_client_id": runtime_settings.oauth_client_id}

    if serves_core:
        from market_intelligence.services.core.routes import (
            install_routes as install_core,
        )

        install_core(app, settings=runtime_settings, gameday_store=gameday_store)
    if profile in {ServiceProfile.MONOLITH, ServiceProfile.GAMETIME}:
        from market_intelligence.services.gametime.routes import (
            install_routes as install_gametime,
        )

        install_gametime(app, gameday_store)
    return app


def _rag_scope(corpus_name: str) -> tuple[str, str]:
    """Return (project, location) from a corpus resource name.

    The numeric project number avoids a Resource Manager lookup in the SDK.
    """
    parts = corpus_name.split("/")
    if len(parts) < 6 or parts[0] != "projects" or parts[2] != "locations":
        raise ValueError(f"Invalid RAG corpus resource name: {corpus_name}")
    return parts[1], parts[3]
