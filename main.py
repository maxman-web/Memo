import os
import time
import json
import shlex
import shutil
import tempfile
import asyncio
import aiohttp
import aiofiles
import re
import sqlite3
import mimetypes
import difflib
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from aiohttp import web
from telethon import TelegramClient, events, Button, functions, types
from telethon.errors import FloodWaitError
from telethon.network import ConnectionTcpIntermediate


# ============================================================
# OPTIONAL POSTGRES
# ============================================================
try:
    import psycopg2
    from psycopg2.pool import SimpleConnectionPool

    HAS_POSTGRES_LIB = True

except ImportError:
    psycopg2 = None
    SimpleConnectionPool = None
    HAS_POSTGRES_LIB = False


# ============================================================
# CONFIGURATION
# ============================================================
str_api_id = os.environ.get("API_ID", "").strip()
API_HASH = os.environ.get("API_HASH", "").strip()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()

WEBSITE_HOME = os.environ.get("WEBSITE_HOME", "").strip()
CHANNEL_LINK = os.environ.get("CHANNEL_LINK", "").strip()
BASE_URL = os.environ.get("BASE_URL", "").strip().rstrip("/")
MIRROR_DEFAULT_REFERER = os.environ.get("MIRROR_DEFAULT_REFERER", "").strip()

TMDB_API_KEY = os.environ.get("TMDB_API_KEY", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

AUTH_USERS_RAW = os.environ.get("AUTH_USERS", "").strip()

AUTH_USERS = [
    int(x.strip())
    for x in AUTH_USERS_RAW.split(",")
    if x.strip().isdigit()
]

FORCE_SUB_CHANNEL = os.environ.get(
    "FORCE_SUB_CHANNEL",
    ""
).strip()


# ============================================================
# OPTIONAL PERFORMANCE CONFIG
# ============================================================
QUEUE_WORKERS = max(
    1,
    int(
        os.environ.get(
            "QUEUE_WORKERS",
            "1"
        )
    )
)

STREAM_CONCURRENCY = max(
    1,
    int(
        os.environ.get(
            "STREAM_CONCURRENCY",
            "8"
        )
    )
)

STREAM_CHUNK_SIZE = max(
    64 * 1024,
    int(
        os.environ.get(
            "STREAM_CHUNK_SIZE",
            str(1024 * 1024)
        )
    )
)

AUTO_DELETE_SECONDS = max(
    30,
    int(
        os.environ.get(
            "AUTO_DELETE_SECONDS",
            "600"
        )
    )
)


if FORCE_SUB_CHANNEL.replace("-", "").isdigit():
    FORCE_SUB_CHANNEL = int(FORCE_SUB_CHANNEL)


# ============================================================
# CHANNEL IDs
#
# DB_CHANNEL_ID:
#   PRIVATE DESTINATION / REAL BOT VAULT
#
# PUBLIC_DB_CHANNEL_ID:
#   PUBLIC MIGRATION SOURCE
# ============================================================
def parse_id(value):
    value = str(value).strip()

    if not value:
        return 0

    if value.startswith("@"):
        return value

    try:
        return int(value)

    except ValueError:
        return 0


DB_CHANNEL_ID = parse_id(
    os.environ.get(
        "DB_CHANNEL_ID",
        "0"
    )
)

PUBLIC_DB_CHANNEL_ID = parse_id(
    os.environ.get(
        "PUBLIC_DB_CHANNEL_ID",
        "0"
    )
)


# ============================================================
# BASIC VALIDATION
# ============================================================
if not str_api_id:
    print("❌ API_ID is missing!")
    raise SystemExit(1)

if not API_HASH:
    print("❌ API_HASH is missing!")
    raise SystemExit(1)

if not BOT_TOKEN:
    print("❌ BOT_TOKEN is missing!")
    raise SystemExit(1)

if not DB_CHANNEL_ID:
    print("❌ DB_CHANNEL_ID is missing!")
    raise SystemExit(1)


try:
    API_ID = int(str_api_id)

except ValueError:
    print("❌ API_ID must be a number!")
    raise SystemExit(1)


# ============================================================
# VIDEO FORMAT POLICY
#
# ONLY THESE EXTENSIONS ARE ACCEPTED.
#
# Images:
#   jpg/png/webp/gif -> rejected
#
# Documents:
#   pdf/zip/doc/txt -> rejected
#
# Subtitles:
#   srt/ass/sub -> rejected
# ============================================================
VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".avi",
    ".mov",
    ".webm",
    ".m4v",
    ".ts",
    ".mts",
    ".m2ts",
    ".mpeg",
    ".mpg",
    ".3gp",
    ".3g2",
    ".flv",
    ".wmv",
    ".asf",
    ".ogv",
    ".vob",
    ".rm",
    ".rmvb",
}

VIDEO_MIME_TYPES = {
    "video/mp4",
    "video/x-matroska",
    "video/webm",
    "video/quicktime",
    "video/x-msvideo",
    "video/x-ms-wmv",
    "video/mpeg",
    "video/3gpp",
    "video/x-flv",
    "video/ogg",
    "video/mp2t",
}


# ============================================================
# QUEUES / LOCKS
# ============================================================
WORK_QUEUE = asyncio.Queue()

MIGRATION_LOCK = asyncio.Lock()

STREAM_SEMAPHORE = asyncio.Semaphore(
    STREAM_CONCURRENCY
)


# ============================================================
# TELEGRAM CLIENT
# ============================================================
bot = TelegramClient(
    "MaxCinema_Render_Session",
    API_ID,
    API_HASH,
    connection=ConnectionTcpIntermediate,
    timeout=120,
    request_retries=10,
    retry_delay=5
)

print("✅ Bot is Starting...")


# ============================================================
# HELPERS
# ============================================================
def now_utc():
    return datetime.now(timezone.utc)


def human_size(size):
    if size is None:
        return "Unknown"

    try:
        size = float(size)

    except Exception:
        return "Unknown"

    units = [
        "B",
        "KB",
        "MB",
        "GB",
        "TB"
    ]

    for unit in units:

        if size < 1024:
            return f"{size:.2f} {unit}"

        size /= 1024

    return f"{size:.2f} PB"


def sanitize_filename(name):
    """
    Make filenames safe for local storage.
    """

    if not name:
        return "video.mp4"

    name = str(name).strip()

    # Remove path traversal
    name = name.replace(
        "\\",
        "_"
    )

    name = name.replace(
        "/",
        "_"
    )

    name = re.sub(
        r"[\x00-\x1f\x7f]",
        "_",
        name
    )

    name = re.sub(
        r'[<>:"|?*]',
        "_",
        name
    )

    name = re.sub(
        r"\s+",
        " ",
        name
    ).strip()

    if not name:
        name = "video.mp4"

    return name[:240]


def get_extension(name):
    if not name:
        return ""

    return Path(
        str(name).strip()
    ).suffix.lower()


def is_video_filename(name):
    """
    Strict video filename validation.
    """

    if not name:
        return False

    return (
        get_extension(name)
        in VIDEO_EXTENSIONS
    )


def is_video_mime(mime):
    if not mime:
        return False

    mime = str(
        mime
    ).lower().split(
        ";",
        1
    )[0].strip()

    return mime.startswith(
        "video/"
    ) or mime in VIDEO_MIME_TYPES


def is_video_message(msg):
    """
    Strict Telegram media validation.

    A Telegram document is accepted only when:
      1. It has a known video extension, OR
      2. Telegram explicitly reports a video MIME type.

    Photos and text are NEVER accepted.
    """

    if not msg:
        return False

    # Telegram native video
    if getattr(msg, "video", None):
        return True

    document = getattr(
        msg,
        "document",
        None
    )

    if not document:
        return False

    mime_type = getattr(
        document,
        "mime_type",
        None
    )

    if is_video_mime(
        mime_type
    ):
        return True

    file_name = get_message_filename(
        msg
    )

    return is_video_filename(
        file_name
    )


# ============================================================
# SMART FILENAME / META PARSER
# ============================================================
def parse_media_meta(file_name):

    if not file_name:

        return (
            "Unknown File",
            "movie",
            None,
            None
        )

    clean_name = re.sub(
        r"[._-]",
        " ",
        str(file_name)
    ).strip()

    clean_name = re.sub(
        r"\s+",
        " ",
        clean_name
    )

    # --------------------------------------------------------
    # S01E02
    # --------------------------------------------------------
    match = re.search(
        r"(.*?)\bS(\d{1,2})\s*E(\d{1,3})\b",
        clean_name,
        re.IGNORECASE
    )

    if match:

        title = match.group(
            1
        ).strip()

        return (
            title,
            "series",
            int(match.group(2)),
            int(match.group(3))
        )

    # --------------------------------------------------------
    # 1x02
    # --------------------------------------------------------
    match = re.search(
        r"(.*?)\b(\d{1,2})x(\d{1,3})\b",
        clean_name,
        re.IGNORECASE
    )

    if match:

        title = match.group(
            1
        ).strip()

        return (
            title,
            "series",
            int(match.group(2)),
            int(match.group(3))
        )

    # --------------------------------------------------------
    # Episode 02 / Ep 02
    # --------------------------------------------------------
    match = re.search(
        r"(.*?)\b(?:Ep|Episode)\s*(\d{1,3})\b",
        clean_name,
        re.IGNORECASE
    )

    if match:

        title = match.group(
            1
        ).strip()

        return (
            title,
            "series",
            1,
            int(match.group(2))
        )

    # --------------------------------------------------------
    # Remove common release metadata
    # --------------------------------------------------------
    movie_title = re.sub(
        r"\b("
        r"1080p|720p|2160p|4320p|4k|"
        r"hdr|hdr10|web\s*dl|webdl|web-rip|webrip|"
        r"bluray|blu-ray|brrip|dvdrip|"
        r"x264|h264|x265|h265|hevc|av1|"
        r"hindi|english|dual\s*audio|multi\s*audio|"
        r"proper|repack|remux"
        r")\b.*",
        "",
        clean_name,
        flags=re.IGNORECASE
    ).strip()

    return (
        movie_title or clean_name,
        "movie",
        None,
        None
    )


# ============================================================
# DATABASE
# ============================================================
USE_POSTGRES = bool(
    DATABASE_URL
    and HAS_POSTGRES_LIB
)


PG_POOL = None


# ============================================================
# POSTGRES
# ============================================================
if USE_POSTGRES:

    print("🐘 Database Mode: PostgreSQL")

    try:

        PG_MIN = max(
            1,
            int(
                os.environ.get(
                    "PG_MIN_CONNECTIONS",
                    "1"
                )
            )
        )

        PG_MAX = max(
            PG_MIN,
            int(
                os.environ.get(
                    "PG_MAX_CONNECTIONS",
                    "5"
                )
            )
        )

        PG_POOL = SimpleConnectionPool(
            PG_MIN,
            PG_MAX,
            DATABASE_URL
        )

        conn = PG_POOL.getconn()

        try:

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        user_id BIGINT PRIMARY KEY,
                        created_at TIMESTAMPTZ
                        DEFAULT NOW()
                    )
                    """
                )

                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS vault (
                        msg_id BIGINT PRIMARY KEY,
                        file_name TEXT,
                        title TEXT,
                        media_type TEXT,
                        season INTEGER,
                        episode INTEGER,
                        created_at TIMESTAMPTZ
                        DEFAULT NOW()
                    )
                    """
                )

                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS vault_map (
                        public_msg_id BIGINT PRIMARY KEY,
                        vault_msg_id BIGINT NOT NULL
                    )
                    """
                )

                cursor.execute(
                    """
                    ALTER TABLE vault
                    ADD COLUMN IF NOT EXISTS
                    title TEXT
                    """
                )

                cursor.execute(
                    """
                    ALTER TABLE vault
                    ADD COLUMN IF NOT EXISTS
                    media_type TEXT
                    """
                )

                cursor.execute(
                    """
                    ALTER TABLE vault
                    ADD COLUMN IF NOT EXISTS
                    season INTEGER
                    """
                )

                cursor.execute(
                    """
                    ALTER TABLE vault
                    ADD COLUMN IF NOT EXISTS
                    episode INTEGER
                    """
                )

                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS
                    idx_vault_title
                    ON vault(title)
                    """
                )

                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS
                    idx_vault_media_type
                    ON vault(media_type)
                    """
                )

                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS
                    idx_vault_season_episode
                    ON vault(
                        season,
                        episode
                    )
                    """
                )

                conn.commit()

        finally:

            PG_POOL.putconn(
                conn
            )

        print(
            "✅ PostgreSQL tables ready."
        )

    except Exception as e:

        print(
            f"❌ PostgreSQL initialization failed: {e}"
        )

        USE_POSTGRES = False
        PG_POOL = None


