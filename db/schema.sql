-- Dota 2 site database schema (SQLite).

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS profiles (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT    NOT NULL
                              CHECK (length(trim(name)) BETWEEN 1 AND 64),
    -- SteamID64 of a personal account: 17 digits, always starts with 7656119.
    steam_id          TEXT    NOT NULL UNIQUE
                              CHECK (steam_id GLOB '7656119[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'),
    -- Official Dota 2 medal: medal = rank_tier // 10, stars = rank_tier % 10.
    rank_tier         INTEGER,
    leaderboard_rank  INTEGER,
    -- External Dota rating (for example site_rating from dota-rating service).
    dota_rating       INTEGER NOT NULL DEFAULT 0
                              CHECK (dota_rating >= 0),
    -- Score on a -10..+10 scale (21 states), starts at 0.
    politeness_rating INTEGER NOT NULL DEFAULT 0
                              CHECK (politeness_rating BETWEEN -10 AND 10),
    avatar_url        TEXT,
    -- 1 once the owner confirmed the profile by logging in through Steam.
    verified          INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0, 1)),
    created_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS steam_verifications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    steam_id     TEXT    NOT NULL,
    code         TEXT    NOT NULL UNIQUE,
    status       TEXT    NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending', 'confirmed')),
    created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    expires_at   TEXT    NOT NULL,
    confirmed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_steam_verifications_steam_id
    ON steam_verifications (steam_id, status);

-- One active rating per author per profile; value is +1 or -1.
CREATE TABLE IF NOT EXISTS profile_ratings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id      INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
    author_steam_id TEXT    NOT NULL
                            CHECK (author_steam_id GLOB '7656119[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'),
    value           INTEGER NOT NULL CHECK (value IN (-1, 1)),
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (profile_id, author_steam_id)
);

CREATE INDEX IF NOT EXISTS idx_profile_ratings_profile_id
    ON profile_ratings (profile_id);

-- Tags chosen with a politeness rating; deleted together with the rating.
CREATE TABLE IF NOT EXISTS profile_rating_tags (
    rating_id INTEGER NOT NULL REFERENCES profile_ratings (id) ON DELETE CASCADE,
    tag       TEXT    NOT NULL CHECK (length(tag) BETWEEN 1 AND 32),
    PRIMARY KEY (rating_id, tag)
);

CREATE INDEX IF NOT EXISTS idx_profile_rating_tags_rating_id
    ON profile_rating_tags (rating_id);

CREATE TABLE IF NOT EXISTS profile_comments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id      INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
    author_steam_id TEXT    NOT NULL
                            CHECK (author_steam_id GLOB '7656119[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'),
    text            TEXT    NOT NULL CHECK (length(trim(text)) BETWEEN 1 AND 1000),
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_profile_comments_profile_id
    ON profile_comments (profile_id, id);

-- One-time authorization codes issued after the user consents to share their
-- profile with a Discord bot; exchanged for profile data via /api/discord/token.
CREATE TABLE IF NOT EXISTS discord_auth_codes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT    NOT NULL UNIQUE,
    steam_id     TEXT    NOT NULL,
    redirect_uri TEXT    NOT NULL,
    state        TEXT,
    status       TEXT    NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending', 'used')),
    created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    expires_at   TEXT    NOT NULL,
    used_at      TEXT
);

CREATE INDEX IF NOT EXISTS idx_discord_auth_codes_steam_id
    ON discord_auth_codes (steam_id, status);

CREATE TRIGGER IF NOT EXISTS profiles_set_updated_at
AFTER UPDATE ON profiles
FOR EACH ROW
WHEN NEW.updated_at = OLD.updated_at
BEGIN
    UPDATE profiles
    SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    WHERE id = NEW.id;
END;
