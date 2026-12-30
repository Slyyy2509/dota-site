import os
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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
from backend.ratelimit import RateLimiter
from backend.service import (
    MAX_POLITENESS_RATING,
    MIN_POLITENESS_RATING,
    NEGATIVE_RATING_TAGS,
    POSITIVE_RATING_TAGS,
    RATING_TAG_LABELS,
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
    "REDIRECT_URI_REQUIRED": "Не указан адрес возврата.",
    "INVALID_REDIRECT_URI": "Некорректный адрес возврата.",
    "REDIRECT_URI_NOT_ALLOWED": "Адрес возврата не разрешён.",
    "REDIRECT_URI_MISMATCH": "Адрес возврата не совпадает с исходным.",
    "INVALID_STATE": "Некорректный параметр state.",
    "AUTHOR_REQUIRED": "Автор не определён.",
    "AUTHOR_NOT_FOUND": "Профиль автора не найден.",
    "AUTH_REQUIRED": "Требуется вход.",
    "INVALID_RATING": "Некорректная оценка.",
    "INVALID_DOTA_RATING": "Некорректный рейтинг Dota.",
    "RATINGS_REQUIRED": "Укажите рейтинг вежливости или рейтинг Dota.",
    "SELF_RATING": "Нельзя оценивать собственный профиль.",
    "SELF_COMMENT": "Нельзя комментировать собственный профиль.",
    "RATING_ALREADY_EXISTS": (
        "Вы уже оставили оценку. Сначала снимите старую оценку, чтобы поставить новую."
    ),
    "RATING_LIMIT_REACHED": (
        f"Рейтинг должен оставаться в диапазоне от {MIN_POLITENESS_RATING} "
        f"до {MAX_POLITENESS_RATING}."
    ),
    "RATING_NOT_FOUND": "Оценка не найдена.",
    "TAGS_REQUIRED": "Выберите хотя бы один тег оценки.",
    "INVALID_TAGS": "Некорректные теги оценки.",
    "RATINGS_KEY_INVALID": "Неверный или отсутствующий API-ключ.",
    "RATE_LIMITED": "Слишком много запросов. Попробуйте позже.",
    "CODE_MISMATCH": "Код не совпадает с кодом, выданным в этом браузере.",
    "COMMENT_REQUIRED": "Введите текст комментария.",
    "COMMENT_TOO_LONG": "Комментарий слишком длинный (максимум 1000 символов).",
}

HTTP_ERROR_TEXT_RU = {
    400: "Некорректный запрос.",
    404: "Страница не найдена.",
    405: "Метод не поддерживается.",
    429: "Слишком много запросов. Попробуйте позже.",
}


def _safe_next(target):
    if not isinstance(target, str) or not target.startswith("/"):
        return None
    if target.startswith("//"):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


def _signed(value):
    return f"{int(value):+d}"


RU_MONTHS = (
    "янв", "фев", "мар", "апр", "май", "июн",
    "июл", "авг", "сен", "окт", "ноя", "дек",
)


def _ru_date(value):
    if not isinstance(value, str) or len(value) < 10:
        return value
    try:
        year, month, day = int(value[0:4]), int(value[5:7]), int(value[8:10])
    except ValueError:
        return value
    if not 1 <= month <= 12:
        return value
    return f"{day} {RU_MONTHS[month - 1]} {year}"


MAX_REDIRECT_URI_LENGTH = 2000
MAX_STATE_LENGTH = 512
RATINGS_API_KEY_ENV = "DOTA_RATINGS_API_KEY"
PROFILES_PER_PAGE = 12
LOGIN_RATE_LIMIT = 10
LOGIN_RATE_WINDOW_SECONDS = 60
SEARCH_RATE_LIMIT = 30
SEARCH_RATE_WINDOW_SECONDS = 60
PROFILE_OPEN_RATE_LIMIT = 20
PROFILE_OPEN_RATE_WINDOW_SECONDS = 60


def _allowed_discord_redirects():
    raw = os.environ.get("DOTA_DISCORD_ALLOWED_REDIRECTS", "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _validate_redirect_uri(uri):
    if not isinstance(uri, str) or not uri.strip():
        raise VerificationError(
            "REDIRECT_URI_REQUIRED", "redirect_uri is required", 400
        )
    if len(uri) > MAX_REDIRECT_URI_LENGTH:
        raise VerificationError(
            "INVALID_REDIRECT_URI", "redirect_uri is too long", 400
        )
    parts = urlsplit(uri)
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or parts.username
        or parts.password
    ):
        raise VerificationError(
            "INVALID_REDIRECT_URI",
            "redirect_uri must be a valid http(s) URL",
            400,
        )
    # Default-deny: when the allowlist is missing or empty, every redirect is
    # rejected instead of allowing arbitrary callback URLs.
    allowed = _allowed_discord_redirects()
    if uri not in allowed:
        raise VerificationError(
            "REDIRECT_URI_NOT_ALLOWED", "redirect_uri is not allowed", 400
        )
    return uri


