import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.exceptions import HTTPException

import backend.db as db
from backend.service import (
    MAX_POLITENESS_RATING,
    MIN_POLITENESS_RATING,
    VerificationError,
    VerificationService,
)

ERROR_TEXT_RU = {
    "INVALID_LINK": "Ссылка на профиль Steam некорректна.",
    "PROFILE_NOT_FOUND": "Профиль не найден.",
    "PROFILE_PRIVATE": (
        "Профиль Steam закрыт. Сделайте его публичным и повторите попытку."
    ),
    "STEAM_UNAVAILABLE": "Steam недоступен, попробуйте позже.",
    "CODE_REQUIRED": "Не указан код подтверждения.",
    "CODE_NOT_FOUND": "Код не найден, запросите новый.",
    "CODE_ALREADY_USED": "Код уже использован, запросите новый.",
    "CODE_EXPIRED": "Код истёк, запросите новый.",
    "CODE_NOT_IN_PROFILE": "Код не найден в описании профиля Steam.",
    "AUTHOR_REQUIRED": "Автор не определён.",
    "AUTHOR_NOT_FOUND": "Профиль автора не найден.",
    "AUTH_REQUIRED": "Требуется вход.",
    "INVALID_RATING": "Некорректная оценка.",
    "SELF_RATING_FORBIDDEN": "Нельзя оценивать свой профиль.",
    "RATING_ALREADY_EXISTS": (
        "Вы уже оставили оценку. Сначала снимите старую оценку, чтобы поставить новую."
    ),
    "RATING_NOT_FOUND": "Оценка не найдена.",
    "RATE_LIMITED": "Слишком много запросов. Попробуйте позже.",
    "COMMENT_REQUIRED": "Введите текст комментария.",
    "COMMENT_TOO_LONG": "Комментарий слишком длинный (максимум 1000 символов).",
}

HTTP_ERROR_TEXT_RU = {
    400: "Некорректный запрос.",
    404: "Страница не найдена.",
    405: "Метод не поддерживается.",
    429: "Слишком много запросов. Попробуйте позже.",
}

# scope -> (max requests, window in seconds)
RATE_LIMITS = {
    "verify_start": (10, 60),
    "verify_confirm": (20, 60),
    "rating": (30, 60),
    "comment": (10, 60),
    "search": (30, 60),
}

RATE_SCOPE_BY_ENDPOINT = {
    "login_page": "verify_start",
    "login_start": "verify_start",
    "verify_start": "verify_start",
    "login_confirm": "verify_confirm",
    "verify_confirm": "verify_confirm",
    "profile_rate_action": "rating",
    "rate_profile": "rating",
    "remove_profile_rating": "rating",
    "profile_comment_create": "comment",
    "add_comment": "comment",
    "index": "search",
    "search_profiles": "search",
}


class RateLimiter:
    def __init__(self):
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, key, limit, window):
        now = time.monotonic()
        cutoff = now - window
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = deque()
                self._hits[key] = hits
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            if len(self._hits) > 10000:
                self._hits = {
                    k: v for k, v in self._hits.items() if v and v[-1] > cutoff
                }
            return True


def _pending_code(code):
    if not isinstance(code, str) or not code.strip():
        raise VerificationError("CODE_REQUIRED", "Confirmation code is required", 400)
    normalized = code.strip().upper()
    pending = session.get("pending")
    pending_code = pending.get("code") if isinstance(pending, dict) else None
    if not pending_code or not secrets.compare_digest(
        str(pending_code).upper(), normalized
    ):
        raise VerificationError(
            "CODE_NOT_FOUND",
            "Confirmation code does not belong to this session",
            404,
        )
    return normalized


def _safe_next(target):
    if not isinstance(target, str) or not target.startswith("/"):
        return None
    if target.startswith("//"):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


_PROFILE_PATH_RE = re.compile(r"^/profiles/(7656119\d{10})/?$")


def _steam_link_from_next(next_url):
    if not next_url:
        return ""
    match = _PROFILE_PATH_RE.match(urlsplit(next_url).path)
    if match is None:
        return ""
    return f"https://steamcommunity.com/profiles/{match.group(1)}"


def _signed(value):
    return f"{int(value):+d}"


def _load_secret_key(db_path):
    env_value = os.environ.get("DOTA_SECRET_KEY")
    if env_value:
        return env_value
    key_path = Path(db_path).resolve().parent / ".secret_key"
    try:
        stored = key_path.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    except FileNotFoundError:
        pass
    value = secrets.token_hex(32)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(value, encoding="utf-8")
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return value


