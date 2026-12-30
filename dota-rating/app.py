import logging
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from dotarating.client import InvalidTargetError, PlayerNotFoundError, UpstreamError
from dotarating.service import CalculationTimeoutError, Service

DEMO_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Рейтинг сайта Dota 2</title>
<style>
  :root { color-scheme: light dark; }
  body {
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    margin: 0; padding: 32px 16px; background: #f5f6f8; color: #1c1e21;
  }
  main { max-width: 720px; margin: 0 auto; }
  h1 { font-size: 24px; margin: 0 0 6px; }
  .sub { color: #606770; margin: 0 0 24px; font-size: 15px; }
  form { display: flex; gap: 10px; margin-bottom: 24px; }
  input {
    flex: 1; padding: 12px 14px; font-size: 15px; border: 1px solid #ccd0d5;
    border-radius: 8px; background: #fff; color: #1c1e21;
  }
  button {
    padding: 12px 22px; font-size: 15px; border: 0; border-radius: 8px;
    background: #3b6ef5; color: #fff; cursor: pointer;
  }
  button:disabled { opacity: .6; cursor: default; }
  .card {
    background: #fff; border: 1px solid #e4e6eb; border-radius: 12px;
    padding: 24px; display: none;
  }
  .card.visible { display: block; }
  .head { display: flex; align-items: center; gap: 16px; margin-bottom: 20px; }
  .head img.avatar {
    width: 64px; height: 64px; border-radius: 50%; object-fit: cover;
    background: #e4e6eb;
  }
  .nickname { font-size: 20px; font-weight: 600; }
  .medal { display: inline-flex; align-items: center; gap: 6px; margin-top: 4px; color: #606770; }
  .medal img { width: 24px; height: 24px; }
  .rating-value { font-size: 48px; font-weight: 700; line-height: 1.1; }
  .rating-label { font-size: 13px; text-transform: uppercase; letter-spacing: .06em; color: #606770; }
  .disclaimer { margin-top: 6px; font-size: 13px; color: #8a8d91; }
  .meta { margin-top: 16px; font-size: 15px; line-height: 1.7; }
  .note { margin-top: 12px; font-size: 14px; color: #4b4f56; }
  .error { color: #c0392b; margin-top: 16px; }
  @media (prefers-color-scheme: dark) {
    body { background: #18191a; color: #e4e6eb; }
    .sub, .medal, .rating-label, .note { color: #b0b3b8; }
    .disclaimer { color: #8a8d91; }
    input { background: #242526; color: #e4e6eb; border-color: #3a3b3c; }
    .card { background: #242526; border-color: #3a3b3c; }
  }
</style>
</head>
<body>
<main>
  <h1>Рейтинг сайта игрока Dota 2</h1>
  <p class="sub">Вставьте ссылку Dotabuff, account_id или SteamID64.</p>
  <form id="form">
    <input id="target" placeholder="https://www.dotabuff.com/players/1061867570" required>
    <button id="submit" type="submit">Показать</button>
  </form>
  <div id="error" class="error" hidden></div>
  <section id="card" class="card">
    <div class="head">
      <img id="avatar" class="avatar" alt="" hidden>
      <div>
        <div id="nickname" class="nickname"></div>
        <div class="medal">
          <img id="medal-icon" alt="" hidden>
          <span id="medal-label"></span>
        </div>
      </div>
    </div>
    <div class="rating-label">Рейтинг сайта</div>
    <div id="rating-value" class="rating-value"></div>
    <div id="rating-disclaimer" class="disclaimer">Это оценка сайта, а не MMR из Dota 2.</div>
    <div class="meta">
      <div id="matches-used"></div>
      <div id="confidence"></div>
      <div id="matches-stats"></div>
    </div>
    <div id="note" class="note"></div>
  </section>
</main>
<script>
const CONFIDENCE_RU = { none: "нет", low: "низкая", medium: "средняя", high: "высокая" };
const form = document.getElementById("form");
const input = document.getElementById("target");
const button = document.getElementById("submit");
const errorBox = document.getElementById("error");
const card = document.getElementById("card");

function setText(id, text) {
  document.getElementById(id).textContent = text;
}

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = false;
  card.classList.remove("visible");
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorBox.hidden = true;
  button.disabled = true;
  button.textContent = "Считаю...";
  try {
    const response = await fetch("/api/profile?target=" + encodeURIComponent(input.value.trim()));
    const payload = await response.json();
    if (!response.ok) {
      showError((payload.error && payload.error.message) || "Ошибка запроса");
      return;
    }
    render(payload);
  } catch (err) {
    showError("Не удалось связаться с сервером");
  } finally {
    button.disabled = false;
    button.textContent = "Показать";
  }
});

function render(data) {
  const profile = data.profile || {};
  const rank = data.rank || {};
  const rating = data.site_rating || {};
  const matches = data.matches || {};

  const avatar = document.getElementById("avatar");
  if (profile.avatar) {
    avatar.src = profile.avatar;
    avatar.hidden = false;
  } else {
    avatar.hidden = true;
  }
  setText("nickname", profile.nickname || "Игрок");

  const medalIcon = document.getElementById("medal-icon");
  if (rank.icon_url) {
    medalIcon.src = rank.icon_url;
    medalIcon.hidden = false;
  } else {
    medalIcon.hidden = true;
  }
  setText("medal-label", rank.label || "Не откалиброван");

  if (rating.value === null || rating.value === undefined) {
    setText("rating-value", "Нет оценки");
  } else {
    setText("rating-value", String(rating.value));
  }
  setText("matches-used", "Учтено рейтинговых матчей: " + (rating.matches_used ?? 0));
  setText("confidence", "Уверенность: " + (CONFIDENCE_RU[rating.confidence] || rating.confidence || "нет"));
  const winrate = matches.winrate === null || matches.winrate === undefined
    ? "-" : matches.winrate + "%";
  setText(
    "matches-stats",
    "Матчи: " + (matches.total ?? 0) + " (" + (matches.wins ?? 0) + " W / " +
    (matches.losses ?? 0) + " L), винрейт " + winrate
  );
  setText("note", rating.note || "");
  card.classList.add("visible");
}
</script>
</body>
</html>
"""


def _error_response(status_code, code, message):
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def create_app(service=None):
    app = FastAPI(title="Dota 2 site rating")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "OPTIONS"],
        allow_headers=["*"],
    )
    svc = service or Service()

    @app.exception_handler(InvalidTargetError)
    async def invalid_target_handler(request: Request, exc: InvalidTargetError):
        return _error_response(400, "invalid_target", str(exc))

    @app.exception_handler(PlayerNotFoundError)
    async def player_not_found_handler(request: Request, exc: PlayerNotFoundError):
        return _error_response(404, "player_not_found", str(exc))

    @app.exception_handler(UpstreamError)
    async def upstream_error_handler(request: Request, exc: UpstreamError):
        return _error_response(502, "upstream_error", str(exc))

    @app.exception_handler(CalculationTimeoutError)
    async def timeout_handler(request: Request, exc: CalculationTimeoutError):
        return _error_response(504, "timeout", str(exc))

    @app.get("/", response_class=HTMLResponse)
    def index():
        return HTMLResponse(DEMO_HTML)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/api/profile")
    def profile_by_target(target: str = ""):
        return svc.get_profile(target)

    @app.get("/api/profile/{account_id}")
    def profile_by_account(account_id: str):
        return svc.get_profile(account_id)

    return app


app = create_app()


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8001"))
    uvicorn.run("app:app", host=host, port=port)


if __name__ == "__main__":
    main()