# ============================================================
# SQLITE
# ============================================================
if not USE_POSTGRES:

    print(
        "💾 Database Mode: SQLite + Telegram Backup"
    )

    sqlite_conn = sqlite3.connect(
        "bot_users.db",
        check_same_thread=False,
        timeout=30
    )

    sqlite_conn.row_factory = sqlite3.Row

    sqlite_cursor = sqlite_conn.cursor()

    try:

        sqlite_cursor.execute(
            "PRAGMA journal_mode=WAL"
        )

        sqlite_cursor.execute(
            "PRAGMA synchronous=NORMAL"
        )

        sqlite_cursor.execute(
            "PRAGMA busy_timeout=30000"
        )

    except Exception:
        pass

    sqlite_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            created_at TEXT
            DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    sqlite_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS vault (
            msg_id INTEGER PRIMARY KEY,
            file_name TEXT,
            title TEXT,
            media_type TEXT,
            season INTEGER,
            episode INTEGER,
            created_at TEXT
            DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    sqlite_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS vault_map (
            public_msg_id INTEGER PRIMARY KEY,
            vault_msg_id INTEGER NOT NULL
        )
        """
    )

    sqlite_cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS
        idx_vault_title
        ON vault(title)
        """
    )

    sqlite_cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS
        idx_vault_media_type
        ON vault(media_type)
        """
    )

    sqlite_cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS
        idx_vault_season_episode
        ON vault(
            season,
            episode
        )
        """
    )

    sqlite_cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS
        idx_vault_map_vault
        ON vault_map(vault_msg_id)
        """
    )

    sqlite_conn.commit()


# ============================================================
# DATABASE CONNECTION HELPERS
# ============================================================
def get_pg_conn():

    if not PG_POOL:
        raise RuntimeError(
            "PostgreSQL pool is unavailable."
        )

    return PG_POOL.getconn()


def release_pg_conn(conn):

    if PG_POOL and conn:
        PG_POOL.putconn(
            conn
        )


# ============================================================
# BOT-SAFE MESSAGE LOOKUP
#
# Telegram flatly refuses GetHistoryRequest (history browsing,
# offset_date iteration, search) for BOT accounts, no matter
# what rights the bot has in the channel. It raises:
#
#   "The API access for bot users is restricted..."
#
# What bots CAN do is fetch specific message IDs directly
# (channels.GetMessages). Everything below is built only on
# top of that, so it works from a bot session.
# ============================================================
async def get_message_by_id(chat, msg_id):

    try:
        return await bot.get_messages(
            chat,
            ids=msg_id
        )

    except Exception:
        return None


async def get_messages_by_ids(chat, msg_ids):
    """
    Batched version of get_message_by_id. Telegram accepts a
    list of IDs in one call, which is far cheaper than one
    call per ID when scanning a whole channel.
    """

    if not msg_ids:
        return []

    try:

        messages = await bot.get_messages(
            chat,
            ids=list(msg_ids)
        )

        if not isinstance(messages, list):
            messages = [messages]

        return messages

    except Exception as e:

        print(
            f"Batch fetch failed for "
            f"{msg_ids[0]}-{msg_ids[-1]}: {e}"
        )

        return [None] * len(msg_ids)


async def find_message_near_id(chat, msg_id, max_probe=5):
    """
    get_messages(ids=X) returns None for a deleted/nonexistent
    ID. Probe a few IDs outward to find a real message near the
    one requested, so gaps don't break boundary searches.
    """

    msg = await get_message_by_id(chat, msg_id)

    if msg:
        return msg

    for offset in range(1, max_probe + 1):

        for candidate in (msg_id + offset, msg_id - offset):

            if candidate < 1:
                continue

            msg = await get_message_by_id(chat, candidate)

            if msg:
                return msg

    return None


async def find_latest_message_id(chat, cap=2_000_000):
    """
    Bots can't ask Telegram "what's the newest message" via any
    history API. Instead, probe IDs directly (allowed for bots),
    expanding exponentially until messages stop existing, then
    binary-search the exact boundary.
    """

    lo, hi, last_found = 1, 1, None

    while hi < cap:

        if await find_message_near_id(chat, hi, max_probe=0):

            last_found = hi
            lo = hi
            hi *= 2

            await asyncio.sleep(0.05)

        else:
            break

    if last_found is None:
        return None

    low, high = lo, hi

    while low < high - 1:

        mid = (low + high) // 2

        if await find_message_near_id(chat, mid, max_probe=0):
            low = mid
        else:
            high = mid

        await asyncio.sleep(0.05)

    return low


async def find_id_for_date(chat, target_date, hi_bound):
    """
    Binary search message IDs for the first one whose date is
    >= target_date. Relies on IDs increasing with time, which
    holds for a normal (non-merged) channel.
    """

    lo, hi, result = 1, hi_bound, hi_bound

    while lo <= hi:

        mid = (lo + hi) // 2

        msg = await find_message_near_id(chat, mid)

        if not msg or not msg.date:
            hi = mid - 1
            continue

        msg_date = msg.date

        if msg_date.tzinfo is None:

            msg_date = msg_date.replace(
                tzinfo=timezone.utc
            )

        if msg_date < target_date:
            lo = mid + 1
        else:
            result = mid
            hi = mid - 1

        await asyncio.sleep(0.05)

    return result


async def find_backup_message(
    chat,
    latest_id,
    tag="#USER_BACKUP",
    batch_size=100,
    max_batches=200
):
    """
    Replaces bot.iter_messages(chat, search=tag) which bots
    can't use. Scans backward in ID batches (newest first,
    since backups are re-uploaded periodically) looking for a
    document whose caption contains `tag`.
    """

    if not latest_id:
        return None

    end = latest_id
    batches_checked = 0

    while end >= 1 and batches_checked < max_batches:

        start = max(1, end - batch_size + 1)
        batch_ids = list(range(start, end + 1))

        messages = await get_messages_by_ids(chat, batch_ids)

        for msg in reversed(messages):

            if (
                msg
                and msg.document
                and msg.text
                and tag in msg.text
            ):
                return msg

        end = start - 1
        batches_checked += 1

        await asyncio.sleep(0.2)

    return None


# ============================================================
# TELEGRAM DATABASE BACKUP
# ============================================================
async def sync_database_from_tg():

    if USE_POSTGRES:
        return

    try:

        print(
            "🔄 Looking for SQLite backup..."
        )

        backup_path = (
            "bot_users.restore.db"
        )

        latest_id = await find_latest_message_id(
            DB_CHANNEL_ID
        )

        msg = await find_backup_message(
            DB_CHANNEL_ID,
            latest_id
        )

        if not msg:

            print(
                "ℹ️ No previous database backup found."
            )

            return

        await bot.download_media(
            msg.document,
            file=backup_path
        )

        if not os.path.exists(
            backup_path
        ):
            return

        # Validate SQLite database before replacing
        try:

            test_conn = sqlite3.connect(
                backup_path
            )

            test_conn.execute(
                "PRAGMA integrity_check"
            )

            test_conn.close()

        except Exception as e:

            print(
                f"❌ Backup validation failed: {e}"
            )

            try:
                os.remove(
                    backup_path
                )
            except Exception:
                pass

            return

        # Close current connection first.
        try:
            sqlite_conn.close()
        except Exception:
            pass

        os.replace(
            backup_path,
            "bot_users.db"
        )

        print(
            "✅ Database backup restored."
        )

    except Exception as e:

        print(
            f"❌ Database sync failed: {e}"
        )


async def backup_database_to_tg():

    if USE_POSTGRES:
        return

    try:

        if not os.path.exists(
            "bot_users.db"
        ):
            return

        # Checkpoint WAL so the main DB contains
        # recent changes before uploading it.
        try:

            sqlite_cursor.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)"
            )

            sqlite_conn.commit()

        except Exception:
            pass

        latest_id = await find_latest_message_id(
            DB_CHANNEL_ID
        )

        old_backup = await find_backup_message(
            DB_CHANNEL_ID,
            latest_id
        )

        if old_backup:

            try:
                await old_backup.delete()

            except Exception:
                pass

        await bot.send_file(
            DB_CHANNEL_ID,
            "bot_users.db",
            caption=(
                "💾 #USER_BACKUP\n"
                "DO NOT DELETE."
            )
        )

        print(
            "✅ SQLite backup uploaded."
        )

    except Exception as e:

        print(
            f"❌ Backup upload failed: {e}"
        )


# ============================================================
# USER DATABASE
# ============================================================
def add_user(user_id):

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    INSERT INTO users (
                        user_id
                    )
                    VALUES (%s)
                    ON CONFLICT (user_id)
                    DO NOTHING
                    """,
                    (user_id,)
                )

                conn.commit()

        except Exception as e:

            print(
                f"PostgreSQL user error: {e}"
            )

            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass

        finally:

            release_pg_conn(
                conn
            )

        return

    try:

        sqlite_cursor.execute(
            """
            INSERT OR IGNORE INTO users (
                user_id
            )
            VALUES (?)
            """,
            (user_id,)
        )

        changed = (
            sqlite_cursor.rowcount > 0
        )

        sqlite_conn.commit()

        if changed:

            try:

                asyncio.create_task(
                    backup_database_to_tg()
                )

            except Exception:
                pass

    except Exception as e:

        print(
            f"SQLite user error: {e}"
        )


def get_all_users():

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    SELECT user_id
                    FROM users
                    ORDER BY user_id
                    """
                )

                return [
                    row[0]
                    for row in cursor.fetchall()
                ]

        except Exception as e:

            print(
                f"PostgreSQL fetch error: {e}"
            )

            return []

        finally:

            release_pg_conn(
                conn
            )

    try:

        sqlite_cursor.execute(
            """
            SELECT user_id
            FROM users
            """
        )

        return [
            row[0]
            for row in sqlite_cursor.fetchall()
        ]

    except Exception as e:

        print(
            f"SQLite fetch error: {e}"
        )

        return []


def get_user_count():

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    "SELECT COUNT(*) FROM users"
                )

                return cursor.fetchone()[0]

        except Exception:
            return 0

        finally:
            release_pg_conn(conn)

    try:

        sqlite_cursor.execute(
            "SELECT COUNT(*) FROM users"
        )

        return sqlite_cursor.fetchone()[0]

    except Exception:
        return 0


# ============================================================
# VAULT INDEX
# ============================================================
def add_vault_item(
    msg_id,
    file_name
):

    if not is_video_filename(
        file_name
    ):

        print(
            f"⚠️ Rejected non-video: {file_name}"
        )

        return False

    title, media_type, season, episode = (
        parse_media_meta(
            file_name
        )
    )

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    INSERT INTO vault (
                        msg_id,
                        file_name,
                        title,
                        media_type,
                        season,
                        episode
                    )
                    VALUES (
                        %s, %s, %s,
                        %s, %s, %s
                    )

                    ON CONFLICT (msg_id)
                    DO UPDATE SET
                        file_name =
                            EXCLUDED.file_name,
                        title =
                            EXCLUDED.title,
                        media_type =
                            EXCLUDED.media_type,
                        season =
                            EXCLUDED.season,
                        episode =
                            EXCLUDED.episode
                    """,
                    (
                        msg_id,
                        file_name,
                        title,
                        media_type,
                        season,
                        episode
                    )
                )

                conn.commit()

            return True

        except Exception as e:

            print(
                f"PostgreSQL vault error: {e}"
            )

            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass

            return False

        finally:

            release_pg_conn(
                conn
            )

    try:

        sqlite_cursor.execute(
            """
            INSERT OR REPLACE INTO vault (
                msg_id,
                file_name,
                title,
                media_type,
                season,
                episode
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                msg_id,
                file_name,
                title,
                media_type,
                season,
                episode
            )
        )

        sqlite_conn.commit()

        return True

    except Exception as e:

        print(
            f"SQLite vault error: {e}"
        )

        return False


# ============================================================
# FUZZY SEARCH
#
# Telegram filenames are messy (dots/underscores instead of
# spaces, release-group tags, random casing) and people type
# messy queries back ("stranger things s2 pls", "kung fu panda
# 4 full movie hd"). A strict AND-of-every-word substring match
# fails both of those constantly - one extra/missing word and
# the whole search comes back empty, so it falls through to
# "not found, forwarding to admins" even when the title exists.
#
# This scores every title/file_name instead of requiring an
# exact match:
#   1. Normalizes punctuation the same way on both sides.
#   2. Pulls an explicit season/episode out of the query if
#      present and matches it against the structured columns
#      (so "season 2 episode 1" matches "S02E01" even though
#      those don't share any words).
#   3. Drops filler words ("movie", "hd", "please", "download"...).
#   4. Scores by fraction-of-words-matched + a fuzzy similarity
#      ratio, so partial / reordered / lightly-misspelled
#      queries still surface the right result.
# ============================================================
SEARCH_STOPWORDS = {
    "the", "a", "an", "of", "and", "or",
    "please", "pls", "plz", "send", "want", "need", "for",
    "me", "us", "kindly", "abeg",
    "movie", "movies", "film", "films", "video", "videos",
    "download", "downloads", "link", "links", "watch",
    "full", "hd", "hq", "1080p", "720p",
    "episode", "episodes", "season", "seasons", "series",
    "part", "sub", "subbed", "dub", "dubbed", "eng", "english",
}


def normalize_search_text(text):

    if not text:
        return ""

    text = re.sub(
        r"[._\-:;,'\"!]+",
        " ",
        str(text)
    )

    text = re.sub(
        r"\s+",
        " ",
        text
    ).strip().lower()

    return text


def extract_season_episode_from_query(cleaned_query):
    """
    Returns (season, episode, remaining_query_text).
    """

    q = cleaned_query

    patterns = [
        r"\bs(\d{1,2})\s*e(\d{1,3})\b",
        r"\b(\d{1,2})x(\d{1,3})\b",
        r"\bseason\s*(\d{1,2})\D{0,10}episode\s*(\d{1,3})\b",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            q
        )

        if match:

            remaining = (
                q[:match.start()]
                + " "
                + q[match.end():]
            ).strip()

            return (
                int(match.group(1)),
                int(match.group(2)),
                remaining
            )

    match = re.search(
        r"\bseason\s*(\d{1,2})\b",
        q
    )

    if match:

        remaining = (
            q[:match.start()]
            + " "
            + q[match.end():]
        ).strip()

        return (
            int(match.group(1)),
            None,
            remaining
        )

    return None, None, q


def strip_search_stopwords(text):

    words = [
        w
        for w in text.split()
        if w not in SEARCH_STOPWORDS
    ]

    return " ".join(words)


def get_all_media_entries():
    """
    Pulls every movie/series row for in-memory fuzzy scoring.

    A LIKE '%word%' scan already can't use an index (the
    leading wildcard defeats it) on either SQLite or Postgres,
    so it was already a full table scan under the hood. Doing
    that scan once here and scoring in Python isn't slower for
    a vault of any realistic size, and it lets us match on
    meaning instead of only exact substrings.
    """

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    SELECT
                        msg_id,
                        file_name,
                        title,
                        media_type,
                        season,
                        episode
                    FROM vault
                    WHERE media_type IN (
                        'movie',
                        'series'
                    )
                    """
                )

                return cursor.fetchall()

        except Exception as e:

            print(
                f"PostgreSQL fetch-all error: {e}"
            )

            return []

        finally:

            release_pg_conn(conn)

    try:

        sqlite_cursor.execute(
            """
            SELECT
                msg_id,
                file_name,
                title,
                media_type,
                season,
                episode
            FROM vault
            WHERE media_type IN (
                'movie',
                'series'
            )
            """
        )

        return sqlite_cursor.fetchall()

    except Exception as e:

        print(
            f"SQLite fetch-all error: {e}"
        )

        return []


