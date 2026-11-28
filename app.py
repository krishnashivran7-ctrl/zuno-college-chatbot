from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from chatbot_engine import find_best_answer, is_ai_configured, STARTER_MODE_INSTRUCTIONS
from supabase_store import (
    get_faqs, get_all_knowledge, add_knowledge,
    save_chat_history, create_enquiry, list_enquiries,
    update_enquiry as update_enquiry_record,
    add_faq as supabase_add_faq, edit_faq as supabase_edit_faq,
    delete_faq as supabase_delete_faq, get_admin_dashboard_stats,
    get_recent_unanswered, get_admin_by_username, update_admin,
    get_user_by_email, get_user_by_id, get_user_by_google_sub,
    create_user, update_user, create_email_otp, count_recent_otps,
    get_latest_email_otp, increment_email_otp_attempts, delete_email_otps,
    delete_email_otp,
    create_conversation, list_conversations, get_conversation,
    list_messages, recent_messages, recent_user_messages, save_conversation_turn,
    delete_conversation as delete_supabase_conversation, update_conversation
)
from functools import wraps
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
import io
import os
import re
import hmac
import hashlib
import secrets
import smtplib
import requests
from xml.etree.ElementTree import Element, SubElement, tostring
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import urlsplit, urlencode
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

app = Flask(__name__)

# Secret key for session security
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv("COOKIE_SECURE", "false").lower() == "true"
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024  # 15 MB upload limit


@app.get("/health")
def health_check():
    supabase_ready = bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_SERVICE_ROLE_KEY"))
    return jsonify({
        "status": "ok",
        "services": {
            "app": "online",
            "assistant": "ready" if is_ai_configured() else "not configured",
            "account_sync": "ready" if supabase_ready else "not configured",
            "guest_memory": "ready"
        }
    })


@app.get("/robots.txt")
def robots_txt():
    sitemap_url = f"{request.url_root.rstrip('/')}/sitemap.xml"
    return app.response_class(
        f"User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /assistant\nDisallow: /api/\nSitemap: {sitemap_url}\n",
        mimetype="text/plain",
    )


@app.get("/sitemap.xml")
def sitemap_xml():
    sitemap = Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    page = SubElement(sitemap, "url")
    SubElement(page, "loc").text = url_for("home", _external=True)
    return app.response_class(
        tostring(sitemap, encoding="utf-8", xml_declaration=True),
        mimetype="application/xml",
    )

# -----------------------------------------
# ADMIN AUTHENTICATION
# -----------------------------------------

def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin_id"):
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapped


# -----------------------------------------
# USER ACCOUNT AUTHENTICATION + EMAIL OTP
# -----------------------------------------

def user_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"error": "Please sign in first."}), 401
        return view(*args, **kwargs)
    return wrapped


