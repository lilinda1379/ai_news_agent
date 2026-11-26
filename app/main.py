from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from app.agent.loop import AgentRunner, ModelResponse, OpenAIChatGateway
from app.agent.tool_registry import ToolRegistry
from app.config import AppConfig
from app.database import Database
from app.payments.alipay import AlipayGateway
from app.payments.routes import BUYER_COOKIE, build_payment_router, current_vid
from app.payments.service import PaymentService
from app.services import quota
from app.services.digest import DigestService
from app.services.feishu import FeishuPush
from app.services.scheduler import DigestScheduler
from app.tools.filesystem import FilesystemTools
from app.tools.news import NewsSearchTool


APP_DIR = Path(__file__).parent
# 访客标识的有效期：半年，够长到不会频繁丢额度，又不至于永久
BUYER_COOKIE_MAX_AGE = 60 * 60 * 24 * 180


class MissingGateway:
    def complete(self, messages, tools) -> ModelResponse:
        raise RuntimeError("OPENAI_API_KEY is not configured")


class SettingsPayload(BaseModel):
    identity: str = Field(min_length=1, max_length=100)
    topics: list[str] = Field(min_length=1, max_length=10)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    timezone: str = "Asia/Shanghai"
    push_time: str = Field(default="09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    push_enabled: bool = False

    @field_validator("identity")
    @classmethod
    def clean_identity(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("identity is required")
        return value

    @field_validator("topics", "keywords")
    @classmethod
    def clean_terms(cls, values: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(value.strip() for value in values if value.strip()))
        if not cleaned and values:
            raise ValueError("terms cannot contain only whitespace")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("unknown timezone") from exc
        return value


def create_app(
    config: AppConfig | None = None,
    *,
    gateway: Any | None = None,
    news_fetch=None,
    push=None,
    scheduler=None,
    payment_gateway: AlipayGateway | None = None,
) -> FastAPI:
    config = config or AppConfig.from_env()
    database = Database(config.database_path)
    filesystem = FilesystemTools(config.workspace_root)
    news = NewsSearchTool(fetch=news_fetch)
    registry = ToolRegistry(filesystem, news)
    if gateway is None:
        gateway = (
            OpenAIChatGateway(config.openai_api_key, config.openai_base_url, config.openai_model)
            if config.openai_api_key
            else MissingGateway()
        )
    runner = AgentRunner(gateway, registry, max_steps=config.agent_max_steps)
    push_function = push or FeishuPush(config.feishu_webhook_url).send
    digest_service = DigestService(database, runner, push=push_function)
    digest_scheduler = scheduler or DigestScheduler(
        lambda: digest_service.generate("scheduled")
    )
    payments = PaymentService(
        database,
        payment_gateway
        or AlipayGateway(
            app_id=config.alipay_app_id,
            app_private_key=config.alipay_app_private_key,
            alipay_public_key=config.alipay_public_key,
            server_url=config.alipay_gateway,
            seller_id=config.alipay_seller_id,
        ),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        database.initialize()
        digest_scheduler.configure(database.get_settings())
        digest_scheduler.start()
        try:
            yield
        finally:
            digest_scheduler.shutdown()

    application = FastAPI(title="每日 AI 新闻助手 Agent", lifespan=lifespan)
    application.state.database = database
    application.state.digest_service = digest_service
    application.state.digest_scheduler = digest_scheduler
    application.state.payments = payments
    templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
    application.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

    @application.middleware("http")
    async def attach_buyer_vid(request: Request, call_next):
        """给每个浏览器发一个匿名 vid，用它记账免费额度和次数包（不做账号密码体系）。"""
        existing = request.cookies.get(BUYER_COOKIE)
        vid = existing or secrets.token_hex(16)
        request.state.buyer_vid = vid
        response = await call_next(request)
        if existing != vid:
            response.set_cookie(
                BUYER_COOKIE,
                vid,
                max_age=BUYER_COOKIE_MAX_AGE,
                httponly=True,
                samesite="lax",
                secure=config.public_base_url.startswith("https://"),
            )
        return response

    application.include_router(
        build_payment_router(
            templates=templates,
            database=database,
            payments=payments,
            config=config,
        )
    )

    def _settings_for(request: Request) -> dict[str, Any]:
        vid = current_vid(request)
        return database.get_profile(vid) or database.get_settings()

    def _local_date(settings: dict[str, Any]) -> str:
        return datetime.now(ZoneInfo(settings["timezone"])).date().isoformat()

    @application.get("/", response_class=HTMLResponse)
    def index(request: Request):
        vid = current_vid(request)
        settings = _settings_for(request)
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "settings": settings,
                "digests": database.list_digests_for_vid(vid),
                "balance": quota.describe_balance(database, vid, _local_date(settings)),
                "payments_enabled": config.payments_enabled,
                "paid_notice": request.query_params.get("paid", ""),
            },
        )

    @application.get("/health")
    def health() -> dict[str, str]:
        database.get_settings()
        return {"status": "ok"}

    @application.get("/api/settings")
    def get_settings(request: Request) -> dict[str, Any]:
        return _settings_for(request)

    @application.put("/api/settings")
    def put_settings(payload: SettingsPayload, request: Request) -> dict[str, Any]:
        values = payload.model_dump()
        vid = current_vid(request)
        saved = database.save_profile(vid, values) if vid else database.save_settings(values)
        # 定时推送只有站主那一份，保留全局设置并让调度器跟着更新
        global_settings = database.save_settings(values)
        digest_scheduler.configure(global_settings)
        return saved

    @application.post("/api/digests/generate", status_code=201)
    def generate_digest(request: Request) -> dict[str, Any]:
        try:
            return digest_service.generate(
                "manual",
                buyer_vid=current_vid(request),
                settings=_settings_for(request),
            )
        except quota.QuotaExceeded as exc:
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        except RuntimeError as exc:
            if "already running" in str(exc):
                raise HTTPException(status_code=409, detail="Agent is already running") from exc
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @application.get("/api/digests")
    def list_digests(request: Request, limit: int = 20) -> list[dict[str, Any]]:
        return database.list_digests_for_vid(current_vid(request), max(1, min(limit, 100)))

    @application.get("/api/balance")
    def get_balance(request: Request) -> dict[str, Any]:
        settings = _settings_for(request)
        return quota.describe_balance(database, current_vid(request), _local_date(settings))

    @application.get("/api/digests/{digest_id}")
    def get_digest(digest_id: int) -> dict[str, Any]:
        digest = database.get_digest(digest_id)
        if digest is None:
            raise HTTPException(status_code=404, detail="digest not found")
        return digest

    return application


app = create_app()

