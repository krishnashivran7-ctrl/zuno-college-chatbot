"""Supabase data-access layer for Zuno's Flask application.

All calls are server-side. The service-role key bypasses RLS, so every
user-owned operation below explicitly scopes reads/updates/deletes by user_id.
"""
from __future__ import annotations
from typing import Any, Optional
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from supabase_client import get_supabase


def _rows(response: Any) -> list[dict]:
    return response.data or []


def _one(table: str, **filters) -> Optional[dict]:
    query = get_supabase().table(table).select("*")
    for key, value in filters.items():
        query = query.eq(key, value)
    rows = _rows(query.limit(1).execute())
    return rows[0] if rows else None


# -------------------- General knowledge and admin data --------------------
def get_faqs() -> list[dict]:
    return _rows(get_supabase().table("faqs").select(
        "id,question,answer,category"
    ).order("id").execute())


def get_verified_knowledge() -> list[dict]:
    rows = _rows(get_supabase().table("knowledge_base").select(
        "id,title,content,category,source_name,source_url,is_verified,verified_at,updated_at"
    ).eq("is_verified", True).order("updated_at", desc=True).limit(1000).execute())
    # Verification is only meaningful when the record has a usable HTTPS source.
    return [row for row in rows if _is_https_source(row.get("source_url"))]


def _is_https_source(value: Any) -> bool:
    try:
        parsed = urlsplit(str(value or "").strip())
        return parsed.scheme.lower() == "https" and bool(parsed.hostname)
    except ValueError:
        return False


def get_all_knowledge(limit: int = 500) -> list[dict]:
    return _rows(get_supabase().table("knowledge_base").select(
        "id,title,content,category,source_name,source_url,is_verified,verified_at,updated_at"
    ).order("updated_at", desc=True).limit(limit).execute())


def add_knowledge(payload: dict) -> dict:
    rows = _rows(get_supabase().table("knowledge_base").insert(payload).execute())
    return rows[0] if rows else {}


def save_chat_history(user_question: str, chatbot_answer: str, confidence_score: float,
                      category: str, session_id: Optional[str] = None,
                      user_id: Optional[str] = None) -> dict:
    # user_id belongs to Supabase Auth UUIDs, not custom integer Flask accounts.
    payload = {"user_question": user_question, "chatbot_answer": chatbot_answer,
               "confidence_score": confidence_score, "category": category,
               "session_id": session_id, "user_id": user_id}
    rows = _rows(get_supabase().table("chat_history").insert(payload).execute())
    return rows[0] if rows else {}


def create_enquiry(question: str, category: str = "General",
                   user_id: Optional[str] = None) -> dict:
    payload = {"question": question, "category": category,
               "status": "Pending", "user_id": user_id}
    rows = _rows(get_supabase().table("enquiries").insert(payload).execute())
    return rows[0] if rows else {}


def list_enquiries(limit: int = 500) -> list[dict]:
    return _rows(get_supabase().table("enquiries").select(
        "id,question,category,status,admin_reply,created_at,user_id"
    ).order("id", desc=True).limit(limit).execute())


def update_enquiry(enquiry_id: int, status: str, admin_reply: str = "") -> dict:
    allowed = {"Pending", "In Progress", "Resolved", "Closed"}
    if status not in allowed:
        raise ValueError(f"Invalid enquiry status: {status}")
    rows = _rows(get_supabase().table("enquiries").update(
        {"status": status, "admin_reply": admin_reply}
    ).eq("id", enquiry_id).execute())
    return rows[0] if rows else {}


def add_faq(question: str, answer: str, category: str = "General") -> dict:
    rows = _rows(get_supabase().table("faqs").insert(
        {"question": question, "answer": answer, "category": category or "General"}
    ).execute())
    return rows[0] if rows else {}


def edit_faq(faq_id: int, question: str, answer: str, category: str) -> dict:
    rows = _rows(get_supabase().table("faqs").update(
        {"question": question, "answer": answer, "category": category or "General"}
    ).eq("id", faq_id).execute())
    return rows[0] if rows else {}