def _json_payload():
    """Return a JSON object for API handlers; reject other JSON shapes as empty."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def send_email_otp(email, otp):
    """Send OTP through Mailjet or Brevo HTTPS APIs, with local SMTP as fallback."""
    mailjet_api_key = (os.getenv("MAILJET_API_KEY") or "").strip()
    mailjet_secret_key = (os.getenv("MAILJET_SECRET_KEY") or "").strip()
    if mailjet_api_key or mailjet_secret_key:
        sender = (os.getenv("MAILJET_SENDER_EMAIL") or "").strip()
        if not mailjet_api_key or not mailjet_secret_key:
            return False, "Mailjet email delivery is not configured. Add both Mailjet API keys in Render."
        if not sender:
            return False, "Mailjet email delivery is not configured. Add MAILJET_SENDER_EMAIL in Render."
        try:
            response = requests.post(
                "https://api.mailjet.com/v3.1/send",
                auth=(mailjet_api_key, mailjet_secret_key),
                headers={"accept": "application/json", "content-type": "application/json"},
                json={
                    "Messages": [{
                        "From": {"Email": sender, "Name": "Zuno"},
                        "To": [{"Email": email}],
                        "Subject": "Your Zuno verification code",
                        "TextPart": (
                            f"Your Zuno verification code is {otp}. It expires in 10 minutes. "
                            "If you did not request this, ignore this email."
                        ),
                    }]
                },
                timeout=15,
            )
            response.raise_for_status()
            result = response.json()
            messages = result.get("Messages", []) if isinstance(result, dict) else []
            if messages and messages[0].get("Status") != "success":
                app.logger.error("Mailjet did not accept the OTP message.")
                return False, "Mailjet did not accept the email. Check the sender verification and API key permissions."
            return True, None
        except requests.RequestException as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            app.logger.error("Mailjet OTP delivery failed (status=%s, error=%s).", status, type(exc).__name__)
            if status == 401:
                return False, "Mailjet rejected the API keys. Check MAILJET_API_KEY and MAILJET_SECRET_KEY in Render."
            if status == 403:
                return False, "Mailjet denied the send. Verify the sender address and account sending access."
            if status in (400, 404, 422):
                return False, "Mailjet rejected the sender or email request. Verify the sender address in Mailjet."
            if status == 429:
                return False, "Mailjet email limit reached. Please try again later."
            return False, "Could not send the verification email through Mailjet. Try again shortly."

    brevo_api_key = (os.getenv("BREVO_API_KEY") or "").strip()
    sender = (os.getenv("BREVO_SENDER_EMAIL") or os.getenv("SMTP_EMAIL") or "").strip()
    if brevo_api_key:
        if not sender:
            return False, "Email delivery is not configured. Add BREVO_SENDER_EMAIL."
        try:
            response = requests.post(
                "https://api.brevo.com/v3/smtp/email",
                headers={
                    "api-key": brevo_api_key,
                    "accept": "application/json",
                    "content-type": "application/json",
                },
                json={
                    "sender": {"name": "Zuno", "email": sender},
                    "to": [{"email": email}],
                    "subject": "Your Zuno verification code",
                    "textContent": (
                        f"Your Zuno verification code is {otp}. It expires in 10 minutes. "
                        "If you did not request this, ignore this email."
                    ),
                },
                timeout=15,
            )
            response.raise_for_status()
            return True, None
        except requests.RequestException as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            # Log only Brevo's short machine-readable error code, never its body/message,
            # which could contain recipient or account data.
            provider_code = None
            if response is not None:
                try:
                    error_body = response.json()
                    raw_code = error_body.get("code") if isinstance(error_body, dict) else None
                    if isinstance(raw_code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", raw_code):
                        provider_code = raw_code
                except (ValueError, TypeError):
                    pass
            app.logger.error(
                "Brevo OTP delivery failed (status=%s, provider_code=%s, error=%s).",
                status, provider_code or "unavailable", type(exc).__name__
            )
            if status == 401:
                return False, "Brevo did not recognize the API key. Check BREVO_API_KEY in Render."
            if status == 403:
                if provider_code and "ip" in provider_code.lower():
                    return False, "Brevo blocked this server IP. Check the Brevo Authorized IPs list."
                return False, "Brevo denied the send. Check its API key permission, Authorized IPs, and transactional email account status."
            if status in (400, 404, 422):
                return False, "Brevo rejected the sender or email request. Verify the sender in Brevo."
            if status == 429:
                return False, "Brevo email limit reached. Please try again later."
            return False, "Could not send the verification email through Brevo. Try again shortly."

    # Gmail remains available for local development; free hosted services commonly block SMTP.
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    port = int(os.getenv("SMTP_PORT", "587"))
    sender = (os.getenv("SMTP_EMAIL") or "").strip()
    password = re.sub(r"\s+", "", os.getenv("SMTP_APP_PASSWORD") or "")
    if not sender or not password:
        return False, "Email delivery is not configured. Add SMTP_EMAIL and SMTP_APP_PASSWORD to .env."
    if sender.lower().endswith("@gmail.com") and len(password) != 16:
        return False, "Gmail email delivery needs a valid 16-character App Password in SMTP_APP_PASSWORD."
    message = EmailMessage()
    message["Subject"] = "Your Zuno verification code"
    message["From"] = f"Zuno <{sender}>"
    message["To"] = email
    message.set_content(f"Your Zuno verification code is {otp}. It expires in 10 minutes. If you did not request this, ignore this email.")
    try:
        with smtplib.SMTP(host, port, timeout=15) as smtp:
            smtp.starttls()
            smtp.login(sender, password)
            smtp.send_message(message)
        return True, None
    except smtplib.SMTPAuthenticationError as exc:
        app.logger.error("OTP email provider rejected SMTP credentials (code %s).", exc.smtp_code)
        return False, "Email provider rejected its credentials. Check SMTP_EMAIL and create a new Gmail App Password."
    except smtplib.SMTPServerDisconnected:
        app.logger.error("Gmail closed the OTP SMTP connection during authentication.")
        return False, "Gmail closed the sign-in connection. Confirm the App Password belongs to SMTP_EMAIL and try again."
    except (smtplib.SMTPException, OSError) as exc:
        app.logger.error("OTP email delivery failed (%s).", type(exc).__name__)
        return False, "Could not send the verification email. Check SMTP settings."


def verify_turnstile(token):
    secret = os.getenv("TURNSTILE_SECRET_KEY")
    if not secret:
        return False, "not_configured"
    if not token:
        return False, "missing_token"
    try:
        response = requests.post("https://challenges.cloudflare.com/turnstile/v0/siteverify", data={"secret": secret, "response": token}, timeout=10)
        response.raise_for_status()
        result = response.json()
        if result.get("success"):
            return True, None
        error_codes = result.get("error-codes") or []
        app.logger.warning("Turnstile rejected verification (codes=%s).", error_codes)
        if "invalid-input-secret" in error_codes:
            return False, "not_configured"
        return False, "rejected"
    except (requests.RequestException, ValueError) as exc:
        app.logger.warning("Turnstile verification service unavailable (%s).", type(exc).__name__)
        return False, "unavailable"


def turnstile_error_response(reason):
    if reason == "not_configured":
        return jsonify({"error": "Human verification is not configured correctly. Check the Turnstile site and secret keys."}), 503
    if reason == "unavailable":
        return jsonify({"error": "Human verification service is unavailable. Please try again shortly."}), 503
    return jsonify({"error": "Complete the human verification and try again."}), 400


def otp_hash(email, otp):
    secret = app.config["SECRET_KEY"].encode()
    return hmac.new(secret, f"{email.lower()}:{otp}".encode(), hashlib.sha256).hexdigest()


def _check_email_otp(email, otp, purpose):
    if not re.fullmatch(r"\d{6}", otp):
        return None, (jsonify({"error": "Enter the six-digit code from your email."}), 400)
    row = get_latest_email_otp(email, purpose)
    if not row:
        return None, (jsonify({"error": "That code is invalid or expired. Request a new one."}), 400)
    expires = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        delete_email_otps(email, purpose)
        return None, (jsonify({"error": "That code has expired. Request a new one."}), 400)
    if int(row.get("attempts") or 0) >= 5:
        return None, (jsonify({"error": "Too many attempts. Request a new code."}), 429)
    if not hmac.compare_digest(row["otp_hash"], otp_hash(email, otp)):
        increment_email_otp_attempts(row["id"], row.get("attempts", 0))
        return None, (jsonify({"error": "That code is incorrect."}), 400)
    return row, None


def _send_recovery_code(email, purpose):
    if count_recent_otps(email) >= 3:
        return False, "Too many codes requested. Try again in 15 minutes."
    otp = f"{secrets.randbelow(1000000):06d}"
    create_email_otp(email, otp_hash(email, otp), purpose,
                     (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat())
    sent, error = send_email_otp(email, otp)
    if not sent:
        delete_email_otps(email, purpose)
        return False, error
    return True, None


@app.route("/api/auth/request-password-reset", methods=["POST"])
def auth_request_password_reset():
    data = _json_payload()
    email = str(data.get("email", "")).strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify({"error": "Enter a valid email address."}), 400
    captcha_ok, captcha_reason = verify_turnstile(data.get("captcha_token"))
    if not captcha_ok:
        return turnstile_error_response(captcha_reason)
    try:
        user = get_user_by_email(email)
        if user and user.get("email_verified"):
            sent, error = _send_recovery_code(email, "password_reset")
            if not sent:
                return jsonify({"error": error}), 429 if error.startswith("Too many") else 503
            session["pending_password_reset"] = email
        # Same response whether the address exists, avoiding account discovery.
        return jsonify({"message": "If a verified Zuno account uses that email, a reset code has been sent."})
    except Exception:
        app.logger.exception("Password reset code request failed")
        return jsonify({"error": "Could not request a reset code. Please try again."}), 500


@app.route("/api/auth/reset-password", methods=["POST"])
def auth_reset_password():
    data = _json_payload()
    email = str(data.get("email", "")).strip().lower()
    otp = str(data.get("otp", "")).strip()
    password = str(data.get("password", ""))
    confirm = str(data.get("confirm_password", ""))
    if email != session.get("pending_password_reset"):
        return jsonify({"error": "Request a password reset code first."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400
    if password != confirm:
        return jsonify({"error": "Passwords do not match. Please correct them."}), 400
    try:
        row, failure = _check_email_otp(email, otp, "password_reset")
        if failure:
            return failure
        user = get_user_by_email(email)
        if not user or not update_user(user["id"], {"password_hash": generate_password_hash(password)}):
            return jsonify({"error": "Could not update the password. Try again."}), 500
        delete_email_otps(email, "password_reset")
        session.pop("pending_password_reset", None)
        return jsonify({"message": "Password reset complete. Sign in with your new password."})
    except Exception:
        app.logger.exception("Password reset confirmation failed")
        return jsonify({"error": "Could not reset the password. Please try again."}), 500


ADMIN_RECOVERY_EMAIL = "zuno.connect.ai@gmail.com"


@app.route("/api/admin/request-password-reset", methods=["POST"])
def admin_request_password_reset():
    data = _json_payload()
    captcha_ok, captcha_reason = verify_turnstile(data.get("captcha_token"))
    if not captcha_ok:
        return turnstile_error_response(captcha_reason)
    try:
        admin = get_admin_by_username(ADMIN_RECOVERY_EMAIL)
        if admin:
            sent, error = _send_recovery_code(ADMIN_RECOVERY_EMAIL, "admin_password_reset")
            if not sent:
                return jsonify({"error": error}), 429 if error.startswith("Too many") else 503
            session["pending_admin_password_reset"] = ADMIN_RECOVERY_EMAIL
        return jsonify({"message": "If admin recovery is available, a reset code has been sent to the Zuno admin email."})
    except Exception:
        app.logger.exception("Admin password reset code request failed")
        return jsonify({"error": "Could not request an admin reset code. Please try again."}), 500


@app.route("/api/admin/reset-password", methods=["POST"])
def admin_reset_password():
    data = _json_payload()
    otp = str(data.get("otp", "")).strip()
    password = str(data.get("password", ""))
    confirm = str(data.get("confirm_password", ""))
    email = ADMIN_RECOVERY_EMAIL
    if session.get("pending_admin_password_reset") != email:
        return jsonify({"error": "Request an admin reset code first."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400
    if password != confirm:
        return jsonify({"error": "Passwords do not match. Please correct them."}), 400
    try:
        row, failure = _check_email_otp(email, otp, "admin_password_reset")
        if failure:
            return failure
        admin = get_admin_by_username(email)
        if not admin or not update_admin(admin["id"], {"password_hash": generate_password_hash(password)}):
            return jsonify({"error": "Could not update the admin password."}), 500
        delete_email_otps(email, "admin_password_reset")
        session.pop("pending_admin_password_reset", None)
        return jsonify({"message": "Admin password reset complete. Sign in with the new password."})
    except Exception:
        app.logger.exception("Admin password reset confirmation failed")
        return jsonify({"error": "Could not reset the admin password. Please try again."}), 500


@app.route("/api/auth/register", methods=["POST"])
def auth_register():
    data = _json_payload()
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    confirm_password = str(data.get("confirm_password", ""))
    if not name or len(name) > 80 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify({"error": "Enter a valid name and email address."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400
    if password != confirm_password:
        return jsonify({"error": "Passwords do not match. Please correct them."}), 400
    captcha_ok, captcha_reason = verify_turnstile(data.get("captcha_token"))
    if not captcha_ok:
        return turnstile_error_response(captcha_reason)
    try:
        if get_user_by_email(email):
            return jsonify({"error": "An account with this email already exists. Please sign in."}), 409
        if count_recent_otps(email) >= 3:
            return jsonify({"error": "Too many verification codes requested. Try again in 15 minutes."}), 429
        otp = f"{secrets.randbelow(1000000):06d}"
        create_email_otp(email, otp_hash(email, otp), "register",
                         (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat())
        sent, error = send_email_otp(email, otp)
        if not sent:
            delete_email_otps(email, "register")
            return jsonify({"error": error}), 503
        session["pending_registration"] = {
            "name": name, "email": email,
            "password_hash": generate_password_hash(password)
        }
        return jsonify({"message": "Verification code sent to your email. It expires in 10 minutes."}), 200
    except Exception:
        app.logger.exception("Supabase registration request failed")
        return jsonify({"error": "Could not start registration. Please try again."}), 500

@app.route("/api/auth/verify-email", methods=["POST"])
def auth_verify_email():
    data = _json_payload()
    pending = session.get("pending_registration") or {}
    pending_login_email = session.get("pending_login_email")
    email = str(data.get("email", "")).strip().lower()
    otp = str(data.get("otp", "")).strip()
    purpose = "register" if pending and email == pending.get("email") else "login"
    if purpose == "login" and email != pending_login_email:
        return jsonify({"error": "Invalid or expired verification request."}), 400
    if not re.fullmatch(r"\d{6}", otp):
        return jsonify({"error": "Invalid or expired verification request."}), 400
    try:
        row = get_latest_email_otp(email, purpose)
        if not row:
            return jsonify({"error": "Verification code expired. Please register again."}), 400
        expires = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires < datetime.now(timezone.utc):
            delete_email_otps(email, purpose)
            return jsonify({"error": "Verification code expired. Please register again."}), 400
        if int(row.get("attempts") or 0) >= 5:
            return jsonify({"error": "Too many attempts. Please request a new code."}), 429
        if not hmac.compare_digest(row["otp_hash"], otp_hash(email, otp)):
            increment_email_otp_attempts(row["id"], row.get("attempts", 0))
            return jsonify({"error": "Incorrect verification code."}), 400
        if purpose == "register":
            user = create_user(pending["name"], email, pending["password_hash"], email_verified=True)
            session.pop("pending_registration", None)
        else:
            user = get_user_by_email(email)
            if not user or not user.get("email_verified"):
                session.pop("pending_login_email", None)
                return jsonify({"error": "No verified Zuno account was found for this email."}), 404
            update_user(user["id"], {"last_login": datetime.now(timezone.utc).isoformat()})
            user = get_user_by_id(user["id"])
            session.pop("pending_login_email", None)
        delete_email_otps(email, purpose)
        session["user_id"] = user["id"]
        session["user_email"] = email
        session["user_name"] = user.get("full_name") or pending.get("name") or "Zuno User"
        message = "Email verified. Your Zuno account is ready." if purpose == "register" else "Signed in with your email code."
        return jsonify({"message": message,
                        "user": {"id": user["id"], "name": session["user_name"], "email": email}})
    except Exception:
        app.logger.exception("Supabase email verification failed")
        return jsonify({"error": "Could not complete registration."}), 500

@app.route("/api/auth/resend-otp", methods=["POST"])
def auth_resend_otp():
    pending = session.get("pending_registration") or {}
    email = pending.get("email") or session.get("pending_login_email")
    purpose = "register" if pending else "login"
    if not email:
        return jsonify({"error": "No pending registration was found."}), 400
    try:
        if count_recent_otps(email) >= 3:
            return jsonify({"error": "Too many codes requested. Try again in 15 minutes."}), 429
        otp = f"{secrets.randbelow(1000000):06d}"
        otp_row = create_email_otp(email, otp_hash(email, otp), purpose,
                                   (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat())
        sent, error = send_email_otp(email, otp)
        if not sent:
            delete_email_otp(otp_row["id"])
            return jsonify({"error": error}), 503
        return jsonify({"message": "A new verification code has been sent."})
    except Exception:
        app.logger.exception("Supabase OTP resend failed")
        return jsonify({"error": "Could not send a new verification code."}), 500


@app.route("/api/auth/request-login-otp", methods=["POST"])
def auth_request_login_otp():
    data = _json_payload()
    email = str(data.get("email", "")).strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify({"error": "Enter a valid email address."}), 400
    captcha_ok, captcha_reason = verify_turnstile(data.get("captcha_token"))
    if not captcha_ok:
        return turnstile_error_response(captcha_reason)
    try:
        user = get_user_by_email(email)
        if not user or not user.get("email_verified"):
            return jsonify({"error": "No verified Zuno account was found. Create an account first."}), 404
        if count_recent_otps(email) >= 3:
            return jsonify({"error": "Too many verification codes requested. Try again in 15 minutes."}), 429
        otp = f"{secrets.randbelow(1000000):06d}"
        create_email_otp(email, otp_hash(email, otp), "login",
                         (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat())
        sent, error = send_email_otp(email, otp)
        if not sent:
            delete_email_otps(email, "login")
            return jsonify({"error": error}), 503
        session.pop("pending_registration", None)
        session["pending_login_email"] = email
        return jsonify({"message": "Sign-in code sent. Check your email; it expires in 10 minutes."})
    except Exception:
        app.logger.exception("Supabase email-code login request failed")
        return jsonify({"error": "Could not send a sign-in code. Please try again."}), 500

@app.route("/api/auth/login", methods=["POST"])
def auth_login():
    data = _json_payload()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    captcha_ok, captcha_reason = verify_turnstile(data.get("captcha_token"))
    if not captcha_ok:
        return turnstile_error_response(captcha_reason)
    try:
        user = get_user_by_email(email)
        if not user or not user.get("password_hash") or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Incorrect email or password."}), 401
        if not user.get("email_verified"):
            return jsonify({"error": "Please verify your email before signing in."}), 403
        update_user(user["id"], {"last_login": datetime.now(timezone.utc).isoformat()})
        session["user_id"] = user["id"]
        session["user_email"] = user["email"]
        session["user_name"] = user["full_name"]
        return jsonify({"message": "Signed in successfully.",
                        "user": {"id": user["id"], "name": user["full_name"], "email": user["email"]}})
    except Exception:
        app.logger.exception("Supabase login failed")
        return jsonify({"error": "Could not sign in right now. Please try again."}), 500

@app.route("/api/auth/me")
def auth_me():
    if not session.get("user_id"):
        return jsonify({"authenticated": False}), 200
    return jsonify({"authenticated": True, "user": {"id": session["user_id"], "name": session.get("user_name"), "email": session.get("user_email")}})


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    for key in ("user_id", "user_email", "user_name", "pending_registration", "pending_login_email", "github_oauth_state"):
        session.pop(key, None)
    return jsonify({"message": "Signed out."})


@app.route("/api/conversations", methods=["GET", "POST"])
@user_required
def conversations_api():
    try:
        if request.method == "POST":
            title = str(_json_payload().get("title", "New conversation"))[:100]
            row = create_conversation(session["user_id"], title)
            return jsonify({"id": row["id"], "title": row["title"]})
        return jsonify({"conversations": list_conversations(session["user_id"])})
    except Exception:
        app.logger.exception("Supabase conversation list/create failed")
        return jsonify({"error": "Could not load or create conversations."}), 500


@app.route("/api/conversations/<int:conversation_id>")
@user_required
def conversation_detail(conversation_id):
    try:
        conversation = get_conversation(conversation_id, session["user_id"])
        if not conversation:
            return jsonify({"error": "Conversation not found."}), 404
        messages = list_messages(conversation_id, session["user_id"])
        return jsonify({"conversation": conversation, "messages": messages})
    except Exception:
        app.logger.exception("Supabase conversation fetch failed")
        return jsonify({"error": "Could not load this conversation."}), 500


@app.route("/api/conversations/<int:conversation_id>", methods=["DELETE"])
@user_required
def delete_conversation(conversation_id):
    try:
        if not delete_supabase_conversation(conversation_id, session["user_id"]):
            return jsonify({"error": "Conversation not found."}), 404
        return jsonify({"message": "Conversation deleted."})
    except Exception:
        app.logger.exception("Supabase conversation deletion failed")
        return jsonify({"error": "Could not delete conversation."}), 500


@app.route("/api/conversations/<int:conversation_id>", methods=["PATCH"])
@user_required
def update_conversation_api(conversation_id):
    data = _json_payload()
    changes = {}
    if "title" in data:
        title = re.sub(r"\s+", " ", str(data.get("title", ""))).strip()[:100]
        if not title:
            return jsonify({"error": "Enter a conversation name."}), 400
        changes["title"] = title
    if "is_pinned" in data:
        changes["is_pinned"] = bool(data["is_pinned"])
    if not changes:
        return jsonify({"error": "No supported changes were provided."}), 400
    try:
        row = update_conversation(conversation_id, session["user_id"], **changes)
        if not row:
            return jsonify({"error": "Conversation not found."}), 404
        return jsonify({"conversation": row})
    except Exception:
        app.logger.exception("Supabase conversation update failed")
        return jsonify({"error": "Could not save changes. If pinning, apply supabase_conversation_pins.sql in Supabase first."}), 503


@app.post("/api/conversations/<int:conversation_id>/share")
@user_required
def create_conversation_share(conversation_id):
    if not get_conversation(conversation_id, session["user_id"]):
        return jsonify({"error": "Conversation not found."}), 404
    serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="zuno-conversation-share-v1")
    token = serializer.dumps({"conversation_id": int(conversation_id), "user_id": int(session["user_id"])})
    return jsonify({"url": url_for("shared_conversation", token=token, _external=True)})


@app.get("/shared/<token>")
def shared_conversation(token):
    serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="zuno-conversation-share-v1")
    try:
        payload = serializer.loads(token, max_age=60 * 60 * 24 * 30)
        conversation_id, user_id = int(payload["conversation_id"]), int(payload["user_id"])
        conversation = get_conversation(conversation_id, user_id)
        if not conversation:
            return render_template("shared_conversation.html", unavailable=True), 404
        messages = list_messages(conversation_id, user_id)
        return render_template("shared_conversation.html", conversation=conversation, messages=messages)
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        return render_template("shared_conversation.html", unavailable=True), 404
    except Exception:
        app.logger.exception("Shared conversation could not be loaded")
        return render_template("shared_conversation.html", unavailable=True), 503




# -----------------------------------------
# GOOGLE SIGN-IN (Google Identity ID token)
# -----------------------------------------

@app.route("/api/auth/google", methods=["POST"])
def auth_google():
    data = _json_payload()
    token = str(data.get("credential", "")).strip()
    captcha_ok, captcha_reason = verify_turnstile(data.get("captcha_token"))
    if not captcha_ok:
        return turnstile_error_response(captcha_reason)
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not client_id:
        return jsonify({"error": "Google Sign-In is not configured yet. Add GOOGLE_CLIENT_ID to .env."}), 503
    if not token:
        return jsonify({"error": "Google credential is missing."}), 400
    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as google_requests
        claims = id_token.verify_oauth2_token(token, google_requests.Request(), client_id)
        email = str(claims.get("email", "")).lower().strip()
        name = str(claims.get("name", "Zuno User")).strip()[:80]
        subject = str(claims.get("sub", ""))
        if not email or not subject or not claims.get("email_verified"):
            return jsonify({"error": "Google account email is not verified."}), 403

        # Match the immutable Google subject first. Link by email only when
        # the existing account has no conflicting Google identity.
        user = get_user_by_google_sub(subject)
        if user and user["email"].lower() != email:
            return jsonify({"error": "This Google account is linked to a different Zuno email."}), 409
        if not user:
            user = get_user_by_email(email)
            if user and user.get("google_sub") not in (None, "", subject):
                return jsonify({"error": "This email is already linked to another Google account."}), 409
            if user:
                update_user(user["id"], {"google_sub": subject, "email_verified": True,
                                         "last_login": datetime.now(timezone.utc).isoformat()})
                user = get_user_by_id(user["id"])
            else:
                user = create_user(name, email, google_sub=subject, email_verified=True)

        session["user_id"] = user["id"]
        session["user_email"] = user["email"]
        session["user_name"] = user["full_name"] or name
        return jsonify({"message": "Signed in with Google.",
                        "user": {"id": user["id"], "name": session["user_name"], "email": user["email"]}})
    except Exception:
        app.logger.exception("Google sign-in token validation or Supabase account operation failed")
        return jsonify({"error": "Google sign-in could not be completed."}), 401


def _github_callback_url():
    return (os.getenv("GITHUB_CALLBACK_URL") or "").strip()


@app.route("/api/auth/github", methods=["POST"])
def auth_github_start():
    client_id = (os.getenv("GITHUB_CLIENT_ID") or "").strip()
    if not client_id or not (os.getenv("GITHUB_CLIENT_SECRET") or "").strip() or not _github_callback_url():
        return jsonify({"error": "GitHub sign-in is not configured yet."}), 503
    captcha_ok, captcha_reason = verify_turnstile(_json_payload().get("captcha_token"))
    if not captcha_ok:
        return turnstile_error_response(captcha_reason)
    state = secrets.token_urlsafe(32)
    session["github_oauth_state"] = state
    callback = _github_callback_url()
    authorize = "https://github.com/login/oauth/authorize?" + urlencode(
        {"client_id": client_id, "redirect_uri": callback,
         "scope": "read:user user:email", "state": state}
    )
    return jsonify({"url": authorize})


@app.route("/api/auth/github/callback")
def auth_github_callback():
    state = str(request.args.get("state", ""))
    expected_state = session.pop("github_oauth_state", None)
    code = str(request.args.get("code", ""))
    client_id = (os.getenv("GITHUB_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("GITHUB_CLIENT_SECRET") or "").strip()
    if not expected_state or not hmac.compare_digest(state, expected_state) or not code:
        return redirect(url_for("home", auth_error="github_state"))
    try:
        token_response = requests.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={"client_id": client_id, "client_secret": client_secret,
                  "code": code, "redirect_uri": _github_callback_url()}, timeout=15)
        token_response.raise_for_status()
        access_token = token_response.json().get("access_token")
        if not access_token:
            raise ValueError("GitHub did not return an access token")
        headers = {"Authorization": f"Bearer {access_token}",
                   "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        profile_response = requests.get("https://api.github.com/user", headers=headers, timeout=15)
        profile_response.raise_for_status()
        profile = profile_response.json()
        emails_response = requests.get("https://api.github.com/user/emails", headers=headers, timeout=15)
        emails_response.raise_for_status()
        verified_email = next((item.get("email", "").strip().lower() for item in emails_response.json()
                               if item.get("verified") and item.get("primary") and item.get("email")), None)
        if not verified_email:
            return redirect(url_for("home", auth_error="github_email"))
        user = get_user_by_email(verified_email)
        if user:
            if not user.get("email_verified"):
                return redirect(url_for("home", auth_error="github_email"))
            update_user(user["id"], {"last_login": datetime.now(timezone.utc).isoformat()})
            user = get_user_by_id(user["id"])
        else:
            name = (profile.get("name") or profile.get("login") or "Zuno User").strip()[:80]
            user = create_user(name, verified_email, email_verified=True)
        session["user_id"] = user["id"]
        session["user_email"] = user["email"]
        session["user_name"] = user.get("full_name") or profile.get("name") or "Zuno User"
        return redirect(url_for("assistant"))
    except (requests.RequestException, ValueError, TypeError):
        app.logger.exception("GitHub OAuth sign-in failed")
        return redirect(url_for("home", auth_error="github_failed"))

# -----------------------------------------
# -----------------------------------------
# GENERAL VERIFIED KNOWLEDGE API
# -----------------------------------------
@app.route("/api/admin/knowledge", methods=["GET", "POST"])
@admin_required
def admin_knowledge():
    try:
        if request.method == "GET":
            return jsonify(get_all_knowledge(limit=500))

        data = _json_payload()
        title = str(data.get("title", "")).strip()[:200]
        content = str(data.get("content", "")).strip()[:10000]
        category = str(data.get("category", "General")).strip()[:80]
        source_name = str(data.get("source_name", "")).strip()[:160]
        source_url = str(data.get("source_url", "")).strip()[:1000]
        parsed_source_url = urlsplit(source_url)
        if (not title or not content or
                parsed_source_url.scheme.lower() != "https" or not parsed_source_url.hostname):
            return jsonify({"error": "Title, content and an HTTPS source URL are required."}), 400
        verified_value = data.get("is_verified", False)
        if not isinstance(verified_value, bool):
            return jsonify({"error": "is_verified must be a boolean."}), 400
        verified = verified_value
        verified_at = datetime.now(timezone.utc).isoformat() if verified else None
        saved = add_knowledge({
            "title": title, "content": content,
            "category": category, "source_name": source_name,
            "source_url": source_url, "is_verified": verified,
            "verified_at": verified_at
        })
        return jsonify({"message": "Knowledge record saved.", "id": saved.get("id"),
                        "is_verified": verified}), 201
    except Exception:
        app.logger.exception("Supabase knowledge operation failed")
        return jsonify({"error": "Could not access the Supabase knowledge base."}), 500

# -----------------------------------------
# HOME PAGE
# -----------------------------------------

@app.route("/")
def home():
    # The shared base template hosts the sign-in, email OTP and Google sign-in UI.
    # Pass the public provider keys on the homepage as well as the assistant page.
    return render_template(
        "index.html",
        google_client_id=os.getenv("GOOGLE_CLIENT_ID", ""),
        turnstile_site_key=os.getenv("TURNSTILE_SITE_KEY", ""),
        github_enabled=bool(os.getenv("GITHUB_CLIENT_ID") and os.getenv("GITHUB_CLIENT_SECRET") and os.getenv("GITHUB_CALLBACK_URL"))
    )


@app.route("/assistant")
def assistant():
    return render_template(
        "assistant.html",
        google_client_id=os.getenv("GOOGLE_CLIENT_ID", ""),
        turnstile_site_key=os.getenv("TURNSTILE_SITE_KEY", ""),
        github_enabled=bool(os.getenv("GITHUB_CLIENT_ID") and os.getenv("GITHUB_CLIENT_SECRET") and os.getenv("GITHUB_CALLBACK_URL"))
    )


# -----------------------------------------
# AI CHATBOT API
# -----------------------------------------

def _recent_conversation_context(conversation_id, user_id, limit=12):
    """Load recent messages only from a conversation owned by this user."""
    if not conversation_id or not user_id:
        return []
    try:
        return recent_messages(int(conversation_id), int(user_id), limit=limit)
    except (ValueError, TypeError):
        return []


def _guest_conversation_context(messages, limit=12):
    """Accept bounded, client-held context for guest chats (never as identity)."""
    if not isinstance(messages, list):
        return []
    context = []
    for item in messages[-limit:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        content = content.strip()[:4000]
        if content:
            context.append({"role": role, "content": content})
    return context


def _account_cross_chat_memory(user_id, limit=100):
    """Build bounded personalization context from only this account's messages."""
    signal = re.compile(
        r"(?:\bmy name is\b|\bmy name\b|\bmera naam\b|\bmere naam\b|"
        r"\bmyself\b|\bcall me\b|\bmujhe\s+\w+\s+(?:bulao|bulana)\b|"
        r"\bi am\b|\bi'm\b|"
        r"\bi study\b|\bmy class\b|\bi prefer\b|\bi learn best\b|\bmy goal\b|"
        r"\bmy exam\b|\bi'm preparing\b|\bi am preparing\b|"
        r"\bmujhe\s+\w+\s+pasand\b|\bmujhe\s+\w+\s+samajh\s+mein\s+aata\b)", re.IGNORECASE
    )
    try:
        rows = recent_user_messages(int(user_id), limit=limit)
    except Exception:
        app.logger.exception("Could not load account memory")
        rows = []
    facts = []
    for row in rows:
        content = re.sub(r"\s+", " ", str(row.get("content") or "")).strip()
        if content and signal.search(content):
            facts.append(content[:220])
    facts = list(dict.fromkeys(facts))[-20:]
    # The account name is first-party profile data and can answer a basic
    # "what is my name?" question even if the user never stated it in chat.
    account_name = str(session.get("user_name") or "").strip()
    if account_name and account_name.casefold() not in {"zuno user", "user"}:
        facts.insert(0, f"The signed-in user's profile name is {account_name}.")
    if not facts:
        return ""
    return "Personalization context from the account profile and earlier chats:\n" + "\n".join(
        f"- {fact}" for fact in facts
    )[:5000]


