"""支付宝 AI 付（Vibe Pay · AI 网页应用收款）接入层。"""

from app.payments.alipay import AlipayGateway, PaymentError, PaymentNotConfigured
from app.payments.service import PaymentService
from app.payments.skus import SKUS, Sku, get_sku

__all__ = [
    "AlipayGateway",
    "PaymentError",
    "PaymentNotConfigured",
    "PaymentService",
    "SKUS",
    "Sku",
    "get_sku",
]
