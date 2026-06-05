import os
import io
import csv
import time
import asyncio
from typing import Optional, List, Dict, Tuple, Literal
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta
import traceback
import discord
from discord import app_commands
from discord.ext import commands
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

PLAYER_ROLE_PREFIXES = [
    p.strip() for p in os.getenv("PLAYER_ROLE_PREFIXES", "Vanguard-B").split(",")
    if p.strip()
]

OFFICER_ROLE_NAME = os.getenv("OFFICER_ROLE_NAME", "Outlaws Managers").strip()

TZ = ZoneInfo("America/Chicago")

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
"""


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(CREATE_SQL)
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


async def compute_expected_members(guild: discord.Guild, role_prefixes: list[str]) -> set[int]:
    """
    Expected submitters = members who have ANY role whose name starts with one of the prefixes.
    """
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
        

# =========================
# Commands
# =========================
StatusKind = Literal["stats", "boss", "both"]


class GameSubmissions(commands.Cog):
    def __init__(self, bot_: commands.Bot):
        self.bot = bot_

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

        # Expected roster (supports multiple prefixes if you implemented that)
        try:
            expected = await compute_expected_members(interaction.guild, PLAYER_ROLE_PREFIXES)
            prefix_text = ", ".join(PLAYER_ROLE_PREFIXES)
        except NameError:
            expected = await compute_expected_members(interaction.guild, PLAYER_ROLE_PREFIX)
            prefix_text = PLAYER_ROLE_PREFIX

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
        lines.append(f"Expected roster (role prefixes): **{prefix_text}*** — **{len(expected)}** members")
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
            expected = await compute_expected_members(interaction.guild, PLAYER_ROLE_PREFIXES)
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
            f"Expected (roles `{PLAYER_ROLE_PREFIXES}*`): **{len(expected)}**\n"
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

        # Expected roster (based on Vanguard-B* roles)
        try:
            expected = await compute_expected_members(interaction.guild, PLAYER_ROLE_PREFIXES)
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

        try:
            expected = await compute_expected_members(interaction.guild, PLAYER_ROLE_PREFIXES)
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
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
            await interaction.response.send_message(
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

        await interaction.response.send_message(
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
