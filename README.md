# Dota 2 Site

Веб-сайт с профилями игроков Dota 2: вход через подтверждение Steam-профиля, рейтинг вежливости и комментарии.

Пользователь вводит ссылку на Steam-профиль, получает код подтверждения, вставляет его в описание (Summary) профиля Steam, после чего может войти в личный кабинет, ставить оценки `-10..+10` и писать комментарии другим игрокам.

## Структура

- `backend/` - Flask-приложение: HTML-страницы, JSON API, работа со Steam и SQLite.
- `cli.py` - консольный клиент для сценария подтверждения профиля.
- `db/schema.sql` - схема SQLite-базы.
- `tests/` - тесты основного сайта.
- `dota-rating/` - отдельный сервис расчёта рейтинга игрока по матчам через OpenDota (см. `dota-rating/README.md`).
- `start_site.bat`, `verify_steam.bat` - скрипты запуска для Windows.

## Запуск

Требуется Python 3.11+.

```bash
pip install -r requirements.txt
python -m backend.app
```

Сервер запускается через waitress в рабочем режиме, без автоперезагрузки. По умолчанию он слушает `http://127.0.0.1:8000` (адрес и порт можно изменить через переменные окружения). На Windows удобнее запускать `start_site.bat`.

Cookie сессии защищены флагом `Secure` по умолчанию (рабочий сервер за HTTPS). Для локальной разработки по HTTP задайте `DOTA_COOKIE_SECURE=0` — это уже сделано в `start_site.bat`.

База данных `db/dota_site.db` и секретный ключ `db/.secret_key` создаются автоматически при первом запуске и не попадают в git.

### CLI

При запущенном сервере:

```bash
python cli.py
```

Или `verify_steam.bat` на Windows.

## Переменные окружения

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DOTA_HOST` | `127.0.0.1` | Адрес, на котором слушает сервер |
| `DOTA_PORT` | `8000` | Порт сервера |
| `DOTA_SECRET_KEY` | генерируется в `db/.secret_key` | Ключ подписи сессий |
| `DOTA_SESSION_DAYS` | `30` | Время жизни сессии в днях |
| `DOTA_COOKIE_SECURE` | `1` | Флаг `Secure` у cookie сессии; `0` - только для локальной разработки по HTTP |
| `DOTA_RATINGS_API_KEY` | не задана | Секретный ключ для `PUT /api/profiles/<steam_id>/ratings` (заголовок `X-API-Key`); если не задан, запросы отклоняются с 401 |
| `DOTA_API_URL` | `http://127.0.0.1:8000` | Адрес API для `cli.py` |
| `DOTA_DB_PATH` | `db/dota_site.db` | Путь к файлу базы данных SQLite |
| `DOTA_DISCORD_ALLOWED_REDIRECTS` | не задана | Список разрешённых `redirect_uri` для Discord-флоу через запятую; если не задан или пуст - все адреса возврата отклоняются |

## Основные маршруты

- `GET /` - поиск игроков и профилей Steam.
- `GET /rating` - рейтинг игроков с разделением на добрых и токсичных.
- `GET /login`, `POST /login`, `POST /login/confirm` - подтверждение Steam-профиля.
- `GET /cabinet` - редирект на собственный профиль.
- `GET /profiles/<steam_id>` - страница профиля с оценкой и комментариями.
- `POST /profiles/<steam_id>/rating` - поставить/снять оценку.
- `POST /profiles/<steam_id>/comments` - добавить комментарий.
- `GET /health` - проверка доступности.
- `GET /docs` - документация API (ссылка в футере).
- `GET /discord/authorize`, `POST /discord/authorize` - согласие на передачу профиля Discord-боту.

JSON API:

- `POST /api/verify/start`, `POST /api/verify/confirm` - начать и завершить подтверждение.
- `GET /api/me` - текущий пользователь.
- `GET /api/profiles?q=...` - поиск профилей.
- `GET /api/profiles/<steam_id>` - профиль игрока.
- `POST /api/profiles/<steam_id>/rating`, `DELETE /api/profiles/<steam_id>/rating` - оценка.
- `PUT /api/profiles/<steam_id>/ratings` - передать рейтинг вежливости и/или рейтинг Dota (`politeness_rating` от -10 до 10, `dota_rating` - целое число от 0 до 100000). Требуется заголовок `X-API-Key` с ключом из `DOTA_RATINGS_API_KEY`; без ключа или при неверном ключе - 401. Поля можно передавать по отдельности, возвращается обновлённый профиль.
- `GET /api/profiles/<steam_id>/comments`, `POST /api/profiles/<steam_id>/comments` - комментарии.
- `POST /api/discord/token` - обмен одноразового кода (выданного после согласия на `/discord/authorize`) на профиль игрока с рейтингами `politeness_rating` и `dota_rating`; тело `{"code": "...", "redirect_uri": "..."}`, код действует 5 минут.

## Тесты

```bash
python -m pytest
```

Тесты сервиса `dota-rating` запускаются отдельно:

```bash
cd dota-rating
python -m pytest
```

Живой тест OpenDota включается переменной `RUN_LIVE_TESTS=1`.

## Безопасность

- Не коммитьте `db/.secret_key`, `db/*.db`, `dota-rating/data/` и файлы `.env`.
- В production задайте `DOTA_SECRET_KEY` через переменную окружения.
- Для доступа к OpenDota можно задать `OPENDOTA_API_KEY` (см. `dota-rating/README.md`).
