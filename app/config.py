import os

# Nhãn hiển thị -> mã bar của OKX
BARS = ["5m", "15m", "1H", "4H", "1D"]
OKX_BAR = {"5m": "5m", "15m": "15m", "1H": "1H", "4H": "4H", "1D": "1Dutc"}
BAR_SECS = {"5m": 300, "15m": 900, "1H": 3600, "4H": 14400, "1D": 86400}
WS_CHANNEL_TO_BAR = {f"candle{v}": k for k, v in OKX_BAR.items()}

DEFAULT_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
    "https://decrypt.co/feed",
    "https://news.google.com/rss/search?q=Federal+Reserve+OR+inflation+OR+CPI+OR+tariffs+OR+dollar+when:2d&hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/search?q=bitcoin+ETF+OR+crypto+regulation+OR+SEC+crypto+when:2d&hl=en-US&gl=US&ceid=US:en",
]


def _num(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, "") or default)
    except ValueError:
        return default


class Settings:
    INST_ID = os.getenv("INST_ID", "BTC-USDT-SWAP")
    OKX_REST_URL = os.getenv("OKX_REST_URL", "https://www.okx.com")
    OKX_WS_PUBLIC = os.getenv("OKX_WS_PUBLIC", "wss://ws.okx.com:8443/ws/v5/public")
    OKX_WS_BUSINESS = os.getenv("OKX_WS_BUSINESS", "wss://ws.okx.com:8443/ws/v5/business")

    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite"
    GEMINI_FALLBACK_MODELS = [
        m.strip()
        for m in (os.getenv("GEMINI_FALLBACK_MODELS", "") or "gemini-flash-lite-latest,gemini-3.1-flash-lite").split(",")
        if m.strip()
    ]

    MACRO_INTERVAL_MIN = _num("MACRO_INTERVAL_MIN", 30)
    STRATEGY_INTERVAL_MIN = _num("STRATEGY_INTERVAL_MIN", 15)

    START_CAPITAL = _num("START_CAPITAL", 1000)
    MARGIN_PER_TRADE = _num("MARGIN_PER_TRADE", 100)
    FEE_RATE = _num("FEE_RATE", 0.0005)
    MAX_LEVERAGE = int(_num("MAX_LEVERAGE", 20))
    # risk = AI đề xuất % rủi ro mỗi lệnh, hệ thống tự tính ký quỹ; fixed = ký quỹ cố định MARGIN_PER_TRADE
    SIZING_MODE = "fixed" if os.getenv("SIZING_MODE", "risk").strip().lower() == "fixed" else "risk"
    MAX_RISK_PCT = _num("MAX_RISK_PCT", 2.0)
    # ai = AI tự chọn market/limit; market = mọi lệnh vào ngay theo giá hiện tại
    ENTRY_MODE = (os.getenv("ENTRY_MODE", "ai").strip().lower() or "ai")
    if ENTRY_MODE not in ("ai", "market"):
        ENTRY_MODE = "ai"

    # --- kiểm tra chiến thuật & quản trị rủi ro danh mục (chỉ cấu hình bằng .env)
    MIN_RR = _num("MIN_RR", 1.2)                       # R:R tối thiểu tới TP1
    MIN_SL_ATR = _num("MIN_SL_ATR", 0.5)               # cắt lỗ tối thiểu theo ATR của khung
    MAX_TOTAL_RISK_PCT = _num("MAX_TOTAL_RISK_PCT", 5.0)  # tổng rủi ro các lệnh mở + chờ, % vốn
    MAX_SAME_SIDE = int(_num("MAX_SAME_SIDE", 3))      # số lệnh tối đa cùng hướng
    # --- độ thực tế của giả lập
    SLIPPAGE = _num("SLIPPAGE", 0.0002)                # trượt giá khi vào market / cắt lỗ / hết hạn (0.02%)

    # Token bảo vệ các API thay đổi dữ liệu (POST). Để trống = không xác thực (chỉ nên dùng khi chạy local)
    API_TOKEN = os.getenv("API_TOKEN", "").strip()

    RSS_FEEDS = [u.strip() for u in os.getenv("RSS_FEEDS", "").split(",") if u.strip()] or DEFAULT_FEEDS
    DB_PATH = os.getenv("DB_PATH", "data/app.db")

    @property
    def ai_enabled(self) -> bool:
        return bool(self.GEMINI_API_KEY)


settings = Settings()
