"""支付相关的 HTTP 路由。

约定：
- 页面类（价格页、回跳页）用 HTML；
- 异步通知 `POST /pay/notify` 必须回纯文本 `success`，返回别的东西支付宝会一直重试；
- 其余接口回 JSON，方便前端 fetch。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from app.config import AppConfig
from app.database import Database
from app.payments.alipay import PaymentError, PaymentNotConfigured
from app.payments.service import PaymentService
from app.payments.skus import SKUS, get_sku
from app.services import quota

BUYER_COOKIE = "na_vid"


def current_vid(request: Request) -> str:
    return getattr(request.state, "buyer_vid", "") or request.cookies.get(BUYER_COOKIE, "")


def _public_url(request: Request, config: AppConfig, path: str) -> str:
    if config.public_base_url:
        return f"{config.public_base_url}{path}"
    base = str(request.base_url).rstrip("/")
    return f"{base}{path}"


def build_payment_router(
    *,
    templates: Any,
    database: Database,
    payments: PaymentService,
    config: AppConfig,
) -> APIRouter:
    router = APIRouter()

    def _balance_context(request: Request) -> dict[str, Any]:
        vid = current_vid(request)
        settings = database.get_profile(vid) or database.get_settings()
        local_date = datetime.now(ZoneInfo(settings["timezone"])).date().isoformat()
        balance = quota.describe_balance(database, vid, local_date)
        return {
            "skus": list(SKUS.values()),
            "balance": balance,
            "payments_enabled": config.payments_enabled,
            "gateway_status": payments.gateway.describe(),
        }

    @router.get("/pricing")
    def pricing_page(request: Request):
        context = _balance_context(request)
        context["restored"] = request.query_params.get("restored", "")
        context["restore_error"] = request.query_params.get("restore_error", "")
        context["paid"] = request.query_params.get("paid", "")
        return templates.TemplateResponse(request=request, name="pricing.html", context=context)

    # 注意顺序：/pay/notify 必须注册在 /pay/{sku_id} 之前，否则 "notify"
    # 会被当成 sku_id 匹配掉，支付宝的异步通知永远进不来。
    @router.post("/pay/notify")
    async def payment_notify(request: Request):
        form = await request.form()
        _ok, body = payments.handle_notify({key: str(value) for key, value in form.items()})
        return PlainTextResponse(body, status_code=200)

    @router.get("/pay/return")
    def payment_return(request: Request):
        out_trade_no = request.query_params.get("out_trade_no", "")
        if out_trade_no:
            try:
                payments.sync_order(out_trade_no)
            except PaymentError:
                pass  # 回跳只是「支付结束」的信号，真正状态以查单/通知为准
        return RedirectResponse(f"/pricing?paid={quote(out_trade_no)}", status_code=303)

    @router.post("/pay/{sku_id}")
    def start_payment(sku_id: str, request: Request):
        vid = current_vid(request)
        sku = get_sku(sku_id)
        if sku is None or not vid:
            return RedirectResponse("/pricing?restore_error=" + quote("商品不存在"), status_code=303)
        try:
            out_trade_no, form = payments.create_checkout(
                vid,
                sku.sku_id,
                notify_url=_public_url(request, config, "/pay/notify"),
                return_url=_public_url(request, config, "/pay/return"),
            )
        except PaymentNotConfigured as exc:
            return RedirectResponse(
                "/pricing?restore_error=" + quote(f"支付还没配置好：{exc}"), status_code=303
            )
        except PaymentError as exc:
            return RedirectResponse("/pricing?restore_error=" + quote(str(exc)), status_code=303)
        # 直接把收银台表单吐给浏览器，表单一渲染就会自动提交到支付宝
        return HTMLResponse(form, headers={"X-Out-Trade-No": out_trade_no})

    @router.get("/api/orders/{out_trade_no}")
    def order_status(out_trade_no: str, request: Request):
        order = database.get_order(out_trade_no)
        if order is None or order["buyer_vid"] != current_vid(request):
            return JSONResponse({"error": "order not found"}, status_code=404)
        return JSONResponse(
            {
                "out_trade_no": order["out_trade_no"],
                "status": order["status"],
                "credits": order["credits"],
                "amount_cents": order["amount_cents"],
            }
        )

    @router.get("/restore")
    def restore_page():
        return RedirectResponse("/pricing", status_code=303)

    @router.post("/restore")
    async def restore_credits(request: Request):
        form = await request.form()
        out_trade_no = str(form.get("out_trade_no", "")).strip()
        vid = current_vid(request)
        if not out_trade_no:
            return RedirectResponse(
                "/pricing?restore_error=" + quote("请填写订单号"), status_code=303
            )
        try:
            result = payments.restore(out_trade_no, vid)
        except PaymentError as exc:
            return RedirectResponse("/pricing?restore_error=" + quote(str(exc)), status_code=303)
        if result.get("restored"):
            return RedirectResponse(f"/pricing?restored={result['credits']}", status_code=303)
        return RedirectResponse(
            "/pricing?restore_error=" + quote("这个订单已经恢复到当前浏览器了"), status_code=303
        )

    return router


__all__ = ["build_payment_router", "current_vid", "BUYER_COOKIE"]
