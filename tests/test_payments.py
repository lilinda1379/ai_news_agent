import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import ModelResponse, ToolCall
from app.config import AppConfig
from app.database import Database
from app.main import create_app
from app.payments.alipay import AlipayGateway, PaymentError
from app.payments.service import PaymentService
from app.services.digest import DigestService
from app.services.quota import QuotaExceeded


RSS_XML = b"""<rss version="2.0"><channel><item>
<title>Agent Update</title><link>https://example.com/agent</link>
<description>Details</description><pubDate>Tue, 27 Oct 2026 01:00:00 GMT</pubDate>
<source>Example AI</source></item></channel></rss>"""


class FakeRunner:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def run(self, system_prompt, task):
        if self.fail:
            raise RuntimeError("model unavailable")
        return SimpleNamespace(content="# 今日简报\n\n- [Agent](https://example.com/agent)", trace=[])


class FakeAlipayGateway:
    """不联网的假网关：只验证业务编排，签名/表单交给真实 SDK 的单测。"""

    def __init__(self, paid_on_query: bool = False) -> None:
        self.app_id = "2021000000000000"
        self.seller_id = ""
        self.notify_url = ""
        self.return_url = ""
        self.configured = True
        self.paid_on_query = paid_on_query
        self.forms: list[tuple[str, str, str]] = []

    def describe(self) -> str:
        return "已配置（测试环境）"

    def verify_notify(self, params) -> bool:
        return params.get("sign") == "GOOD"

    def page_pay_form(self, *, out_trade_no: str, amount_yuan: str, subject: str) -> str:
        self.forms.append((out_trade_no, amount_yuan, subject))
        return f"<form action='https://alipay.example'>{out_trade_no}</form>"

    def query_trade(self, *, out_trade_no: str):
        if self.paid_on_query:
            return {
                "trade_status": "TRADE_SUCCESS",
                "total_amount": "9.90",
                "trade_no": "T-QUERY",
                "out_trade_no": out_trade_no,
            }
        return {"trade_status": "WAIT_BUYER_PAY"}


def make_db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "pay.db")
    database.initialize()
    return database


def make_payments(tmp_path: Path, gateway=None):
    database = make_db(tmp_path)
    gateway = gateway or FakeAlipayGateway()
    return database, PaymentService(database, gateway), gateway


def notify_params(out_trade_no: str, **overrides) -> dict[str, str]:
    params = {
        "out_trade_no": out_trade_no,
        "total_amount": "9.90",
        "trade_status": "TRADE_SUCCESS",
        "trade_no": "T-1",
        "app_id": "2021000000000000",
        "sign": "GOOD",
        "sign_type": "RSA2",
    }
    params.update(overrides)
    return params


# ---- 免费额度与扣次 ---------------------------------------------------


def test_free_quota_then_credit_pack(tmp_path):
    database = make_db(tmp_path)
    service = DigestService(database, FakeRunner())
    settings = database.get_settings()

    for _ in range(3):
        digest = service.generate("manual", buyer_vid="vid-a", settings=settings)
        assert digest["status"] == "completed"
        assert digest["quota_kind"] == "free"

    with pytest.raises(QuotaExceeded):
        service.generate("manual", buyer_vid="vid-a", settings=settings)

    database.add_credits("vid-a", 2, "purchase")
    paid = service.generate("manual", buyer_vid="vid-a", settings=settings)
    assert paid["quota_kind"] == "credits"
    assert database.credit_balance("vid-a") == 1


def test_failed_generation_refunds_credit(tmp_path):
    database = make_db(tmp_path)
    ok_service = DigestService(database, FakeRunner())
    settings = database.get_settings()
    for _ in range(3):
        ok_service.generate("manual", buyer_vid="vid-a", settings=settings)

    database.add_credits("vid-a", 1, "purchase")
    broken = DigestService(database, FakeRunner(fail=True))
    with pytest.raises(RuntimeError):
        broken.generate("manual", buyer_vid="vid-a", settings=settings)

    assert database.credit_balance("vid-a") == 1


def test_quota_exceeded_returns_402(tmp_path):
    config = AppConfig(
        openai_api_key="test-key",
        openai_base_url="https://llm.example/v1",
        openai_model="test-model",
        feishu_webhook_url="",
        database_path=tmp_path / "agent.db",
        workspace_root=tmp_path / "workspace",
        app_timezone="Asia/Shanghai",
    )
    responses = []
    for _ in range(4):
        responses.append(
            ModelResponse(
                content=None,
                tool_calls=[ToolCall("call-1", "search_news", '{"query":"AI Agent","limit":5}')],
            )
        )
        responses.append(
            ModelResponse(content="# 简报\n\n- [x](https://example.com/agent)", tool_calls=[])
        )

    class QueueGateway:
        def complete(self, messages, tools):
            return responses.pop(0)

    app = create_app(config, gateway=QueueGateway(), news_fetch=lambda _: RSS_XML)
    with TestClient(app) as client:
        statuses = [client.post("/api/digests/generate").status_code for _ in range(4)]

    assert statuses == [201, 201, 201, 402]


