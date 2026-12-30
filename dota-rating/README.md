# Dota 2 Rating Service

Небольшой HTTP-сервис, который по ссылке Dotabuff, `account_id` или SteamID64 отдаёт профиль игрока Dota 2 и считает собственный рейтинг игрока по его последним рейтинговым матчам и медали.

Сервис не показывает MMR с чужих сайтов: значение `site_rating` - это оценка, посчитанная по открытым матчам через Glicko-1. Официальная медаль (`rank`) показывается как есть.

## Запуск

```bash
pip install -r requirements.txt
uvicorn app:app --host 127.0.0.1 --port 8000
```

Демо-страница: http://127.0.0.1:8000/

CLI (печатает JSON в stdout, ошибки в stderr):

```bash
python cli.py 1061867570
```

## Переменные окружения

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `OPENDOTA_API_KEY` | не задана | Ключ OpenDota (добавляется как `api_key` к запросам, не логируется) |
| `DB_PATH` | `data/dota_rating.db` | Путь к SQLite-кэшу |
| `CACHE_TTL_SECONDS` | `21600` | Время жизни готового ответа профиля |
| `MATCH_WINDOW` | `100` | Сколько последних матчей смотреть (не больше 100) |
| `PORT` | `8000` | Порт при запуске через `python app.py` |
| `CALC_TIMEOUT_SECONDS` | `300` | Максимальное время расчёта, после него ответ 504 |

## API

- `GET /api/profile?target=<urlencoded>` - target может быть ссылкой Dotabuff, `account_id` или SteamID64.
- `GET /api/profile/{account_id}` - только числовой `account_id`.
- `GET /healthz` - `{"ok": true}`.
- `GET /` - демо-страница.

Примеры:

```bash
curl "http://127.0.0.1:8000/api/profile?target=https%3A%2F%2Fwww.dotabuff.com%2Fplayers%2F1061867570"
curl "http://127.0.0.1:8000/api/profile/1061867570"
```

### Поля ответа

```json
{
  "source": "own-glicko-v1",
  "account_id": 1061867570,
  "dotabuff_url": "https://ru.dotabuff.com/players/1061867570",
  "profile": {
    "nickname": "Flusk",
    "avatar": "https://avatars.steamstatic.com/example.jpg",
    "steam_profile": "https://steamcommunity.com/profiles/76561199022133298/",
    "country": "ru"
  },
  "rank": {
    "rank_tier": 53,
    "medal": "Legend",
    "stars": 3,
    "label": "Legend 3",
    "icon_url": "https://www.opendota.com/assets/images/dota2/rank_icons/rank_icon_5.png",
    "leaderboard_rank": null,
    "is_official_medal": true
  },
  "site_rating": {
    "value": 3465,
    "label": "Рейтинг сайта",
    "is_estimate": true,
    "matches_used": 87,
    "anchor_rating": 3465,
    "delta_from_anchor": 0,
    "confidence": "high",
    "note": "Оценка по последним рейтинговым матчам. Не является MMR из Dota 2."
  },
  "matches": {
    "total": 1043,
    "wins": 535,
    "losses": 508,
    "winrate": 51.3
  }
}
```

- `rank` - официальная медаль из OpenDota (`rank_tier // 10` - медаль, `rank_tier % 10` - звёзды). Для Immortal и пустого `rank_tier` подпись отличается, иконка есть только для медалей 1-8.
- `site_rating.value` - "Рейтинг сайта", целое число или `null`, если медали нет или не нашлось валидных рейтинговых матчей. `confidence`: `none`, `low` (1-19 матчей), `medium` (20-59), `high` (60+).
- `matches` - общая статистика побед и поражений из OpenDota, `winrate` в процентах с одним знаком.

### Ошибки

Формат `{"error": {"code": "...", "message": "..."}}`:

- 400 `invalid_target` - не удалось разобрать `target`;
- 404 `player_not_found` - игрок не найден в OpenDota или профиль скрыт;
- 502 `upstream_error` - OpenDota недоступна после повторов;
- 504 `timeout` - расчёт не уложился в отведённое время.

CORS разрешён для любого origin: данные публичные и только для чтения.

## Алгоритм

1. Берутся последние матчи игрока из `/players/{account_id}/matches`, остаются только рейтинговые: `lobby_type == 7` и не Turbo (`game_mode != 23`). Матчи сортируются от старых к новым, дубли убираются.
2. Для каждого матча детали (`/matches/{match_id}`) берутся из кэша или из OpenDota. Матч пропускается, если в нём меньше 10 игроков с `account_id`, нет `radiant_win` или нет целевого игрока.
3. Каждый игрок при первом появлении инициализируется Glicko-1 состоянием: при медали `rating = seed(rank_tier)`, `rd = 100`; без медали `rating = 2500`, `rd = 350`. `seed` - центр звезды медали по таблице сообщества.
4. Матчи обрабатываются от старых к новым: средний рейтинг и командный RD (`sqrt` среднего квадрата RD) считаются по командам, все 10 игроков обновляются формулой Glicko-1, личный RD ограничен снизу 100.
5. Итог: `round(rating)` - `site_rating.value`, `anchor_rating = seed(rank_tier)` и `delta_from_anchor = value - anchor_rating`. Если у игрока нет медали или нет валидных матчей, `value = null`, `confidence = "none"`.

Кэш: детали матчей хранятся в SQLite бессрочно и переиспользуются между игроками; готовый ответ профиля - с TTL `CACHE_TTL_SECONDS`. Запросы к OpenDota идут последовательно с паузой не меньше 1.05 с, при 429 сервис ждёт `Retry-After` (или 60 с), при 5xx и таймаутах - 2, 4, 8 с.

## Ограничения

- Медаль - грубый ориентир, `rank_tier` может отставать от текущей формы игрока.
- `rank_tier` в деталях матча, скорее всего, текущая медаль игрока, а не медаль на момент матча; это допустимо для стартового якоря.
- Точность оценки ориентировочно ±200-400.
- Turbo и unranked матчи не учитываются; окно - только последние 100 матчей.
- Первый расчёт может занять около 2 минут из-за ограничения OpenDota (60 запросов в минуту).

## Дисклеймер

Рейтинг сайта - это оценка по открытым матчам, а не официальный MMR Dota 2. Точный MMR видит только владелец аккаунта в клиенте.
