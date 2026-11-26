CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    identity TEXT NOT NULL,
    topics_json TEXT NOT NULL,
    keywords_json TEXT NOT NULL,
    timezone TEXT NOT NULL,
    push_time TEXT NOT NULL,
    push_enabled INTEGER NOT NULL CHECK (push_enabled IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('manual', 'scheduled')),
    local_date TEXT NOT NULL,
    content_md TEXT,
    trace_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    push_status TEXT NOT NULL CHECK (push_status IN ('pending', 'sent', 'failed', 'skipped')),
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

INSERT OR IGNORE INTO settings (
    id, identity, topics_json, keywords_json, timezone,
    push_time, push_enabled, updated_at
) VALUES (
    1, 'AI 从业者', '["AI Agent"]', '[]', 'Asia/Shanghai',
    '09:00', 0, CURRENT_TIMESTAMP
);

-- 每个浏览器访客（buyer_vid）自己的订阅偏好；没有记录时回退到 settings 里的默认档案。
CREATE TABLE IF NOT EXISTS profiles (
    buyer_vid TEXT PRIMARY KEY,
    identity TEXT NOT NULL,
    topics_json TEXT NOT NULL,
    keywords_json TEXT NOT NULL,
    timezone TEXT NOT NULL,
    push_time TEXT NOT NULL,
    push_enabled INTEGER NOT NULL CHECK (push_enabled IN (0, 1)),
    updated_at TEXT NOT NULL
);

-- 支付宝订单。out_trade_no 是商户侧唯一单号，也是和支付宝对账的唯一锚点。
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    out_trade_no TEXT NOT NULL UNIQUE,
    buyer_vid TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    credits INTEGER NOT NULL CHECK (credits > 0),
    status TEXT NOT NULL CHECK (status IN ('created', 'paid', 'closed', 'failed')),
    alipay_trade_no TEXT,
    notify_payload TEXT,
    created_at TEXT NOT NULL,
    paid_at TEXT
);

-- 次数流水（append-only）。当前余额 = SUM(delta)，充值/消费/退款都只追加，不改历史。
CREATE TABLE IF NOT EXISTS credits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buyer_vid TEXT NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('purchase', 'consume', 'refund', 'adjust')),
    order_id INTEGER,
    digest_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_credits_vid ON credits (buyer_vid);
CREATE INDEX IF NOT EXISTS idx_orders_vid ON orders (buyer_vid);


