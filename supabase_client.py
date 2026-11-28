"""Server-side Supabase client for Zuno.

Keep SUPABASE_SERVICE_ROLE_KEY private. Never import this module in browser code.
"""
import os
from functools import lru_cache

from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv()


@lru_cache(maxsize=1)
def get_supabase() -> Client:
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

    if not url:
        raise RuntimeError("SUPABASE_URL is missing from .env")
    if not key:
        raise RuntimeError("SUPABASE_SERVICE_ROLE_KEY is missing from .env")

    return create_client(url, key)
