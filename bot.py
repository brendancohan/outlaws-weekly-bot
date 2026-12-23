import os
import io
import re
import csv
import time
import asyncio
from typing import Optional, List, Dict, Tuple, Literal
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta
import traceback
import discord
from discord import app_commands
from discord.ext import commands, tasks
import aiosqlite

# Optional .env loading (useful on Discloud if env vars are stored in a .env file)
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass


# =========================
# Configuration (ENV VARS)
# =========================
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "submissions.db").strip()

raw_prefixes = os.getenv("PLAYER_ROLE_PREFIXES") or os.getenv("PLAYER_ROLE_PREFIX") or "Vanguard-B"
PLAYER_ROLE_PREFIXES = [
    p.strip() for p in raw_prefixes.split(",")
    if p.strip()
]

OFFICER_ROLE_NAME = os.getenv("OFFICER_ROLE_NAME", "Outlaws Managers").strip()

TZ = ZoneInfo(os.getenv("TIMEZONE", "America/New_York").strip())

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DEFAULT_REMINDER_SLOTS = {
    "first": (3, 9, 0),    # Thursday 09:00 (Channel ping + DM)
    "last": (3, 20, 0),    # Thursday 20:00 (Channel ping + DM)
    "shame": (4, 9, 0),    # Friday 09:00 (Channel ping only, no DM)
}
REMINDER_CATCHUP_MINUTES = 15

# Boss constraints
MIN_BOSS_LEVEL = 18
MAX_BOSS_LEVEL = 30
MIN_HITS = 1
MAX_HITS = 12
MIN_DAMAGE_MILLIONS = 2.0
MAX_DAMAGE_MILLIONS = 99999.9
MIN_WAR_POWER_MILLIONS = 1.0
MAX_WAR_POWER_MILLIONS = 1000.0


# Stats constraints
MAX_LEADERSHIP = 5000
MAX_BACKUP_MINIONS = 5000


# =========================
# Discord Intents
# =========================
intents = discord.Intents.default()
intents.message_content = False
intents.members = True  # required for role-based expected submitter lists
bot = commands.Bot(command_prefix="!", intents=intents)


# =========================
# Helpers
# =========================
def now_ts() -> int:
    return int(time.time())


def game_week_start_date(dt: datetime) -> datetime:
    """Saturday 00:00 (America/Chicago) that starts the current game week."""
    dt = dt.astimezone(TZ)
    days_since_saturday = (dt.weekday() - 5) % 7  # Sat=5
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days_since_saturday)
    return start


def week_id_now() -> str:
    """Game week id: YYYY-MM-DD (Saturday start date)."""
    start = game_week_start_date(datetime.now(TZ))
    return start.date().isoformat()


def week_range_text(week_id: str) -> str:
    """Sat YYYY-MM-DD → Fri YYYY-MM-DD"""
    try:
        start = datetime.fromisoformat(week_id).replace(tzinfo=TZ)
        end = (start + timedelta(days=6)).date().isoformat()
        return f"Sat {start.date().isoformat()} → Fri {end}"
    except Exception:
        return "Sat → Fri"


_WEEKDAY_ALIASES = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}


def parse_weekday(text: str) -> int:
    key = str(text).strip().lower()
    if key in _WEEKDAY_ALIASES:
        return _WEEKDAY_ALIASES[key]
    raise ValueError("Day must be a weekday name or abbreviation (e.g. Thursday, Thu, Friday, Fri).")


def parse_time_hm(text: str) -> Tuple[int, int]:
    raw = str(text).strip().lower()
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", raw)
    if not m:
        m4 = re.fullmatch(r"(\d{2})(\d{2})", raw)
        if not m4:
            raise ValueError("Time must be like 09:00, 20:00, 0900, 8:00 PM, or 8pm.")
        hour, minute = int(m4.group(1)), int(m4.group(2))
        ampm = None
    else:
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        ampm = m.group(3)

    if ampm:
        if not (1 <= hour <= 12):
            raise ValueError("12-hour time must have an hour between 1 and 12.")
        if ampm == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("Time must be between 00:00 and 23:59.")
    return hour, minute


def format_schedule(weekday: int, hour: int, minute: int) -> str:
    day = DAY_NAMES[weekday]
    dt = datetime(2026, 1, 1, hour, minute, tzinfo=TZ)
    ampm = dt.strftime("%I:%M %p").lstrip("0")
    return f"{day} at {ampm} ({hour:02d}:{minute:02d})"


def scheduled_dt_for_week(week_id: str, weekday: int, hour: int, minute: int) -> datetime:
    start = datetime.fromisoformat(week_id).replace(tzinfo=TZ, hour=0, minute=0, second=0, microsecond=0)
    offset_days = (weekday - 5) % 7
    target_date = (start + timedelta(days=offset_days)).date()
    return datetime(target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=TZ)


def parse_int(name: str, s: str) -> int:
    try:
        return int(str(s).strip())
    except Exception:
        raise ValueError(f"{name} must be a whole number.")


def parse_float(name: str, s: str) -> float:
    try:
        return float(str(s).strip())
    except Exception:
        raise ValueError(f"{name} must be a number (decimals allowed).")


def parse_millions_with_suffix(name: str, s: str) -> float:
    """
    Accepts:
      - "534"   -> 534.0 (millions)
      - "534m"  -> 534.0 (millions)
      - "1.234b"-> 1234.0 (millions)
      - commas/spaces are ignored: "1,234" -> 1234.0
    """
    raw = str(s).strip().lower().replace(",", "")
    mult = 1.0

    if raw.endswith("b"):
        mult = 1000.0
        raw = raw[:-1].strip()
    elif raw.endswith("m"):
        mult = 1.0
        raw = raw[:-1].strip()

    try:
        return float(raw) * mult
    except Exception:
        raise ValueError(f"{name} must be like 24.5, 534, 534m, or 1.234b.")

def validate_boss(level: int) -> None:
    if not (MIN_BOSS_LEVEL <= level <= MAX_BOSS_LEVEL):
        raise ValueError(f"Boss level must be between {MIN_BOSS_LEVEL} and {MAX_BOSS_LEVEL}.")


def validate_hits(hits: int) -> None:
    if not (MIN_HITS <= hits <= MAX_HITS):
        raise ValueError(f"Hits must be between {MIN_HITS} and {MAX_HITS}.")


def validate_casualties(casualties: int) -> None:
    if casualties < 0:
        raise ValueError("Casualties must be 0 or higher.")


def validate_damage_millions(dmg: float) -> None:
    if not (MIN_DAMAGE_MILLIONS <= dmg <= MAX_DAMAGE_MILLIONS):
        raise ValueError(f"Damage (in millions) must be between {MIN_DAMAGE_MILLIONS:g} and {MAX_DAMAGE_MILLIONS:g}.")

def validate_war_power_millions(x: float) -> None:
    if not (MIN_WAR_POWER_MILLIONS <= x <= MAX_WAR_POWER_MILLIONS):
        raise ValueError(
            f"Species War Power must be between {MIN_WAR_POWER_MILLIONS:g} and {MAX_WAR_POWER_MILLIONS:g} million."
        )

def validate_leadership(x: int) -> None:
    if not (0 <= x <= MAX_LEADERSHIP):
        raise ValueError(f"Leadership must be between 0 and {MAX_LEADERSHIP}.")


def validate_backup_minions(x: int) -> None:
    if not (0 <= x <= MAX_BACKUP_MINIONS):
        raise ValueError(f"Backup minions must be between 0 and {MAX_BACKUP_MINIONS}.")


def is_officer(interaction: discord.Interaction) -> bool:
    """ONLY allow users who have the configured officer role name."""
    if interaction.guild is None:
        return False
    member = interaction.guild.get_member(interaction.user.id)
    if member is None:
        return False
    return any(r.name == OFFICER_ROLE_NAME for r in member.roles)