def search_vault(query, limit=8):

    raw_query = normalize_search_text(
        query
    )

    season, episode, remaining = (
        extract_season_episode_from_query(
            raw_query
        )
    )

    cleaned_query = strip_search_stopwords(
        remaining
    )

    query_words = cleaned_query.split()

    if not query_words and season is None:
        return []

    rows = get_all_media_entries()

    scored = []

    for row in rows:

        (
            msg_id,
            file_name,
            title,
            media_type,
            row_season,
            row_episode
        ) = row

        if (
            season is not None
            and row_season != season
        ):

            continue

        if (
            episode is not None
            and row_episode != episode
        ):

            continue

        norm_title = normalize_search_text(
            title or ""
        )

        norm_file = normalize_search_text(
            file_name or ""
        )

        combined = f"{norm_title} {norm_file}"

        if query_words:

            matched = sum(
                1
                for w in query_words
                if w in combined
            )

            word_score = (
                matched / len(query_words)
            )

            fuzzy_score = difflib.SequenceMatcher(
                None,
                cleaned_query,
                norm_title
            ).ratio()

            # Also compare space-stripped versions, so a
            # concatenated query like "kungfupanda4" still
            # matches "Kung Fu Panda 4" even though neither
            # substring nor word-overlap sees it that way.
            squashed_query = cleaned_query.replace(
                " ",
                ""
            )

            squashed_title = norm_title.replace(
                " ",
                ""
            )

            if squashed_query:

                fuzzy_score = max(
                    fuzzy_score,
                    difflib.SequenceMatcher(
                        None,
                        squashed_query,
                        squashed_title
                    ).ratio()
                )

            score = (
                (word_score * 0.7)
                + (fuzzy_score * 0.3)
            )

            # A clean substring match is almost certainly
            # the right result - float it to the top.
            if (
                cleaned_query
                and cleaned_query in norm_title
            ):

                score = max(
                    score,
                    0.95
                )

            elif (
                len(squashed_query) >= 4
                and squashed_query in squashed_title
            ):

                score = max(
                    score,
                    0.9
                )

            # Require a reasonable blended score - this is
            # what lets "kung fu panda 4 full movie" still
            # match "Kung.Fu.Panda.4.2024.1080p.mkv" (noise
            # words just don't hurt the score) while still
            # rejecting genuinely unrelated titles.
            if score < 0.45:

                continue

        else:

            # Season/episode-only query - already filtered
            # against the structured columns above.
            score = 1.0

        scored.append(
            (
                score,
                msg_id
            )
        )

    scored.sort(
        key=lambda item: item[0],
        reverse=True
    )

    return [
        msg_id
        for _, msg_id in scored[:limit]
    ]


def get_vault_record(msg_id):

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    SELECT
                        msg_id,
                        file_name,
                        title,
                        media_type,
                        season,
                        episode
                    FROM vault
                    WHERE msg_id = %s
                    """,
                    (msg_id,)
                )

                row = cursor.fetchone()

                return row

        except Exception:
            return None

        finally:
            release_pg_conn(conn)

    try:

        sqlite_cursor.execute(
            """
            SELECT
                msg_id,
                file_name,
                title,
                media_type,
                season,
                episode
            FROM vault
            WHERE msg_id = ?
            """,
            (msg_id,)
        )

        return sqlite_cursor.fetchone()

    except Exception:
        return None


def get_vault_count():

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM vault
                    WHERE media_type IN (
                        'movie',
                        'series'
                    )
                    """
                )

                return cursor.fetchone()[0]

        except Exception:
            return 0

        finally:
            release_pg_conn(conn)

    try:

        sqlite_cursor.execute(
            """
            SELECT COUNT(*)
            FROM vault
            WHERE media_type IN (
                'movie',
                'series'
            )
            """
        )

        return sqlite_cursor.fetchone()[0]

    except Exception:
        return 0


# ============================================================
# FILE HELPERS
# ============================================================
def get_message_filename(msg):

    try:

        if getattr(
            msg,
            "file",
            None
        ):

            name = getattr(
                msg.file,
                "name",
                None
            )

            if name:
                return str(name)

    except Exception:
        pass

    try:

        document = getattr(
            msg,
            "document",
            None
        )

        if document:

            for attr in document.attributes:

                if isinstance(
                    attr,
                    types.DocumentAttributeFilename
                ):

                    return attr.file_name

    except Exception:
        pass

    return ""


def get_message_filename_or_fallback(msg):

    name = get_message_filename(
        msg
    )

    if name:

        return sanitize_filename(
            name
        )

    # Native Telegram video may not have
    # a filename. Give it a safe MP4 name.
    if getattr(
        msg,
        "video",
        None
    ):

        return (
            f"Video_{msg.id}.mp4"
        )

    return ""


# ============================================================
# VAULT MESSAGE
# ============================================================
async def get_vault_message(
    vault_id
):

    try:

        msg = await bot.get_messages(
            DB_CHANNEL_ID,
            ids=vault_id
        )

        if (
            msg
            and msg.media
            and is_video_message(msg)
        ):

            return msg

    except Exception as e:

        print(
            f"Vault lookup failed "
            f"for {vault_id}: {e}"
        )

    return None


# ============================================================
# PUBLIC -> PRIVATE MAPPING
# ============================================================
def save_public_mapping(
    public_msg_id,
    vault_msg_id
):

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    INSERT INTO vault_map (
                        public_msg_id,
                        vault_msg_id
                    )
                    VALUES (%s, %s)

                    ON CONFLICT (
                        public_msg_id
                    )
                    DO UPDATE SET
                        vault_msg_id =
                        EXCLUDED.vault_msg_id
                    """,
                    (
                        public_msg_id,
                        vault_msg_id
                    )
                )

                conn.commit()

        except Exception as e:

            print(
                f"Mapping error: {e}"
            )

            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass

        finally:

            release_pg_conn(conn)

        return

    try:

        sqlite_cursor.execute(
            """
            INSERT OR REPLACE INTO
            vault_map (
                public_msg_id,
                vault_msg_id
            )
            VALUES (?, ?)
            """,
            (
                public_msg_id,
                vault_msg_id
            )
        )

        sqlite_conn.commit()

    except Exception as e:

        print(
            f"Mapping error: {e}"
        )


def get_vault_id_from_public(
    public_msg_id
):

    if USE_POSTGRES:

        conn = None

        try:

            conn = get_pg_conn()

            with conn.cursor() as cursor:

                cursor.execute(
                    """
                    SELECT vault_msg_id
                    FROM vault_map
                    WHERE public_msg_id = %s
                    """,
                    (public_msg_id,)
                )

                row = cursor.fetchone()

                return (
                    row[0]
                    if row
                    else None
                )

        except Exception:
            return None

        finally:
            release_pg_conn(conn)

    try:

        sqlite_cursor.execute(
            """
            SELECT vault_msg_id
            FROM vault_map
            WHERE public_msg_id = ?
            """,
            (public_msg_id,)
        )

        row = sqlite_cursor.fetchone()

        return (
            row[0]
            if row
            else None
        )

    except Exception:
        return None


def is_public_message_migrated(
    public_msg_id
):

    return (
        get_vault_id_from_public(
            public_msg_id
        )
        is not None
    )


# ============================================================
# PUBLIC CARD
# ============================================================
async def send_public_card(
    caption,
    buttons,
    poster_path=None
):

    if not FORCE_SUB_CHANNEL:

        raise RuntimeError(
            "FORCE_SUB_CHANNEL is not configured, "
            "so there is no public channel to post "
            "cards to."
        )

    if poster_path:

        try:

            public_msg = await bot.send_file(
                FORCE_SUB_CHANNEL,
                poster_path,
                caption=caption,
                buttons=buttons
            )

        finally:

            try:

                if os.path.exists(
                    poster_path
                ):

                    os.remove(
                        poster_path
                    )

            except Exception:
                pass

    else:

        public_msg = await bot.send_message(
            FORCE_SUB_CHANNEL,
            caption,
            buttons=buttons
        )

    return public_msg


# ============================================================
# MIRROR URL, FILENAME & VIDEO PROBE HELPERS
# ============================================================
TELEGRAM_BOT_MAX_UPLOAD_BYTES = 2000 * 1024 * 1024  # 2000 MiB bot upload ceiling
HTTP_DOWNLOAD_CHUNK_BYTES = 1024 * 1024             # 1 MiB safe streaming chunk
HTTP_DOWNLOAD_MAX_RETRIES = 4

_MARKDOWN_LINK_RE = re.compile(r"^\[([^\]]*)\]\((https?://[^)\s]+)\)$", re.IGNORECASE)
_INLINE_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_CONTENT_DISP_UTF8_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)")
_CONTENT_DISP_PLAIN_RE = re.compile(r'filename\s*=\s*"?([^";]+)"?', re.IGNORECASE)

_MIME_TO_EXT = {
    "video/mp4": ".mp4",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-msvideo": ".avi",
    "video/x-ms-wmv": ".wmv",
    "video/mpeg": ".mpeg",
    "video/3gpp": ".3gp",
    "video/x-flv": ".flv",
    "video/ogg": ".ogv",
    "video/mp2t": ".ts",
}


def clean_mirror_url(raw_url):
    """Unwrap Markdown/Telegram-formatted links and return a clean HTTP(S) URL or None."""
    if not raw_url:
        return None

    candidate = str(raw_url).strip().strip("<>\"'")

    # Telethon's event.text formats links as [text](https://...) — unwrap if present
    md_match = _MARKDOWN_LINK_RE.match(candidate)
    if md_match:
        candidate = md_match.group(2).strip()
    elif "](" in candidate and candidate.startswith("[") and candidate.endswith(")"):
        candidate = candidate.split("](", 1)[1][:-1].strip()

    # Strip accidental trailing punctuation from pasted messages
    candidate = candidate.rstrip(".,;)")

    try:
        parsed = urlsplit(candidate)
    except Exception:
        return None

    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None

    # Encode raw spaces or unsafe chars without double-encoding existing %XX escapes
    safe_path = quote(unquote(parsed.path), safe="/:@!$&'()*+,;=-._~")
    safe_query = quote(unquote(parsed.query), safe="=&/:@!$'()*+,;?-._~")
    return urlunsplit((parsed.scheme, parsed.netloc, safe_path, safe_query, ""))


def infer_filename_from_url(url, content_disposition=None, content_type=None):
    """Derive a sanitized video filename from headers or URL path."""
    raw_name = None

    if content_disposition:
        m_utf8 = _CONTENT_DISP_UTF8_RE.search(content_disposition)
        if m_utf8:
            raw_name = unquote(m_utf8.group(1).strip())
        else:
            m_plain = _CONTENT_DISP_PLAIN_RE.search(content_disposition)
            if m_plain:
                raw_name = unquote(m_plain.group(1).strip())

    if not raw_name and url:
        try:
            path_part = unquote(urlsplit(url).path or "")
            base = os.path.basename(path_part.rstrip("/"))
            if base:
                raw_name = base
        except Exception:
            pass

    name = sanitize_filename(raw_name or "video.mp4")

    if not is_video_filename(name):
        mime = (content_type or "").lower().split(";", 1)[0].strip()
        ext = _MIME_TO_EXT.get(mime, ".mp4")
        stem = Path(name).stem or "video"
        name = sanitize_filename(f"{stem}{ext}")

    return name


def ensure_video_extension(requested_name, fallback_url=None, content_type=None):
    """Ensure a user-supplied filename ends with a supported video extension."""
    cleaned = sanitize_filename(requested_name)
    if is_video_filename(cleaned):
        return cleaned

    ext = ""
    if fallback_url:
        try:
            url_ext = get_extension(os.path.basename(unquote(urlsplit(fallback_url).path or "")))
            if url_ext in VIDEO_EXTENSIONS:
                ext = url_ext
        except Exception:
            pass

    if not ext and content_type:
        mime = content_type.lower().split(";", 1)[0].strip()
        ext = _MIME_TO_EXT.get(mime, "")

    if not ext:
        ext = ".mp4"

    return sanitize_filename(f"{cleaned}{ext}")


_REF_FLAG_RE = re.compile(r"^(?:ref|referer)=(.+)$", re.IGNORECASE)


def _parse_curl_mirror(body):
    """Parse a pasted `curl` or `!curl` command into ([(url, name)], headers_dict)."""
    normalized = re.sub(r"\\\s*\r?\n", " ", body).strip()
    if normalized.startswith("!"):
        normalized = normalized[1:].strip()

    try:
        tokens = shlex.split(normalized)
    except ValueError:
        tokens = normalized.split()

    if not tokens or tokens[0].lower() != "curl":
        return [], {}

    headers = {}
    output_name = None
    found_urls = []

    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-H", "--header") and i + 1 < len(tokens):
            hdr = tokens[i + 1]
            if ":" in hdr:
                k, v = hdr.split(":", 1)
                headers[k.strip()] = v.strip()
            i += 2
            continue
        if tok in ("-A", "--user-agent") and i + 1 < len(tokens):
            headers["User-Agent"] = tokens[i + 1].strip()
            i += 2
            continue
        if tok in ("-e", "--referer") and i + 1 < len(tokens):
            headers["Referer"] = tokens[i + 1].strip()
            i += 2
            continue
        if tok in ("-b", "--cookie") and i + 1 < len(tokens):
            headers["Cookie"] = tokens[i + 1].strip()
            i += 2
            continue
        if tok in ("-o", "--output") and i + 1 < len(tokens):
            out_raw = os.path.basename(tokens[i + 1].replace("\\", "/").strip())
            if out_raw:
                output_name = out_raw
            i += 2
            continue
        if tok.startswith("-"):
            # Skip flags that take no value (-L, -f, -s, -S, -k, etc.)
            i += 1
            continue

        cu = clean_mirror_url(tok)
        if cu:
            found_urls.append(cu)
        i += 1

    tasks = []
    for idx, url in enumerate(found_urls):
        name = None
        if idx == 0 and output_name:
            name = ensure_video_extension(output_name, fallback_url=url)
        tasks.append((url, name))

    return tasks, headers


def parse_mirror_command(raw_text, entity_urls=None):
    """Parse /mirror arguments into (tasks, custom_headers).

    Supports:
      - /mirror https://example.com/movie.mp4
      - /mirror https://example.com/movie.mp4 MyMovie.mp4
      - /mirror https://example.com/movie.mp4 MyMovie.mp4 ref=https://scenepacks.com/
      - /mirror !curl -L -f -H "Referer: https://scenepacks.com/" -o "Movie.mp4" "https://..."
      - Multi-line lists of `url [optional name]`
    """
    text = (raw_text or "").strip()
    body = re.sub(r"^/mirror(?:@\w+)?", "", text, count=1, flags=re.IGNORECASE).strip()
    custom_headers = {}

    if not body and entity_urls:
        tasks = []
        for u in entity_urls:
            cu = clean_mirror_url(u)
            if cu:
                tasks.append((cu, None))
        return tasks, custom_headers

    if not body:
        return [], custom_headers

    # Detect pasted curl / !curl command
    if re.match(r"^!?\s*curl\b", body, re.IGNORECASE):
        curl_tasks, curl_headers = _parse_curl_mirror(body)
        if curl_tasks:
            return curl_tasks, curl_headers

    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]

    # Extract any standalone `ref=...` / `referer=...` lines
    filtered_lines = []
    for line in lines:
        m_ref = _REF_FLAG_RE.match(line)
        if m_ref:
            ref_url = clean_mirror_url(m_ref.group(1))
            if ref_url:
                custom_headers["Referer"] = ref_url
            continue
        filtered_lines.append(line)

    lines = filtered_lines
    tasks = []

    # Multi-line mode: each line has `url [optional filename] [optional ref=...]`
    if len(lines) > 1:
        for line in lines:
            parts = line.split()
            clean_parts = []
            for p in parts:
                m_ref = _REF_FLAG_RE.match(p)
                if m_ref:
                    ref_url = clean_mirror_url(m_ref.group(1))
                    if ref_url:
                        custom_headers["Referer"] = ref_url
                else:
                    clean_parts.append(p)
            if not clean_parts:
                continue
            url = clean_mirror_url(clean_parts[0])
            if not url:
                continue
            custom_name = " ".join(clean_parts[1:]).strip() if len(clean_parts) > 1 else None
            if custom_name:
                custom_name = ensure_video_extension(custom_name, fallback_url=url)
            tasks.append((url, custom_name))
        if tasks:
            return tasks, custom_headers

    # Single-line mode: strip inline `ref=...` / `referer=...` tokens first
    raw_tokens = " ".join(lines).split()
    tokens = []
    for tok in raw_tokens:
        m_ref = _REF_FLAG_RE.match(tok)
        if m_ref:
            ref_url = clean_mirror_url(m_ref.group(1))
            if ref_url:
                custom_headers["Referer"] = ref_url
        else:
            tokens.append(tok)

    url_positions = []
    for idx, tok in enumerate(tokens):
        cu = clean_mirror_url(tok)
        if cu:
            url_positions.append((idx, cu))

    if not url_positions and entity_urls:
        for u in entity_urls:
            cu = clean_mirror_url(u)
            if cu:
                tasks.append((cu, None))
        return tasks, custom_headers

    for pos_idx, (tok_idx, cu) in enumerate(url_positions):
        next_url_idx = url_positions[pos_idx + 1][0] if pos_idx + 1 < len(url_positions) else len(tokens)
        name_tokens = tokens[tok_idx + 1:next_url_idx]
        custom_name = " ".join(name_tokens).strip() if name_tokens else None
        if custom_name:
            custom_name = ensure_video_extension(custom_name, fallback_url=cu)
        tasks.append((cu, custom_name))

    return tasks, custom_headers


def parse_mirror_text(raw_text, entity_urls=None):
    """Backward-compatible wrapper returning only the parsed (url, name) task list."""
    tasks, _ = parse_mirror_command(raw_text, entity_urls=entity_urls)
    return tasks


async def probe_video_metadata(file_path):
    """Use ffprobe to extract (duration, width, height) for Telegram streaming attributes."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json",
        file_path,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
        if proc.returncode != 0 or not stdout:
            return 0, 0, 0
        info = json.loads(stdout.decode("utf-8", errors="ignore"))
        duration = int(float((info.get("format") or {}).get("duration") or 0))
        streams = info.get("streams") or []
        width = int(streams[0].get("width") or 0) if streams else 0
        height = int(streams[0].get("height") or 0) if streams else 0
        return max(0, duration), max(0, width), max(0, height)
    except Exception:
        return 0, 0, 0


