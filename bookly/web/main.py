"""Entry point for the demo console: uv run uvicorn bookly.web.main:app --port 8000"""

import os

from bookly import config
from bookly.web.app import create_web_app

config.load_dotenv()
app = create_web_app(passcode=os.environ.get("BOOKLY_DEMO_PASSCODE") or None)
