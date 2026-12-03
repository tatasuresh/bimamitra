"""The only file that calls Gemini text/vision. Every call returns (result, usage) so cost is visible."""
from functools import lru_cache
from pathlib import Path

import numpy as np
from google import genai
from google.genai import types
from pydantic import BaseModel

from app import config


@lru_cache
def embed_client() -> genai.Client:
    return genai.Client(vertexai=True, project=config.PROJECT, location=config.EMBED_LOCATION)


@lru_cache
def client() -> genai.Client:
    return genai.Client(vertexai=True, project=config.PROJECT, location=config.FLASH_LOCATION)


def _usage(step: str, model: str, meta) -> dict:
    tin = getattr(meta, "prompt_token_count", 0) or 0
    tout = (getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)
    price = config.PRICES_USD_PER_1M.get(model)
    cost = 0 if price is None else round((tin * price[0] + tout * price[1]) / 1e6 * config.USD_TO_INR, 4)
    return {"step": step, "model": model, "input_tokens": tin, "output_tokens": tout, "cost_inr": cost,
            "price_known": price is not None}


def pdf_part(path: Path) -> types.Part:
    return types.Part.from_bytes(data=path.read_bytes(), mime_type="application/pdf")


def image_part(data: bytes) -> types.Part:
    return types.Part.from_bytes(data=data, mime_type="image/jpeg")


def text_part(text: str) -> types.Part:
    return types.Part.from_text(text=text)


def parse(step: str, instructions: str, content: list, schema: type[BaseModel]) -> tuple[BaseModel, dict]:
    r = client().models.generate_content(
        model=config.FLASH_MODEL, contents=[types.Content(role="user", parts=content)],
        config=types.GenerateContentConfig(system_instruction=instructions, temperature=0,
                                           response_mime_type="application/json", response_schema=schema))
    if r.parsed is None:
        raise ValueError(f"{step}: model did not return valid {schema.__name__}")
    return r.parsed, _usage(step, config.FLASH_MODEL, r.usage_metadata)


def write(step: str, instructions: str, text: str) -> tuple[str, dict]:
    r = client().models.generate_content(
        model=config.FLASH_MODEL, contents=text,
        config=types.GenerateContentConfig(system_instruction=instructions, temperature=0.3))
    return (r.text or "").strip(), _usage(step, config.FLASH_MODEL, r.usage_metadata)


def embed(step: str, texts: list[str]) -> tuple[np.ndarray, dict]:
    # One text per request: gemini-embedding-001 on Vertex accepts a single input at a time.
    rows = [embed_client().models.embed_content(model=config.EMBEDDING_MODEL, contents=t).embeddings[0].values for t in texts]
    v = np.array(rows, dtype=np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    return v, _usage(step, config.EMBEDDING_MODEL, None)
