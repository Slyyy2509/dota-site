import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from backend.rank import (
    normalize_leaderboard_rank,
    normalize_rank_tier,
    rank_icon_url,
    rank_label,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "db" / "schema.sql"
DEFAULT_DB_PATH = Path(
    os.environ.get("DOTA_DB_PATH") or (PROJECT_ROOT / "db" / "dota_site.db")
)


def connect(db_path=DEFAULT_DB_PATH):
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


class RatingAlreadyExistsError(Exception):
    """The author already has an active rating on this profile."""


class RatingLimitError(Exception):
    """The profile rating cannot move past the allowed bounds."""


_OLD_PROFILES_RATING_CHECK = "politeness_rating BETWEEN 0 AND 5"


def _migrate_profiles_rating_scale(conn):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'profiles'"
    ).fetchone()
    if row is None or _OLD_PROFILES_RATING_CHECK not in row["sql"]:
        return
    conn.executescript(
        """
        ALTER TABLE profiles RENAME TO profiles_legacy;
        CREATE TABLE profiles (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            name              TEXT    NOT NULL
                                      CHECK (length(trim(name)) BETWEEN 1 AND 64),
            steam_id          TEXT    NOT NULL UNIQUE
                                      CHECK (steam_id GLOB '7656119[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'),
            dota_rating       INTEGER NOT NULL DEFAULT 0
                                      CHECK (dota_rating >= 0),
            politeness_rating INTEGER NOT NULL DEFAULT 0
                                      CHECK (politeness_rating BETWEEN -10 AND 10),
            avatar_url        TEXT,
            verified          INTEGER NOT NULL DEFAULT 1 CHECK (verified IN (0, 1)),
            created_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        INSERT INTO profiles (id, name, steam_id, dota_rating, politeness_rating,
                              avatar_url, verified, created_at, updated_at)
            SELECT id, name, steam_id, dota_rating,
                   CAST(ROUND(politeness_rating) AS INTEGER),
                   avatar_url, 1, created_at, updated_at
            FROM profiles_legacy;
        DROP TABLE profiles_legacy;
        """
    )


def _migrate_profiles_verified(conn):
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(profiles)")}
    if not columns or "verified" in columns:
        return
    # Profiles that predate this column were all created through verification.
    conn.execute(
        "ALTER TABLE profiles ADD COLUMN verified INTEGER NOT NULL DEFAULT 1 "
        "CHECK (verified IN (0, 1))"
    )


def _migrate_profiles_dota_rating(conn):
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(profiles)")}
    if not columns or "dota_rating" in columns:
        return
    conn.execute(
        "ALTER TABLE profiles ADD COLUMN dota_rating INTEGER NOT NULL DEFAULT 0 "
        "CHECK (dota_rating >= 0)"
    )


def _migrate_profiles_rank(conn):
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(profiles)")}
    if not columns:
        return
    if "rank_tier" not in columns:
        conn.execute("ALTER TABLE profiles ADD COLUMN rank_tier INTEGER")
    if "leaderboard_rank" not in columns:
        conn.execute("ALTER TABLE profiles ADD COLUMN leaderboard_rank INTEGER")


def init_db(db_path=DEFAULT_DB_PATH):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        _migrate_profiles_rating_scale(conn)
        _migrate_profiles_verified(conn)
        _migrate_profiles_dota_rating(conn)
        _migrate_profiles_rank(conn)
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