# ---- 下单 / 通知 / 查单 ------------------------------------------------


def test_checkout_creates_order_and_form(tmp_path):
    database, payments, gateway = make_payments(tmp_path)

    out_trade_no, form = payments.create_checkout("vid-a", "pack_10")

    order = database.get_order(out_trade_no)
    assert order["status"] == "created"
    assert order["amount_cents"] == 990
    assert order["credits"] == 10
    assert gateway.forms == [(out_trade_no, "9.90", "每日AI新闻助手 10次简报包")]
    assert out_trade_no in form


def test_checkout_rejects_unknown_sku(tmp_path):
    _database, payments, _gateway = make_payments(tmp_path)
    with pytest.raises(Exception):
        payments.create_checkout("vid-a", "pack_missing")


def test_notify_credits_once(tmp_path):
    database, payments, _gateway = make_payments(tmp_path)
    out_trade_no, _form = payments.create_checkout("vid-a", "pack_10")

    ok, body = payments.handle_notify(notify_params(out_trade_no))
    assert (ok, body) == (True, "success")
    assert database.credit_balance("vid-a") == 10
    assert database.get_order(out_trade_no)["status"] == "paid"

    # 支付宝会重发通知，第二次必须不重复加次数
    ok_again, body_again = payments.handle_notify(notify_params(out_trade_no))
    assert (ok_again, body_again) == (True, "success")
    assert database.credit_balance("vid-a") == 10


def test_notify_rejects_bad_signature(tmp_path):
    database, payments, _gateway = make_payments(tmp_path)
    out_trade_no, _form = payments.create_checkout("vid-a", "pack_10")

    ok, body = payments.handle_notify(notify_params(out_trade_no, sign="FORGED"))

    assert (ok, body) == (False, "fail")
    assert database.credit_balance("vid-a") == 0
    assert database.get_order(out_trade_no)["status"] == "created"


def test_notify_rejects_amount_mismatch(tmp_path):
    database, payments, _gateway = make_payments(tmp_path)
    out_trade_no, _form = payments.create_checkout("vid-a", "pack_10")

    ok, body = payments.handle_notify(notify_params(out_trade_no, total_amount="0.01"))

    assert (ok, body) == (False, "fail")
    assert database.credit_balance("vid-a") == 0


def test_notify_unknown_order_fails(tmp_path):
    _database, payments, _gateway = make_payments(tmp_path)
    ok, body = payments.handle_notify(notify_params("NA-NOT-EXIST"))
    assert (ok, body) == (False, "fail")


def test_query_fallback_marks_paid(tmp_path):
    database, payments, gateway = make_payments(tmp_path, FakeAlipayGateway(paid_on_query=True))
    out_trade_no, _form = payments.create_checkout("vid-a", "pack_10")

    order = payments.sync_order(out_trade_no)

    assert order["status"] == "paid"
    assert database.credit_balance("vid-a") == 10
    assert gateway.paid_on_query is True


def test_restore_moves_credits_to_new_browser(tmp_path):
    database, payments, _gateway = make_payments(tmp_path)
    out_trade_no, _form = payments.create_checkout("vid-a", "pack_10")
    payments.handle_notify(notify_params(out_trade_no))

    first = payments.restore(out_trade_no, "vid-b")
    assert first["restored"] is True
    assert database.credit_balance("vid-b") == 10

    # 同一订单不能无限次恢复
    again = payments.restore(out_trade_no, "vid-b")
    assert again["restored"] is False
    assert database.credit_balance("vid-b") == 10


# ---- 真实签名 ---------------------------------------------------------


def test_verify_notify_with_real_rsa_keypair():
    from Crypto.PublicKey import RSA
    from alipay.aop.api.util.SignatureUtils import get_sign_content, sign_with_rsa2

    key = RSA.generate(2048)
    private_pem = key.export_key().decode("utf-8")
    public_body = "".join(
        line
        for line in key.publickey().export_key().decode("utf-8").splitlines()
        if line and not line.startswith("-----")
    )
    private_body = "".join(
        line for line in private_pem.splitlines() if line and not line.startswith("-----")
    )

    params = {
        "app_id": "2021000000000000",
        "out_trade_no": "NA20261126000000ABCD",
        "trade_status": "TRADE_SUCCESS",
        "total_amount": "9.90",
        "sign_type": "RSA2",
    }
    # 支付宝规则：待验签内容要排除 sign 与 sign_type，其余按字典序拼接
    signed_body = {key: value for key, value in params.items() if key != "sign_type"}
    signature = sign_with_rsa2(private_body, get_sign_content(signed_body), "utf-8")

    gateway = AlipayGateway(
        app_id="2021000000000000",
        app_private_key=private_pem,
        alipay_public_key=public_body,
    )
    assert gateway.verify_notify({**params, "sign": signature}) is True
    assert gateway.verify_notify({**params, "sign": signature, "total_amount": "0.01"}) is False


