"""支付宝 SDK 的薄封装。

设计目标：
- 只在真正需要下单/查单时才导入 `alipay-sdk-python`，没装 SDK 时应用照样能启动，
  只是把「去付款」按钮降级成「支付未配置」提示。
- 对外只暴露 4 个动作：生成收银台表单、查单、关单、验签异步通知。
- 私钥/公钥统一接受「裸 base64」或「完整 PEM」两种写法，内部统一成 SDK 需要的格式。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PAID_STATUSES = frozenset({"TRADE_SUCCESS", "TRADE_FINISHED"})
# 退款/关单/分账类通知可能带这些字段，不能当成付款成功
NON_PAYMENT_MARKERS = ("out_biz_no", "gmt_refund", "refund_fee")


class PaymentError(Exception):
    """支付链路里的可预期错误（签名失败、支付宝返回业务错误等）。"""


class PaymentNotConfigured(PaymentError):
    """缺少 app_id / 密钥时抛出，用于把失败原因说清楚。"""


def _strip_pem_markers(value: str) -> str:
    lines = [
        line.strip()
        for line in value.strip().splitlines()
        if line.strip() and not line.strip().startswith("-----")
    ]
    return "".join(lines)


def _read_key_text(raw: str) -> str:
    """支持 `ALIPAY_APP_PRIVATE_KEY=@/path/to/key.pem` 的写法，避免把长密钥塞进服务器配置。"""
    raw = (raw or "").strip()
    if raw.startswith("@"):
        return Path(raw[1:]).expanduser().read_text(encoding="utf-8").strip()
    return raw


def _import_crypto_key(pem: str, *, private: bool):
    from Crypto.PublicKey import RSA

    try:
        return RSA.import_key(pem)
    except (ValueError, IndexError, TypeError) as exc:  # pragma: no cover - 只在配置写错时触发
        kind = "应用私钥" if private else "支付宝公钥"
        raise PaymentNotConfigured(f"{kind}格式无法识别，请粘贴完整 PEM 或裸 base64") from exc


def normalize_private_key(raw: str) -> str:
    """把任意常见格式的应用私钥转换成一行的 PKCS#1 base64（SDK 需要这个形态）。"""
    text = _read_key_text(raw)
    if not text:
        raise PaymentNotConfigured("未配置 ALIPAY_APP_PRIVATE_KEY")
    if not text.lstrip().startswith("-----"):
        # 裸 base64 就是 PKCS#1 的 DER，直接交给 SDK 自己补 marker
        key = _import_crypto_key(
            f"-----BEGIN RSA PRIVATE KEY-----\n{_strip_pem_markers(text)}\n-----END RSA PRIVATE KEY-----",
            private=True,
        )
    else:
        key = _import_crypto_key(text, private=True)
    exported = key.export_key().decode("utf-8")
    return _strip_pem_markers(exported)


def normalize_public_key(raw: str) -> str:
    """支付宝公钥统一成 SubjectPublicKeyInfo（PUBLIC KEY）的一行 base64。"""
    text = _read_key_text(raw)
    if not text:
        raise PaymentNotConfigured("未配置 ALIPAY_PUBLIC_KEY")
    if not text.lstrip().startswith("-----"):
        key = _import_crypto_key(
            f"-----BEGIN PUBLIC KEY-----\n{_strip_pem_markers(text)}\n-----END PUBLIC KEY-----",
            private=False,
        )
    else:
        key = _import_crypto_key(text, private=False)
    return _strip_pem_markers(key.export_key().decode("utf-8"))


def amount_matches(expected_cents: int, total_amount: Any) -> bool:
    """比较「分」与支付宝返回的「元」字符串，全程不碰浮点。"""
    text = str(total_amount or "").strip()
    if not text:
        return False
    try:
        yuan, _, cents = text.partition(".")
        cents = (cents + "00")[:2]
        return int(yuan) * 100 + int(cents) == expected_cents
    except ValueError:
        return False


def is_paid_notification(params: Mapping[str, str]) -> bool:
    """只有付款成功、且不是退款/关单/分账事件时才算付款。"""
    if str(params.get("trade_status", "")) not in PAID_STATUSES:
        return False
    return not any(params.get(marker) for marker in NON_PAYMENT_MARKERS)


_RESPONSE_FIELDS = (
    "code",
    "msg",
    "sub_code",
    "sub_msg",
    "trade_status",
    "total_amount",
    "trade_no",
    "buyer_user_id",
    "out_trade_no",
    "fund_change",
)


