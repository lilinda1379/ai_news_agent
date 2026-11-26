from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Sku:
    """一个可售卖的次数包。金额统一用「分」存储，避免浮点误差。"""

    sku_id: str
    name: str
    credits: int
    amount_cents: int
    badge: str
    description: str

    @property
    def amount_yuan(self) -> str:
        """支付宝 total_amount 要求「元 + 两位小数」的字符串。"""
        return f"{self.amount_cents // 100}.{self.amount_cents % 100:02d}"

    @property
    def unit_price_yuan(self) -> str:
        return f"{self.amount_cents / self.credits / 100:.2f}"

    @property
    def subject(self) -> str:
        """订单标题：支付宝禁止 & = / 等特殊字符，这里只用中文和数字。"""
        return f"每日AI新闻助手 {self.credits}次简报包"


SKUS: dict[str, Sku] = {
    "pack_trial": Sku(
        sku_id="pack_trial",
        name="1 次体验包",
        credits=1,
        amount_cents=1,
        badge="体验价",
        description="0.01 元试一条，走完整条「生成 → 来源校验 → 推送」链路。",
    ),
    "pack_10": Sku(
        sku_id="pack_10",
        name="10 次简报包",
        credits=10,
        amount_cents=990,
        badge="轻量",
        description="适合偶尔补充阅读，买完即用，不过期。",
    ),
    "pack_30": Sku(
        sku_id="pack_30",
        name="30 次简报包",
        credits=30,
        amount_cents=2490,
        badge="更划算",
        description="日均一条的用量，单条更便宜，适合长期订阅。",
    ),
}


def get_sku(sku_id: str) -> Sku | None:
    return SKUS.get(sku_id)