@app.route("/api/files/extract", methods=["POST"])
def extract_user_document():
    """Extract selectable text or OCR text from PDF, DOCX, TXT and images in memory."""
    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return jsonify({"error": "Choose a PDF, DOCX, TXT or image file first."}), 400
    filename = secure_filename(uploaded.filename)
    extension = os.path.splitext(filename)[1].lower()
    allowed = {".pdf", ".docx", ".txt", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}
    if extension not in allowed:
        return jsonify({"error": "Supported formats: PDF, DOCX, TXT, PNG, JPG, WEBP and TIFF."}), 400
    raw = uploaded.read()
    if not raw:
        return jsonify({"error": "The selected file is empty."}), 400

    extracted = ""
    ocr_used = False
    try:
        if extension == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            if getattr(reader, "is_encrypted", False):
                return jsonify({"error": "This PDF is password-protected. Upload an unlocked copy."}), 400
            pages = reader.pages[:20]
            extracted = "\n\n".join((page.extract_text() or "") for page in pages).strip()
            # Scanned PDFs have no selectable text; OCR up to 20 pages.
            if len(extracted) < 40:
                try:
                    import fitz
                    import pytesseract
                    pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
                    from PIL import Image
                    pdf = fitz.open(stream=raw, filetype="pdf")
                    pieces = []
                    for page in pdf[:20]:
                        pix = page.get_pixmap(matrix=fitz.Matrix(1.7, 1.7), alpha=False)
                        image = Image.open(io.BytesIO(pix.tobytes("png")))
                        pieces.append(pytesseract.image_to_string(image))
                    extracted = "\n\n".join(pieces).strip()
                    ocr_used = bool(extracted)
                except ImportError:
                    return jsonify({"error": "This looks like a scanned PDF. OCR packages are missing; install the OCR requirements and Tesseract before trying again."}), 500
                except Exception as exc:
                    app.logger.warning("PDF OCR failed: %s", exc)
                    return jsonify({"error": "Scanned PDF OCR could not run. Check that Tesseract OCR is installed and available on PATH."}), 400
        elif extension == ".docx":
            from docx import Document
            document = Document(io.BytesIO(raw))
            extracted = "\n".join(p.text for p in document.paragraphs)
            for table in document.tables:
                extracted += "\n" + "\n".join(" | ".join(c.text for c in row.cells) for row in table.rows)
        elif extension == ".txt":
            extracted = raw.decode("utf-8-sig")
        else:
            try:
                import pytesseract
                pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
                from PIL import Image
                image = Image.open(io.BytesIO(raw))
                if image.width * image.height > 25_000_000:
                    return jsonify({"error": "Image is too large. Please resize it to 25 megapixels or less."}), 400
                extracted = pytesseract.image_to_string(image)
                ocr_used = True
            except ImportError:
                return jsonify({"error": "Image OCR packages are missing. Install the OCR requirements first."}), 500
            except Exception as exc:
                app.logger.warning("Image OCR failed: %s", exc)
                return jsonify({"error": "Image OCR could not run. Check that Tesseract OCR is installed and available on PATH."}), 400
    except ImportError:
        return jsonify({"error": "Document support is not installed. Install pypdf and python-docx."}), 500
    except Exception as exc:
        app.logger.warning("Document extraction failed: %s", exc)
        return jsonify({"error": "I couldn't read this file. It may be damaged, encrypted or unsupported."}), 400

    extracted = re.sub(r"\n{3,}", "\n\n", extracted).strip()
    if not extracted:
        return jsonify({"error": "No readable text was found. Try a clearer image or a document with selectable text."}), 400
    return jsonify({"filename": filename, "characters": len(extracted), "text": extracted[:30000], "truncated": len(extracted) > 30000, "ocr_used": ocr_used})


