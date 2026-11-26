"""订单 / 通知 / 查单的业务编排。

这一层不碰 SDK 细节（那是 `alipay.py`），也不碰 HTTP（那是 `routes.py`），
只负责：生成订单号 → 落库 → 交给支付宝 → 收到结果后把次数记到账上。
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.database import Database
from app.payments.alipay import (
    AlipayGateway,
    PaymentError,
    PaymentNotConfigured,
    amount_matches,
    is_paid_notification,
)
from app.payments.skus import Sku, get_sku


def new_out_trade_no() -> str:
    """商户订单号：只含大写字母和数字，长度固定 24，天然唯一。"""
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"NA{stamp}{secrets.token_hex(4).upper()}"


class PaymentService:
    def __init__(self, database: Database, gateway: AlipayGateway) -> None:
        self.database = database
        self.gateway = gateway

    # ---- 下单 ---------------------------------------------------------

    def create_checkout(
        self,
        buyer_vid: str,
        sku_id: str,
        *,
        notify_url: str = "",
        return_url: str = "",
    ) -> tuple[str, str]:
        """返回 (out_trade_no, 收银台 HTML)。配置不全时抛 PaymentNotConfigured。"""
        sku: Sku | None = get_sku(sku_id)
        if sku is None:
            raise PaymentError(f"未知的商品：{sku_id}")
        if not self.gateway.configured:
            raise PaymentNotConfigured(self.gateway.describe())

        out_trade_no = new_out_trade_no()
        self.database.create_order(
            out_trade_no,
            buyer_vid,
            sku.sku_id,
            sku.amount_cents,
            sku.credits,
        )
        gateway = self.gateway
        if notify_url:
            gateway.notify_url = notify_url
        if return_url:
            gateway.return_url = return_url
        try:
            form = gateway.page_pay_form(
                out_trade_no=out_trade_no,
                amount_yuan=sku.amount_yuan,
                subject=sku.subject,
            )
        except Exception:
            self.database.close_order(out_trade_no, status="failed")
            raise
        return out_trade_no, form

    # ---- 异步通知 -----------------------------------------------------

    def handle_notify(self, params: Mapping[str, str]) -> tuple[bool, str]:
        """返回 (是否处理成功, 给支付宝的纯文本响应)。只有返回 success 才会停止重试。"""
        payload = {str(key): str(value) for key, value in params.items()}
        out_trade_no = payload.get("out_trade_no", "")
        if not out_trade_no:
            return False, "fail"
        try:
            if not self.gateway.verify_notify(payload):
                return False, "fail"
            if payload.get("app_id") and payload["app_id"] != self.gateway.app_id:
                return False, "fail"
            order = self.database.get_order(out_trade_no)
            if order is None:
                return False, "fail"
            if not amount_matches(int(order["amount_cents"]), payload.get("total_amount")):
                return False, "fail"
            if self.gateway.seller_id:
                seller = payload.get("seller_id", "")
                if seller and seller != self.gateway.seller_id:
                    return False, "fail"

            trade_status = payload.get("trade_status", "")
            if is_paid_notification(payload):
                self._mark_paid(order, payload)
            elif trade_status == "TRADE_CLOSED":
                self.database.close_order(out_trade_no, status="closed")
            # WAIT_BUYER_PAY 等其他状态：什么都不做，但要回 success 停止重试
            return True, "success"
        except Exception:  # 通知里任何异常都要回 fail，让支付宝重试
            return False, "fail"

    def _mark_paid(self, order: Mapping[str, Any], payload: Mapping[str, str]) -> bool:
        """幂等入账：只有第一次成功把订单改成 paid 时才加次数。"""
        out_trade_no = str(order["out_trade_no"])
        changed = self.database.mark_order_paid(
            out_trade_no,
            alipay_trade_no=str(payload.get("trade_no", "")),
            notify_payload=json.dumps(dict(payload), ensure_ascii=False),
        )
        if changed:
            self.database.add_credits(
                str(order["buyer_vid"]),
                int(order["credits"]),
                "purchase",
                order_id=int(order["id"]),
            )
        return changed

    # ---- 查单兜底 -----------------------------------------------------

    def sync_order(self, out_trade_no: str) -> dict[str, Any]:
        """主动查单。用户付完款但通知丢了/回跳先到，都靠这个把状态补上。"""
        order = self.database.get_order(out_trade_no)
        if order is None:
            raise PaymentError("订单不存在")
        if order["status"] == "paid":
            return order
        if not self.gateway.configured:
            return order
        result = self.gateway.query_trade(out_trade_no=out_trade_no)
        if is_paid_notification(result) or str(result.get("trade_status", "")) in (
            "TRADE_SUCCESS",
            "TRADE_FINISHED",
        ):
            if amount_matches(int(order["amount_cents"]), result.get("total_amount")):
                self._mark_paid(
                    order,
                    {
                        "trade_no": str(result.get("trade_no", "")),
                        "total_amount": str(result.get("total_amount", "")),
                        "trade_status": str(result.get("trade_status", "")),
                    },
                )
        elif str(result.get("trade_status", "")) == "TRADE_CLOSED":
            self.database.close_order(out_trade_no, status="closed")
        return self.database.get_order(out_trade_no) or order

    # ---- 换浏览器后找回次数 ---------------------------------------------

    def restore(self, out_trade_no: str, buyer_vid: str) -> dict[str, Any]:
        """清缓存/换浏览器丢了 vid 时，用订单号把已买次数挂到当前浏览器上。"""
        order = self.database.get_order(out_trade_no.strip())
        if order is None:
            raise PaymentError("没找到这个订单号，请检查是否输入正确")
        if order["status"] != "paid":
            # 可能用户付完立刻来恢复，先查一次阿里侧
            order = self.sync_order(out_trade_no.strip())
        if order["status"] != "paid":
            raise PaymentError("这个订单还没支付成功，无法恢复次数")
        if order["buyer_vid"] == buyer_vid:
            return {"restored": False, "credits": int(order["credits"]), "order": order}
        if self.database.credit_exists_for_order(buyer_vid, int(order["id"])):
            return {"restored": False, "credits": int(order["credits"]), "order": order}
        self.database.add_credits(
            buyer_vid,
            int(order["credits"]),
            "adjust",
            order_id=int(order["id"]),
        )
        return {"restored": True, "credits": int(order["credits"]), "order": order}


__all__ = ["PaymentService", "new_out_trade_no"]