# ============================================================
# AUTO DELETE
# ============================================================
async def auto_delete_task(
    event,
    messages,
    delay=AUTO_DELETE_SECONDS
):

    await asyncio.sleep(
        delay
    )

    try:

        for msg in messages:

            try:
                await msg.delete()

            except Exception:
                pass

        try:

            await event.respond(
                "⏱️ *Files auto-deleted for "
                "security. Request them again "
                "if needed!*"
            )

        except Exception:
            pass

    except Exception:
        pass


def get_file_size(message):
    """
    Best-effort file size lookup from a sent/received message.
    """

    try:

        if getattr(message, "file", None):

            size = getattr(
                message.file,
                "size",
                None
            )

            if size:
                return size

    except Exception:
        pass

    try:

        document = getattr(
            message,
            "document",
            None
        )

        if document:

            return getattr(
                document,
                "size",
                None
            )

    except Exception:
        pass

    return None


def auto_delete_delay_for_size(
    total_bytes,
    min_delay=AUTO_DELETE_SECONDS,
    max_delay=7200,
    assumed_speed_mbps=2,
    buffer_seconds=120
):
    """
    Scales the auto-delete window to the file size instead of
    using one fixed delay for everything.

    - assumed_speed_mbps is intentionally conservative (2 MB/s,
      ~16 Mbps) to cover slower/mobile connections rather than
      best-case wifi.
    - buffer_seconds adds slack on top of the raw download-time
      estimate so people aren't racing the clock.
    - min_delay is a floor: small files never get an
      uncomfortably short window (defaults to AUTO_DELETE_SECONDS,
      so it stays configurable via the existing env var).
    - max_delay is a ceiling so a huge file can't leave content
      sitting in a chat indefinitely, defeating the point of
      auto-delete.
    """

    if not total_bytes:
        return min_delay

    estimated_seconds = (
        total_bytes
        / (assumed_speed_mbps * 1024 * 1024)
    ) + buffer_seconds

    return max(
        min_delay,
        min(
            int(estimated_seconds),
            max_delay
        )
    )


# ============================================================
# FORCE SUB
# ============================================================
_SUBSCRIPTION_CACHE = {}
_SUBSCRIPTION_CACHE_TTL = 300


async def check_subscription(
    user_id
):

    if not FORCE_SUB_CHANNEL:
        return True

    if user_id in AUTH_USERS:
        return True

    now = time.time()

    cached = _SUBSCRIPTION_CACHE.get(
        user_id
    )

    if (
        cached
        and (now - cached[1])
        < _SUBSCRIPTION_CACHE_TTL
    ):

        return cached[0]

    try:

        await bot(
            functions.channels.GetParticipantRequest(
                channel=FORCE_SUB_CHANNEL,
                participant=user_id
            )
        )

        _SUBSCRIPTION_CACHE[user_id] = (
            True,
            now
        )

        return True

    except Exception as e:

        # Log the REAL reason instead of silently treating
        # every error as "not joined". The most common cause
        # is that the bot isn't an admin of FORCE_SUB_CHANNEL -
        # Telegram requires that to look up another user's
        # membership status.
        print(
            f"⚠️ Force-sub check failed for "
            f"user {user_id}: "
            f"{type(e).__name__}: {e}"
        )

        # Don't cache the failure - someone who just joined
        # should be able to hit "Try Again" immediately
        # instead of being stuck behind a stale cached "no".
        return False


# ============================================================
# PROGRESS BAR
# ============================================================
async def progress_bar(
    current,
    total,
    status_msg,
    action_name,
    last_time_ref
):

    now = time.time()

    if (
        now - last_time_ref[0]
        < 5
    ):

        return

    if total:

        percentage = (
            current
            * 100
            / total
        )

    else:

        percentage = 0

    filled = int(
        percentage / 10
    )

    filled = min(
        max(
            filled,
            0
        ),
        10
    )

    bar = (
        "▓" * filled
        +
        "░" * (
            10 - filled
        )
    )

    try:

        await status_msg.edit(
            f"{action_name}\n"
            f"{bar} "
            f"**{percentage:.1f}%**\n"
            f"`{human_size(current)}`"
            + (
                f" / `{human_size(total)}`"
                if total
                else ""
            )
        )

        last_time_ref[0] = now

    except FloodWaitError as fw:
        last_time_ref[0] = now + max(5, int(getattr(fw, "seconds", 10)))

    except Exception:
        pass


# ============================================================
# SMART DOWNLOAD
# ============================================================
async def smart_download(
    client,
    message,
    filename,
    progress_callback
):

    if not is_video_message(
        message
    ):

        return False

    dir_name = os.path.dirname(str(filename))
    base_name = sanitize_filename(os.path.basename(str(filename)))
    if not is_video_filename(base_name):
        return False

    target_path = os.path.join(dir_name, base_name) if dir_name else base_name

    try:

        await client.download_media(
            message,
            file=target_path,
            progress_callback=progress_callback
        )

        if os.path.exists(
            target_path
        ):

            return True

    except Exception as e:

        print(
            f"Primary Telegram download "
            f"failed: {e}"
        )

    try:

        if (
            hasattr(
                message,
                "media"
            )
            and hasattr(
                message.media,
                "document"
            )
        ):

            await client.download_media(
                message.media.document,
                file=target_path,
                progress_callback=progress_callback
            )

            if os.path.exists(
                target_path
            ):

                return True

    except Exception as e:

        print(
            f"Fallback Telegram download "
            f"failed: {e}"
        )

    return False


# ============================================================
# MIGRATION
# ============================================================
async def migrate_message(
    public_msg,
    status_msg=None
):

    if not public_msg:
        return False, None

    # STRICT VIDEO CHECK
    if not is_video_message(
        public_msg
    ):

        return False, None

    public_id = public_msg.id

    existing_id = (
        get_vault_id_from_public(
            public_id
        )
    )

    if existing_id:

        return (
            False,
            existing_id
        )

    file_name = (
        get_message_filename_or_fallback(
            public_msg
        )
    )

    if not is_video_filename(
        file_name
    ):

        return False, None

    try:

        forwarded = await bot.forward_messages(
            DB_CHANNEL_ID,
            public_id,
            from_peer=PUBLIC_DB_CHANNEL_ID
        )

        if isinstance(
            forwarded,
            list
        ):

            if not forwarded:
                return False, None

            vault_msg = forwarded[0]

        else:

            vault_msg = forwarded

        if not vault_msg:
            return False, None

        # Confirm the forwarded item is a video.
        if not is_video_message(
            vault_msg
        ):

            try:
                await vault_msg.delete()
            except Exception:
                pass

            return False, None

        if not add_vault_item(
            vault_msg.id,
            file_name
        ):

            return False, None

        save_public_mapping(
            public_id,
            vault_msg.id
        )

        return (
            True,
            vault_msg.id
        )

    except Exception as e:

        print(
            f"Migration failed for "
            f"{public_id}: {e}"
        )

        return (
            False,
            None
        )


def parse_migration_date(
    value
):

    try:

        return datetime.strptime(
            value,
            "%Y-%m-%d"
        ).replace(
            tzinfo=timezone.utc
        )

    except Exception:

        return None


async def migrate_by_range(
    start_id,
    end_id,
    status_msg
):

    if MIGRATION_LOCK.locked():

        await status_msg.edit(
            "⚠️ A migration is already running."
        )

        return

    async with MIGRATION_LOCK:

        migrated = 0
        skipped = 0
        failed = 0
        checked = 0

        try:

            if start_id < end_id:

                step_range = range(
                    start_id,
                    end_id + 1
                )

            else:

                step_range = range(
                    start_id,
                    end_id - 1,
                    -1
                )

            total = len(
                step_range
            )

            for msg_id in step_range:

                checked += 1

                if is_public_message_migrated(
                    msg_id
                ):

                    skipped += 1
                    continue

                try:

                    public_msg = await bot.get_messages(
                        PUBLIC_DB_CHANNEL_ID,
                        ids=msg_id
                    )

                except Exception as e:

                    print(
                        f"Could not read public "
                        f"ID {msg_id}: {e}"
                    )

                    failed += 1
                    continue

                if (
                    not public_msg
                    or not public_msg.media
                ):

                    skipped += 1
                    continue

                # Only migrate videos.
                if not is_video_message(
                    public_msg
                ):

                    skipped += 1
                    continue

                ok, private_id = (
                    await migrate_message(
                        public_msg,
                        status_msg
                    )
                )

                if ok:

                    migrated += 1

                elif private_id:

                    skipped += 1

                else:

                    failed += 1

                if (
                    checked % 10 == 0
                    or checked == total
                ):

                    await status_msg.edit(
                        "🔄 **Migration Running**\n\n"
                        f"📊 Checked: "
                        f"`{checked}/{total}`\n"
                        f"🎬 Videos: "
                        f"`{migrated}`\n"
                        f"⏭️ Skipped: "
                        f"`{skipped}`\n"
                        f"❌ Failed: "
                        f"`{failed}`"
                    )

                await asyncio.sleep(
                    0.15
                )

            await status_msg.edit(
                "✅ **Migration Complete**\n\n"
                f"📊 Checked: `{checked}`\n"
                f"🎬 Videos migrated: "
                f"`{migrated}`\n"
                f"⏭️ Skipped: `{skipped}`\n"
                f"❌ Failed: `{failed}`"
            )

        except Exception as e:

            await status_msg.edit(
                f"❌ Migration stopped:\n`{e}`"
            )


# ============================================================
# DUPLICATE UPDATE GUARD
#
# Telegram / Telethon's own retry logic can occasionally
# redeliver the same update more than once - after a reconnect,
# on a flaky connection, or if more than one instance of this
# bot is accidentally running against the same bot token (very
# common right after a redeploy on some hosts). This blocks a
# message from being handled twice.
#
# Registered as the very FIRST NewMessage handler: Telethon
# calls handlers in registration order, and raising
# StopPropagation here prevents every handler below it from
# running again for a message we've already processed.
# ============================================================
_SEEN_EVENTS = {}
_SEEN_EVENTS_LOCK = asyncio.Lock()
_SEEN_TTL_SECONDS = 60
_SEEN_MAX_ENTRIES = 2000


async def _is_duplicate_event(chat_id, msg_id):

    key = (chat_id, msg_id)
    now = time.time()

    async with _SEEN_EVENTS_LOCK:

        if len(_SEEN_EVENTS) > _SEEN_MAX_ENTRIES:

            cutoff = now - _SEEN_TTL_SECONDS

            for old_key, seen_at in list(
                _SEEN_EVENTS.items()
            ):

                if seen_at < cutoff:
                    del _SEEN_EVENTS[old_key]

        seen_at = _SEEN_EVENTS.get(key)

        if (
            seen_at is not None
            and (now - seen_at) < _SEEN_TTL_SECONDS
        ):
            return True

        _SEEN_EVENTS[key] = now

        return False


@bot.on(events.NewMessage())
async def duplicate_guard_handler(event):

    if await _is_duplicate_event(
        event.chat_id,
        event.id
    ):

        print(
            f"⚠️ Ignored duplicate update: "
            f"chat={event.chat_id} msg={event.id}"
        )

        raise events.StopPropagation