@app.route("/api/chat", methods=["POST"])
def chat():

    data = _json_payload()
    question = data.get("question", "")
    if not isinstance(question, str):
        return jsonify({"error": "Question must be text."}), 400
    question = question.strip()

    if not question:
        return jsonify({
            "error": "Please enter a question."
        }), 400
    if len(question) > 5000:
        return jsonify({"error": "Question must be 5,000 characters or fewer."}), 400

    # Load only this signed-in user's recent thread messages for conversational context.
    requested_conversation_id = data.get("conversation_id")
    if session.get("user_id"):
        recent_context = _recent_conversation_context(
            requested_conversation_id, session.get("user_id"), limit=12
        )
    else:
        recent_context = _guest_conversation_context(data.get("conversation_history"), limit=12)

    # Get AI-generated response from Groq with recent conversation context.
    document_context = str(data.get("document_context") or "")[:30000]
    if session.get("user_id"):
        # Authenticated memory is read server-side and scoped to the session user.
        cross_chat_memory = _account_cross_chat_memory(session.get("user_id"))
    else:
        cross_chat_memory = data.get("cross_chat_memory")
        if not isinstance(cross_chat_memory, str):
            cross_chat_memory = ""
        cross_chat_memory = cross_chat_memory.strip()[:5000]
    result = find_best_answer(
        question, conversation_history=recent_context,
        cross_chat_memory=cross_chat_memory, document_context=document_context,
        starter_mode=(data.get("starter_mode") if isinstance(data.get("starter_mode"), str)
                      and data.get("starter_mode") in STARTER_MODE_INSTRUCTIONS else None)
    )

    answer = result.get("answer")
    category = result.get("category", "General")
    ticket_created = result.get("needs_ticket", False)

    if not answer:
        return jsonify({
            "answer": "I'm having trouble responding right now. Please try again.",
            "ticket_created": False,
            "category": "General"
        }), 200

    conversation_id = None
    storage_warning = False

    # Guests keep their chat and context in this browser; answering must not
    # depend on Supabase being configured or on an account/OTP.
    if ticket_created:
        try:
            create_enquiry(question, category, user_id=session.get("user_id"))
        except Exception:
            ticket_created = False
            app.logger.exception("Zuno enquiry save failed")

    if session.get("user_id"):
        try:
            history_category = "Unanswered" if ticket_created else category
            save_chat_history(
                user_question=question,
                chatbot_answer=answer,
                confidence_score=round(result.get("confidence", 0) * 100, 2),
                category=history_category,
                session_id=str(data.get("conversation_id")) if data.get("conversation_id") else None,
                user_id=None
            )
            requested_id = data.get("conversation_id")
            conversation = None
            if requested_id:
                try:
                    conversation = get_conversation(int(requested_id), session["user_id"])
                except (ValueError, TypeError):
                    conversation = None
            if not conversation:
                conversation = create_conversation(session["user_id"], question[:70] or "New conversation")
            conversation_id = conversation["id"]
            save_conversation_turn(conversation_id, session["user_id"], question, answer)
        except Exception:
            storage_warning = True
            app.logger.exception("Zuno signed-in conversation save failed")

    return jsonify({
        "answer": answer,
        "confidence": round(
            result.get("confidence", 0) * 100, 2
        ),
        "ticket_created": ticket_created,
        "category": category,
        "sources": result.get("sources", []),
        "conversation_id": conversation_id,
        "storage_warning": storage_warning
    })


