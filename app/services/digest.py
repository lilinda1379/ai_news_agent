from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo
from datetime import datetime

from app.agent.loop import AgentLoopError, AgentRunner
from app.agent.prompts import SYSTEM_PROMPT, build_digest_task
from app.database import Database
from app.services import quota


PushFunction = Callable[[str], str]


class DigestService:
    def __init__(
        self,
        database: Database,
        runner: AgentRunner,
        push: PushFunction | None = None,
    ) -> None:
        self.database = database
        self.runner = runner
        self.push = push
        # 调度任务和手动点击可能同时触发；同一时刻只允许跑一个 Agent
        self._run_lock = threading.Lock()

    def generate(
        self,
        trigger_type: str = "manual",
        *,
        buyer_vid: str = "",
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("generation already running")
        try:
            return self._generate_locked(trigger_type, buyer_vid, settings)
        finally:
            self._run_lock.release()

    def _generate_locked(
        self,
        trigger_type: str,
        buyer_vid: str,
        settings: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if settings is None:
            settings = self.database.get_profile(buyer_vid) or self.database.get_settings()
        local_date = datetime.now(ZoneInfo(settings["timezone"])).date().isoformat()
        # 先算额度再落库：额度不够时不该留下一条 running 记录。
        # 定时任务是站主自己那条 09:00 推送，不参与访客的每日免费额度。
        quota_kind = (
            quota.plan_quota(self.database, buyer_vid, local_date)
            if trigger_type == "manual"
            else quota.QUOTA_FREE
        )
        digest_id = self.database.create_digest(trigger_type, local_date, buyer_vid, quota_kind)
        quota.charge(self.database, buyer_vid, digest_id, quota_kind)
        trace: list[dict[str, Any]] = []
        try:
            result = self.runner.run(
                SYSTEM_PROMPT,
                build_digest_task(settings, local_date),
            )
            trace = result.trace
            push_status = "skipped"
            if settings["push_enabled"] and self.push is not None:
                push_status = self.push(result.content)
            self.database.complete_digest(
                digest_id,
                content_md=result.content,
                trace=trace,
                push_status=push_status,
            )
            return self.database.get_digest(digest_id)
        except AgentLoopError as exc:
            quota.refund(self.database, buyer_vid, digest_id, quota_kind)
            self.database.fail_digest(digest_id, str(exc), exc.trace)
            raise
        except Exception as exc:
            quota.refund(self.database, buyer_vid, digest_id, quota_kind)
            self.database.fail_digest(digest_id, str(exc), trace)
            raise