# ============================================================
# MIGRATION COMMAND
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/migrate(?:\s|$)"
    )
)
async def migrate_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    if not PUBLIC_DB_CHANNEL_ID:

        return await event.reply(
            "❌ `PUBLIC_DB_CHANNEL_ID` "
            "is not configured."
        )

    args = event.text.split()

    if len(args) < 2:

        return await event.reply(
            "📦 **Migration Usage**\n\n"
            "`/migrate 100-500`\n"
            "Migrate IDs 100 → 500.\n\n"
            "`/migrate 19417`\n"
            "Start at 19417 and migrate downward.\n\n"
            "`/migrate date 2026-01-01`\n"
            "Migrate from that date until now.\n\n"
            "`/migrate date 2026-01-01 2026-08-10`\n"
            "Migrate between two dates.\n\n"
            "🎬 Only video files are migrated."
        )

    # --------------------------------------------------------
    # DATE MIGRATION
    # --------------------------------------------------------
    if args[1].lower() == "date":

        if len(args) < 3:

            return await event.reply(
                "❌ Example:\n"
                "`/migrate date 2026-01-01`"
            )

        start_date = parse_migration_date(
            args[2]
        )

        if not start_date:

            return await event.reply(
                "❌ Invalid start date.\n"
                "Use `YYYY-MM-DD`."
            )

        end_date = None

        if len(args) >= 4:

            end_date = parse_migration_date(
                args[3]
            )

            if not end_date:

                return await event.reply(
                    "❌ Invalid end date.\n"
                    "Use `YYYY-MM-DD`."
                )

            end_date = end_date.replace(
                hour=23,
                minute=59,
                second=59
            )

        status = await event.reply(
            "🔍 **Locating message range "
            "for that date...**"
        )

        latest_id = await find_latest_message_id(
            PUBLIC_DB_CHANNEL_ID
        )

        if not latest_id:

            return await status.edit(
                "❌ Could not resolve any messages "
                "in the public DB."
            )

        start_id = await find_id_for_date(
            PUBLIC_DB_CHANNEL_ID,
            start_date,
            latest_id
        )

        end_id = (
            await find_id_for_date(
                PUBLIC_DB_CHANNEL_ID,
                end_date,
                latest_id
            )
            if end_date
            else latest_id
        )

        await status.edit(
            "🚀 **Starting migration**\n\n"
            f"📅 Resolved to ID range:\n"
            f"From: `{start_id}`\n"
            f"To: `{end_id}`"
        )

        asyncio.create_task(
            migrate_by_range(
                start_id,
                end_id,
                status
            )
        )

        return

    # --------------------------------------------------------
    # RANGE MIGRATION
    # --------------------------------------------------------
    value = args[1]

    if "-" in value:

        try:

            first, second = value.split(
                "-",
                1
            )

            start_id = int(first)
            end_id = int(second)

        except Exception:

            return await event.reply(
                "❌ Invalid range.\n"
                "Example: `/migrate 100-500`"
            )

    else:

        try:

            start_id = int(value)

        except ValueError:

            return await event.reply(
                "❌ Invalid ID."
            )

        status = await event.reply(
            "🔍 Finding oldest message "
            "in public DB..."
        )

        oldest_msg = await find_message_near_id(
            PUBLIC_DB_CHANNEL_ID,
            1,
            max_probe=50
        )

        if not oldest_msg:

            return await status.edit(
                "❌ Public DB is empty "
                "or unreachable."
            )

        end_id = oldest_msg.id

        await status.edit(
            f"🚀 **Starting downward migration**\n\n"
            f"From: `{start_id}`\n"
            f"To: `{end_id}`\n\n"
            "🎬 Video files only."
        )

        asyncio.create_task(
            migrate_by_range(
                start_id,
                end_id,
                status
            )
        )

        return

    status = await event.reply(
        f"🚀 **Starting migration**\n\n"
        f"From: `{start_id}`\n"
        f"To: `{end_id}`"
    )

    asyncio.create_task(
        migrate_by_range(
            start_id,
            end_id,
            status
        )
    )


# ============================================================
# CHECK PUBLIC DB
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/checkpublicdb$"
    )
)
async def check_public_db_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    if not PUBLIC_DB_CHANNEL_ID:

        return await event.reply(
            "❌ `PUBLIC_DB_CHANNEL_ID` is missing."
        )

    try:

        channel = await bot.get_entity(
            PUBLIC_DB_CHANNEL_ID
        )

        await event.reply(
            "✅ **Public Migration Source Verified**\n\n"
            f"🏷️ **Name:** "
            f"{getattr(channel, 'title', 'Unknown')}\n"
            f"🆔 **ID:** `{PUBLIC_DB_CHANNEL_ID}`\n\n"
            "🎬 Migration accepts videos only."
        )

    except Exception as e:

        await event.reply(
            "❌ Could not access public DB.\n\n"
            f"`{e}`"
        )


# ============================================================
# CHECK PRIVATE DB
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/checkchannel$"
    )
)
async def check_channel_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    try:

        channel = await bot.get_entity(
            DB_CHANNEL_ID
        )

        await event.reply(
            "✅ **Private Vault Verified**\n\n"
            f"🏷️ **Name:** "
            f"{getattr(channel, 'title', 'Unknown')}\n"
            f"🆔 **ID:** `{DB_CHANNEL_ID}`"
        )

    except Exception as e:

        await event.reply(
            "❌ Could not access private vault.\n\n"
            f"`{e}`"
        )


# ============================================================
# CHECK DATABASE
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/checkdb$"
    )
)
async def check_db_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    try:

        count = get_vault_count()

        if USE_POSTGRES:

            await event.reply(
                f"🐘 **PostgreSQL**\n\n"
                f"🎬 Video files: `{count}`"
            )

        else:

            await event.reply(
                f"💾 **SQLite**\n\n"
                f"🎬 Video files: `{count}`"
            )

    except Exception as e:

        await event.reply(
            f"❌ Database error:\n`{e}`"
        )


# ============================================================
# HEALTH
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/health$"
    )
)
async def health_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    try:

        me = await bot.get_me()

        vault_count = (
            get_vault_count()
        )

        user_count = (
            get_user_count()
        )

        await event.reply(
            "🟢 **MAXCINEMA HEALTH**\n\n"
            f"🤖 Bot: `@{me.username}`\n"
            f"💾 Database: "
            f"`{'PostgreSQL' if USE_POSTGRES else 'SQLite'}`\n"
            f"🎬 Videos: `{vault_count}`\n"
            f"👥 Users: `{user_count}`\n"
            f"📥 Queue: `{WORK_QUEUE.qsize()}`\n"
            f"🔄 Migration: "
            f"`{'RUNNING' if MIGRATION_LOCK.locked() else 'IDLE'}`\n"
            f"🌐 Stream limit: `{STREAM_CONCURRENCY}`"
        )

    except Exception as e:

        await event.reply(
            f"🔴 **Health Check Failed**\n\n"
            f"`{e}`"
        )


# ============================================================
# VIDEO STATS
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/videostats$"
    )
)
async def video_stats_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    try:

        if USE_POSTGRES:

            conn = None

            try:

                conn = get_pg_conn()

                with conn.cursor() as cursor:

                    cursor.execute(
                        """
                        SELECT
                            media_type,
                            COUNT(*)
                        FROM vault
                        GROUP BY media_type
                        ORDER BY media_type
                        """
                    )

                    rows = cursor.fetchall()

            finally:

                release_pg_conn(
                    conn
                )

        else:

            sqlite_cursor.execute(
                """
                SELECT
                    media_type,
                    COUNT(*)
                FROM vault
                GROUP BY media_type
                ORDER BY media_type
                """
            )

            rows = sqlite_cursor.fetchall()

        lines = [
            "📊 **VIDEO VAULT STATS**",
            ""
        ]

        total = 0

        for row in rows:

            media_type = row[0]
            count = row[1]

            total += count

            lines.append(
                f"🎬 {media_type}: `{count}`"
            )

        lines.extend(
            [
                "",
                f"📦 Total: `{total}`"
            ]
        )

        await event.reply(
            "\n".join(lines)
        )

    except Exception as e:

        await event.reply(
            f"❌ Stats error:\n`{e}`"
        )


# ============================================================
# VAULT LOOKUP
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/vault\s+\d+$"
    )
)
async def vault_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    try:

        msg_id = int(
            event.text.split()[1]
        )

        record = get_vault_record(
            msg_id
        )

        if not record:

            return await event.reply(
                "❌ Vault record not found."
            )

        await event.reply(
            "🎬 **VAULT ITEM**\n\n"
            f"🆔 ID: `{record[0]}`\n"
            f"📁 File: `{record[1]}`\n"
            f"🎞️ Title: `{record[2]}`\n"
            f"📌 Type: `{record[3]}`\n"
            f"📺 Season: `{record[4] or '-'}`\n"
            f"🎬 Episode: `{record[5] or '-'}`"
        )

    except Exception as e:

        await event.reply(
            f"❌ Vault lookup failed:\n`{e}`"
        )


# ============================================================
# ADMIN SEARCH
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/find(?:\s|$)"
    )
)
async def find_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    query = (
        event.text
        .replace(
            "/find",
            "",
            1
        )
        .strip()
    )

    if not query:

        return await event.reply(
            "❌ Usage:\n"
            "`/find Stranger Things`"
        )

    ids = search_vault(
        query
    )

    if not ids:

        return await event.reply(
            "❌ No videos found."
        )

    lines = [
        "🔎 **VIDEO SEARCH RESULTS**",
        ""
    ]

    for msg_id in ids:

        record = get_vault_record(
            msg_id
        )

        if record:

            lines.append(
                f"🎬 `{record[0]}` — "
                f"{record[1]}"
            )

    await event.reply(
        "\n".join(lines)
    )


# ============================================================
# START
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/start"
    )
)
async def start_handler(event):

    sender = await event.get_sender()

    if not sender:
        return

    add_user(
        sender.id
    )

    args = event.text.split()

    is_joined = await check_subscription(
        sender.id
    )

    # ========================================================
    # DEEP LINK
    # ========================================================
    if len(args) > 1:

        param = args[1]

        if not is_joined:

            me = await bot.get_me()

            msg = (
                "⛔ **Access Denied!**\n\n"
                "You must join our main channel "
                "to download this file."
            )

            btn = [
                [
                    Button.url(
                        "📢 Join Channel",
                        url=(
                            CHANNEL_LINK
                            or
                            "https://t.me/MaxCinemaOfficial"
                        )
                    )
                ],
                [
                    Button.url(
                        "🔄 Try Again",
                        url=(
                            f"https://t.me/"
                            f"{me.username}"
                            f"?start={param}"
                        )
                    )
                ]
            ]

            return await event.reply(
                msg,
                buttons=btn
            )

        status = await event.reply(
            "📂 **Fetching your video...**"
        )

        # ====================================================
        # PACK
        # ====================================================
        if param.startswith(
            "pack_"
        ):

            try:

                _, start_id, end_id = (
                    param.split("_")
                )

                ids_to_fetch = range(
                    int(start_id),
                    int(end_id) + 1
                )

                found_any = False

                sent_messages = []

                for msg_id in ids_to_fetch:

                    msg = await get_vault_message(
                        msg_id
                    )

                    if not msg:
                        continue

                    sent_file = (
                        await bot.send_file(
                            event.chat_id,
                            msg.media,
                            caption=msg.text
                        )
                    )

                    sent_messages.append(
                        sent_file
                    )

                    found_any = True

                if found_any:

                    total_size = sum(
                        (get_file_size(m) or 0)
                        for m in sent_messages
                    )

                    delay = auto_delete_delay_for_size(
                        total_size
                    )

                    warning = await event.reply(
                        "⏳ **SECURITY:** "
                        f"*Videos will auto-delete "
                        f"in {delay // 60} "
                        "minutes.*\n\n"
                        "👉 Forward them to your "
                        "**Saved Messages** now to "
                        "keep them."
                    )

                    sent_messages.append(
                        warning
                    )

                    asyncio.create_task(
                        auto_delete_task(
                            event,
                            sent_messages,
                            delay=delay
                        )
                    )

                    await status.delete()

                else:

                    await status.edit(
                        "❌ Video pack not found."
                    )

            except Exception as e:

                await status.edit(
                    f"❌ Pack error:\n`{e}`"
                )

        # ====================================================
        # SINGLE VIDEO
        # ====================================================
        else:

            try:

                msg_id = int(
                    param
                )

                msg = await get_vault_message(
                    msg_id
                )

                # Try public -> private mapping.
                if not msg:

                    mapped_id = (
                        get_vault_id_from_public(
                            msg_id
                        )
                    )

                    if mapped_id:

                        msg = (
                            await get_vault_message(
                                mapped_id
                            )
                        )

                if (
                    msg
                    and msg.media
                    and is_video_message(msg)
                ):

                    sent_file = (
                        await bot.send_file(
                            event.chat_id,
                            msg.media,
                            caption=msg.text
                        )
                    )

                    delay = auto_delete_delay_for_size(
                        get_file_size(sent_file)
                    )

                    warning = await event.reply(
                        "⏳ **SECURITY:** "
                        f"*This video will auto-delete "
                        f"in {delay // 60} "
                        "minutes.*\n\n"
                        "👉 Forward it to your "
                        "**Saved Messages** now to "
                        "keep it."
                    )

                    asyncio.create_task(
                        auto_delete_task(
                            event,
                            [
                                sent_file,
                                warning
                            ],
                            delay=delay
                        )
                    )

                    await status.delete()

                else:

                    await status.edit(
                        "❌ Video not found."
                    )

            except Exception as e:

                await status.edit(
                    f"❌ Error processing video:\n"
                    f"`{e}`"
                )

        return

    # ========================================================
    # ADMIN START
    # ========================================================
    if sender.id in AUTH_USERS:

        admin_guide = (
            "**👑 MAXCINEMA ADMIN GUIDE**\n\n"

            "**1️⃣ MIRROR**\n"
            "`/mirror https://link/movie.mp4 [OptionalName.mp4]`\n"
            "Or reply to a video: `/mirror Name.mkv`\n\n"

            "**2️⃣ ADD VIDEO**\n"
            "Reply `/add` to a video.\n\n"

            "**3️⃣ POST**\n"
            "Reply photo + `/post`.\n\n"

            "**4️⃣ POST ID**\n"
            "`/postid 1234 Caption`\n\n"

            "**5️⃣ POST PACK**\n"
            "`/postpack 100-107 Caption`\n\n"

            "**6️⃣ TMDB**\n"
            "`/tmdb Inception`\n\n"

            "**7️⃣ BROADCAST**\n"
            "`/broadcast Message`\n\n"

            "**8️⃣ STATS**\n"
            "`/stats`\n\n"

            "**9️⃣ VIDEO STATS**\n"
            "`/videostats`\n\n"

            "**🔟 INDEX VAULT**\n"
            "`/indexvault`\n\n"

            "**1️⃣1️⃣ FIND VIDEO**\n"
            "`/find Movie Name`\n\n"

            "**1️⃣2️⃣ VAULT ITEM**\n"
            "`/vault 1234`\n\n"

            "**1️⃣3️⃣ MIGRATION**\n"
            "`/migrate 100-500`\n"
            "`/migrate 19417`\n"
            "`/migrate date 2026-01-01`\n\n"

            "**1️⃣4️⃣ CHECK PUBLIC DB**\n"
            "`/checkpublicdb`\n\n"

            "**1️⃣5️⃣ CHECK PRIVATE DB**\n"
            "`/checkchannel`\n\n"

            "**1️⃣6️⃣ HEALTH**\n"
            "`/health`\n\n"

            "🎬 **VIDEO ONLY:**\n"
            "MP4 • MKV • AVI • MOV • WEBM • "
            "M4V • TS • MPEG • MPG • 3GP • "
            "FLV • WMV • OGV • and more."
        )

        await event.reply(
            admin_guide
        )

    else:

        welcome_text = (
            "**👋 Welcome to MaxCinema Bot!**\n\n"
            "🎬 I store and deliver video files "
            "for the main channel.\n\n"
            "Supported videos include:\n"
            "MP4 • MKV • AVI • MOV • WEBM • M4V"
        )

        buttons = []

        if CHANNEL_LINK:

            buttons.append(
                [
                    Button.url(
                        "📢 Join Main Channel",
                        url=CHANNEL_LINK
                    )
                ]
            )

        buttons.append(
            [
                Button.inline(
                    "📝 Request a Movie",
                    data="help_request"
                )
            ]
        )

        await event.reply(
            welcome_text,
            buttons=buttons
        )


