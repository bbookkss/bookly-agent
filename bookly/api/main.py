"""Entry point for running the Bookly API on its own: uv run uvicorn bookly.api.main:app --port 8001"""

from bookly import config
from bookly.api import app_from_env

config.load_dotenv()
app = app_from_env()
