"""
Bima Mitra: claims engine
File   : app/config.py
Purpose: One place for every setting: models, prices, file paths and business thresholds.
         Business rules (limits, thresholds) live here so a claims manager can change them
         without touching agent code.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

APP_NAME = "Bima Mitra"
PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "")
# Live audio is not served from every region, so it is set apart from where the app is hosted.
LIVE_LOCATION = os.getenv("LIVE_LOCATION", "asia-south1")
EMBED_LOCATION = os.getenv("EMBED_LOCATION", "asia-south1")   # measured faster from India than global
SILENCE_MS = int(os.getenv("SILENCE_MS", "500"))   # pause that ends the customer's turn
FLASH_LOCATION = os.getenv("FLASH_LOCATION", "global")
LIVE_MODEL = os.getenv("LIVE_MODEL", "gemini-3.8-live")
FLASH_MODEL = os.getenv("FLASH_MODEL", "gemini-3.8-flash")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ["GOOGLE_CLOUD_LOCATION"] = LIVE_LOCATION  # read by ADK for the live connection

# USD per 1M tokens (input, output). Flash price valid to 31 Dec 2026; re-check before quoting.
PRICES_USD_PER_1M = {"gemini-3.8-flash": (0.75, 3.75)}
USD_TO_INR = float(os.getenv("USD_TO_INR", "88"))

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT_DIR / "data"))
DB_PATH = DATA_DIR / "claims.db"                  # business data: policies, claims, audit log
CHECKPOINT_DB_PATH = DATA_DIR / "checkpoints.db"  # LangGraph state, so a paused claim can resume later
SAMPLE_CLAIMS_DIR = DATA_DIR / "sample_claims"    # 20 ready-made claims (PDFs) for demos and evals
UPLOADS_DIR = DATA_DIR / "uploads"                # claims submitted through the API / portal
POLICY_WORDING_PATH = ROOT_DIR / "data" / "policy_wording.md"
POLICY_INDEX_PATH = DATA_DIR / "policy_index.json"  # cached embeddings of policy clauses
EVAL_LABELS_PATH = DATA_DIR / "eval_labels.csv"

# ---------------------------------------------------------------------------
# Business rules (the "risk appetite" of the insurer)
# ---------------------------------------------------------------------------
AUTO_APPROVE_LIMIT_INR = 50_000      # above this, a human must approve even a clean claim
FRAUD_SIU_THRESHOLD = 50             # fraud score >= 50 -> Special Investigation Unit
FRAUD_REVIEW_THRESHOLD = 25          # fraud score 25-49 -> claims adjuster review
TOTAL_LOSS_RATIO = 0.75              # repair cost > 75% of IDV -> constructive total loss
INTIMATION_DAYS_LIMIT = 7            # claim should be reported within 7 days of the accident
EARLY_CLAIM_DAYS = 30                # accident within 30 days of policy start is a fraud signal
ESTIMATE_INFLATION_RATIO = 1.40      # garage estimate > 140% of surveyor assessment is a fraud signal
RETRIEVAL_TOP_K = 6                  # how many policy clauses to retrieve for the coverage check