# -----------------------------------------
# ADMIN LOGIN
# -----------------------------------------

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():

    if request.method == "POST":

        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get(
            "password", ""
        )

        try:
            admin = get_admin_by_username(username)
        except Exception:
            app.logger.exception("Supabase admin lookup failed")
            admin = None

        stored_password_hash = (admin or {}).get("password_hash") or (admin or {}).get("password")
        if admin and stored_password_hash and check_password_hash(stored_password_hash, password):

            session["admin_id"] = admin["id"]
            session["admin_username"] = admin["username"]

            return redirect(
                url_for("admin_dashboard")
            )

        return render_template(
            "admin_login.html",
            error="Invalid username or password.",
            turnstile_site_key=os.getenv("TURNSTILE_SITE_KEY", "")
        )

    return render_template("admin_login.html", turnstile_site_key=os.getenv("TURNSTILE_SITE_KEY", ""))


# -----------------------------------------
# ADMIN LOGOUT
# -----------------------------------------

@app.route("/admin/logout")
def admin_logout():

    session.pop("admin_id", None)
    session.pop("admin_username", None)

    return redirect(
        url_for("admin_login")
    )


# -----------------------------------------
# ADMIN DASHBOARD
# -----------------------------------------

@app.route("/admin")
@admin_required
def admin_dashboard():
    try:
        stats = get_admin_dashboard_stats()
        unanswered = get_recent_unanswered(limit=10)
        return render_template(
            "admin_dashboard.html",
            stats=stats,
            categories=stats["categories"],
            unanswered=unanswered
        )
    except Exception:
        app.logger.exception("Supabase admin dashboard load failed")
        return render_template(
            "admin_dashboard.html",
            stats={"total": 0, "pending": 0, "resolved": 0},
            categories=[],
            unanswered=[],
            error="Could not load dashboard data from Supabase."
        )


