import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
TWELVE_DATA_API_KEY = os.getenv("TWELVE_DATA_API_KEY", "").strip()
ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "").strip()
MARKET_DATA_PROVIDER = os.getenv("MARKET_DATA_PROVIDER", "twelvedata").strip().lower()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DATABASE_PATH = os.getenv("DATABASE_PATH", "./data/trading_signals.db")
if not DATABASE_URL:
    Path(DATABASE_PATH).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
APP_VERSION = "1.2.0"
STRATEGY_VERSION = "trend-momentum-1.0"

REPORT_JOB_TOKEN = os.getenv("REPORT_JOB_TOKEN", "").strip()