def create_app(db_path=db.DEFAULT_DB_PATH, steam_client=None):
    db.init_db(db_path)
    service = VerificationService(db_path=db_path, steam_client=steam_client)
    app = Flask(__name__)
    app.config["SECRET_KEY"] = _load_secret_key(db_path)
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
        days=int(os.environ.get("DOTA_SESSION_DAYS", "30"))
    )
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.jinja_env.filters["signed"] = _signed
    limiter = RateLimiter()

    def csrf_token():
        token = session.get("_csrf")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf"] = token
        return token

    def check_csrf():
        expected = session.get("_csrf")
        provided = request.form.get("_csrf", "")
        if not expected or not secrets.compare_digest(expected, provided):
            abort(400)

    def api_author():
        steam_id = session.get("steam_id")
        if not steam_id:
            raise VerificationError("AUTH_REQUIRED", "Login is required", 401)
        return steam_id

    def flash_error(exc):
        flash(ERROR_TEXT_RU.get(exc.code, exc.message), "error")

    @app.before_request
    def load_current_user():
        if session:
            session.permanent = True
        g.user = None
        steam_id = session.get("steam_id")
        if steam_id:
            try:
                g.user = service.get_profile(steam_id)
            except VerificationError:
                session.pop("steam_id", None)

    @app.before_request
    def enforce_rate_limits():
        scope = RATE_SCOPE_BY_ENDPOINT.get(request.endpoint)
        if scope is None:
            return None
        limit, window = RATE_LIMITS[scope]
        key = f"{scope}:{request.remote_addr or 'unknown'}"
        if limiter.allow(key, limit, window):
            return None
        if request.path.startswith("/api/"):
            return (
                jsonify(error=ERROR_TEXT_RU["RATE_LIMITED"], code="RATE_LIMITED"),
                429,
            )
        abort(429)

    @app.context_processor
    def inject_globals():
        return {
            "current_user": g.get("user"),
            "csrf_token": csrf_token,
            "min_rating": MIN_POLITENESS_RATING,
            "max_rating": MAX_POLITENESS_RATING,
        }

    @app.errorhandler(VerificationError)
    def handle_verification_error(exc):
        return jsonify(error=exc.message, code=exc.code), exc.http_status

    @app.errorhandler(HTTPException)
    def handle_http_error(exc):
        if request.path.startswith("/api/"):
            return jsonify(error=exc.description, code=exc.name), exc.code
        description = HTTP_ERROR_TEXT_RU.get(exc.code, exc.description)
        return render_template("error.html", error=exc, description=description), exc.code

    @app.get("/health")
    def health():
        return jsonify(status="ok")

    # --- Public HTML pages ---

    @app.get("/")
    def index():
        query = request.args.get("q", "").strip()
        found = service.search_players(query)
        return render_template(
            "index.html",
            profiles=found["profiles"],
            steam_results=found["steam_results"],
            query=query,
        )

    @app.get("/profiles/<steam_id>")
    def profile_page(steam_id):
        try:
            try:
                profile = service.get_profile(steam_id)
            except VerificationError as exc:
                if exc.code != "PROFILE_NOT_FOUND":
                    raise
                profile = service.ensure_profile_from_steam(steam_id)
            comments = service.list_comments(steam_id)
        except VerificationError as exc:
            abort(exc.http_status, description=ERROR_TEXT_RU.get(exc.code, exc.message))
        author_rating = None
        if g.user:
            author_rating = service.get_author_rating(steam_id, g.user["steam_id"])
        return render_template(
            "profile.html",
            profile=profile,
            comments=comments,
            author_rating=author_rating,
        )

    @app.get("/steam/<vanity>")
    def steam_profile_open(vanity):
        try:
            profile = service.open_vanity(vanity)
        except VerificationError as exc:
            abort(exc.http_status, description=ERROR_TEXT_RU.get(exc.code, exc.message))
        return redirect(url_for("profile_page", steam_id=profile["steam_id"]))

    # --- Authentication (Steam profile verification) ---

    @app.get("/login")
    def login_page():
        if g.user:
            return redirect(url_for("cabinet"))
        next_url = _safe_next(request.args.get("next")) or ""
        steam_link = _steam_link_from_next(next_url)
        if steam_link:
            try:
                started = service.start(steam_link)
            except VerificationError as exc:
                flash_error(exc)
                return (
                    render_template("login.html", next=next_url, link=steam_link),
                    exc.http_status,
                )
            session["pending"] = started
            return render_template("login_confirm.html", started=started, next=next_url)
        return render_template("login.html", next=next_url, link="")

    @app.post("/login")
    def login_start():
        check_csrf()
        link = request.form.get("link", "")
        next_url = _safe_next(request.form.get("next")) or ""
        try:
            started = service.start(link)
        except VerificationError as exc:
            flash_error(exc)
            return render_template("login.html", next=next_url, link=link), exc.http_status
        session["pending"] = started
        return render_template("login_confirm.html", started=started, next=next_url)

    @app.post("/login/confirm")
    def login_confirm():
        check_csrf()
        code = request.form.get("code", "")
        next_url = _safe_next(request.form.get("next")) or ""
        try:
            profile = service.confirm(_pending_code(code))
        except VerificationError as exc:
            if exc.code in ("CODE_NOT_IN_PROFILE", "PROFILE_PRIVATE"):
                flash_error(exc)
                pending = session.get("pending") or {
                    "code": code,
                    "steam_id": "",
                    "expires_at": "",
                }
                return (
                    render_template("login_confirm.html", started=pending, next=next_url),
                    exc.http_status,
                )
            flash_error(exc)
            target = url_for("login_page")
            if next_url:
                target = url_for("login_page", next=next_url)
            return redirect(target)
        session["steam_id"] = profile["steam_id"]
        session.pop("pending", None)
        flash("Вы вошли в личный кабинет.", "success")
        return redirect(next_url or url_for("cabinet"))

    @app.post("/logout")
    def logout():
        check_csrf()
        session.pop("steam_id", None)
        session.pop("pending", None)
        flash("Вы вышли из аккаунта.", "success")
        return redirect(url_for("index"))

    @app.get("/cabinet")
    def cabinet():
        if not g.user:
            return redirect(url_for("login_page", next=url_for("cabinet")))
        comments = service.list_comments(g.user["steam_id"])
        return render_template("cabinet.html", profile=g.user, comments=comments)

    # --- Rating and comments (HTML forms, login required) ---

    @app.post("/profiles/<steam_id>/rating")
    def profile_rate_action(steam_id):
        check_csrf()
        if not g.user:
            return redirect(
                url_for("login_page", next=url_for("profile_page", steam_id=steam_id))
            )
        action = request.form.get("action")
        try:
            if action == "up":
                service.rate_profile(steam_id, g.user["steam_id"], 1)
            elif action == "down":
                service.rate_profile(steam_id, g.user["steam_id"], -1)
            elif action == "remove":
                service.remove_rating(steam_id, g.user["steam_id"])
            else:
                raise VerificationError("INVALID_RATING", "Unknown rating action", 400)
            flash("Оценка обновлена.", "success")
        except VerificationError as exc:
            flash_error(exc)
        return redirect(url_for("profile_page", steam_id=steam_id))

    @app.post("/profiles/<steam_id>/comments")
    def profile_comment_create(steam_id):
        check_csrf()
        if not g.user:
            return redirect(
                url_for("login_page", next=url_for("profile_page", steam_id=steam_id))
            )
        try:
            service.add_comment(steam_id, g.user["steam_id"], request.form.get("text"))
            flash("Комментарий добавлен.", "success")
        except VerificationError as exc:
            flash_error(exc)
        return redirect(url_for("profile_page", steam_id=steam_id))

    # --- JSON API ---

    @app.post("/api/verify/start")
    def verify_start():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = {}
        result = service.start(payload.get("link"))
        session["pending"] = result
        return jsonify(result), 201

    @app.post("/api/verify/confirm")
    def verify_confirm():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = {}
        result = service.confirm(_pending_code(payload.get("code")))
        session.pop("pending", None)
        return jsonify(result)

    @app.get("/api/me")
    def api_me():
        return jsonify(service.get_profile(api_author()))

    @app.get("/api/profiles")
    def search_profiles():
        query = request.args.get("q", "").strip()
        found = service.search_players(query)
        return jsonify(profiles=found["profiles"], steam_results=found["steam_results"])

    @app.get("/api/profiles/<steam_id>")
    def profile(steam_id):
        return jsonify(service.get_profile(steam_id))

    @app.post("/api/profiles/<steam_id>/rating")
    def rate_profile(steam_id):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = {}
        result = service.rate_profile(steam_id, api_author(), payload.get("value"))
        return jsonify(result), 201

    @app.delete("/api/profiles/<steam_id>/rating")
    def remove_profile_rating(steam_id):
        return jsonify(service.remove_rating(steam_id, api_author()))

    @app.get("/api/profiles/<steam_id>/comments")
    def list_comments(steam_id):
        return jsonify(comments=service.list_comments(steam_id))

    @app.post("/api/profiles/<steam_id>/comments")
    def add_comment(steam_id):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = {}
        result = service.add_comment(steam_id, api_author(), payload.get("text"))
        return jsonify(result), 201

    return app


def main():
    host = os.environ.get("DOTA_HOST", "192.168.1.45")
    port = int(os.environ.get("DOTA_PORT", "8000"))
    use_reloader = os.environ.get("DOTA_RELOAD", "1") != "0"
    app = create_app()
    app.run(host=host, port=port, debug=False, use_reloader=use_reloader)


if __name__ == "__main__":
    main()