def test_gateway_reports_missing_config():
    gateway = AlipayGateway()
    assert gateway.configured is False
    assert gateway.missing_fields == [
        "ALIPAY_APP_ID",
        "ALIPAY_APP_PRIVATE_KEY",
        "ALIPAY_PUBLIC_KEY",
    ]


# ---- 页面 -------------------------------------------------------------


def test_pricing_page_lists_packs(tmp_path):
    config = AppConfig(
        openai_api_key="test-key",
        openai_base_url="https://llm.example/v1",
        openai_model="test-model",
        feishu_webhook_url="",
        database_path=tmp_path / "agent.db",
        workspace_root=tmp_path / "workspace",
        app_timezone="Asia/Shanghai",
        alipay_app_id="2021000000000000",
        alipay_app_private_key="placeholder",
        alipay_public_key="placeholder",
    )
    app = create_app(config, payment_gateway=FakeAlipayGateway())

    with TestClient(app) as client:
        page = client.get("/pricing")

    assert page.status_code == 200
    assert "10 次简报包" in page.text
    assert "30 次简报包" in page.text
    assert "/pay/pack_10" in page.text
    assert "1 次体验包" in page.text
    assert "/pay/pack_trial" in page.text


def test_trial_pack_costs_one_cent():
    """体验价档位必须落成 0.01 元；支付宝 total_amount 只认「元 + 两位小数」。"""
    from app.payments.skus import SKUS, get_sku

    trial = get_sku("pack_trial")
    assert trial is not None
    assert trial.credits == 1
    assert trial.amount_yuan == "0.01"
    assert trial.subject == "每日AI新闻助手 1次简报包"
    assert all(sku.amount_cents >= 1 for sku in SKUS.values())


def test_notify_route_is_not_swallowed_by_sku_route(tmp_path):
    """/pay/notify 必须命中通知处理，不能被 /pay/{sku_id} 抢走。"""
    config = AppConfig(
        openai_api_key="test-key",
        openai_base_url="https://llm.example/v1",
        openai_model="test-model",
        feishu_webhook_url="",
        database_path=tmp_path / "agent.db",
        workspace_root=tmp_path / "workspace",
        app_timezone="Asia/Shanghai",
        alipay_app_id="2021000000000000",
        alipay_app_private_key="placeholder",
        alipay_public_key="placeholder",
    )
    app = create_app(config, payment_gateway=FakeAlipayGateway())

    with TestClient(app) as client:
        response = client.post(
            "/pay/notify",
            data={
                "trade_status": "TRADE_SUCCESS",
                "out_trade_no": "NA-NOT-EXIST",
                "total_amount": "9.90",
                "sign": "FORGED",
            },
            follow_redirects=False,
        )

    assert response.status_code == 200
    assert response.text == "fail"


class _StubSdkClient:
    """假 SDK 客户端：真 SDK 的 execute() 返回响应节点的 JSON 字符串。"""

    def __init__(self, payload: str) -> None:
        self.payload = payload
        self.calls = 0

    def execute(self, request):
        self.calls += 1
        return self.payload


class _StubGateway(AlipayGateway):
    def __init__(self, payload: str) -> None:
        super().__init__(
            app_id="2021000000000000",
            app_private_key="placeholder",
            alipay_public_key="placeholder",
            server_url="https://openapi-sandbox.example/gateway.do",
        )
        self.stub = _StubSdkClient(payload)

    @property
    def configured(self) -> bool:  # 跳过密钥校验，只测响应解析
        return True

    @property
    def client(self):
        return self.stub


def test_query_trade_parses_sdk_json_string():
    """真实 SDK 的 execute() 返回 JSON 字符串，必须解析成字段而不是当成对象。"""
    payload = json.dumps(
        {
            "code": "10000",
            "msg": "Success",
            "trade_status": "TRADE_SUCCESS",
            "total_amount": "0.01",
            "trade_no": "2026112722001435150509239509",
            "buyer_user_id": "2088722121535150",
            "out_trade_no": "NA1",
        }
    )
    gateway = _StubGateway(payload)

    data = gateway.query_trade(out_trade_no="NA1")

    assert data["trade_status"] == "TRADE_SUCCESS"
    assert data["total_amount"] == "0.01"
    assert data["trade_no"] == "2026112722001435150509239509"
    assert gateway.stub.calls == 1


def test_query_trade_maps_missing_trade_to_waiting():
    gateway = _StubGateway(json.dumps({"code": "40004", "sub_code": "ACQ.TRADE_NOT_EXIST"}))

    assert gateway.query_trade(out_trade_no="NA2")["trade_status"] == "WAIT_BUYER_PAY"


def test_query_trade_raises_on_business_error():
    gateway = _StubGateway(
        json.dumps({"code": "40004", "sub_code": "ACQ.SYSTEM_ERROR", "sub_msg": "系统错误"})
    )

    with pytest.raises(PaymentError) as error:
        gateway.query_trade(out_trade_no="NA3")

    assert "系统错误" in str(error.value)