# ============================================================
# REQUEST CALLBACK
# ============================================================
@bot.on(
    events.CallbackQuery(
        data="help_request"
    )
)
async def callback_handler(event):

    await event.answer(
        "💡 TYPE:\n/request Movie Name",
        alert=True
    )


# ============================================================
# REQUEST
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/request"
    )
)
async def request_handler(event):

    raw_cmd = getattr(event, "raw_text", None) or event.text or ""
    query = re.sub(r"^/request(?:@\w+)?", "", raw_cmd, count=1, flags=re.IGNORECASE).strip()

    sender = await event.get_sender()

    if not query:

        return await event.reply(
            "❌ Usage:\n"
            "`/request Movie Name`"
        )

    status = await event.reply(
        f"🔍 Searching for `{query}`..."
    )

    try:

        msg_ids = search_vault(
            query
        )

        if msg_ids:

            messages = await bot.get_messages(
                DB_CHANNEL_ID,
                ids=msg_ids
            )

            if not isinstance(
                messages,
                list
            ):

                messages = [
                    messages
                ]

            found = False
            sent_messages = []

            for msg in messages:

                if (
                    msg
                    and msg.media
                    and is_video_message(msg)
                ):

                    try:
                        sent_file = await bot.send_file(
                            event.chat_id,
                            msg.media,
                            caption=msg.text
                        )
                    except FloodWaitError as fw:
                        await asyncio.sleep(int(getattr(fw, "seconds", 5)) + 1)
                        sent_file = await bot.send_file(
                            event.chat_id,
                            msg.media,
                            caption=msg.text
                        )

                    sent_messages.append(
                        sent_file
                    )

                    found = True
                    await asyncio.sleep(0.35)

            if found:

                total_size = sum(
                    (get_file_size(m) or 0)
                    for m in sent_messages
                )

                delay = auto_delete_delay_for_size(
                    total_size
                )

                warning = await event.reply(
                    "⏳ **SECURITY:** "
                    f"*Videos auto-delete in "
                    f"{delay // 60} minutes.*\n\n"
                    "👉 Forward them to your "
                    "**Saved Messages** now to "
                    "keep them."
                )

                sent_messages.append(
                    warning
                )

                asyncio.create_task(
                    auto_delete_task(
                        event,
                        sent_messages,
                        delay=delay
                    )
                )

                return await status.edit(
                    "✅ **Here is what I found!**"
                )

        await status.edit(
            "⚠️ Not found. "
            "Forwarding request to admins..."
        )

        if AUTH_USERS:

            first_name = (
                getattr(
                    sender,
                    "first_name",
                    "Unknown"
                )
                if sender
                else "Unknown"
            )

            sender_id = (
                sender.id
                if sender
                else "Unknown"
            )

            for admin_id in AUTH_USERS:

                try:

                    await bot.send_message(
                        admin_id,
                        (
                            "📩 **NEW REQUEST!**\n\n"
                            f"👤 {first_name}\n"
                            f"🆔 `{sender_id}`\n"
                            f"📝 `{query}`"
                        )
                    )

                except Exception:
                    pass

            await event.reply(
                "✅ **Request Sent to Admins!**"
            )

    except Exception as e:

        await status.edit(
            f"❌ Search error:\n`{e}`"
        )


# ============================================================
# INDEX PRIVATE VAULT
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/indexvault$"
    )
)
async def index_vault_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    status = await event.reply(
        "🔍 **Locating newest message in vault...**"
    )

    count = 0
    skipped = 0
    checked = 0

    try:

        latest_id = await find_latest_message_id(
            DB_CHANNEL_ID
        )

        if not latest_id:

            return await status.edit(
                "❌ Could not resolve any messages "
                "in the vault."
            )

        await status.edit(
            "🔄 **Starting video vault indexing...**\n\n"
            f"📈 Scanning IDs `1` → `{latest_id}`"
        )

        batch_size = 100

        for batch_start in range(
            1,
            latest_id + 1,
            batch_size
        ):

            batch_ids = list(
                range(
                    batch_start,
                    min(
                        batch_start + batch_size,
                        latest_id + 1
                    )
                )
            )

            messages = await get_messages_by_ids(
                DB_CHANNEL_ID,
                batch_ids
            )

            for msg in messages:

                checked += 1

                if not msg or not msg.media:

                    skipped += 1
                    continue

                # STRICT VIDEO CHECK
                if not is_video_message(
                    msg
                ):

                    skipped += 1
                    continue

                file_name = (
                    get_message_filename_or_fallback(
                        msg
                    )
                )

                if not file_name:

                    skipped += 1
                    continue

                if not is_video_filename(
                    file_name
                ):

                    skipped += 1
                    continue

                if add_vault_item(
                    msg.id,
                    file_name
                ):

                    count += 1

            try:

                await status.edit(
                    f"🔄 Checked `{checked}/{latest_id}`\n"
                    f"🎬 Indexed: `{count}`\n"
                    f"⏭️ Skipped: `{skipped}`"
                )

            except Exception:
                pass

            await asyncio.sleep(0.3)

        await status.edit(
            f"✅ **Video Indexing Complete**\n\n"
            f"🎬 Indexed: `{count}` videos\n"
            f"⏭️ Skipped: `{skipped}` non-videos"
        )

        if not USE_POSTGRES:

            asyncio.create_task(
                backup_database_to_tg()
            )

    except Exception as e:

        await status.edit(
            f"❌ Indexing failed:\n`{e}`"
        )


# ============================================================
# STATS
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/stats$"
    )
)
async def stats_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    users = get_user_count()
    videos = get_vault_count()

    await event.reply(
        "📊 **Bot Statistics**\n\n"
        f"👥 Users: **{users}**\n"
        f"🎬 Videos: **{videos}**\n"
        f"📥 Queue: **{WORK_QUEUE.qsize()}**"
    )


# ============================================================
# BROADCAST
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/broadcast"
    )
)
async def broadcast_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    msg = (
        event.text
        .replace(
            "/broadcast",
            "",
            1
        )
        .strip()
    )

    if not msg:

        return await event.reply(
            "❌ Usage:\n"
            "`/broadcast Hello everyone!`"
        )

    users = get_all_users()

    status = await event.reply(
        f"🚀 Broadcasting to `{len(users)}` users..."
    )

    sent = 0

    for user in users:

        try:

            await bot.send_message(
                user,
                msg
            )

            sent += 1

            await asyncio.sleep(
                0.1
            )

        except Exception:
            pass

    await status.edit(
        "✅ **Broadcast Complete!**\n\n"
        f"Delivered: `{sent}/{len(users)}`"
    )


# ============================================================
# TMDB
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/tmdb"
    )
)
async def tmdb_handler(event):

    if event.sender_id not in AUTH_USERS:
        return

    query = (
        event.text
        .replace(
            "/tmdb",
            "",
            1
        )
        .strip()
    )

    if not query:

        return await event.reply(
            "❌ Usage:\n"
            "`/tmdb Inception`"
        )

    if not TMDB_API_KEY:

        return await event.reply(
            "❌ TMDB_API_KEY is missing."
        )

    status = await event.reply(
        "🔍 Fetching TMDB..."
    )

    try:

        async with aiohttp.ClientSession() as session:

            url = (
                "https://api.themoviedb.org/3/"
                "search/movie"
            )

            params = {
                "api_key": TMDB_API_KEY,
                "query": query
            }

            async with session.get(
                url,
                params=params
            ) as response:

                data = await response.json()

        if not data.get(
            "results"
        ):

            return await status.edit(
                "❌ Movie not found."
            )

        movie = data[
            "results"
        ][0]

        title = movie.get(
            "title",
            "Unknown"
        )

        year = (
            movie.get(
                "release_date",
                ""
            )
            .split("-")[0]
        )

        rating = movie.get(
            "vote_average",
            "N/A"
        )

        overview = movie.get(
            "overview",
            "No summary."
        )

        poster_path = movie.get(
            "poster_path"
        )

        poster_url = (
            "https://image.tmdb.org/t/p/w500"
            f"{poster_path}"
            if poster_path
            else None
        )

        caption = (
            f"🎬 **{title} ({year})**\n\n"
            f"⭐ **Rating:** {rating}/10\n\n"
            f"📖 **Plot:** {overview}\n\n"
            f"👇 **Download Below**"
        )

        if poster_url:

            await bot.send_file(
                event.chat_id,
                poster_url,
                caption=caption
            )

            await status.delete()

        else:

            await status.edit(
                caption
            )

    except Exception as e:

        await status.edit(
            f"❌ TMDB error:\n`{e}`"
        )


# ============================================================
# ADD VIDEO
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/add$"
    )
)
async def add_handler(event):

    sender = await event.get_sender()

    if (
        not AUTH_USERS
        or sender.id not in AUTH_USERS
    ):

        return

    reply = await event.get_reply_message()

    if not reply or not reply.media:

        return await event.reply(
            "❌ Reply to a video file.\n\n"
            "🎬 Supported:\n"
            "MP4 • MKV • AVI • MOV • WEBM • M4V"
        )

    # STRICT VIDEO CHECK
    if not is_video_message(
        reply
    ):

        return await event.reply(
            "❌ This is not a supported video.\n\n"
            "Photos, subtitles, PDFs, ZIPs, "
            "and other documents are rejected.\n\n"
            "🎬 Supported video formats:\n"
            "MP4 • MKV • AVI • MOV • WEBM • M4V • "
            "TS • MPEG • MPG • 3GP • FLV • WMV"
        )

    try:

        original_caption = (
            reply.text or ""
        )

        original_name = (
            get_message_filename_or_fallback(
                reply
            )
        )

        if not original_name:

            original_name = (
                f"Video_{reply.id}.mp4"
            )

        if not is_video_filename(
            original_name
        ):

            return await event.reply(
                "❌ Video filename/format "
                "could not be identified."
            )

        vault_msg = await bot.send_file(
            DB_CHANNEL_ID,
            reply.media,
            caption=original_caption,
            supports_streaming=True
        )

        if not is_video_message(
            vault_msg
        ):

            try:
                await vault_msg.delete()
            except Exception:
                pass

            return await event.reply(
                "❌ Vault rejected this media "
                "because it is not a supported video."
            )

        index_title = (
            f"{original_name} "
            f"{original_caption}"
        ).strip()

        if not index_title:

            index_title = (
                original_name
            )

        if add_vault_item(
            vault_msg.id,
            original_name
        ):

            await event.reply(
                "✅ **Video Added & Indexed!**\n\n"
                f"📂 **Vault ID:** `{vault_msg.id}`\n"
                f"🎬 **File:** `{original_name}`\n\n"
                "👇 Reply with Photo + `/post` "
                "to publish."
            )

        else:

            await event.reply(
                "❌ Video uploaded but database "
                "indexing failed."
            )

    except Exception as e:

        await event.reply(
            f"❌ Error adding video:\n`{e}`"
        )


# ============================================================
# POST ID
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/postid"
    )
)
async def postid_handler(event):

    sender = await event.get_sender()

    if (
        not AUTH_USERS
        or sender.id not in AUTH_USERS
    ):

        return

    args = event.text.split(
        " ",
        2
    )

    if len(args) < 3:

        return await event.reply(
            "❌ Usage:\n"
            "`/postid 1234 Your Movie Caption`"
        )

    try:

        vault_id = int(
            args[1]
        )

    except ValueError:

        return await event.reply(
            "❌ ID must be a number."
        )

    caption = args[2].strip()

    vault_msg = await get_vault_message(
        vault_id
    )

    if not vault_msg:

        return await event.reply(
            "❌ That ID is not a valid "
            "video in the PRIVATE storage channel."
        )

    me = await bot.get_me()

    deep_link = (
        f"https://t.me/"
        f"{me.username}"
        f"?start={vault_id}"
    )

    buttons = []

    if WEBSITE_HOME:

        buttons.append(
            [
                Button.url(
                    "🌍 Visit Website",
                    url=WEBSITE_HOME
                )
            ]
        )

    buttons.append(
        [
            Button.url(
                "📂 Get File",
                url=deep_link
            )
        ]
    )

    poster = (
        await event.download_media()
        if event.photo
        else None
    )

    if not poster:

        reply = (
            await event.get_reply_message()
        )

        if reply and reply.photo:

            poster = (
                await reply.download_media()
            )

    try:

        public_msg = (
            await send_public_card(
                caption,
                buttons,
                poster
            )
        )

        save_public_mapping(
            public_msg.id,
            vault_id
        )

        await event.reply(
            "✅ **Published!**\n\n"
            f"🆔 Vault ID: `{vault_id}`"
        )

    except Exception as e:

        await event.reply(
            f"❌ Error:\n`{e}`"
        )


