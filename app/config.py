"""Application configuration and constants."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = Path(os.getenv("TWIGGY_DB_PATH", str(BASE_DIR / "twiggy.db")))

# Auth / JWT
SECRET_KEY = os.getenv("TWIGGY_SECRET_KEY", secrets.token_urlsafe(48))
JWT_ALGORITHM = "HS256"
TOKEN_EXPIRE_HOURS = int(os.getenv("TWIGGY_TOKEN_EXPIRE_HOURS", "24"))

# Commerce rules
CONFIRMATION_TTL_SECONDS = int(os.getenv("TWIGGY_CONFIRM_TTL_SECONDS", "600"))  # 10 min
HIGH_VALUE_THRESHOLD_INR = 2000.0
DELIVERY_FEE_INR = 29.0
TAX_RATE = 0.05  # 5% GST on food
AVG_SPEED_KM_PER_MIN = 0.4  # ~24 km/h city delivery speed

# Order lifecycle simulator (seconds per stage transition)
SIMULATOR_STAGE_SECONDS = float(os.getenv("TWIGGY_SIM_STAGE_SECONDS", "8.0"))
ORDER_STAGES = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
]

# Optional external LLM (OpenAI-compatible: OpenAI, Groq, OpenRouter, Gemini OpenAI compat)
LLM_API_KEY = os.getenv("LLM_API_KEY", os.getenv("OPENAI_API_KEY", ""))
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")

# Canonical coordinates for the 6 Twiggy cities (used as default user address lat/lng)
CITY_COORDS = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
}

DEFAULT_CITY_ADDRESS = {
    "bengaluru": "MG Road, Indiranagar, Bengaluru",
    "mumbai": "Bandra West, Mumbai",
    "delhi": "Connaught Place, New Delhi",
    "hyderabad": "Banjara Hills, Hyderabad",
    "chennai": "T. Nagar, Chennai",
    "pune": "Koregaon Park, Pune",
}

VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}
