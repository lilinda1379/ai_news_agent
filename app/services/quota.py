"""免费额度与次数包扣减规则。

规则很简单，集中放一处：
- 每个访客（buyer_vid）每天免费 3 条（按本地日期统计「已完成」的简报）；
- 免费用完就扣次数包余额，余额为 0 时拒绝生成并给出购买引导；
- 扣减和退款都通过 credits 流水，余额永远是 SUM(delta)。
"""

from __future__ import annotations

from app.database import Database

FREE_DAILY_LIMIT = 3

QUOTA_FREE = "free"
QUOTA_CREDITS = "credits"


class QuotaExceeded(RuntimeError):
    """免费额度用完且次数包余额为 0。"""

    def __init__(self, message: str = "") -> None:
        super().__init__(
            message
            or f"今天的 {FREE_DAILY_LIMIT} 条免费简报已经用完了，买一个次数包就能继续生成。"
        )


def plan_quota(database: Database, buyer_vid: str, local_date: str) -> str:
    """决定这次生成算免费额度还是扣次数包；都不够就抛 QuotaExceeded。"""
    used_today = database.count_completed_digests(buyer_vid, local_date)
    if used_today < FREE_DAILY_LIMIT:
        return QUOTA_FREE
    if database.credit_balance(buyer_vid) <= 0:
        raise QuotaExceeded()
    return QUOTA_CREDITS


def charge(database: Database, buyer_vid: str, digest_id: int, quota_kind: str) -> None:
    if quota_kind == QUOTA_CREDITS:
        database.add_credits(buyer_vid, -1, "consume", digest_id=digest_id)


def refund(database: Database, buyer_vid: str, digest_id: int, quota_kind: str) -> None:
    """生成失败时把扣掉的那一次还回去。"""
    if quota_kind == QUOTA_CREDITS:
        database.add_credits(buyer_vid, 1, "adjust", digest_id=digest_id)


def describe_balance(database: Database, buyer_vid: str, local_date: str) -> dict[str, object]:
    used_today = database.count_completed_digests(buyer_vid, local_date)
    return {
        "free_limit": FREE_DAILY_LIMIT,
        "free_used": used_today,
        "free_left": max(0, FREE_DAILY_LIMIT - used_today),
        "credits": database.credit_balance(buyer_vid),
    }