# -----------------------------------------
# FAQ MANAGEMENT
# -----------------------------------------

@app.route("/admin/faqs")
@admin_required
def admin_faqs():
    try:
        faqs = get_faqs()
        return render_template("admin_faqs.html", faqs=faqs)
    except Exception:
        app.logger.exception("Supabase FAQ list failed")
        return render_template("admin_faqs.html", faqs=[], error="Could not load FAQs from Supabase.")


@app.route("/admin/faqs/add", methods=["POST"])
@admin_required
def add_faq():
    question = request.form.get("question", "").strip()
    answer = request.form.get("answer", "").strip()
    category = request.form.get("category", "General").strip()
    if question and answer:
        try:
            supabase_add_faq(question, answer, category)
        except Exception:
            app.logger.exception("Supabase FAQ insert failed")
    return redirect(url_for("admin_faqs"))


@app.route("/admin/faqs/<int:faq_id>/edit", methods=["POST"])
@admin_required
def edit_faq(faq_id):
    try:
        supabase_edit_faq(
            faq_id,
            request.form.get("question", "").strip(),
            request.form.get("answer", "").strip(),
            request.form.get("category", "General").strip()
        )
    except Exception:
        app.logger.exception("Supabase FAQ update failed")
    return redirect(url_for("admin_faqs"))