def _response_fields(response: Any) -> dict[str, str]:
    """把 SDK 的返回值统一成字段字典。

    `alipay-sdk-python` 的 `execute()` 验签通过后返回的是**响应节点的 JSON 字符串**，
    而不是响应对象；只有少数版本才会给对象。两种都要吃得下。
    """
    if isinstance(response, str):
        try:
            payload = json.loads(response)
        except ValueError as exc:
            raise PaymentError(f"支付宝返回无法解析：{response[:120]}") from exc
        if not isinstance(payload, dict):
            raise PaymentError(f"支付宝返回格式异常：{response[:120]}")
        return {str(key): "" if value is None else str(value) for key, value in payload.items()}
    if isinstance(response, dict):
        return {str(key): "" if value is None else str(value) for key, value in response.items()}
    return {name: str(getattr(response, name, "") or "") for name in _RESPONSE_FIELDS}



class AlipayGateway:
    """AI 网页应用收款（`alipay.trade.page.pay`）的最小可用封装。"""

    def __init__(
        self,
        *,
        app_id: str = "",
        app_private_key: str = "",
        alipay_public_key: str = "",
        server_url: str = "https://openapi-sandbox.dl.alipaydev.com/gateway.do",
        notify_url: str = "",
        return_url: str = "",
        seller_id: str = "",
    ) -> None:
        self.app_id = (app_id or "").strip()
        self._private_key_raw = app_private_key or ""
        self._public_key_raw = alipay_public_key or ""
        self.server_url = server_url or "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
        self.notify_url = (notify_url or "").strip()
        self.return_url = (return_url or "").strip()
        self.seller_id = (seller_id or "").strip()
        self._private_key: str | None = None
        self._public_key: str | None = None
        self._client: Any | None = None

    # ---- 配置状态 -----------------------------------------------------

    @property
    def missing_fields(self) -> list[str]:
        missing = []
        if not self.app_id:
            missing.append("ALIPAY_APP_ID")
        if not self._private_key_raw.strip():
            missing.append("ALIPAY_APP_PRIVATE_KEY")
        if not self._public_key_raw.strip():
            missing.append("ALIPAY_PUBLIC_KEY")
        return missing

    @property
    def configured(self) -> bool:
        return not self.missing_fields

    def describe(self) -> str:
        if self.configured:
            mode = "沙箱" if "sandbox" in self.server_url or "alipaydev" in self.server_url else "生产"
            return f"已配置（{mode}环境，app_id={self.app_id}）"
        return "未配置：" + "、".join(self.missing_fields)

    # ---- 懒加载 SDK ---------------------------------------------------

    @property
    def private_key(self) -> str:
        if self._private_key is None:
            self._private_key = normalize_private_key(self._private_key_raw)
        return self._private_key

    @property
    def public_key(self) -> str:
        if self._public_key is None:
            self._public_key = normalize_public_key(self._public_key_raw)
        return self._public_key

    def _require_sdk(self):
        try:
            from alipay.aop.api.AlipayClientConfig import AlipayClientConfig
            from alipay.aop.api.DefaultAlipayClient import DefaultAlipayClient
        except ImportError as exc:  # pragma: no cover - 依赖缺失时
            raise PaymentNotConfigured(
                "未安装 alipay-sdk-python，请先执行 pip install -r requirements.txt"
            ) from exc
        return AlipayClientConfig, DefaultAlipayClient

    @property
    def client(self):
        if not self.configured:
            raise PaymentNotConfigured("支付宝支付未配置：" + "、".join(self.missing_fields))
        if self._client is None:
            AlipayClientConfig, DefaultAlipayClient = self._require_sdk()
            config = AlipayClientConfig()
            config.server_url = self.server_url
            config.app_id = self.app_id
            config.app_private_key = self.private_key
            config.alipay_public_key = self.public_key
            config.charset = "utf-8"
            config.sign_type = "RSA2"
            self._client = DefaultAlipayClient(alipay_client_config=config)
        return self._client

    # ---- 下单 ---------------------------------------------------------

    def page_pay_form(self, *, out_trade_no: str, amount_yuan: str, subject: str) -> str:
        """返回支付宝收银台的 HTML 表单（浏览器渲染即自动提交）。"""
        from alipay.aop.api.domain.AlipayTradePagePayModel import AlipayTradePagePayModel
        from alipay.aop.api.request.AlipayTradePagePayRequest import AlipayTradePagePayRequest

        request = AlipayTradePagePayRequest()
        if self.notify_url:
            request.notify_url = self.notify_url
        if self.return_url:
            request.return_url = self.return_url
        model = AlipayTradePagePayModel()
        model.out_trade_no = out_trade_no
        model.total_amount = amount_yuan
        model.subject = subject
        model.product_code = "FAST_INSTANT_TRADE_PAY"
        request.biz_model = model
        try:
            # 必须是 page_execute：execute() 拿不到收银台表单
            return self.client.page_execute(request)
        except PaymentError:
            raise
        except Exception as exc:  # pragma: no cover - 网络/签名异常
            raise PaymentError(f"生成支付表单失败：{exc}") from exc

    # ---- 查单 ---------------------------------------------------------

    def query_trade(self, *, out_trade_no: str) -> dict[str, Any]:
        from alipay.aop.api.domain.AlipayTradeQueryModel import AlipayTradeQueryModel
        from alipay.aop.api.request.AlipayTradeQueryRequest import AlipayTradeQueryRequest

        request = AlipayTradeQueryRequest()
        model = AlipayTradeQueryModel()
        model.out_trade_no = out_trade_no
        request.biz_model = model
        try:
            response = self.client.execute(request)
        except PaymentError:
            raise
        except Exception as exc:  # pragma: no cover - 网络异常
            raise PaymentError(f"查询订单失败：{exc}") from exc

        fields = _response_fields(response)
        code = fields.get("code", "")
        if code != "10000":
            sub_code = fields.get("sub_code", "")
            # ACQ.TRADE_NOT_EXIST 表示用户还没付过，属于正常状态
            if sub_code == "ACQ.TRADE_NOT_EXIST":
                return {"trade_status": "WAIT_BUYER_PAY", "raw_code": sub_code}
            detail = f"{sub_code or code} {fields.get('sub_msg') or fields.get('msg')}".strip()
            raise PaymentError(f"查询订单失败：{detail}")
        return {
            "trade_status": fields.get("trade_status", ""),
            "total_amount": fields.get("total_amount", ""),
            "trade_no": fields.get("trade_no", ""),
            "buyer_id": fields.get("buyer_user_id", ""),
            "out_trade_no": fields.get("out_trade_no", "") or out_trade_no,
        }

    # ---- 关单 / 退款 --------------------------------------------------

    def close_trade(self, *, out_trade_no: str) -> None:
        from alipay.aop.api.domain.AlipayTradeCloseModel import AlipayTradeCloseModel
        from alipay.aop.api.request.AlipayTradeCloseRequest import AlipayTradeCloseRequest

        request = AlipayTradeCloseRequest()
        model = AlipayTradeCloseModel()
        model.out_trade_no = out_trade_no
        request.biz_model = model
        try:
            self.client.execute(request)
        except PaymentError:
            raise
        except Exception as exc:  # pragma: no cover
            raise PaymentError(f"关闭交易失败：{exc}") from exc

    def refund(self, *, out_trade_no: str, amount_yuan: str, reason: str = "") -> dict[str, Any]:
        """全额/部分退款。每次新退款必须换新的 out_request_no。"""
        from alipay.aop.api.domain.AlipayTradeRefundModel import AlipayTradeRefundModel
        from alipay.aop.api.request.AlipayTradeRefundRequest import AlipayTradeRefundRequest

        request = AlipayTradeRefundRequest()
        model = AlipayTradeRefundModel()
        model.out_trade_no = out_trade_no
        model.refund_amount = amount_yuan
        model.out_request_no = f"R{out_trade_no}"[:64]
        if reason:
            model.refund_reason = reason
        request.biz_model = model
        try:
            response = self.client.execute(request)
        except PaymentError:
            raise
        except Exception as exc:  # pragma: no cover
            raise PaymentError(f"退款失败：{exc}") from exc
        fields = _response_fields(response)
        code = fields.get("code", "")
        if code != "10000":
            raise PaymentError(f"退款失败：{fields.get('sub_msg') or code}")
        return {"fund_change": fields.get("fund_change", "")}

    # ---- 异步通知验签 -------------------------------------------------

    def verify_notify(self, params: Mapping[str, str]) -> bool:
        """按官方规则验签：剔除 sign / sign_type 和空值，其余按字典序拼 &k=v。"""
        signature = str(params.get("sign", "") or "")
        if not signature:
            return False
        from alipay.aop.api.util.SignatureUtils import get_sign_content, verify_with_rsa

        body = {
            key: value
            for key, value in params.items()
            if key not in ("sign", "sign_type") and str(value or "") != ""
        }
        if not body:
            return False
        content = get_sign_content(body)
        try:
            # rsa.verify 只接受 bytes，传字符串会抛 TypeError 被误判成验签失败
            return bool(verify_with_rsa(self.public_key, content.encode("utf-8"), signature))
        except Exception:  # pragma: no cover - 签名格式异常当作验签失败
            return False


def rsa2_sign(private_key_pem_body: str, content: str) -> str:
    """给测试和自检用：用应用私钥按 RSA2 生成签名。"""
    from alipay.aop.api.util.SignatureUtils import sign_with_rsa2

    return sign_with_rsa2(private_key_pem_body, content, "utf-8")


__all__ = [
    "AlipayGateway",
    "PaymentError",
    "PaymentNotConfigured",
    "PAID_STATUSES",
    "amount_matches",
    "is_paid_notification",
    "normalize_private_key",
    "normalize_public_key",
    "rsa2_sign",
]