def user_label(guild: Optional[discord.Guild], user_id: int) -> str:
    """
    Friendly display for reports: **DisplayName** (<@id>).
    Falls back to mention only if the member isn't cached.
    """
    if guild is None:
        return f"<@{user_id}>"
    m = guild.get_member(user_id)
    if m is None:
        return f"<@{user_id}>"
    # Escape markdown a bit (basic) by replacing asterisks
    name = (m.display_name or m.name).replace("*", "")
    return f"**{name}** (<@{user_id}>)"


async def get_stats_original(guild_id: int, week: str, user_id: int) -> Optional[tuple]:
    """
    First recorded /swstats submission for the week.
    Returns: (war_power, leadership, backup_minions, submitted_ts)
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT war_power, leadership, backup_minions, submitted_ts
            FROM weekly_stats_history
            WHERE guild_id=? AND week_id=? AND user_id=?
            ORDER BY submitted_ts ASC
            LIMIT 1
            """,
            (guild_id, week, user_id),
        ) as cur:
            return await cur.fetchone()

# =========================
# Database
# =========================
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS weekly_stats (
  guild_id INTEGER NOT NULL,
  week_id TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  war_power REAL NOT NULL,
  leadership INTEGER NOT NULL,
  backup_minions INTEGER NOT NULL,
  updated_ts INTEGER NOT NULL,
  PRIMARY KEY (guild_id, week_id, user_id)
);