@app.route("/admin/faqs/<int:faq_id>/delete", methods=["POST"])
@admin_required
def delete_faq(faq_id):
    try:
        supabase_delete_faq(faq_id)
    except Exception:
        app.logger.exception("Supabase FAQ delete failed")
    return redirect(url_for("admin_faqs"))


# -----------------------------------------
# ENQUIRY MANAGEMENT
# -----------------------------------------

@app.route("/admin/enquiries")
@admin_required
def admin_enquiries():
    try:
        enquiries = list_enquiries(limit=1000)
        return render_template("admin_enquiries.html", enquiries=enquiries)
    except Exception:
        app.logger.exception("Supabase enquiries list failed")
        return render_template("admin_enquiries.html", enquiries=[], error="Could not load enquiries from Supabase.")


@app.route("/admin/enquiries/<int:enquiry_id>/update", methods=["POST"])
@admin_required
def update_enquiry(enquiry_id):
    status = request.form.get("status", "Pending")
    reply = request.form.get("admin_reply", "").strip()
    try:
        update_enquiry_record(enquiry_id, status, reply)
    except Exception:
        app.logger.exception("Supabase enquiry update failed")
    return redirect(url_for("admin_enquiries"))


# -----------------------------------------
# RUN APPLICATION
# -----------------------------------------

if __name__ == "__main__":

    app.run(debug=os.getenv("FLASK_DEBUG", "false").lower() == "true")