# ============================================================
# POST PACK
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/postpack"
    )
)
async def postpack_handler(event):

    sender = await event.get_sender()

    if (
        not AUTH_USERS
        or sender.id not in AUTH_USERS
    ):

        return

    args = event.text.split()

    if len(args) < 2:

        return await event.reply(
            "❌ Usage:\n"
            "`/postpack 100-107 Caption`"
        )

    range_str = args[1]

    try:

        start_id, end_id = (
            range_str.split("-")
        )

        start_id = int(
            start_id
        )

        end_id = int(
            end_id
        )

    except Exception:

        return await event.reply(
            "❌ Invalid format.\n"
            "Use `100-107`."
        )

    caption = (
        event.text
        .replace(
            "/postpack",
            "",
            1
        )
        .replace(
            range_str,
            "",
            1
        )
        .strip()
        or
        "🎬 **New Season Pack!**"
    )

    me = await bot.get_me()

    pack_link = (
        f"https://t.me/"
        f"{me.username}"
        f"?start=pack_"
        f"{start_id}_"
        f"{end_id}"
    )

    buttons = [
        [
            Button.url(
                "📂 Get Full Season",
                url=pack_link
            )
        ]
    ]

    if WEBSITE_HOME:

        buttons.insert(
            0,
            [
                Button.url(
                    "🌍 Visit Website",
                    url=WEBSITE_HOME
                )
            ]
        )

    poster = (
        await event.download_media()
        if event.photo
        else None
    )

    try:

        ok_count = 0

        for item_id in range(
            start_id,
            end_id + 1
        ):

            if await get_vault_message(
                item_id
            ):

                ok_count += 1

        if ok_count == 0:

            return await event.reply(
                "❌ None of those IDs "
                "contain videos."
            )

        public_msg = (
            await send_public_card(
                caption,
                buttons,
                poster
            )
        )

        save_public_mapping(
            public_msg.id,
            start_id
        )

        await event.reply(
            "✅ **Pack Published!**\n\n"
            f"🎬 Videos available: `{ok_count}`\n"
            f"🔗 {pack_link}"
        )

    except Exception as e:

        await event.reply(
            f"❌ Error:\n`{e}`"
        )


# ============================================================
# POST
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/post(?!id|pack)"
    )
)
async def post_handler(event):

    sender = await event.get_sender()

    if (
        not AUTH_USERS
        or sender.id not in AUTH_USERS
    ):

        return

    reply = await event.get_reply_message()

    if not reply:

        return await event.reply(
            "⚠️ Reply to a Vault ID message."
        )

    vault_id = None

    for line in (
        reply.text or ""
    ).split("\n"):

        if "Vault ID:" in line:

            vault_id = re.sub(
                r"[^0-9]",
                "",
                line.split(
                    "Vault ID:",
                    1
                )[1]
            )

    if not vault_id:

        return await event.reply(
            "❌ No Vault ID found."
        )

    vault_msg = await get_vault_message(
        int(vault_id)
    )

    if not vault_msg:

        return await event.reply(
            "❌ Vault ID does not exist "
            "or is not a video."
        )

    caption = (
        event.text
        .replace(
            "/post",
            "",
            1
        )
        .strip()
        or
        "🎬 **New Movie Uploaded!**"
    )

    me = await bot.get_me()

    deep_link = (
        f"https://t.me/"
        f"{me.username}"
        f"?start={vault_id}"
    )

    buttons = []

    if WEBSITE_HOME:

        buttons.append(
            [
                Button.url(
                    "🌍 Visit Website",
                    url=WEBSITE_HOME
                )
            ]
        )

    buttons.append(
        [
            Button.url(
                "📂 Get File",
                url=deep_link
            )
        ]
    )

    poster = (
        await event.download_media()
        if event.photo
        else None
    )

    try:

        public_msg = (
            await send_public_card(
                caption,
                buttons,
                poster
            )
        )

        save_public_mapping(
            public_msg.id,
            int(vault_id)
        )

        await event.reply(
            "✅ **Published!**\n\n"
            f"🆔 Vault ID: `{vault_id}`"
        )

    except Exception as e:

        await event.reply(
            f"❌ Error:\n`{e}`"
        )


# ============================================================
# CORE MIRROR PROCESSOR
# ============================================================
async def _download_with_curl(
    clean_url,
    work_dir,
    resolved_name,
    headers,
    status_msg,
    last_time,
    expected_total=0
):
    """Fallback downloader using curl -L -f -C - (handles hosts that block aiohttp TLS/headers)."""
    if not shutil.which("curl"):
        raise RuntimeError("curl is not available for fallback download")

    out_name = resolved_name or infer_filename_from_url(clean_url)
    local_path = os.path.join(work_dir, out_name)

    cmd = [
        "curl",
        "-L",
        "-f",
        "-s",
        "-S",
        "-C", "-",
        "--retry", "3",
        "--retry-delay", "3",
        "--connect-timeout", "30",
        "--max-time", "3600",
        "--max-filesize", str(TELEGRAM_BOT_MAX_UPLOAD_BYTES),
    ]
    for k, v in (headers or {}).items():
        if v:
            cmd.extend(["-H", f"{k}: {v}"])
    cmd.extend(["-o", local_path, clean_url])

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        while proc.returncode is None:
            await asyncio.sleep(2)
            if os.path.exists(local_path):
                cur_size = os.path.getsize(local_path)
                if cur_size > TELEGRAM_BOT_MAX_UPLOAD_BYTES:
                    proc.kill()
                    raise RuntimeError(
                        f"Download exceeded Telegram's "
                        f"`{human_size(TELEGRAM_BOT_MAX_UPLOAD_BYTES)}` bot upload limit."
                    )
                await progress_bar(
                    cur_size,
                    expected_total,
                    status_msg,
                    "⬇️ **Downloading (curl)...**",
                    last_time,
                )
    except asyncio.CancelledError:
        try:
            proc.kill()
        except Exception:
            pass
        raise

    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        err_msg = (stderr or b"").decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"curl download failed (code {proc.returncode}): {err_msg or 'unknown error'}")

    if not os.path.exists(local_path) or os.path.getsize(local_path) <= 0:
        raise RuntimeError("curl download produced an empty file")

    return local_path, out_name


async def _download_url_to_file(
    url,
    work_dir,
    requested_name,
    status_msg,
    last_time,
    custom_headers=None
):
    """Download a remote HTTP(S) video with browser headers, Referer fallback, Range resume, and curl fallback."""
    clean_url = clean_mirror_url(url)
    if not clean_url:
        raise ValueError(f"Invalid video URL: {url}")

    parsed = urlsplit(clean_url)
    origin_referer = f"{parsed.scheme}://{parsed.netloc}/"
    user_headers = dict(custom_headers or {})
    explicit_ref = None
    for k in list(user_headers.keys()):
        if k.lower() == "referer":
            explicit_ref = user_headers.pop(k)

    # Build ordered Referer candidates to try on 403 hotlink protection
    referer_candidates = []
    for cand in (explicit_ref, MIRROR_DEFAULT_REFERER or None, origin_referer, None):
        if cand not in referer_candidates:
            referer_candidates.append(cand)

    base_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Connection": "keep-alive",
    }
    base_headers.update(user_headers)

    timeout = aiohttp.ClientTimeout(
        total=3600,
        connect=30,
        sock_connect=30,
        sock_read=90,
    )
    connector = aiohttp.TCPConnector(limit=8, ttl_dns_cache=300)

    resolved_name = requested_name
    local_path = None
    downloaded = 0
    total_size = 0
    last_error = None
    ref_idx = 0
    saw_403 = False

    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        for attempt in range(1, HTTP_DOWNLOAD_MAX_RETRIES + len(referer_candidates) + 1):
            active_referer = referer_candidates[min(ref_idx, len(referer_candidates) - 1)]
            req_headers = dict(base_headers)
            if active_referer:
                req_headers["Referer"] = active_referer
            if downloaded > 0:
                req_headers["Range"] = f"bytes={downloaded}-"

            try:
                async with session.get(
                    clean_url,
                    headers=req_headers,
                    allow_redirects=True,
                ) as resp:
                    if resp.status == 416 and total_size > 0 and downloaded >= total_size:
                        return local_path, resolved_name

                    if resp.status == 403:
                        saw_403 = True
                        if ref_idx + 1 < len(referer_candidates):
                            ref_idx += 1
                            continue
                        break

                    if resp.status not in (200, 206):
                        if resp.status in (429, 500, 502, 503, 504) and attempt < HTTP_DOWNLOAD_MAX_RETRIES:
                            await asyncio.sleep(min(15, attempt * 3))
                            continue
                        raise RuntimeError(f"Remote server returned HTTP {resp.status}")

                    content_type = (resp.headers.get("Content-Type") or "").lower().split(";", 1)[0].strip()
                    if (
                        content_type.startswith("text/")
                        or content_type.startswith("image/")
                        or content_type in ("application/pdf", "application/json", "application/xhtml+xml")
                    ):
                        raise RuntimeError(
                            f"URL returned `{content_type}` instead of a video file "
                            "(link may be expired, need login/cookies, or be behind a bot challenge)."
                        )

                    if not resolved_name:
                        resolved_name = infer_filename_from_url(
                            str(resp.url),
                            content_disposition=resp.headers.get("Content-Disposition"),
                            content_type=content_type,
                        )
                    else:
                        resolved_name = ensure_video_extension(
                            resolved_name,
                            fallback_url=str(resp.url),
                            content_type=content_type,
                        )

                    if not local_path:
                        local_path = os.path.join(work_dir, resolved_name)

                    # Determine full file size & open mode
                    if resp.status == 206:
                        cr = resp.headers.get("Content-Range") or ""
                        if "/" in cr:
                            total_str = cr.rsplit("/", 1)[1].strip()
                            if total_str.isdigit():
                                total_size = int(total_str)
                        mode = "ab"
                    else:
                        # Server sent full body (200); reset any partial download
                        downloaded = 0
                        cl = (resp.headers.get("Content-Length") or "").strip()
                        total_size = int(cl) if cl.isdigit() else 0
                        mode = "wb"

                    if total_size > TELEGRAM_BOT_MAX_UPLOAD_BYTES:
                        raise RuntimeError(
                            f"File is `{human_size(total_size)}`, which exceeds Telegram's "
                            f"`{human_size(TELEGRAM_BOT_MAX_UPLOAD_BYTES)}` bot upload limit."
                        )

                    async with aiofiles.open(local_path, mode) as f:
                        async for chunk in resp.content.iter_chunked(HTTP_DOWNLOAD_CHUNK_BYTES):
                            if not chunk:
                                continue
                            await f.write(chunk)
                            downloaded += len(chunk)

                            if downloaded > TELEGRAM_BOT_MAX_UPLOAD_BYTES:
                                raise RuntimeError(
                                    f"Download exceeded Telegram's "
                                    f"`{human_size(TELEGRAM_BOT_MAX_UPLOAD_BYTES)}` bot upload limit."
                                )

                            await progress_bar(
                                downloaded,
                                total_size,
                                status_msg,
                                "⬇️ **Downloading...**",
                                last_time,
                            )

                    if total_size > 0 and downloaded < total_size:
                        raise aiohttp.ClientPayloadError(
                            f"Incomplete download ({downloaded}/{total_size} bytes)"
                        )

                    return local_path, resolved_name

            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < HTTP_DOWNLOAD_MAX_RETRIES:
                    backoff = min(15, attempt * 3)
                    try:
                        await status_msg.edit(
                            f"⚠️ **Connection interrupted ({attempt}/{HTTP_DOWNLOAD_MAX_RETRIES})**\n"
                            f"Resuming in `{backoff}s`... (`{human_size(downloaded)}` saved)"
                        )
                    except Exception:
                        pass
                    await asyncio.sleep(backoff)
                    continue
                break

    # Automatic curl fallback when aiohttp is blocked (403/WAF/TLS) or fails
    if saw_403 or last_error is not None:
        curl_headers = dict(base_headers)
        if explicit_ref:
            curl_headers["Referer"] = explicit_ref
        elif MIRROR_DEFAULT_REFERER:
            curl_headers["Referer"] = MIRROR_DEFAULT_REFERER
        else:
            curl_headers["Referer"] = origin_referer

        try:
            await status_msg.edit("🔄 **Retrying download with curl engine...**")
        except Exception:
            pass

        try:
            return await _download_with_curl(
                clean_url=clean_url,
                work_dir=work_dir,
                resolved_name=resolved_name,
                headers=curl_headers,
                status_msg=status_msg,
                last_time=last_time,
                expected_total=total_size,
            )
        except Exception as curl_exc:
            if saw_403:
                raise RuntimeError(
                    "Remote server returned HTTP 403 (hotlink/Referer protection). "
                    "Try passing the source site with `ref=https://example.com/` "
                    f"or pasting the curl command. ({curl_exc})"
                ) from curl_exc
            raise RuntimeError(f"Download failed after aiohttp + curl fallback: {curl_exc}") from curl_exc

    raise RuntimeError(f"Download failed: {last_error}")