def _clean_state(state):
    if state is None:
        return ""
    if not isinstance(state, str) or len(state) > MAX_STATE_LENGTH:
        raise VerificationError("INVALID_STATE", "Invalid state parameter", 400)
    return state


def _with_query(url, params):
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in params.items():
        if value is not None:
            query[key] = value
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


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
    # Secure cookies are on by default (production over HTTPS). Local HTTP
    # development can opt out with DOTA_COOKIE_SECURE=0.
    app.config["SESSION_COOKIE_SECURE"] = (
        os.environ.get("DOTA_COOKIE_SECURE", "1") != "0"
    )
    limiter = RateLimiter()
    limiter.configure("login", LOGIN_RATE_LIMIT, LOGIN_RATE_WINDOW_SECONDS)
    limiter.configure("search", SEARCH_RATE_LIMIT, SEARCH_RATE_WINDOW_SECONDS)
    limiter.configure(
        "profile_open", PROFILE_OPEN_RATE_LIMIT, PROFILE_OPEN_RATE_WINDOW_SECONDS
    )
    app.extensions["dota_rate_limiter"] = limiter
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.jinja_env.filters["signed"] = _signed
    app.jinja_env.filters["ru_date"] = _ru_date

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

    def check_rate_limit(bucket):
        client_key = request.remote_addr or "unknown"
        if limiter.allow(bucket, client_key):
            return
        if request.path.startswith("/api/"):
            raise VerificationError("RATE_LIMITED", "Too many requests", 429)
        abort(429)

    def require_ratings_api_key():
        expected = os.environ.get(RATINGS_API_KEY_ENV, "").strip()
        provided = request.headers.get("X-API-Key", "").strip()
        if not provided:
            authorization = request.headers.get("Authorization", "")
            if authorization[:7].lower() == "bearer ":
                provided = authorization[7:].strip()
        if (
            not expected
            or not provided
            or not secrets.compare_digest(
                expected.encode("utf-8"), provided.encode("utf-8")
            )
        ):
            raise VerificationError(
                "RATINGS_KEY_INVALID", "Invalid or missing API key", 401
            )

    @app.before_request
    def apply_rate_limits():
        endpoint = request.endpoint
        if endpoint in (
            "login_start",
            "login_confirm",
            "verify_start",
            "verify_confirm",
        ):
            if request.method == "POST":
                check_rate_limit("login")
        elif endpoint == "index":
            if request.args.get("q", "").strip():
                check_rate_limit("search")
        elif endpoint == "search_profiles":
            check_rate_limit("search")
        elif endpoint == "steam_profile_open":
            check_rate_limit("profile_open")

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

    @app.context_processor
    def inject_globals():
        return {
            "current_user": g.get("user"),
            "csrf_token": csrf_token,
            "min_rating": MIN_POLITENESS_RATING,
            "max_rating": MAX_POLITENESS_RATING,
            "positive_tags": POSITIVE_RATING_TAGS,
            "negative_tags": NEGATIVE_RATING_TAGS,
            "rating_tag_labels": RATING_TAG_LABELS,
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
        all_profiles = found["profiles"]
        try:
            page = int(request.args.get("page", "1"))
        except (TypeError, ValueError):
            page = 1
        total = len(all_profiles)
        pages = max(1, (total + PROFILES_PER_PAGE - 1) // PROFILES_PER_PAGE)
        page = min(max(page, 1), pages)
        start = (page - 1) * PROFILES_PER_PAGE
        return render_template(
            "index.html",
            profiles=all_profiles[start:start + PROFILES_PER_PAGE],
            total_profiles=total,
            page=page,
            pages=pages,
            steam_results=found["steam_results"],
            query=query,
        )

    @app.get("/rating")
    def rating_page():
        category = request.args.get("type", "kind")
        if category not in ("kind", "toxic"):
            category = "kind"
        players = service.leaderboard(category)
        return render_template(
            "rating.html",
            players=players,
            category=category,
        )

    @app.get("/profiles/<steam_id>")
    def profile_page(steam_id):
        try:
            try:
                profile = service.get_profile(steam_id)
            except VerificationError as exc:
                if exc.code != "PROFILE_NOT_FOUND":
                    raise
                check_rate_limit("profile_open")
                profile = service.ensure_profile_from_steam(steam_id)
            comments = service.list_comments(steam_id)
        except VerificationError as exc:
            abort(exc.http_status, description=ERROR_TEXT_RU.get(exc.code, exc.message))
        author_rating = None
        author_tags = []
        if g.user:
            author_rating = service.get_author_rating(steam_id, g.user["steam_id"])
            if author_rating is not None:
                author_tags = service.get_author_tags(steam_id, g.user["steam_id"])
        return render_template(
            "profile.html",
            profile=profile,
            comments=comments,
            author_rating=author_rating,
            author_tags=author_tags,
            profile_tags=service.get_profile_tags(steam_id),
            heroes=service.top_heroes(steam_id),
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
            return redirect(url_for("profile_page", steam_id=g.user["steam_id"]))
        next_url = _safe_next(request.args.get("next")) or ""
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
        pending = session.get("pending")
        expected_code = pending.get("code") if isinstance(pending, dict) else None
        if (
            not expected_code
            or not code
            or not secrets.compare_digest(
                str(expected_code).strip().upper(), str(code).strip().upper()
            )
        ):
            # A code issued to another browser (or no pending login in this
            # session) must never authenticate this client.
            flash(ERROR_TEXT_RU["CODE_MISMATCH"], "error")
            return render_template("login.html", next=next_url, link=""), 400
        try:
            profile = service.confirm(code)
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
        flash("Вы вошли в свой профиль.", "success")
        return redirect(
            next_url or url_for("profile_page", steam_id=profile["steam_id"])
        )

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
        return redirect(url_for("profile_page", steam_id=g.user["steam_id"]))

    @app.get("/docs")
    def api_docs():
        return render_template("api_docs.html")

    # --- Discord bot verification flow ---

    @app.get("/discord/authorize")
    def discord_authorize():
        try:
            redirect_uri = _validate_redirect_uri(request.args.get("redirect_uri"))
            state = _clean_state(request.args.get("state"))
        except VerificationError as exc:
            abort(exc.http_status, description=ERROR_TEXT_RU.get(exc.code, exc.message))
        if not g.user:
            params = {"redirect_uri": redirect_uri}
            if state:
                params["state"] = state
            next_url = url_for("discord_authorize", **params)
            return redirect(url_for("login_page", next=next_url))
        return render_template(
            "discord_authorize.html",
            redirect_uri=redirect_uri,
            state=state,
        )

    @app.post("/discord/authorize")
    def discord_authorize_submit():
        check_csrf()
        try:
            redirect_uri = _validate_redirect_uri(request.form.get("redirect_uri"))
            state = _clean_state(request.form.get("state"))
        except VerificationError as exc:
            abort(exc.http_status, description=ERROR_TEXT_RU.get(exc.code, exc.message))
        if not g.user:
            params = {"redirect_uri": redirect_uri}
            if state:
                params["state"] = state
            next_url = url_for("discord_authorize", **params)
            return redirect(url_for("login_page", next=next_url))
        decision = request.form.get("decision")
        if decision == "approve":
            code = service.create_discord_code(
                g.user["steam_id"], redirect_uri, state or None
            )
            return redirect(
                _with_query(redirect_uri, {"code": code, "state": state or None})
            )
        if decision == "deny":
            return redirect(
                _with_query(
                    redirect_uri,
                    {"error": "access_denied", "state": state or None},
                )
            )
        abort(400)

    # --- Rating and comments (HTML forms, login required) ---

    @app.post("/profiles/<steam_id>/rating")
    def profile_rate_action(steam_id):
        check_csrf()
        if not g.user:
            return redirect(
                url_for("login_page", next=url_for("profile_page", steam_id=steam_id))
            )
        action = request.form.get("action")
        tags = request.form.getlist("tags")
        try:
            if action == "up":
                service.rate_profile(steam_id, g.user["steam_id"], 1, tags)
            elif action == "down":
                service.rate_profile(steam_id, g.user["steam_id"], -1, tags)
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
        return jsonify(result), 201

    @app.post("/api/verify/confirm")
    def verify_confirm():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = {}
        result = service.confirm(payload.get("code"))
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
        result = service.rate_profile(
            steam_id, api_author(), payload.get("value"), payload.get("tags")
        )
        return jsonify(result), 201

    @app.delete("/api/profiles/<steam_id>/rating")
    def remove_profile_rating(steam_id):
        return jsonify(service.remove_rating(steam_id, api_author()))

    @app.put("/api/profiles/<steam_id>/ratings")
    def update_profile_ratings(steam_id):
        require_ratings_api_key()
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = {}
        ratings = {}
        if "politeness_rating" in payload:
            ratings["politeness_rating"] = payload["politeness_rating"]
        if "dota_rating" in payload:
            ratings["dota_rating"] = payload["dota_rating"]
        return jsonify(service.set_profile_ratings(steam_id, **ratings))

    @app.post("/api/discord/token")
    def discord_token():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = {}
        profile = service.exchange_discord_code(
            payload.get("code"), payload.get("redirect_uri")
        )
        return jsonify(profile)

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
    host = os.environ.get("DOTA_HOST", "127.0.0.1")
    port = int(os.environ.get("DOTA_PORT", "8000"))
    app = create_app()
    from waitress import serve

    # Production server: waitress, no auto-reload.
    serve(app, host=host, port=port)


if __name__ == "__main__":
    main()