CREATE TABLE IF NOT EXISTS weekly_stats_history (
  guild_id INTEGER NOT NULL,
  week_id TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  war_power REAL NOT NULL,
  leadership INTEGER NOT NULL,
  backup_minions INTEGER NOT NULL,
  submitted_ts INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stats_hist_week_user
ON weekly_stats_history (guild_id, week_id, user_id, submitted_ts);


CREATE TABLE IF NOT EXISTS boss_entries (
  guild_id INTEGER NOT NULL,
  week_id TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  slot INTEGER NOT NULL,              -- 1 or 2
  boss_level INTEGER NOT NULL,        -- 20-26
  hits INTEGER NOT NULL,              -- 1-10
  casualties INTEGER NOT NULL,        -- 0+
  damage_millions REAL NOT NULL,      -- decimals allowed
  updated_ts INTEGER NOT NULL,
  PRIMARY KEY (guild_id, week_id, user_id, slot)
);

CREATE INDEX IF NOT EXISTS idx_entries_by_week_boss
ON boss_entries (guild_id, week_id, boss_level);

CREATE INDEX IF NOT EXISTS idx_entries_by_week_user
ON boss_entries (guild_id, week_id, user_id);

CREATE TABLE IF NOT EXISTS reminder_config (
  guild_id INTEGER PRIMARY KEY,
  enabled INTEGER NOT NULL DEFAULT 0,
  channel_id INTEGER,
  kind TEXT NOT NULL DEFAULT 'both',
  role_ids TEXT,
  first_day INTEGER NOT NULL DEFAULT 3,
  first_hour INTEGER NOT NULL DEFAULT 9,
  first_minute INTEGER NOT NULL DEFAULT 0,
  last_day INTEGER NOT NULL DEFAULT 3,
  last_hour INTEGER NOT NULL DEFAULT 20,
  last_minute INTEGER NOT NULL DEFAULT 0,
  shame_day INTEGER NOT NULL DEFAULT 4,
  shame_hour INTEGER NOT NULL DEFAULT 9,
  shame_minute INTEGER NOT NULL DEFAULT 0,
  updated_ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS reminder_runs (
  guild_id INTEGER NOT NULL,
  week_id TEXT NOT NULL,
  slot_key TEXT NOT NULL,
  sent_ts INTEGER NOT NULL,
  PRIMARY KEY (guild_id, week_id, slot_key)
);
"""


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(CREATE_SQL)
        async with db.execute("PRAGMA table_info(reminder_config)") as cur:
            cols = {r[1] for r in await cur.fetchall()}
        if "role_ids" not in cols:
            await db.execute("ALTER TABLE reminder_config ADD COLUMN role_ids TEXT")
        await db.commit()


async def upsert_stats(guild_id: int, week: str, user_id: int, war_power: float, leadership: int, backup_minions: int):
    ts = now_ts()
    async with aiosqlite.connect(DB_PATH) as db:
        # Record every submission for "original vs current" comparisons
        await db.execute(
            """
            INSERT INTO weekly_stats_history (guild_id, week_id, user_id, war_power, leadership, backup_minions, submitted_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (guild_id, week, user_id, war_power, leadership, backup_minions, ts),
        )

        await db.execute(
            """
            INSERT INTO weekly_stats (guild_id, week_id, user_id, war_power, leadership, backup_minions, updated_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, week_id, user_id)
            DO UPDATE SET war_power=excluded.war_power,
                          leadership=excluded.leadership,
                          backup_minions=excluded.backup_minions,
                          updated_ts=excluded.updated_ts
            """,
            (guild_id, week, user_id, war_power, leadership, backup_minions, ts),
        )
        await db.commit()


async def upsert_boss_entry(
    guild_id: int,
    week: str,
    user_id: int,
    slot: int,
    boss_level: int,
    hits: int,
    casualties: int,
    damage_millions: float,
):
    ts = now_ts()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO boss_entries (guild_id, week_id, user_id, slot, boss_level, hits, casualties, damage_millions, updated_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, week_id, user_id, slot)
            DO UPDATE SET boss_level=excluded.boss_level,
                          hits=excluded.hits,
                          casualties=excluded.casualties,
                          damage_millions=excluded.damage_millions,
                          updated_ts=excluded.updated_ts
            """,
            (guild_id, week, user_id, slot, boss_level, hits, casualties, damage_millions, ts),
        )
        await db.commit()


async def get_user_stats(guild_id: int, week: str, user_id: int) -> Optional[tuple]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT war_power, leadership, backup_minions FROM weekly_stats WHERE guild_id=? AND week_id=? AND user_id=?",
            (guild_id, week, user_id),
        ) as cur:
            return await cur.fetchone()


async def get_user_bosses(guild_id: int, week: str, user_id: int) -> List[tuple]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT slot, boss_level, hits, casualties, damage_millions
            FROM boss_entries
            WHERE guild_id=? AND week_id=? AND user_id=?
            ORDER BY slot ASC
            """,
            (guild_id, week, user_id),
        ) as cur:
            return await cur.fetchall()


async def clear_user_stats(guild_id: int, week: str, user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM weekly_stats WHERE guild_id=? AND week_id=? AND user_id=?", (guild_id, week, user_id))
        await db.commit()


async def clear_user_bosses(guild_id: int, week: str, user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM boss_entries WHERE guild_id=? AND week_id=? AND user_id=?", (guild_id, week, user_id))
        await db.commit()


async def get_week_boss_entries(guild_id: int, week: str) -> List[tuple]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT user_id, slot, boss_level, hits, casualties, damage_millions
            FROM boss_entries
            WHERE guild_id=? AND week_id=?
            ORDER BY boss_level ASC, user_id ASC, slot ASC
            """,
            (guild_id, week),
        ) as cur:
            return await cur.fetchall()


async def get_week_stats_rows(guild_id: int, week: str) -> List[tuple]:
    """
    Returns: (user_id, war_power, leadership, backup_minions, updated_ts)
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT user_id, war_power, leadership, backup_minions, updated_ts
            FROM weekly_stats
            WHERE guild_id=? AND week_id=?
            """,
            (guild_id, week),
        ) as cur:
            return await cur.fetchall()


async def get_week_stats_submitters(guild_id: int, week: str) -> set[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT DISTINCT user_id FROM weekly_stats WHERE guild_id=? AND week_id=?",
            (guild_id, week),
        ) as cur:
            rows = await cur.fetchall()
    return {r[0] for r in rows}


async def get_week_boss_submitters(guild_id: int, week: str) -> set[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT DISTINCT user_id FROM boss_entries WHERE guild_id=? AND week_id=?",
            (guild_id, week),
        ) as cur:
            rows = await cur.fetchall()
    return {r[0] for r in rows}


async def get_week_boss_totals(guild_id: int, week: str) -> list[tuple]:
    """
    Returns rows: (boss_level, total_hits, total_damage_millions)
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT boss_level, SUM(hits) as total_hits, SUM(damage_millions) as total_damage
            FROM boss_entries
            WHERE guild_id=? AND week_id=?
            GROUP BY boss_level
            ORDER BY boss_level ASC
            """,
            (guild_id, week),
        ) as cur:
            return await cur.fetchall()


async def compute_expected_members(
    guild: discord.Guild,
    role_prefixes: list[str],
    role_ids: Optional[List[int]] = None,
) -> set[int]:
    """
    Expected submitters = members who have ANY configured role ID (if set),
    or ANY role whose name starts with one of the prefixes.
    """
    if role_ids:
        matching_roles = [r for rid in role_ids if (r := guild.get_role(rid)) is not None]
        if not matching_roles:
            raise ValueError(
                "None of the configured roster roles exist in this server. Re-select them in /week reminders."
            )
    else:
        prefixes_lower = [p.lower() for p in role_prefixes]
        matching_roles = [
            r for r in guild.roles
            if any(r.name.lower().startswith(p) for p in prefixes_lower)
        ]
        if not matching_roles:
            raise ValueError(f"No roles found matching prefixes: {', '.join(role_prefixes)}")

    expected: set[int] = set()
    async for member in guild.fetch_members(limit=None):
        if member.bot:
            continue
        if any(role in member.roles for role in matching_roles):
            expected.add(member.id)

    return expected


async def get_expected_roster(guild: discord.Guild) -> Tuple[set[int], str]:
    cfg = await get_reminder_config(guild.id)
    role_ids = cfg.get("role_ids") or []
    expected = await compute_expected_members(guild, PLAYER_ROLE_PREFIXES, role_ids=role_ids)
    if role_ids:
        roster_desc = " ".join(f"<@&{rid}>" for rid in role_ids)
    else:
        roster_desc = ", ".join(f"`{p}*`" for p in PLAYER_ROLE_PREFIXES)
    return expected, roster_desc


def _parse_role_ids(raw: Optional[str]) -> List[int]:
    if not raw:
        return []
    return [int(x) for x in str(raw).split(",") if x.strip().isdigit()]


def _format_role_ids(role_ids: List[int]) -> str:
    return ",".join(str(int(rid)) for rid in role_ids)


def default_reminder_config(guild_id: int) -> dict:
    f_day, f_hr, f_min = DEFAULT_REMINDER_SLOTS["first"]
    l_day, l_hr, l_min = DEFAULT_REMINDER_SLOTS["last"]
    s_day, s_hr, s_min = DEFAULT_REMINDER_SLOTS["shame"]
    return {
        "guild_id": guild_id,
        "enabled": False,
        "channel_id": None,
        "kind": "both",
        "role_ids": [],
        "first_day": f_day,
        "first_hour": f_hr,
        "first_minute": f_min,
        "last_day": l_day,
        "last_hour": l_hr,
        "last_minute": l_min,
        "shame_day": s_day,
        "shame_hour": s_hr,
        "shame_minute": s_min,
    }


def _row_to_reminder_config(row: tuple) -> dict:
    return {
        "guild_id": row[0],
        "enabled": bool(row[1]),
        "channel_id": row[2],
        "kind": row[3],
        "role_ids": _parse_role_ids(row[4]),
        "first_day": row[5],
        "first_hour": row[6],
        "first_minute": row[7],
        "last_day": row[8],
        "last_hour": row[9],
        "last_minute": row[10],
        "shame_day": row[11],
        "shame_hour": row[12],
        "shame_minute": row[13],
    }


async def get_reminder_config(guild_id: int) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT guild_id, enabled, channel_id, kind, role_ids,
                   first_day, first_hour, first_minute,
                   last_day, last_hour, last_minute,
                   shame_day, shame_hour, shame_minute
            FROM reminder_config
            WHERE guild_id=?
            """,
            (guild_id,),
        ) as cur:
            row = await cur.fetchone()
    if row is None:
        return default_reminder_config(guild_id)
    return _row_to_reminder_config(row)


async def get_all_enabled_reminder_configs() -> List[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT guild_id, enabled, channel_id, kind, role_ids,
                   first_day, first_hour, first_minute,
                   last_day, last_hour, last_minute,
                   shame_day, shame_hour, shame_minute
            FROM reminder_config
            WHERE enabled=1 AND channel_id IS NOT NULL
            """
        ) as cur:
            rows = await cur.fetchall()
    return [_row_to_reminder_config(r) for r in rows]


async def upsert_reminder_config(cfg: dict) -> None:
    ts = now_ts()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO reminder_config (
                guild_id, enabled, channel_id, kind, role_ids,
                first_day, first_hour, first_minute,
                last_day, last_hour, last_minute,
                shame_day, shame_hour, shame_minute,
                updated_ts
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id)
            DO UPDATE SET enabled=excluded.enabled,
                          channel_id=excluded.channel_id,
                          kind=excluded.kind,
                          role_ids=excluded.role_ids,
                          first_day=excluded.first_day,
                          first_hour=excluded.first_hour,
                          first_minute=excluded.first_minute,
                          last_day=excluded.last_day,
                          last_hour=excluded.last_hour,
                          last_minute=excluded.last_minute,
                          shame_day=excluded.shame_day,
                          shame_hour=excluded.shame_hour,
                          shame_minute=excluded.shame_minute,
                          updated_ts=excluded.updated_ts
            """,
            (
                cfg["guild_id"],
                1 if cfg["enabled"] else 0,
                cfg["channel_id"],
                cfg["kind"],
                _format_role_ids(cfg.get("role_ids") or []),
                cfg["first_day"], cfg["first_hour"], cfg["first_minute"],
                cfg["last_day"], cfg["last_hour"], cfg["last_minute"],
                cfg["shame_day"], cfg["shame_hour"], cfg["shame_minute"],
                ts,
            ),
        )
        await db.commit()


async def has_reminder_run(guild_id: int, week_id: str, slot_key: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM reminder_runs WHERE guild_id=? AND week_id=? AND slot_key=?",
            (guild_id, week_id, slot_key),
        ) as cur:
            return (await cur.fetchone()) is not None


async def mark_reminder_run(guild_id: int, week_id: str, slot_key: str) -> None:
    ts = now_ts()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO reminder_runs (guild_id, week_id, slot_key, sent_ts)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, week_id, slot_key) DO NOTHING
            """,
            (guild_id, week_id, slot_key, ts),
        )
        await db.commit()


async def clear_reminder_run(guild_id: int, week_id: str, slot_key: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM reminder_runs WHERE guild_id=? AND week_id=? AND slot_key=?",
            (guild_id, week_id, slot_key),
        )
        await db.commit()


async def compute_missing_for_kind(
    guild: discord.Guild, week: str, kind: str
) -> Tuple[List[int], set[int], set[int]]:
    expected, _ = await get_expected_roster(guild)
    stats_submitters = await get_week_stats_submitters(guild.id, week)
    boss_submitters = await get_week_boss_submitters(guild.id, week)

    if kind == "stats":
        submitted = expected.intersection(stats_submitters)
    elif kind == "boss":
        submitted = expected.intersection(boss_submitters)
    else:
        submitted = expected.intersection(stats_submitters).intersection(boss_submitters)

    missing = sorted(expected.difference(submitted))
    return missing, stats_submitters, boss_submitters


def _chunk_text_lines(header: str, items: List[str], limit: int = 1900) -> List[str]:
    chunks: List[str] = []
    current = ""
    for item in items:
        prefix = header + "\n" if not chunks else ""
        if len(prefix) + len(current) + len(item) + 1 > limit:
            if current.strip():
                chunks.append((header + "\n" if not chunks else "") + current.strip())
            current = item + " "
        else:
            current += item + " "
    if current.strip():
        chunks.append((header + "\n" if not chunks else "") + current.strip())
    return chunks


async def send_scheduled_reminder(
    guild: discord.Guild, cfg: dict, week: str, slot_key: str
) -> Tuple[int, int, int]:
    """
    Sends channel pings for missing members, and DMs for 'first'/'last' (never for 'shame').
    Returns (missing_count, dm_sent, dm_failed).
    """
    channel_id = cfg.get("channel_id")
    if not channel_id:
        return 0, 0, 0

    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except Exception:
            return 0, 0, 0

    if not isinstance(channel, discord.TextChannel):
        return 0, 0, 0

    kind = cfg.get("kind", "both")
    missing, _stats_sub, _boss_sub = await compute_missing_for_kind(guild, week, kind)
    if not missing:
        return 0, 0, 0

    if kind == "stats":
        prompt = "Please run **/swstats**"
    elif kind == "boss":
        prompt = "Please run **/boss** (up to 2 entries)"
    else:
        prompt = "Please run **/swstats** and **/boss**"

    if slot_key == "first":
        header = (
            f"📣 **Weekly First Reminder — {week}** ({week_range_text(week)})\n"
            f"{prompt} if you haven’t yet.\n\n"
            f"**Missing ({kind}) ({len(missing)}):**"
        )
    elif slot_key == "last":
        header = (
            f"⏰ **Final Weekly Reminder — {week}** ({week_range_text(week)})\n"
            f"{prompt} as soon as possible before the week closes!\n\n"
            f"**Missing ({kind}) ({len(missing)}):**"
        )
    else:
        header = (
            f"🔔 **Wall of Shame — {week}** ({week_range_text(week)})\n"
            f"The following members have still not submitted ({kind}):\n\n"
            f"**Missing ({len(missing)}):**"
        )

    mentions = [f"<@{uid}>" for uid in missing]
    for msg_text in _chunk_text_lines(header, mentions):
        await channel.send(msg_text)

    if slot_key == "shame":
        return len(missing), 0, 0

    dm_sent = 0
    dm_failed = 0
    dm_text = (
        f"👋 Reminder from **{guild.name}** for week **{week}** ({week_range_text(week)}):\n"
        f"You are missing your weekly submission ({kind}). {prompt} in the server."
    )
    for uid in missing:
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except Exception:
                dm_failed += 1
                continue
        try:
            await member.send(dm_text)
            dm_sent += 1
        except (discord.Forbidden, discord.HTTPException):
            dm_failed += 1
        await asyncio.sleep(0.5)

    return len(missing), dm_sent, dm_failed



def parse_boss_entry(boss_text: str, hits_text: str, casualties_text: str, damage_text: str) -> Tuple[int, int, int, float]:
    boss_level = parse_int("Boss level", boss_text)
    validate_boss(boss_level)

    hits = parse_int("Hits", hits_text)
    validate_hits(hits)

    casualties = parse_int("Casualties", casualties_text)
    validate_casualties(casualties)

    damage = parse_millions_with_suffix("Damage", damage_text)
    validate_damage_millions(damage)

    return boss_level, hits, casualties, damage


# =========================
# UI: Modals
# =========================

class StatsModal(discord.ui.Modal, title="Weekly Stats"):
    war_power = discord.ui.TextInput(
        label="Species War Power (millions)",
        placeholder="Example: 24.5 or 24.5M",
        required=True,
        max_length=12,
    )
    leadership = discord.ui.TextInput(
        label="Leadership (0-5000)",
        placeholder="Example: 3200",
        required=True,
        max_length=4,
    )
    backup_minions = discord.ui.TextInput(
        label="Backup Minions (0-5000)",
        placeholder="Example: 1500",
        required=True,
        max_length=4,
    )

    def __init__(self, week: str):
        super().__init__()
        self.week = week

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        try:
            war_power_val = parse_millions_with_suffix("Species war power", self.war_power.value)
            validate_war_power_millions(war_power_val)

            leadership_val = parse_int("Leadership", self.leadership.value)
            validate_leadership(leadership_val)

            backup_val = parse_int("Backup minions", self.backup_minions.value)
            validate_backup_minions(backup_val)

        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        await upsert_stats(interaction.guild.id, self.week, interaction.user.id, war_power_val, leadership_val, backup_val)
        await interaction.response.send_message(
            f"✅ Saved your **stats** for **{self.week}** ({week_range_text(self.week)}).\n"
            f"You reported **{war_power_val:g}M** Species War Power.\n"
            f"Leadership: **{leadership_val}** | Backup Minions: **{backup_val}**.\n"
            f"⚠️ Make sure you're reporting **Species War** power (not MinSim).\n"
            f"Use **/resetmystats** if this is wrong.",
            ephemeral=True,
        )


class BossModal(discord.ui.Modal):
    boss_level = discord.ui.TextInput(
        label="Boss level (18-30)",
        placeholder="Example: 26",
        required=True,
        max_length=2,
    )
    hits = discord.ui.TextInput(
        label="Hits (1-12)",
        placeholder="Example: 3",
        required=True,
        max_length=2,
    )
    casualties = discord.ui.TextInput(
        label="Casualties (whole number)",
        placeholder="Example: 1200",
        required=True,
        max_length=10,
    )
    damage = discord.ui.TextInput(
        label="Total damage (millions or billions)",
        placeholder="Examples: 124.5 | 1534 | 1.534b",
        required=True,
        max_length=8,
    )

    def __init__(self, week: str, slot: int):
        super().__init__(title=f"Weekly Boss Entry (Boss #{slot})")
        self.week = week
        self.slot = slot

    @staticmethod
    def format_m_or_b(x_millions: float) -> str:
        return f"{x_millions/1000:.3f}B" if x_millions >= 1000 else f"{x_millions:g}M"

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        print("ERROR in BossModal:", repr(error), flush=True)
        print(traceback.format_exc(), flush=True)
        msg = f"❌ Boss submission failed: `{type(error).__name__}`. Please try again or contact an officer."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception:
            pass

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        try:
            boss_level, hits, casualties, dmg = parse_boss_entry(
                self.boss_level.value,
                self.hits.value,
                self.casualties.value,
                self.damage.value
            )
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        avg_m = dmg / hits  # hits validated 1-10

        await upsert_boss_entry(
            interaction.guild.id,
            self.week,
            interaction.user.id,
            self.slot,
            boss_level,
            hits,
            casualties,
            dmg
        )

        await interaction.response.send_message(
            f"✅ Saved **boss #{self.slot}** for **{self.week}** ({week_range_text(self.week)}).\n"
            f"You hit boss **{boss_level}** **{hits}** time(s) for **{self.format_m_or_b(dmg)}** total damage.\n"
            f"Casualties: **{casualties}**. Average: **{self.format_m_or_b(avg_m)}** per hit.\n"
            f"If any of this appears incorrect, run **/resetmybosses** and re-enter the info.",
            ephemeral=True
        )


SLOT_LABELS = {
    "first": "First Reminder (Channel + DM)",
    "last": "Last Reminder (Channel + DM)",
    "shame": "Wall of Shame (Channel only, no DM)",
}


def build_reminder_config_embed(guild: Optional[discord.Guild], cfg: dict) -> discord.Embed:
    status_text = "✅ Enabled" if cfg["enabled"] else "⏸️ Disabled"
    ch_text = f"<#{cfg['channel_id']}>" if cfg["channel_id"] else "*Not set*"
    embed = discord.Embed(
        title="Automatic Weekly Reminders",
        description="Configure scheduled reminders and the Friday Wall of Shame.",
        color=discord.Color.green() if cfg["enabled"] else discord.Color.orange(),
    )
    embed.add_field(name="Status", value=status_text, inline=True)
    embed.add_field(name="Channel", value=ch_text, inline=True)
    embed.add_field(name="Check Kind", value=f"`{cfg['kind']}`", inline=True)
    role_ids = cfg.get("role_ids") or []
    roles_text = " ".join(f"<@&{rid}>" for rid in role_ids) if role_ids else f"Default prefixes: `{', '.join(PLAYER_ROLE_PREFIXES)}*`"
    embed.add_field(name="Roster Roles", value=roles_text, inline=False)
    embed.add_field(name="Timezone", value=f"`{TZ.key}`", inline=False)
    for slot_key in ("first", "last", "shame"):
        sched_str = format_schedule(
            cfg[f"{slot_key}_day"],
            cfg[f"{slot_key}_hour"],
            cfg[f"{slot_key}_minute"],
        )
        embed.add_field(name=SLOT_LABELS[slot_key], value=sched_str, inline=False)
    return embed


class ReminderScheduleModal(discord.ui.Modal):
    day_input = discord.ui.TextInput(
        label="Day of week",
        placeholder="e.g. Thursday, Thu, Friday, Fri",
        required=True,
        max_length=12,
    )
    time_input = discord.ui.TextInput(
        label="Time (Eastern / configured timezone)",
        placeholder="e.g. 09:00, 20:00, 8:00 PM",
        required=True,
        max_length=12,
    )

    def __init__(self, slot_key: str, cfg: dict, parent_interaction: discord.Interaction):
        super().__init__(title=f"Edit {SLOT_LABELS[slot_key][:32]}")
        self.slot_key = slot_key
        self.cfg = dict(cfg)
        self.parent_interaction = parent_interaction
        self.day_input.default = DAY_NAMES[cfg[f"{slot_key}_day"]]
        self.time_input.default = f"{cfg[f'{slot_key}_hour']:02d}:{cfg[f'{slot_key}_minute']:02d}"

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.guild is None or not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return
        try:
            weekday = parse_weekday(self.day_input.value)
            hour, minute = parse_time_hm(self.time_input.value)
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        self.cfg[f"{self.slot_key}_day"] = weekday
        self.cfg[f"{self.slot_key}_hour"] = hour
        self.cfg[f"{self.slot_key}_minute"] = minute
        await upsert_reminder_config(self.cfg)
        await clear_reminder_run(interaction.guild.id, week_id_now(), self.slot_key)

        embed = build_reminder_config_embed(interaction.guild, self.cfg)
        view = ReminderConfigView(self.cfg, self.parent_interaction)
        await interaction.response.send_message(
            f"✅ Updated **{SLOT_LABELS[self.slot_key]}** to **{format_schedule(weekday, hour, minute)}**.",
            ephemeral=True,
        )
        try:
            await self.parent_interaction.edit_original_response(embed=embed, view=view)
        except Exception:
            pass


class ReminderConfigView(discord.ui.View):
    def __init__(self, cfg: dict, root_interaction: Optional[discord.Interaction] = None):
        super().__init__(timeout=300)
        self.cfg = dict(cfg)
        self.root_interaction = root_interaction
        self.toggle_btn.label = "Disable" if self.cfg["enabled"] else "Enable"
        self.toggle_btn.style = discord.ButtonStyle.danger if self.cfg["enabled"] else discord.ButtonStyle.success

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return False
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction):
        self.toggle_btn.label = "Disable" if self.cfg["enabled"] else "Enable"
        self.toggle_btn.style = discord.ButtonStyle.danger if self.cfg["enabled"] else discord.ButtonStyle.success
        embed = build_reminder_config_embed(interaction.guild, self.cfg)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        placeholder="Select reminder channel...",
        channel_types=[discord.ChannelType.text],
        min_values=1,
        max_values=1,
        row=0,
    )
    async def channel_select(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await self._guard(interaction):
            return
        self.cfg["channel_id"] = select.values[0].id
        await upsert_reminder_config(self.cfg)
        await self._refresh(interaction)

    @discord.ui.select(
        cls=discord.ui.RoleSelect,
        placeholder="Select roster roles (multi-select)...",
        min_values=0,
        max_values=25,
        row=1,
    )
    async def role_select(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await self._guard(interaction):
            return
        self.cfg["role_ids"] = [r.id for r in select.values]
        await upsert_reminder_config(self.cfg)
        await self._refresh(interaction)

    @discord.ui.select(
        placeholder="Select submission kind to check...",
        options=[
            discord.SelectOption(label="Both (Stats + Boss)", value="both"),
            discord.SelectOption(label="Stats only", value="stats"),
            discord.SelectOption(label="Boss only", value="boss"),
        ],
        min_values=1,
        max_values=1,
        row=2,
    )
    async def kind_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        if not await self._guard(interaction):
            return
        self.cfg["kind"] = select.values[0]
        await upsert_reminder_config(self.cfg)
        await self._refresh(interaction)

    @discord.ui.button(label="Enable", style=discord.ButtonStyle.success, row=3)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        if not self.cfg["enabled"] and not self.cfg.get("channel_id"):
            await interaction.response.send_message("❌ Please select a reminder channel first.", ephemeral=True)
            return
        self.cfg["enabled"] = not self.cfg["enabled"]
        await upsert_reminder_config(self.cfg)
        await self._refresh(interaction)

    @discord.ui.button(label="Edit First", style=discord.ButtonStyle.secondary, row=3)
    async def edit_first_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            ReminderScheduleModal("first", self.cfg, self.root_interaction or interaction)
        )

    @discord.ui.button(label="Edit Last", style=discord.ButtonStyle.secondary, row=3)
    async def edit_last_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            ReminderScheduleModal("last", self.cfg, self.root_interaction or interaction)
        )

    @discord.ui.button(label="Edit Wall of Shame", style=discord.ButtonStyle.secondary, row=3)
    async def edit_shame_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            ReminderScheduleModal("shame", self.cfg, self.root_interaction or interaction)
        )
        

# =========================
# Commands
# =========================
StatusKind = Literal["stats", "boss", "both"]


class GameSubmissions(commands.Cog):
    def __init__(self, bot_: commands.Bot):
        self.bot = bot_

    @tasks.loop(minutes=1)
    async def reminder_loop(self):
        now = datetime.now(TZ)
        week = week_id_now()
        configs = await get_all_enabled_reminder_configs()

        for cfg in configs:
            guild = self.bot.get_guild(cfg["guild_id"])
            if guild is None:
                continue
            for slot_key in ("first", "last", "shame"):
                try:
                    sched = scheduled_dt_for_week(
                        week,
                        cfg[f"{slot_key}_day"],
                        cfg[f"{slot_key}_hour"],
                        cfg[f"{slot_key}_minute"],
                    )
                    if sched <= now < sched + timedelta(minutes=REMINDER_CATCHUP_MINUTES):
                        if await has_reminder_run(guild.id, week, slot_key):
                            continue
                        await mark_reminder_run(guild.id, week, slot_key)
                        missing_cnt, dm_sent, dm_failed = await send_scheduled_reminder(guild, cfg, week, slot_key)
                        print(
                            f"[reminder_loop] guild={guild.id} week={week} slot={slot_key} "
                            f"missing={missing_cnt} dm_sent={dm_sent} dm_failed={dm_failed}",
                            flush=True,
                        )
                except Exception as e:
                    print(f"[reminder_loop] error guild={guild.id} slot={slot_key}: {e!r}", flush=True)
                    traceback.print_exc()

    @reminder_loop.before_loop
    async def before_reminder_loop(self):
        await self.bot.wait_until_ready()

    # -------- Player commands --------
    @app_commands.command(name="swstats", description="Submit your weekly stats (power, leadership, backup minions).")
    async def stats(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        try:
            week = week_id_now()

            # Opening a modal should be instant, but if anything is flaky,
            # defer first so Discord doesn't time out.
            await interaction.response.send_modal(StatsModal(week=week))

        except Exception as e:
            # If something goes wrong before we respond, Discord shows "did not respond".
            # This ensures the user gets a message and you get a log.
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(f"❌ Error starting /swstats: `{type(e).__name__}`", ephemeral=True)
                else:
                    await interaction.followup.send(f"❌ Error starting /swstats: `{type(e).__name__}`", ephemeral=True)
            except Exception:
                pass
            print("ERROR in /swstats:", repr(e))
            raise

    @app_commands.command(name="boss", description="Submit a boss entry for the current week (up to 2 bosses).")
    @app_commands.describe(slot="Optional: 1 or 2. If omitted, fills the next available slot.")
    async def boss(self, interaction: discord.Interaction, slot: Optional[int] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        week = week_id_now()
        guild_id = interaction.guild.id
        user_id = interaction.user.id

        if slot is not None:
            if slot not in (1, 2):
                await interaction.response.send_message("❌ Slot must be 1 or 2.", ephemeral=True)
                return
            await interaction.response.send_modal(BossModal(week=week, slot=slot))
            return

        # Auto-pick next available slot
        bosses = await get_user_bosses(guild_id, week, user_id)
        used_slots = {row[0] for row in bosses}
        if 1 not in used_slots:
            await interaction.response.send_modal(BossModal(week=week, slot=1))
        elif 2 not in used_slots:
            await interaction.response.send_modal(BossModal(week=week, slot=2))
        else:
            await interaction.response.send_message(
                "❌ You already have **two boss entries** saved this week.\n"
                "Use `/boss slot:1` or `/boss slot:2` to overwrite, or `/resetmybosses` to clear them.",
                ephemeral=True,
            )

    @app_commands.command(name="mysubmission", description="View your stats + boss entries for the current week.")
    async def mysubmission(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        week = week_id_now()
        stats = await get_user_stats(interaction.guild.id, week, interaction.user.id)
        bosses = await get_user_bosses(interaction.guild.id, week, interaction.user.id)

        lines = [f"**Your submission — {week} ({week_range_text(week)})**"]
        if stats:
            war_power, leadership, backup = stats
            lines.append(f"Stats: power **{float(war_power):g}M**, leadership **{leadership}**, backup minions **{backup}**")
        else:
            lines.append("Stats: *(not submitted yet — run `/swstats`)*")

        if bosses:
            for slot, boss, hits, cas, dmg in bosses:
                lines.append(f"Boss #{slot}: **{boss}** | hits **{hits}** | casualties **{cas}** | damage **{float(dmg):g}M**")
        else:
            lines.append("Boss entries: *(none yet — run `/boss`)*")

        await interaction.response.send_message("\n".join(lines), ephemeral=True)


    @app_commands.command(name="swstatscompare", description="Compare your swstats vs prior week or a specified week.")
    @app_commands.describe(
        week="Base week to compare from (YYYY-MM-DD Saturday start). Optional; defaults to current game week.",
        compare_week="Week to compare against. Optional; defaults to the prior game week.",
        include_original="If true, also compare your original vs current submission for the base week (only available after history tracking was added)."
    )
    async def swstatscompare(
        self,
        interaction: discord.Interaction,
        week: Optional[str] = None,
        compare_week: Optional[str] = None,
        include_original: bool = False,
    ):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        base_week = week or week_id_now()

        if compare_week is None:
            try:
                base_date = datetime.fromisoformat(base_week).date()
                compare_week = (base_date - timedelta(days=7)).isoformat()
            except Exception:
                compare_week = None

        current = await get_user_stats(interaction.guild.id, base_week, interaction.user.id)
        if not current:
            await interaction.followup.send(
                f"❌ No stats found for **{base_week}** ({week_range_text(base_week)}). Run **/swstats** first.",
                ephemeral=True,
            )
            return

        war_power, leadership, backup = current

        def fmt(wp, lead, back) -> str:
            return f"power **{float(wp):g}M**, leadership **{int(lead)}**, backup **{int(back)}**"

        lines: List[str] = []
        lines.append(f"**swstats comparison — {user_label(interaction.guild, interaction.user.id)}**")
        lines.append(f"Base week **{base_week}** ({week_range_text(base_week)}): {fmt(war_power, leadership, backup)}")

        if compare_week:
            prev = await get_user_stats(interaction.guild.id, compare_week, interaction.user.id)
            if prev:
                p_wp, p_lead, p_back = prev
                d_wp = float(war_power) - float(p_wp)
                d_lead = int(leadership) - int(p_lead)
                d_back = int(backup) - int(p_back)
                lines.append(f"Compare week **{compare_week}** ({week_range_text(compare_week)}): {fmt(p_wp, p_lead, p_back)}")
                lines.append(f"Δ vs {compare_week}: power **{d_wp:+.1f}M**, leadership **{d_lead:+d}**, backup **{d_back:+d}**")
            else:
                lines.append(f"No stats found for compare week **{compare_week}**.")
        else:
            lines.append("Compare week could not be determined. Provide `compare_week:` explicitly.")

        if include_original:
            orig = await get_stats_original(interaction.guild.id, base_week, interaction.user.id)
            if orig:
                o_wp, o_lead, o_back, o_ts = orig
                d_wp2 = float(war_power) - float(o_wp)
                d_lead2 = int(leadership) - int(o_lead)
                d_back2 = int(backup) - int(o_back)
                when = datetime.fromtimestamp(int(o_ts), TZ).strftime("%Y-%m-%d %H:%M %Z")
                lines.append("")
                lines.append(f"Original submission for **{base_week}** (saved {when}): {fmt(o_wp, o_lead, o_back)}")
                lines.append(f"Δ vs original: power **{d_wp2:+.1f}M**, leadership **{d_lead2:+d}**, backup **{d_back2:+d}**")
            else:
                lines.append("")
                lines.append("Original submission not available for that week (history starts after the update).")

        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(name="resetmystats", description="Erase your weekly stats for the current week.")
    async def resetmystats(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        week = week_id_now()
        existing = await get_user_stats(interaction.guild.id, week, interaction.user.id)
        if not existing:
            await interaction.response.send_message("You don’t have stats saved for this week.", ephemeral=True)
            return
        await clear_user_stats(interaction.guild.id, week, interaction.user.id)
        await interaction.response.send_message("✅ Cleared your weekly stats. Run `/swstats` to re-enter.", ephemeral=True)

    @app_commands.command(name="resetmybosses", description="Erase your boss entries for the current week.")
    async def resetmybosses(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        week = week_id_now()
        bosses = await get_user_bosses(interaction.guild.id, week, interaction.user.id)
        if not bosses:
            await interaction.response.send_message("You don’t have any boss entries saved for this week.", ephemeral=True)
            return
        await clear_user_bosses(interaction.guild.id, week, interaction.user.id)
        await interaction.response.send_message("✅ Cleared your boss entries. Run `/boss` to re-enter.", ephemeral=True)

    @app_commands.command(name="help", description="Show available commands for players and officers.")
    async def help_cmd(self, interaction: discord.Interaction):
        week = week_id_now()
        lines = [
            "**Player commands**",
            f"- `/swstats` — submit weekly stats (power, leadership, backup minions) for **{week}** ({week_range_text(week)})",
            f"- `/swstatscompare` — compare your stats vs prior week (optional week/compare_week/original)",
            f"- `/boss` — submit boss entry (run up to 2 times; use `slot:` to overwrite)",
            f"- `/mysubmission` — view what you’ve submitted this week",
            f"- `/resetmystats` — clear your stats this week",
            f"- `/resetmybosses` — clear your boss entries this week",
            "",
        ]
        if is_officer(interaction):
            lines += [
                f"**Officer commands** (requires **{OFFICER_ROLE_NAME}**)",
                "- `/week current` — show current game week id and range",
                "- `/week status kind:[stats|boss|both]` — who is missing",
                "- `/week remind kind:[stats|boss|both] [channel] [note]` — ping missing players",
                "- `/week reminders` — configure automatic reminders & Wall of Shame schedule",
                "- `/week statsreport` — stats only sorted by power + missing list",
                "- `/week dashboard` — at-a-glance weekly status board (missing + totals)",
                "- `/week report` — totals by boss + player lines",
                "- `/week export` — CSV export",
                "- `/week wipe` — wipe week data",
            ]
        else:
            lines += [
                "**Officer commands**",
                f"- If you have **{OFFICER_ROLE_NAME}**, run `/help` again to see officer tools."
            ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    # -------- Officer commands --------
    week_group = app_commands.Group(name="week", description="Officer commands for weekly tracking")

    @week_group.command(name="current", description="Show the current game week id (Saturday start) and date range.")
    async def week_current(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week_id_now()
        await interaction.response.send_message(
            f"**Current game week:** `{week}`\n**Range:** {week_range_text(week)}",
            ephemeral=True
        )


    @week_group.command(name="dashboard", description="At-a-glance weekly status board (stats, bosses, missing, totals).")
    @app_commands.describe(
        week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.",
        post_to_channel="If true, post a non-ephemeral status message to this channel."
    )
    async def week_dashboard(self, interaction: discord.Interaction, week: Optional[str] = None, post_to_channel: bool = False):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        # Defer to avoid timeouts while fetching members / querying DB
        await interaction.response.defer(ephemeral=not post_to_channel)

        week = week or week_id_now()

        # Expected roster (configured roles or default prefixes)
        expected, prefix_text = await get_expected_roster(interaction.guild)

        stats_submitters = await get_week_stats_submitters(interaction.guild.id, week)
        boss_submitters = await get_week_boss_submitters(interaction.guild.id, week)

        stats_missing = sorted(expected.difference(stats_submitters))
        boss_missing = sorted(expected.difference(boss_submitters))

        totals = await get_week_boss_totals(interaction.guild.id, week)

        def chunk_mentions(ids: list[int], limit: int = 1600) -> list[str]:
            chunks = []
            buf = ""
            for uid in ids:
                m = f"<@{uid}> "
                if len(buf) + len(m) > limit:
                    chunks.append(buf.strip())
                    buf = m
                else:
                    buf += m
            if buf.strip():
                chunks.append(buf.strip())
            return chunks

        lines = []
        lines.append(f"📌 **Weekly Dashboard — {week}** ({week_range_text(week)})")
        lines.append(f"Expected roster: {prefix_text} — **{len(expected)}** members")
        lines.append("")
        lines.append(f"**Stats submitted:** {len(expected.intersection(stats_submitters))}/{len(expected)}  |  **Missing:** {len(stats_missing)}")

        if stats_missing:
            for i, ch in enumerate(chunk_mentions(stats_missing)):
                lines.append(f"Missing stats{'' if i == 0 else ' (cont.)'}: {ch}")
        else:
            lines.append("✅ Missing stats: nobody")

        lines.append("")
        lines.append(f"**Boss submitted:** {len(expected.intersection(boss_submitters))}/{len(expected)}  |  **Missing:** {len(boss_missing)}")

        if boss_missing:
            for i, ch in enumerate(chunk_mentions(boss_missing)):
                lines.append(f"Missing bosses{'' if i == 0 else ' (cont.)'}: {ch}")
        else:
            lines.append("✅ Missing bosses: nobody")

        lines.append("")
        lines.append("**Boss totals (this week):**")

        if not totals:
            lines.append("_No boss entries yet._")
        else:
            for boss_level, total_hits, total_damage in totals:
                dmg_m = float(total_damage or 0.0)
                dmg_str = f"{dmg_m/1000:.3f}B" if dmg_m >= 1000 else f"{dmg_m:g}M"
                lines.append(f"- Boss **{boss_level}** — hits **{int(total_hits or 0)}**, damage **{dmg_str}**")

        text = "\n".join(lines)

        # If too long, send as a file
        if len(text) > 1900:
            data = text.encode("utf-8")
            file = discord.File(fp=io.BytesIO(data), filename=f"dashboard_{week}.txt")
            await interaction.followup.send("Dashboard is long — attaching as a file:", file=file, ephemeral=not post_to_channel)
        else:
            await interaction.followup.send(text, ephemeral=not post_to_channel)
    
    
    @week_group.command(name="status", description="Show who has submitted vs missing (stats/boss/both).")
    @app_commands.describe(
        kind="Which requirement to check: stats, boss, or both",
        week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week."
    )
    async def week_status(self, interaction: discord.Interaction, kind: str, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        kind = kind.lower().strip()
        if kind not in ("stats", "boss", "both"):
            await interaction.response.send_message("❌ kind must be one of: stats, boss, both", ephemeral=True)
            return

        week = week or week_id_now()

        try:
            expected, roster_desc = await get_expected_roster(interaction.guild)
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        stats_submitters = await get_week_stats_submitters(interaction.guild.id, week)
        boss_submitters = await get_week_boss_submitters(interaction.guild.id, week)

        if kind == "stats":
            submitted = expected.intersection(stats_submitters)
        elif kind == "boss":
            submitted = expected.intersection(boss_submitters)
        else:
            submitted = expected.intersection(stats_submitters).intersection(boss_submitters)

        missing = sorted(expected.difference(submitted))

        header = (
            f"**Week Status ({kind}): {week}** ({week_range_text(week)})\n"
            f"Expected ({roster_desc}): **{len(expected)}**\n"
            f"Submitted ({kind}): **{len(submitted)}**\n"
            f"Missing ({kind}): **{len(missing)}**"
        )

        if not missing:
            await interaction.response.send_message(header + "\n✅ Nobody is missing.", ephemeral=True)
            return

        # chunk mentions
        chunks: List[str] = []
        chunk = ""
        for uid in missing:
            mention = f"<@{uid}> "
            if len(chunk) + len(mention) > 1700:
                chunks.append(chunk.strip())
                chunk = mention
            else:
                chunk += mention
        if chunk.strip():
            chunks.append(chunk.strip())

        await interaction.response.send_message(header + "\n\n**Missing:**\n" + chunks[0], ephemeral=True)
        for extra in chunks[1:]:
            await interaction.followup.send(extra, ephemeral=True)

    @week_group.command(name="statsreport", description="Show weekly stats sorted by power, plus missing stats.")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_statsreport(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()

        # Expected roster (configured roles or default prefixes)
        try:
            expected, _ = await get_expected_roster(interaction.guild)
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        # Pull stats rows + sort by war power descending
        rows = await get_week_stats_rows(interaction.guild.id, week)
        # rows: (user_id, war_power, leadership, backup_minions, updated_ts)
        rows_sorted = sorted(rows, key=lambda r: float(r[1]), reverse=True)

        submitted_ids = {r[0] for r in rows_sorted}
        missing_ids = sorted(expected.difference(submitted_ids))

        lines: List[str] = []
        lines.append(f"**Stats Report: {week}** ({week_range_text(week)})")
        lines.append(f"Submitted stats: **{len(submitted_ids)}** / Expected: **{len(expected)}**")
        lines.append("")

        if not rows_sorted:
            lines.append("_No stats submitted yet._")
        else:
            lines.append("**By Power (desc):**")
            for user_id, war_power, leadership, backup_minions, _ts in rows_sorted:
                lines.append(
                    f"- {user_label(interaction.guild, user_id)} — power **{float(war_power):g}M**, leadership **{int(leadership)}**, backup **{int(backup_minions)}**"
                )

        # Add missing section
        lines.append("")
        if not missing_ids:
            lines.append("✅ **Missing stats:** nobody")
        else:
            lines.append(f"❗ **Missing stats ({len(missing_ids)}):**")
            # Mention chunking for Discord message limits
            mention_line = ""
            for uid in missing_ids:
                m = f"<@{uid}> "
                if len(mention_line) + len(m) > 1700:
                    lines.append(mention_line.strip())
                    mention_line = m
                else:
                    mention_line += m
            if mention_line.strip():
                lines.append(mention_line.strip())

        text = "\n".join(lines)

        # If too long, fall back to an attached text file
        if len(text) > 1900:
            data = text.encode("utf-8")
            file = discord.File(fp=io.BytesIO(data), filename=f"statsreport_{week}.txt")
            await interaction.response.send_message(
                f"Stats report is long — attaching as a file for **{week}** ({week_range_text(week)}).",
                file=file,
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(text, ephemeral=True)

    
    @week_group.command(name="reminders", description="Configure automatic reminders and Wall of Shame schedule.")
    async def week_reminders(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        cfg = await get_reminder_config(interaction.guild.id)
        embed = build_reminder_config_embed(interaction.guild, cfg)
        view = ReminderConfigView(cfg, interaction)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @week_group.command(name="remind", description="Ping missing players to submit (stats/boss/both).")
    @app_commands.describe(
        kind="Which requirement to remind: stats, boss, or both",
        week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.",
        channel="Channel to post reminder in (optional; defaults to current channel)",
        note="Optional note (deadline/time/etc.)"
    )
    async def week_remind(
        self,
        interaction: discord.Interaction,
        kind: str,
        week: Optional[str] = None,
        channel: Optional[discord.TextChannel] = None,
        note: Optional[str] = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        kind = kind.lower().strip()
        if kind not in ("stats", "boss", "both"):
            await interaction.response.send_message("❌ kind must be one of: stats, boss, both", ephemeral=True)
            return

        week = week or week_id_now()
        channel = channel or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if channel is None:
            await interaction.response.send_message("❌ Could not determine a text channel to post in.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            expected, _ = await get_expected_roster(interaction.guild)
        except ValueError as e:
            await interaction.followup.send(f"❌ {e}", ephemeral=True)
            return

        stats_submitters = await get_week_stats_submitters(interaction.guild.id, week)
        boss_submitters = await get_week_boss_submitters(interaction.guild.id, week)

        if kind == "stats":
            submitted = expected.intersection(stats_submitters)
            prompt = "Please run **/swstats**"
        elif kind == "boss":
            submitted = expected.intersection(boss_submitters)
            prompt = "Please run **/boss** (up to 2 entries)"
        else:
            submitted = expected.intersection(stats_submitters).intersection(boss_submitters)
            prompt = "Please run **/swstats** and **/boss**"

        missing = sorted(expected.difference(submitted))

        if not missing:
            await interaction.followup.send(
                f"✅ Nobody is missing ({kind}) for **{week}** ({week_range_text(week)}).",
                ephemeral=True,
            )
            return

        note_line = f"\n**Note:** {note}" if note else ""
        header = (
            f"📣 **Weekly reminder — {week}** ({week_range_text(week)})\n"
            f"{prompt} if you haven’t yet.{note_line}\n\n"
            f"**Missing ({kind}) ({len(missing)}):**"
        )

        chunks: List[str] = []
        current = ""
        for uid in missing:
            mention = f"<@{uid}> "
            if len(header) + 2 + len(current) + len(mention) > 1900:
                chunks.append(current.strip())
                current = mention
            else:
                current += mention
        if current.strip():
            chunks.append(current.strip())

        await channel.send(header + "\n" + chunks[0])
        for extra in chunks[1:]:
            await channel.send(extra)

        await interaction.followup.send(
            f"✅ Reminder posted in {channel.mention} for **{week}** ({kind}). Missing pinged: **{len(missing)}**",
            ephemeral=True,
        )

    @week_group.command(name="report", description="Summarize totals by boss and list players per boss.")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_report(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()
        rows = await get_week_boss_entries(interaction.guild.id, week)
        if not rows:
            await interaction.response.send_message(f"No boss entries found for **{week}** ({week_range_text(week)}).", ephemeral=True)
            return

        totals: Dict[int, Dict[str, float]] = {}
        per_boss_lines: Dict[int, List[str]] = {}

        for user_id, slot, boss_level, hits, casualties, dmg_m in rows:
            totals.setdefault(boss_level, {"hits": 0.0, "cas": 0.0, "dmg": 0.0})
            totals[boss_level]["hits"] += hits
            totals[boss_level]["cas"] += casualties
            totals[boss_level]["dmg"] += float(dmg_m)

            per_boss_lines.setdefault(boss_level, [])
            per_boss_lines[boss_level].append(
                f"{user_label(interaction.guild, user_id)} (slot {slot}) — hits **{hits}**, cas **{casualties}**, dmg **{float(dmg_m):g}M**"
            )

        lines = [f"**Week Report: {week}** ({week_range_text(week)})"]
        for b in sorted(totals.keys()):
            t = totals[b]
            lines.append(
                f"\n**Boss {b}** — total hits **{int(t['hits'])}**, total casualties **{int(t['cas'])}**, total damage **{t['dmg']:.2f}M**"
            )
            sublines = per_boss_lines[b]
            for s in sublines[:30]:
                lines.append(f"- {s}")
            if len(sublines) > 30:
                lines.append(f"- …and {len(sublines) - 30} more")

        text = "\n".join(lines)
        if len(text) > 1900:
            summary = [f"**Week Report: {week}** ({week_range_text(week)})"]
            for b in sorted(totals.keys()):
                t = totals[b]
                summary.append(f"Boss {b}: hits {int(t['hits'])}, cas {int(t['cas'])}, dmg {t['dmg']:.2f}M")
            await interaction.response.send_message("\n".join(summary), ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    @week_group.command(name="export", description="Export the week to CSV (includes stats + boss entries).")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_export(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT e.user_id,
                       s.war_power,
                       s.leadership,
                       s.backup_minions,
                       e.slot,
                       e.boss_level,
                       e.hits,
                       e.casualties,
                       e.damage_millions
                FROM boss_entries e
                LEFT JOIN weekly_stats s
                  ON s.guild_id=e.guild_id AND s.week_id=e.week_id AND s.user_id=e.user_id
                WHERE e.guild_id=? AND e.week_id=?
                ORDER BY e.user_id ASC, e.slot ASC
                """,
                (interaction.guild.id, week),
            ) as cur:
                rows = await cur.fetchall()

        # Also include players who submitted stats but no boss entries
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT user_id, war_power, leadership, backup_minions
                FROM weekly_stats
                WHERE guild_id=? AND week_id=?
                AND user_id NOT IN (SELECT DISTINCT user_id FROM boss_entries WHERE guild_id=? AND week_id=?)
                ORDER BY user_id ASC
                """,
                (interaction.guild.id, week, interaction.guild.id, week),
            ) as cur:
                stat_only = await cur.fetchall()

        if not rows and not stat_only:
            await interaction.response.send_message(f"No data found for **{week}** ({week_range_text(week)}).", ephemeral=True)
            return

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "week_id", "week_range", "user_id", "display_name", "user_mention",
            "war_power_millions", "leadership", "backup_minions",
            "slot", "boss_level", "hits", "casualties", "damage_millions"
        ])

        for user_id, war_power, leadership, backup_minions, slot, boss_level, hits, casualties, dmg in rows:
            writer.writerow([
                week, week_range_text(week), user_id, (interaction.guild.get_member(user_id).display_name if interaction.guild and interaction.guild.get_member(user_id) else ""), f"<@{user_id}>",
                war_power, leadership, backup_minions,
                slot, boss_level, hits, casualties, float(dmg)
            ])

        for user_id, war_power, leadership, backup_minions in stat_only:
            writer.writerow([
                week, week_range_text(week), user_id, (interaction.guild.get_member(user_id).display_name if interaction.guild and interaction.guild.get_member(user_id) else ""), f"<@{user_id}>",
                war_power, leadership, backup_minions,
                "", "", "", "", ""
            ])

        data = output.getvalue().encode("utf-8")
        file = discord.File(fp=io.BytesIO(data), filename=f"week_{week}_submissions.csv")
        await interaction.response.send_message(f"✅ CSV export for **{week}** ({week_range_text(week)}):", file=file, ephemeral=True)

    @week_group.command(name="wipe", description="Wipe all stats + boss entries for a given week.")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_wipe(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()
        async with aiosqlite.connect(DB_PATH) as db:
            cur1 = await db.execute("DELETE FROM boss_entries WHERE guild_id=? AND week_id=?", (interaction.guild.id, week))
            cur2 = await db.execute("DELETE FROM weekly_stats WHERE guild_id=? AND week_id=?", (interaction.guild.id, week))
            await db.commit()

        await interaction.response.send_message(
            f"✅ Wiped **{cur1.rowcount}** boss entry row(s) and **{cur2.rowcount}** stats row(s) for **{week}**.",
            ephemeral=True
        )

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    print("App command error:", repr(error))
    if interaction.response.is_done():
        await interaction.followup.send(f"❌ Command error: `{type(error).__name__}`", ephemeral=True)
    else:
        await interaction.response.send_message(f"❌ Command error: `{type(error).__name__}`", ephemeral=True)



@bot.event
async def on_ready():
    await init_db()
    cog = bot.get_cog("GameSubmissions")
    if isinstance(cog, GameSubmissions) and not cog.reminder_loop.is_running():
        cog.reminder_loop.start()
    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} commands.")
    except Exception as e:
        print("Command sync failed:", e)
    print(f"Logged in as {bot.user} (id={bot.user.id})")


async def setup():
    cog = GameSubmissions(bot)
    await bot.add_cog(cog)
    # DO NOT manually add week_group here; discord.py will handle it and avoids double-registration.


async def main():
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is not set.")
    await setup()
    await bot.start(TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