def delete_faq(faq_id: int) -> bool:
    get_supabase().table("faqs").delete().eq("id", faq_id).execute()
    return True


def get_admin_dashboard_stats() -> dict:
    rows = list_enquiries(limit=10000)
    categories: dict[str, int] = {}
    pending = resolved = 0
    for row in rows:
        pending += row.get("status") == "Pending"
        resolved += row.get("status") == "Resolved"
        category = row.get("category") or "General"
        categories[category] = categories.get(category, 0) + 1
    return {"total": len(rows), "pending": pending, "resolved": resolved,
            "categories": [{"category": k, "count": v} for k, v in
                           sorted(categories.items(), key=lambda x: x[1], reverse=True)[:5]]}


def get_recent_unanswered(limit: int = 10) -> list[dict]:
    return _rows(get_supabase().table("chat_history").select(
        "user_question,confidence_score,created_at"
    ).eq("category", "Unanswered").order("id", desc=True).limit(limit).execute())


def get_admin_by_username(username: str) -> Optional[dict]:
    return _one("admins", username=username)


def update_admin(admin_id: int, payload: dict) -> dict:
    rows = _rows(get_supabase().table("admins").update(payload).eq("id", int(admin_id)).execute())
    return rows[0] if rows else {}


# -------------------- Custom Flask account system (integer IDs) --------------------
def get_user_by_email(email: str) -> Optional[dict]:
    return _one("zuno_users", email=email.strip().lower())


def get_user_by_id(user_id: int) -> Optional[dict]:
    return _one("zuno_users", id=int(user_id))


def get_user_by_google_sub(subject: str) -> Optional[dict]:
    return _one("zuno_users", google_sub=subject)


def create_user(full_name: str, email: str, password_hash: Optional[str] = None,
                google_sub: Optional[str] = None, email_verified: bool = True) -> dict:
    payload = {"full_name": full_name, "email": email.strip().lower(),
               "password_hash": password_hash, "google_sub": google_sub,
               "email_verified": email_verified, "last_login": datetime.now(timezone.utc).isoformat()}
    rows = _rows(get_supabase().table("zuno_users").insert(payload).execute())
    if not rows:
        raise RuntimeError("Supabase did not return the created user.")
    return rows[0]


def update_user(user_id: int, payload: dict) -> dict:
    rows = _rows(get_supabase().table("zuno_users").update(payload).eq("id", int(user_id)).execute())
    return rows[0] if rows else {}


