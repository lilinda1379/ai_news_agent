from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _env_int(name: str, default: int) -> int:
    """读正整数环境变量；空值/非法值回退默认，避免启动即崩。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


@dataclass(frozen=True)
class AppConfig:
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    feishu_webhook_url: str
    database_path: Path
    workspace_root: Path
    app_timezone: str
    agent_max_steps: int = 10
    # 支付宝 AI 网页应用收款
    alipay_app_id: str = ""
    alipay_app_private_key: str = ""
    alipay_public_key: str = ""
    alipay_gateway: str = "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
    alipay_seller_id: str = ""
    # 公网地址，用来拼 notify_url / return_url；留空则回落到请求自身的 host
    public_base_url: str = ""

    @classmethod
    def from_env(cls) -> "AppConfig":
        load_dotenv()
        return cls(
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            feishu_webhook_url=os.getenv("FEISHU_WEBHOOK_URL", ""),
            database_path=Path(os.getenv("DATABASE_PATH", "data/ai_news_agent.db")),
            workspace_root=Path(os.getenv("WORKSPACE_ROOT", "data/workspace")),
            app_timezone=os.getenv("APP_TIMEZONE", "Asia/Shanghai"),
            agent_max_steps=_env_int("AGENT_MAX_STEPS", 10),
            alipay_app_id=os.getenv("ALIPAY_APP_ID", "").strip(),
            alipay_app_private_key=os.getenv("ALIPAY_APP_PRIVATE_KEY", "").strip(),
            alipay_public_key=os.getenv("ALIPAY_PUBLIC_KEY", "").strip(),
            alipay_gateway=os.getenv(
                "ALIPAY_GATEWAY", "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
            ).strip(),
            alipay_seller_id=os.getenv("ALIPAY_SELLER_ID", "").strip(),
            public_base_url=os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"),
        )

    @property
    def payments_enabled(self) -> bool:
        """三个必填项齐了才认为支付可用，否则前端只展示价格、不展示付款按钮。"""
        return bool(self.alipay_app_id and self.alipay_app_private_key and self.alipay_public_key)