async def process_task(
    event,
    source,
    name,
    thumb_path,
    cleanup_batch_thumb=False,
    custom_headers=None
):
    work_dir = tempfile.mkdtemp(prefix="memo_mirror_")
    display_name = sanitize_filename(name) if name else None

    if display_name and not is_video_filename(display_name):
        shutil.rmtree(work_dir, ignore_errors=True)
        await event.reply(
            f"❌ Rejected `{display_name}`\n\n"
            "Only supported video formats can be mirrored."
        )
        return False

    label = display_name or (infer_filename_from_url(source) if isinstance(source, str) else "video.mp4")
    status_msg = await event.reply(f"⏳ **Initializing:** `{label}`...")

    last_time = [0]
    current_thumb = thumb_path
    local_file_path = None

    try:
        # ----------------------------------------------------
        # URL SOURCE
        # ----------------------------------------------------
        if isinstance(source, str):
            await status_msg.edit(f"🚀 **Downloading video URL:** `{label}`")
            local_file_path, display_name = await _download_url_to_file(
                url=source,
                work_dir=work_dir,
                requested_name=display_name,
                status_msg=status_msg,
                last_time=last_time,
                custom_headers=custom_headers,
            )

            if not local_file_path or not os.path.exists(local_file_path):
                await status_msg.edit("❌ Download produced no file.")
                return False

            if os.path.getsize(local_file_path) <= 0:
                await status_msg.edit("❌ Downloaded file is empty.")
                return False

        # ----------------------------------------------------
        # TELEGRAM SOURCE
        # ----------------------------------------------------
        else:
            if not is_video_message(source):
                await status_msg.edit("❌ Telegram source is not a supported video.")
                return False

            if not display_name:
                display_name = sanitize_filename(get_message_filename_or_fallback(source))
            local_file_path = os.path.join(work_dir, display_name)

            await status_msg.edit(f"📥 **Downloading from Telegram:** `{display_name}`")

            async def dl_callback(current, total):
                await progress_bar(
                    current,
                    total,
                    status_msg,
                    "📥 **Downloading...**",
                    last_time,
                )

            success = await smart_download(
                bot,
                source,
                local_file_path,
                dl_callback,
            )

            if not success:
                await status_msg.edit("❌ Telegram video download failed.")
                return False

        # ----------------------------------------------------
        # PROBE VIDEO METADATA & GENERATE THUMBNAIL
        # ----------------------------------------------------
        duration, width, height = await probe_video_metadata(local_file_path)

        if not current_thumb:
            generated_thumb = os.path.join(work_dir, "thumb.jpg")
            seek_time = "00:00:05" if (duration == 0 or duration > 6) else "00:00:01"
            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                seek_time,
                "-i",
                local_file_path,
                "-frames:v",
                "1",
                "-y",
                generated_thumb,
            ]

            try:
                process = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(process.wait(), timeout=30)
                except asyncio.TimeoutError:
                    try:
                        process.kill()
                    except Exception:
                        pass
            except Exception:
                pass

            if os.path.exists(generated_thumb) and os.path.getsize(generated_thumb) > 0:
                current_thumb = generated_thumb

        # ----------------------------------------------------
        # UPLOAD TO PRIVATE VAULT
        # ----------------------------------------------------
        await status_msg.edit(f"⚡ **Uploading to Vault:** `{display_name}`")

        last_time = [0]

        async def up_callback(current, total):
            await progress_bar(
                current,
                total,
                status_msg,
                "☁️ **Uploading to Vault...**",
                last_time,
            )

        attributes = [types.DocumentAttributeFilename(file_name=display_name)]
        if duration > 0 or (width > 0 and height > 0):
            attributes.append(
                types.DocumentAttributeVideo(
                    duration=duration,
                    w=width,
                    h=height,
                    supports_streaming=True,
                )
            )

        vault_msg = None
        for up_attempt in range(1, 4):
            try:
                vault_msg = await bot.send_file(
                    DB_CHANNEL_ID,
                    file=local_file_path,
                    caption=f"🔒 {display_name}",
                    thumb=current_thumb,
                    supports_streaming=True,
                    attributes=attributes,
                    part_size_kb=512,
                    progress_callback=up_callback,
                )
                break
            except FloodWaitError as fw:
                wait_s = int(getattr(fw, "seconds", 10)) + 2
                try:
                    await status_msg.edit(f"⏳ **Telegram rate limit — retrying upload in `{wait_s}s`...**")
                except Exception:
                    pass
                await asyncio.sleep(wait_s)
            except Exception as e:
                if up_attempt >= 3:
                    await status_msg.edit(f"❌ Vault upload failed:\n`{e}`")
                    return False
                await asyncio.sleep(up_attempt * 3)

        if not vault_msg or not is_video_message(vault_msg):
            if vault_msg:
                try:
                    await vault_msg.delete()
                except Exception:
                    pass
            await status_msg.edit("❌ Uploaded item was not recognized as a video.")
            return False

        add_vault_item(vault_msg.id, display_name)

        # ----------------------------------------------------
        # FINAL
        # ----------------------------------------------------
        file_size_str = human_size(os.path.getsize(local_file_path))
        stream_url = f"{BASE_URL}/stream/{vault_msg.id}" if BASE_URL else "N/A"

        final_msg = (
            "✅ **Mirror Complete!**\n\n"
            f"📂 **Vault ID:** `{vault_msg.id}`\n"
            f"🎬 **File:** `{display_name}`\n"
            f"📦 **Size:** `{file_size_str}`\n"
            f"🌐 **Stream:** {stream_url}\n"
            "\n👇 Reply with Photo + `/post` to publish."
        )

        await status_msg.edit(final_msg)
        return True

    except Exception as e:
        try:
            await status_msg.edit(f"❌ Error:\n`{e}`")
        except Exception:
            pass
        return False

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        if cleanup_batch_thumb and thumb_path and os.path.exists(thumb_path):
            try:
                os.remove(thumb_path)
            except Exception:
                pass


# ============================================================
# QUEUE WORKER
# ============================================================
async def worker(worker_id=1):

    print(f"👷 Queue Worker {worker_id} Started")

    while True:

        task_data = await WORK_QUEUE.get()

        custom_headers = None
        if len(task_data) == 6:
            event, source, name, thumb_path, cleanup_batch_thumb, custom_headers = task_data
        elif len(task_data) == 5:
            event, source, name, thumb_path, cleanup_batch_thumb = task_data
        else:
            event, source, name, thumb_path = task_data
            cleanup_batch_thumb = False

        try:
            await process_task(
                event,
                source,
                name,
                thumb_path,
                cleanup_batch_thumb=cleanup_batch_thumb,
                custom_headers=custom_headers,
            )

        except Exception as e:
            print(f"Worker {worker_id} failed: {e}")
            try:
                await event.reply(f"❌ Task failed:\n`{e}`")
            except Exception:
                pass

        finally:
            WORK_QUEUE.task_done()
            await asyncio.sleep(2)


# ============================================================
# MIRROR COMMAND
# ============================================================
@bot.on(
    events.NewMessage(
        pattern=r"^/mirror"
    )
)
async def handler(event):

    sender = await event.get_sender()

    if not AUTH_USERS or not sender or sender.id not in AUTH_USERS:
        return

    reply = await event.get_reply_message()

    batch_thumb = (
        await event.download_media()
        if event.photo
        else (
            await reply.download_media()
            if reply and reply.photo
            else None
        )
    )

    raw_text = getattr(event, "raw_text", None) or event.text or ""
    tasks = []
    custom_headers = {}

    # --------------------------------------------------------
    # Reply to Telegram video
    # --------------------------------------------------------
    if reply and is_video_message(reply):

        parts = raw_text.split(None, 1)
        requested_name = (
            parts[1].strip()
            if len(parts) > 1
            else get_message_filename_or_fallback(reply)
        )
        requested_name = sanitize_filename(requested_name)

        if not is_video_filename(requested_name):
            original_name = get_message_filename_or_fallback(reply)
            orig_ext = get_extension(original_name)
            if orig_ext in VIDEO_EXTENSIONS:
                requested_name = sanitize_filename(f"{requested_name}{orig_ext}")
            elif is_video_filename(original_name):
                requested_name = original_name

        if not is_video_filename(requested_name):
            if batch_thumb and os.path.exists(batch_thumb):
                try:
                    os.remove(batch_thumb)
                except Exception:
                    pass
            return await event.reply(
                "❌ Please provide a valid video filename.\n\n"
                "Example:\n"
                "`/mirror Movie.mkv`"
            )

        tasks.append((reply, requested_name))

    # --------------------------------------------------------
    # URLs (supports single URL, URL + name, ref=..., or pasted curl command)
    # --------------------------------------------------------
    else:
        entity_urls = []
        for ent in (getattr(event.message, "entities", None) or []):
            if isinstance(ent, types.MessageEntityTextUrl) and getattr(ent, "url", None):
                entity_urls.append(ent.url)

        tasks, custom_headers = parse_mirror_command(raw_text, entity_urls=entity_urls)

    if not tasks:
        if batch_thumb and os.path.exists(batch_thumb):
            try:
                os.remove(batch_thumb)
            except Exception:
                pass
        return await event.reply(
            "❌ No valid video URLs found.\n\n"
            "Usage:\n"
            "`/mirror https://example.com/movie.mp4`\n"
            "`/mirror https://example.com/movie.mp4 MyMovie.mp4`\n"
            "`/mirror https://example.com/movie.mp4 MyMovie.mp4 ref=https://site.com/`\n"
            "Or paste a `curl` command after `/mirror`!\n\n"
            "Or reply to a Telegram video:\n"
            "`/mirror Movie.mkv`\n\n"
            "Supported:\n"
            "MP4 • MKV • AVI • MOV • WEBM • "
            "M4V • TS • MPEG • MPG • 3GP • "
            "FLV • WMV • OGV"
        )

    position = WORK_QUEUE.qsize() + 1

    await event.reply(
        f"📥 **Added to Queue**\n"
        f"🎬 Videos: `{len(tasks)}`\n"
        f"📍 Position: `{position}`"
    )

    last_idx = len(tasks) - 1
    for idx, (source, name) in enumerate(tasks):
        await WORK_QUEUE.put(
            (
                event,
                source,
                name,
                batch_thumb,
                idx == last_idx,
                custom_headers,
            )
        )


# ============================================================
# WEB STREAMING
# ============================================================
async def stream_handler(
    request
):

    async with STREAM_SEMAPHORE:

        try:

            msg_id = int(
                request.match_info[
                    "msg_id"
                ]
            )

            message = await bot.get_messages(
                DB_CHANNEL_ID,
                ids=msg_id
            )

            if (
                not message
                or not message.file
                or not is_video_message(message)
            ):

                return web.Response(
                    status=404,
                    text="Video not found"
                )

            file_name = (
                get_message_filename(
                    message
                )
                or
                "video.mp4"
            )

            file_name = sanitize_filename(
                file_name
            )

            file_size = (
                getattr(
                    message.document,
                    "size",
                    None
                )
            )

            if not file_size:

                return web.Response(
                    status=404,
                    text="Video size unavailable"
                )

            mime_type = (
                getattr(
                    message.document,
                    "mime_type",
                    None
                )
                or
                mimetypes.guess_type(
                    file_name
                )[0]
                or
                "video/mp4"
            )

            range_header = (
                request.headers.get(
                    "Range"
                )
            )

            start = 0
            end = file_size - 1

            if range_header:

                match = re.match(
                    r"bytes=(\d*)-(\d*)",
                    range_header
                )

                if not match:

                    return web.Response(
                        status=416
                    )

                start_raw = (
                    match.group(1)
                )

                end_raw = (
                    match.group(2)
                )

                if (
                    not start_raw
                    and not end_raw
                ):

                    return web.Response(
                        status=416
                    )

                # bytes=-500000
                if not start_raw:

                    suffix_length = int(
                        end_raw
                    )

                    if suffix_length <= 0:

                        return web.Response(
                            status=416
                        )

                    start = max(
                        file_size
                        - suffix_length,
                        0
                    )

                else:

                    start = int(
                        start_raw
                    )

                    if end_raw:

                        end = min(
                            int(end_raw),
                            file_size - 1
                        )

            if start >= file_size:

                response = web.Response(
                    status=416
                )

                response.headers[
                    "Content-Range"
                ] = (
                    f"bytes */{file_size}"
                )

                return response

            end = min(
                end,
                file_size - 1
            )

            if end < start:

                response = web.Response(
                    status=416
                )

                response.headers[
                    "Content-Range"
                ] = (
                    f"bytes */{file_size}"
                )

                return response

            content_length = (
                end
                - start
                + 1
            )

            status_code = (
                206
                if range_header
                else 200
            )

            response = web.StreamResponse(
                status=status_code
            )

            response.headers[
                "Content-Type"
            ] = mime_type

            response.headers[
                "Accept-Ranges"
            ] = "bytes"

            response.headers[
                "Content-Length"
            ] = str(
                content_length
            )

            if range_header:

                response.headers[
                    "Content-Range"
                ] = (
                    f"bytes {start}-{end}/"
                    f"{file_size}"
                )

            response.headers[
                "Content-Disposition"
            ] = (
                'inline; filename="'
                f'{file_name}"'
            )

            response.headers[
                "Cache-Control"
            ] = (
                "public, max-age=3600"
            )

            await response.prepare(
                request
            )

            # HEAD requests should return
            # headers but no body.
            if request.method == "HEAD":

                await response.write_eof()

                return response

            # Align Telegram download offset
            # to the 1MB boundary.
            offset_limit = (
                STREAM_CHUNK_SIZE
            )

            chunk_start = (
                start
                - (
                    start
                    % offset_limit
                )
            )

            remaining = (
                content_length
            )

            async for chunk in bot.iter_download(
                message.media,
                offset=chunk_start,
                request_size=offset_limit
            ):

                if chunk_start < start:

                    slice_start = (
                        start
                        - chunk_start
                    )

                    chunk = chunk[
                        slice_start:
                    ]

                    chunk_start = start

                if len(chunk) > remaining:

                    chunk = chunk[
                        :remaining
                    ]

                if not chunk:
                    break

                await response.write(
                    chunk
                )

                remaining -= len(
                    chunk
                )

                chunk_start += len(
                    chunk
                )

                if remaining <= 0:
                    break

            await response.write_eof()

            return response

        except asyncio.CancelledError:

            raise

        except Exception as e:

            print(
                f"Streaming error: {e}"
            )

            return web.Response(
                status=500,
                text="Streaming error"
            )


# ============================================================
# WEB ROOT
# ============================================================
async def root_handler(
    request
):

    return web.Response(
        text=(
            "🚀 MaxCinema Bot is Running\n"
            "🎬 Video Streaming Service"
        )
    )


# ============================================================
# WEB HEALTH
# ============================================================
async def web_health_handler(
    request
):

    return web.json_response(
        {
            "status": "ok",
            "service": "MaxCinema",
            "database": (
                "postgresql"
                if USE_POSTGRES
                else "sqlite"
            ),
            "videos": get_vault_count(),
            "queue": WORK_QUEUE.qsize(),
        }
    )


# ============================================================
# WEB SERVER
# ============================================================
async def start_web_server():

    app = web.Application(
        client_max_size=1024 ** 4
    )

    app.add_routes(
        [
            web.get(
                "/",
                root_handler
            ),
            web.get(
                "/health",
                web_health_handler
            ),
            web.get(
                "/stream/{msg_id}",
                stream_handler,
                allow_head=False
            ),
            web.head(
                "/stream/{msg_id}",
                stream_handler
            )
        ]
    )

    runner = web.AppRunner(
        app,
        access_log=None
    )

    await runner.setup()

    port = int(
        os.environ.get(
            "PORT",
            "10000"
        )
    )

    site = web.TCPSite(
        runner,
        "0.0.0.0",
        port
    )

    await site.start()

    print(
        f"✅ Web Server Started "
        f"on Port {port}"
    )


# ============================================================
# STARTUP
# ============================================================
async def startup_tasks():

    await sync_database_from_tg()

    asyncio.create_task(
        start_web_server()
    )

    for i in range(
        QUEUE_WORKERS
    ):

        asyncio.create_task(
            worker(
                i + 1
            )
        )


# ============================================================
# MAIN
# ============================================================
if __name__ == "__main__":

    print(
        "=========================================="
    )

    print(
        "🎬 MAXCINEMA VIDEO BOT"
    )

    print(
        "=========================================="
    )

    print(
        f"🔒 Private Vault: "
        f"{DB_CHANNEL_ID}"
    )

    print(
        f"📦 Public Migration Source: "
        f"{PUBLIC_DB_CHANNEL_ID}"
    )

    print(
        f"🐘 PostgreSQL: "
        f"{USE_POSTGRES}"
    )

    print(
        f"👷 Queue Workers: "
        f"{QUEUE_WORKERS}"
    )

    print(
        f"🌐 Stream Concurrency: "
        f"{STREAM_CONCURRENCY}"
    )

    print(
        "🎬 Video-only mode: ENABLED"
    )

    print(
        "=========================================="
    )

    bot.start(
        bot_token=BOT_TOKEN
    )

    bot.loop.run_until_complete(
        startup_tasks()
    )

    bot.run_until_disconnected()