def create_email_otp(email: str, otp_digest: str, purpose: str = "register",
                     expires_at: Optional[str] = None) -> dict:
    payload = {"email": email.strip().lower(), "otp_hash": otp_digest,
               "purpose": purpose, "expires_at": expires_at or
               (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
               "attempts": 0}
    rows = _rows(get_supabase().table("zuno_email_otps").insert(payload).execute())
    if not rows:
        raise RuntimeError("Supabase did not return the created verification code.")
    return rows[0]


def delete_email_otp(otp_id: int) -> None:
    get_supabase().table("zuno_email_otps").delete().eq("id", int(otp_id)).execute()


def count_recent_otps(email: str, minutes: int = 15) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    rows = _rows(get_supabase().table("zuno_email_otps").select("id")
                 .eq("email", email.strip().lower()).gte("created_at", cutoff).execute())
    return len(rows)


def get_latest_email_otp(email: str, purpose: str = "register") -> Optional[dict]:
    rows = _rows(get_supabase().table("zuno_email_otps").select("*")
                 .eq("email", email.strip().lower()).eq("purpose", purpose)
                 .order("id", desc=True).limit(1).execute())
    return rows[0] if rows else None


def increment_email_otp_attempts(otp_id: int, attempts: int) -> None:
    get_supabase().table("zuno_email_otps").update(
        {"attempts": int(attempts) + 1}
    ).eq("id", int(otp_id)).execute()


def delete_email_otps(email: str, purpose: Optional[str] = None) -> None:
    query = get_supabase().table("zuno_email_otps").delete().eq("email", email.strip().lower())
    if purpose:
        query = query.eq("purpose", purpose)
    query.execute()


# -------------------- Persistent conversations --------------------
def create_conversation(user_id: int, title: str = "New conversation") -> dict:
    rows = _rows(get_supabase().table("zuno_conversations").insert(
        {"user_id": int(user_id), "title": title[:100] or "New conversation"}
    ).execute())
    if not rows:
        raise RuntimeError("Could not create conversation.")
    return rows[0]


def list_conversations(user_id: int) -> list[dict]:
    try:
        return _rows(get_supabase().table("zuno_conversations").select(
            "id,title,created_at,updated_at,is_pinned"
        ).eq("user_id", int(user_id)).order("updated_at", desc=True).execute())
    except Exception:
        # Existing installations can keep working until the pin migration is applied.
        rows = _rows(get_supabase().table("zuno_conversations").select(
            "id,title,created_at,updated_at"
        ).eq("user_id", int(user_id)).order("updated_at", desc=True).execute())
        for row in rows:
            row["is_pinned"] = False
        return rows


def get_conversation(conversation_id: int, user_id: int) -> Optional[dict]:
    return _one("zuno_conversations", id=int(conversation_id), user_id=int(user_id))


def update_conversation(conversation_id: int, user_id: int, **changes) -> Optional[dict]:
    allowed = {key: value for key, value in changes.items()
               if key in {"title", "is_pinned"}}
    if not allowed:
        return get_conversation(conversation_id, user_id)
    selection = "id,title,created_at,updated_at,is_pinned" if "is_pinned" in allowed else "id,title,created_at,updated_at"
    rows = _rows(get_supabase().table("zuno_conversations").update(allowed)
                 .eq("id", int(conversation_id)).eq("user_id", int(user_id))
                 .select(selection).execute())
    return rows[0] if rows else None


def list_messages(conversation_id: int, user_id: int) -> list[dict]:
    return _rows(get_supabase().table("zuno_messages").select(
        "role,content,created_at"
    ).eq("conversation_id", int(conversation_id)).eq("user_id", int(user_id))
     .order("id").execute())


def recent_messages(conversation_id: int, user_id: int, limit: int = 12) -> list[dict]:
    rows = _rows(get_supabase().table("zuno_messages").select(
        "role,content"
    ).eq("conversation_id", int(conversation_id)).eq("user_id", int(user_id))
     .order("id", desc=True).limit(limit).execute())
    return list(reversed(rows))


def recent_user_messages(user_id: int, limit: int = 100) -> list[dict]:
    """Read recent user-authored messages across this account's conversations."""
    safe_limit = max(1, min(int(limit), 200))
    rows = _rows(get_supabase().table("zuno_messages").select(
        "conversation_id,role,content,created_at"
    ).eq("user_id", int(user_id)).eq("role", "user")
     .order("created_at", desc=True).limit(safe_limit).execute())
    return list(reversed(rows))


def save_conversation_turn(conversation_id: int, user_id: int,
                           question: str, answer: str) -> None:
    # Confirm ownership before writing; service_role bypasses RLS.
    if not get_conversation(conversation_id, user_id):
        raise PermissionError("Conversation does not belong to this user.")
    get_supabase().table("zuno_messages").insert([
        {"conversation_id": int(conversation_id), "user_id": int(user_id),
         "role": "user", "content": question},
        {"conversation_id": int(conversation_id), "user_id": int(user_id),
         "role": "assistant", "content": answer},
    ]).execute()
    get_supabase().table("zuno_conversations").update(
        {"updated_at": datetime.now(timezone.utc).isoformat()}
    ).eq("id", int(conversation_id)).eq("user_id", int(user_id)).execute()


def delete_conversation(conversation_id: int, user_id: int) -> bool:
    if not get_conversation(conversation_id, user_id):
        return False
    get_supabase().table("zuno_messages").delete().eq(
        "conversation_id", int(conversation_id)).eq("user_id", int(user_id)).execute()
    get_supabase().table("zuno_conversations").delete().eq(
        "id", int(conversation_id)).eq("user_id", int(user_id)).execute()
    return True