@contextmanager
def session(db_path=DEFAULT_DB_PATH):
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def create_discord_auth_code(conn, code, steam_id, redirect_uri, state, expires_at):
    conn.execute(
        """
        INSERT INTO discord_auth_codes (code, steam_id, redirect_uri, state, expires_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (code, steam_id, redirect_uri, state, expires_at),
    )


def get_discord_auth_code(conn, code):
    return conn.execute(
        "SELECT * FROM discord_auth_codes WHERE code = ?", (code,)
    ).fetchone()


def mark_discord_code_used(conn, code_id):
    cur = conn.execute(
        """
        UPDATE discord_auth_codes
        SET status = 'used', used_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        WHERE id = ? AND status = 'pending'
        """,
        (code_id,),
    )
    return cur.rowcount > 0


def replace_pending_verification(conn, steam_id, code, expires_at):
    conn.execute(
        "DELETE FROM steam_verifications WHERE steam_id = ? AND status = 'pending'",
        (steam_id,),
    )
    conn.execute(
        "INSERT INTO steam_verifications (steam_id, code, expires_at) VALUES (?, ?, ?)",
        (steam_id, code, expires_at),
    )


def get_verification_by_code(conn, code):
    return conn.execute(
        "SELECT * FROM steam_verifications WHERE code = ?", (code,)
    ).fetchone()


def mark_verification_confirmed(conn, verification_id):
    cur = conn.execute(
        """
        UPDATE steam_verifications
        SET status = 'confirmed', confirmed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        WHERE id = ? AND status = 'pending'
        """,
        (verification_id,),
    )
    return cur.rowcount > 0


def upsert_profile(conn, steam_id, name, rank_tier, avatar_url, leaderboard_rank=None):
    rank_tier = normalize_rank_tier(rank_tier)
    leaderboard_rank = normalize_leaderboard_rank(leaderboard_rank)
    conn.execute(
        """
        INSERT INTO profiles (name, steam_id, rank_tier, leaderboard_rank, avatar_url, verified)
        VALUES (?, ?, ?, ?, ?, 1)
        ON CONFLICT(steam_id) DO UPDATE SET
            name = excluded.name,
            rank_tier = excluded.rank_tier,
            leaderboard_rank = excluded.leaderboard_rank,
            avatar_url = excluded.avatar_url,
            verified = 1
        """,
        (name, steam_id, rank_tier, leaderboard_rank, avatar_url),
    )
    return conn.execute(
        "SELECT * FROM profiles WHERE steam_id = ?", (steam_id,)
    ).fetchone()


def create_unverified_profile(
    conn, steam_id, name, rank_tier, avatar_url, leaderboard_rank=None
):
    rank_tier = normalize_rank_tier(rank_tier)
    leaderboard_rank = normalize_leaderboard_rank(leaderboard_rank)
    conn.execute(
        """
        INSERT INTO profiles (name, steam_id, rank_tier, leaderboard_rank, avatar_url, verified)
        VALUES (?, ?, ?, ?, ?, 0)
        ON CONFLICT(steam_id) DO NOTHING
        """,
        (name, steam_id, rank_tier, leaderboard_rank, avatar_url),
    )
    return conn.execute(
        "SELECT * FROM profiles WHERE steam_id = ?", (steam_id,)
    ).fetchone()


def get_profile_by_steam_id(conn, steam_id):
    return conn.execute(
        "SELECT * FROM profiles WHERE steam_id = ?", (steam_id,)
    ).fetchone()


def list_profiles(conn):
    return conn.execute(
        "SELECT * FROM profiles ORDER BY name COLLATE NOCASE, id"
    ).fetchall()


def get_author_rating(conn, profile_id, author_steam_id):
    row = conn.execute(
        """
        SELECT value FROM profile_ratings
        WHERE profile_id = ? AND author_steam_id = ?
        """,
        (profile_id, author_steam_id),
    ).fetchone()
    return row["value"] if row is not None else None


def add_profile_rating(
    conn, profile_id, author_steam_id, value, min_rating, max_rating, tags=()
):
    try:
        cur = conn.execute(
            """
            INSERT INTO profile_ratings (profile_id, author_steam_id, value)
            VALUES (?, ?, ?)
            """,
            (profile_id, author_steam_id, value),
        )
    except sqlite3.IntegrityError as exc:
        raise RatingAlreadyExistsError() from exc
    rating_id = cur.lastrowid
    cur = conn.execute(
        """
        UPDATE profiles
        SET politeness_rating = politeness_rating + ?
        WHERE id = ? AND politeness_rating + ? BETWEEN ? AND ?
        """,
        (value, profile_id, value, min_rating, max_rating),
    )
    if cur.rowcount == 0:
        raise RatingLimitError()
    for tag in tags:
        conn.execute(
            "INSERT INTO profile_rating_tags (rating_id, tag) VALUES (?, ?)",
            (rating_id, tag),
        )


def set_profile_ratings(conn, profile_id, politeness_rating=None, dota_rating=None):
    updates = []
    params = []
    if politeness_rating is not None:
        updates.append("politeness_rating = ?")
        params.append(politeness_rating)
    if dota_rating is not None:
        updates.append("dota_rating = ?")
        params.append(dota_rating)
    if updates:
        conn.execute(
            f"UPDATE profiles SET {', '.join(updates)} WHERE id = ?",
            (*params, profile_id),
        )
    return conn.execute(
        "SELECT * FROM profiles WHERE id = ?", (profile_id,)
    ).fetchone()


def remove_profile_rating(
    conn, profile_id, author_steam_id, min_rating=-10, max_rating=10
):
    row = conn.execute(
        """
        SELECT id, value FROM profile_ratings
        WHERE profile_id = ? AND author_steam_id = ?
        """,
        (profile_id, author_steam_id),
    ).fetchone()
    if row is None:
        return None
    conn.execute("DELETE FROM profile_ratings WHERE id = ?", (row["id"],))
    # Clamp the result so a legacy/out-of-range profile value never violates
    # the politeness_rating CHECK constraint and returns HTTP 500.
    conn.execute(
        """
        UPDATE profiles
        SET politeness_rating = MIN(?, MAX(?, politeness_rating - ?))
        WHERE id = ?
        """,
        (max_rating, min_rating, row["value"], profile_id),
    )
    return row["value"]


def get_profile_tag_counts(conn, profile_id):
    return conn.execute(
        """
        SELECT rt.tag AS tag, COUNT(*) AS count
        FROM profile_rating_tags rt
        JOIN profile_ratings r ON r.id = rt.rating_id
        WHERE r.profile_id = ?
        GROUP BY rt.tag
        ORDER BY COUNT(*) DESC, rt.tag
        """,
        (profile_id,),
    ).fetchall()


def get_author_rating_tags(conn, profile_id, author_steam_id):
    rows = conn.execute(
        """
        SELECT rt.tag AS tag
        FROM profile_rating_tags rt
        JOIN profile_ratings r ON r.id = rt.rating_id
        WHERE r.profile_id = ? AND r.author_steam_id = ?
        ORDER BY rt.tag
        """,
        (profile_id, author_steam_id),
    ).fetchall()
    return [row["tag"] for row in rows]


_COMMENT_SELECT = """
    SELECT c.id, c.profile_id, c.author_steam_id, p.name AS author_name,
           c.text, c.created_at
    FROM profile_comments c
    LEFT JOIN profiles p ON p.steam_id = c.author_steam_id
"""


def create_profile_comment(conn, profile_id, author_steam_id, text):
    cur = conn.execute(
        """
        INSERT INTO profile_comments (profile_id, author_steam_id, text)
        VALUES (?, ?, ?)
        """,
        (profile_id, author_steam_id, text),
    )
    return conn.execute(
        _COMMENT_SELECT + " WHERE c.id = ?", (cur.lastrowid,)
    ).fetchone()


def list_profile_comments(conn, profile_id):
    return conn.execute(
        _COMMENT_SELECT + " WHERE c.profile_id = ? ORDER BY c.id DESC",
        (profile_id,),
    ).fetchall()


def comment_to_dict(row):
    return {
        "id": row["id"],
        "author_steam_id": row["author_steam_id"],
        "author_name": row["author_name"],
        "text": row["text"],
        "created_at": row["created_at"],
    }


def profile_to_dict(row):
    rank_tier = row["rank_tier"]
    leaderboard_rank = row["leaderboard_rank"]
    return {
        "id": row["id"],
        "name": row["name"],
        "steam_id": row["steam_id"],
        "rank_tier": rank_tier,
        "leaderboard_rank": leaderboard_rank,
        "rank_label": rank_label(rank_tier, leaderboard_rank),
        "rank_icon_url": rank_icon_url(rank_tier),
        "dota_rating": row["dota_rating"],
        "politeness_rating": row["politeness_rating"],
        "avatar_url": row["avatar_url"],
        "verified": bool(row["verified"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
