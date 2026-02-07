import os
import io
import csv
import time
import asyncio
from typing import Optional, List, Dict, Tuple
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta
from dotenv import load_dotenv
load_dotenv()

import discord
from discord import app_commands
from discord.ext import commands
import aiosqlite


# =========================
# Configuration (ENV VARS)
# =========================
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "submissions.db").strip()

# Expected submitters are anyone with ANY role whose name starts with this prefix
PLAYER_ROLE_PREFIX = os.getenv("PLAYER_ROLE_PREFIX", "Vanguard-B").strip()

# Officer commands: ONLY users with this role name can run /week commands
OFFICER_ROLE_NAME = os.getenv("OFFICER_ROLE_NAME", "Outlaws Managers").strip()

TZ = ZoneInfo("America/Chicago")

MIN_BOSS_LEVEL = 20
MAX_BOSS_LEVEL = 24

MIN_HITS = 1
MAX_HITS = 10

# Damage input is "millions" (24.5 means 24.5M).
MIN_DAMAGE_MILLIONS = 2.0
MAX_DAMAGE_MILLIONS = 999.9


# =========================
# Discord Intents
# =========================
intents = discord.Intents.default()
intents.message_content = False  # not needed; slash commands & modals only
intents.members = True           # required for role-based missing-submission checks

bot = commands.Bot(command_prefix="!", intents=intents)


# =========================
# Helpers
# =========================
def now_ts() -> int:
    return int(time.time())


def game_week_start_date(dt: datetime) -> datetime:
    """
    Return the Saturday 00:00 (America/Chicago) that starts the current game week.
    Game week runs Saturday -> Friday.
    """
    dt = dt.astimezone(TZ)
    # Python weekday: Mon=0 ... Sat=5 ... Sun=6
    days_since_saturday = (dt.weekday() - 5) % 7
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days_since_saturday)
    return start


def week_id_now() -> str:
    """
    Game week id: YYYY-MM-DD of the Saturday that starts the week (America/Chicago).
    Example: 2026-02-07
    """
    start = game_week_start_date(datetime.now(TZ))
    return start.date().isoformat()


def week_range_text(week_id: str) -> str:
    """
    Given week_id like YYYY-MM-DD (Saturday start), return "Sat YYYY-MM-DD → Fri YYYY-MM-DD".
    """
    try:
        start = datetime.fromisoformat(week_id).replace(tzinfo=TZ)
    except Exception:
        return "Sat → Fri"
    end = (start + timedelta(days=6)).date().isoformat()  # Friday
    return f"Sat {start.date().isoformat()} → Fri {end}"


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
        raise ValueError(
            f"Damage (in millions) must be between {MIN_DAMAGE_MILLIONS:g} and {MAX_DAMAGE_MILLIONS:g}."
        )


def is_officer(interaction: discord.Interaction) -> bool:
    """ONLY allow users who have the configured officer role name."""
    if interaction.guild is None:
        return False
    member = interaction.guild.get_member(interaction.user.id)
    if member is None:
        return False
    return any(r.name == OFFICER_ROLE_NAME for r in member.roles)


# =========================
# Database
# =========================
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS weekly_power (
  guild_id INTEGER NOT NULL,
  week_id TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  war_power INTEGER NOT NULL,
  updated_ts INTEGER NOT NULL,
  PRIMARY KEY (guild_id, week_id, user_id)
);

CREATE TABLE IF NOT EXISTS boss_entries (
  guild_id INTEGER NOT NULL,
  week_id TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  slot INTEGER NOT NULL,              -- 1 or 2
  boss_level INTEGER NOT NULL,        -- 20-24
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


async def upsert_power(guild_id: int, week: str, user_id: int, war_power: int):
    ts = now_ts()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO weekly_power (guild_id, week_id, user_id, war_power, updated_ts)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, week_id, user_id)
            DO UPDATE SET war_power=excluded.war_power, updated_ts=excluded.updated_ts
            """,
            (guild_id, week, user_id, war_power, ts),
        )
        await db.commit()


async def upsert_entry(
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


async def clear_user_week(guild_id: int, week: str, user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM boss_entries WHERE guild_id=? AND week_id=? AND user_id=?", (guild_id, week, user_id))
        await db.execute("DELETE FROM weekly_power WHERE guild_id=? AND week_id=? AND user_id=?", (guild_id, week, user_id))
        await db.commit()


async def get_user_week(guild_id: int, week: str, user_id: int) -> Tuple[Optional[int], List[tuple]]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT war_power FROM weekly_power WHERE guild_id=? AND week_id=? AND user_id=?",
            (guild_id, week, user_id),
        ) as cur:
            row = await cur.fetchone()
            power = row[0] if row else None

        async with db.execute(
            """
            SELECT slot, boss_level, hits, casualties, damage_millions
            FROM boss_entries
            WHERE guild_id=? AND week_id=? AND user_id=?
            ORDER BY slot ASC
            """,
            (guild_id, week, user_id),
        ) as cur:
            entries = await cur.fetchall()

    return power, entries


async def get_week_entries(guild_id: int, week: str) -> List[tuple]:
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


async def get_week_submitters(guild_id: int, week: str) -> set[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT DISTINCT user_id FROM boss_entries WHERE guild_id=? AND week_id=?",
            (guild_id, week),
        ) as cur:
            rows = await cur.fetchall()
    return {r[0] for r in rows}


async def compute_expected_and_missing(
    guild: discord.Guild,
    week: str,
    role_prefix: str,
) -> Tuple[set[int], set[int], List[int]]:
    matching_roles = [r for r in guild.roles if r.name.startswith(role_prefix)]
    if not matching_roles:
        raise ValueError(f"No roles found with prefix `{role_prefix}`.")

    expected: set[int] = set()
    async for member in guild.fetch_members(limit=None):
        if member.bot:
            continue
        if any(role in member.roles for role in matching_roles):
            expected.add(member.id)

    submitted = await get_week_submitters(guild.id, week)
    submitted_expected = expected.intersection(submitted)
    missing = sorted(expected.difference(submitted))

    return expected, submitted_expected, missing


# =========================
# Parsing & Validation
# =========================
def parse_boss_entry(
    boss_text: str,
    hits_text: str,
    casualties_text: str,
    damage_text: str,
) -> Tuple[int, int, int, float]:
    boss_level = parse_int("Boss level", boss_text)
    validate_boss(boss_level)

    hits = parse_int("Hits", hits_text)
    validate_hits(hits)

    casualties = parse_int("Casualties", casualties_text)
    validate_casualties(casualties)

    damage = parse_float("Damage", damage_text)
    validate_damage_millions(damage)

    return boss_level, hits, casualties, damage


# =========================
# UI: Modals & Buttons
# =========================
class SubmitBoss1Modal(discord.ui.Modal, title="Weekly Submission (Boss #1)"):
    war_power = discord.ui.TextInput(
        label="Species War Power (weekly)",
        placeholder="Example: 1234567",
        required=True,
        max_length=12,
    )
    boss_level = discord.ui.TextInput(
        label="Boss level (20-24)",
        placeholder="Example: 24",
        required=True,
        max_length=2,
    )
    hits = discord.ui.TextInput(
        label="Hits (1-10)",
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
        label="Total damage (millions; decimals ok)",
        placeholder="Example: 24.5 (24.5M) or 534 (534M)",
        required=True,
        max_length=8,
    )

    def __init__(self, week: str):
        super().__init__()
        self.week = week

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        try:
            war_power_val = parse_int("Species war power", str(self.war_power.value))
            if war_power_val < 0:
                raise ValueError("Species war power must be 0 or higher.")

            boss_level, hits, casualties, dmg = parse_boss_entry(
                str(self.boss_level.value),
                str(self.hits.value),
                str(self.casualties.value),
                str(self.damage.value),
            )
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        guild_id = interaction.guild.id
        user_id = interaction.user.id

        # Boss #1 overwrites the user's submission for the week (prevents stale boss #2)
        await clear_user_week(guild_id, self.week, user_id)
        await upsert_power(guild_id, self.week, user_id, war_power_val)
        await upsert_entry(guild_id, self.week, user_id, 1, boss_level, hits, casualties, dmg)

        await interaction.response.send_message(
            f"✅ Saved **Boss #1** for **{self.week}** ({week_range_text(self.week)}).\n"
            f"Add a second boss if you hit another one.",
            view=AfterBoss1View(week=self.week, user_id=user_id),
            ephemeral=True,
        )


class SubmitBoss2Modal(discord.ui.Modal, title="Weekly Submission (Boss #2)"):
    boss_level = discord.ui.TextInput(
        label="Boss level (20-24)",
        placeholder="Example: 23",
        required=True,
        max_length=2,
    )
    hits = discord.ui.TextInput(
        label="Hits (1-10)",
        placeholder="Example: 2",
        required=True,
        max_length=2,
    )
    casualties = discord.ui.TextInput(
        label="Casualties (whole number)",
        placeholder="Example: 800",
        required=True,
        max_length=10,
    )
    damage = discord.ui.TextInput(
        label="Total damage (millions; decimals ok)",
        placeholder="Example: 120.5",
        required=True,
        max_length=8,
    )

    def __init__(self, week: str):
        super().__init__()
        self.week = week

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        try:
            boss_level, hits, casualties, dmg = parse_boss_entry(
                str(self.boss_level.value),
                str(self.hits.value),
                str(self.casualties.value),
                str(self.damage.value),
            )
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        guild_id = interaction.guild.id
        user_id = interaction.user.id

        power, entries = await get_user_week(guild_id, self.week, user_id)
        if power is None or not entries:
            await interaction.response.send_message(
                f"❌ No Boss #1 saved for **{self.week}** yet. Run `/submit` first.",
                ephemeral=True,
            )
            return

        await upsert_entry(guild_id, self.week, user_id, 2, boss_level, hits, casualties, dmg)
        await interaction.response.send_message(
            f"✅ Saved **Boss #2** for **{self.week}** ({week_range_text(self.week)}).",
            ephemeral=True
        )


class AfterBoss1View(discord.ui.View):
    def __init__(self, week: str, user_id: int):
        super().__init__(timeout=600)
        self.week = week
        self.user_id = user_id

    @discord.ui.button(label="Add Boss #2", style=discord.ButtonStyle.primary)
    async def add_boss2(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ Only the submitter can use these buttons.", ephemeral=True)
            return
        await interaction.response.send_modal(SubmitBoss2Modal(week=self.week))

    @discord.ui.button(label="View My Submission", style=discord.ButtonStyle.secondary)
    async def view_mine(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ Only the submitter can use these buttons.", ephemeral=True)
            return
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return

        power, entries = await get_user_week(interaction.guild.id, self.week, interaction.user.id)
        if power is None or not entries:
            await interaction.response.send_message(f"No submission found for **{self.week}**.", ephemeral=True)
            return

        lines = [
            f"**{interaction.user.mention} — {self.week} ({week_range_text(self.week)})**",
            f"Power: **{power}**"
        ]
        for slot, boss, hits, cas, dmg in entries:
            lines.append(f"Boss #{slot}: **{boss}** | hits **{hits}** | casualties **{cas}** | damage **{float(dmg):g}M**")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @discord.ui.button(label="Finish", style=discord.ButtonStyle.success)
    async def finish(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ Only the submitter can use these buttons.", ephemeral=True)
            return
        await interaction.response.send_message("✅ All set. Thanks!", ephemeral=True)


# =========================
# Commands
# =========================
class GameSubmissions(commands.Cog):
    def __init__(self, bot_: commands.Bot):
        self.bot = bot_

    # ---- Player commands ----
    @app_commands.command(name="submit", description="Submit your weekly war power + boss stats (up to 2 bosses).")
    async def submit(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        week = week_id_now()
        await interaction.response.send_modal(SubmitBoss1Modal(week=week))

    @app_commands.command(name="mysubmission", description="View your submission for the current game week.")
    async def mysubmission(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        week = week_id_now()
        power, entries = await get_user_week(interaction.guild.id, week, interaction.user.id)
        if power is None or not entries:
            await interaction.response.send_message(
                f"You don’t have a submission saved for **{week}** ({week_range_text(week)}).\nRun `/submit` to enter it.",
                ephemeral=True,
            )
            return

        lines = [
            f"**Your submission — {week} ({week_range_text(week)})**",
            f"Power: **{power}**",
        ]
        for slot, boss, hits, cas, dmg in entries:
            lines.append(f"Boss #{slot}: **{boss}** | hits **{hits}** | casualties **{cas}** | damage **{float(dmg):g}M**")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="resetmysubmission", description="Erase your submission for the current game week (so you can re-submit).")
    async def resetmysubmission(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        week = week_id_now()
        power, entries = await get_user_week(interaction.guild.id, week, interaction.user.id)
        if power is None and not entries:
            await interaction.response.send_message(
                f"You don’t have anything saved for **{week}** ({week_range_text(week)}).",
                ephemeral=True,
            )
            return

        await clear_user_week(interaction.guild.id, week, interaction.user.id)
        await interaction.response.send_message(
            f"✅ Cleared your submission for **{week}** ({week_range_text(week)}).\nRun `/submit` to enter it again.",
            ephemeral=True,
        )

    @app_commands.command(name="help", description="Show available commands for players and officers.")
    async def help_cmd(self, interaction: discord.Interaction):
        current_week = week_id_now()
        lines = []
        lines.append("**Player commands**")
        lines.append(f"- `/submit` — submit stats for the current game week (**{current_week}**, {week_range_text(current_week)})")
        lines.append(f"- `/mysubmission` — view what you submitted for this week")
        lines.append(f"- `/resetmysubmission` — erase your submission for this week and re-submit")
        lines.append("")

        if is_officer(interaction):
            lines.append(f"**Officer commands** (requires **{OFFICER_ROLE_NAME}**)")
            lines.append(f"- `/week current` — show current game week id and date range")
            lines.append(f"- `/week status [week]` — show expected vs submitted vs missing (expected = roles `{PLAYER_ROLE_PREFIX}*`)")
            lines.append(f"- `/week remind [week] [channel] [note]` — ping missing players to submit")
            lines.append(f"- `/week report [week]` — totals by boss + per-player lines")
            lines.append(f"- `/week export [week]` — download a CSV for the week")
            lines.append(f"- `/week wipe [week]` — wipe that week’s stored data")
        else:
            lines.append("**Officer commands**")
            lines.append(f"- If you have the **{OFFICER_ROLE_NAME}** role, run `/help` again to see officer tools.")

        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    # ---- Officer commands ----
    week_group = app_commands.Group(name="week", description="Officer commands for weekly tracking")

    @week_group.command(name="current", description="Show the current game week id (Saturday start) and date range.")
    async def week_current(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires the **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week_id_now()
        await interaction.response.send_message(
            f"**Current game week:** `{week}`\n**Range:** {week_range_text(week)}\n(Weeks reset Friday → Saturday starts the new week.)",
            ephemeral=True
        )

    @week_group.command(name="status", description="Show who has submitted vs missing (based on Vanguard-B roles).")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_status(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires the **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()

        try:
            expected, submitted_expected, missing = await compute_expected_and_missing(
                interaction.guild, week, PLAYER_ROLE_PREFIX
            )
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        header = (
            f"**Week Status: {week}** ({week_range_text(week)})\n"
            f"Expected (roles `{PLAYER_ROLE_PREFIX}*`): **{len(expected)}**\n"
            f"Submitted: **{len(submitted_expected)}**\n"
            f"Missing: **{len(missing)}**"
        )

        if not missing:
            await interaction.response.send_message(header + "\n✅ Nobody is missing.", ephemeral=True)
            return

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

    @week_group.command(name="remind", description="Ping missing players to submit (based on Vanguard-B roles).")
    @app_commands.describe(
        week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.",
        channel="Channel to post the reminder in (optional; defaults to current channel)",
        note="Optional note (deadline/time/etc.)"
    )
    async def week_remind(
        self,
        interaction: discord.Interaction,
        week: Optional[str] = None,
        channel: Optional[discord.TextChannel] = None,
        note: Optional[str] = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires the **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()
        channel = channel or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if channel is None:
            await interaction.response.send_message("❌ Could not determine a text channel to post in.", ephemeral=True)
            return

        try:
            expected, submitted_expected, missing = await compute_expected_and_missing(
                interaction.guild, week, PLAYER_ROLE_PREFIX
            )
        except ValueError as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return

        if not missing:
            await interaction.response.send_message(
                f"✅ Nobody is missing for **{week}** ({week_range_text(week)}).\n"
                f"Expected: {len(expected)} | Submitted: {len(submitted_expected)}",
                ephemeral=True,
            )
            return

        note_line = f"\n**Note:** {note}" if note else ""
        header = (
            f"📣 **Weekly submission reminder — {week}** ({week_range_text(week)})\n"
            f"Please run **/submit** if you haven’t yet.{note_line}\n\n"
            f"**Missing submissions ({len(missing)}):**"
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
            f"✅ Reminder posted in {channel.mention} for **{week}** ({week_range_text(week)}).\n"
            f"Expected: **{len(expected)}** | Submitted: **{len(submitted_expected)}** | Missing pinged: **{len(missing)}**",
            ephemeral=True,
        )

    @week_group.command(name="report", description="Summarize totals by boss and list players per boss.")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_report(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires the **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()
        rows = await get_week_entries(interaction.guild.id, week)
        if not rows:
            await interaction.response.send_message(f"No entries found for **{week}** ({week_range_text(week)}).", ephemeral=True)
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
                f"<@{user_id}> (slot {slot}) — hits **{hits}**, cas **{casualties}**, dmg **{float(dmg_m):g}M**"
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

    @week_group.command(name="export", description="Export the week to CSV.")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_export(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires the **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                SELECT e.user_id,
                       p.war_power,
                       e.slot,
                       e.boss_level,
                       e.hits,
                       e.casualties,
                       e.damage_millions
                FROM boss_entries e
                LEFT JOIN weekly_power p
                  ON p.guild_id=e.guild_id AND p.week_id=e.week_id AND p.user_id=e.user_id
                WHERE e.guild_id=? AND e.week_id=?
                ORDER BY e.user_id ASC, e.slot ASC
                """,
                (interaction.guild.id, week),
            ) as cur:
                rows = await cur.fetchall()

        if not rows:
            await interaction.response.send_message(f"No entries found for **{week}** ({week_range_text(week)}).", ephemeral=True)
            return

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "week_id", "week_range", "user_id", "user_mention", "war_power",
            "slot", "boss_level", "hits", "casualties", "damage_millions"
        ])
        for user_id, war_power, slot, boss_level, hits, casualties, dmg in rows:
            writer.writerow([week, week_range_text(week), user_id, f"<@{user_id}>", war_power, slot, boss_level, hits, casualties, float(dmg)])

        data = output.getvalue().encode("utf-8")
        file = discord.File(fp=io.BytesIO(data), filename=f"week_{week}_submissions.csv")

        await interaction.response.send_message(f"✅ CSV export for **{week}** ({week_range_text(week)}):", file=file, ephemeral=True)

    @week_group.command(name="wipe", description="Wipe all submissions for a given week.")
    @app_commands.describe(week="Week ID like 2026-02-07 (Saturday start). Optional; defaults to current game week.")
    async def week_wipe(self, interaction: discord.Interaction, week: Optional[str] = None):
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server.", ephemeral=True)
            return
        if not is_officer(interaction):
            await interaction.response.send_message(f"❌ Requires the **{OFFICER_ROLE_NAME}** role.", ephemeral=True)
            return

        week = week or week_id_now()
        async with aiosqlite.connect(DB_PATH) as db:
            cur1 = await db.execute("DELETE FROM boss_entries WHERE guild_id=? AND week_id=?", (interaction.guild.id, week))
            cur2 = await db.execute("DELETE FROM weekly_power WHERE guild_id=? AND week_id=?", (interaction.guild.id, week))
            await db.commit()

        await interaction.response.send_message(
            f"✅ Wiped **{cur1.rowcount}** boss entry row(s) and **{cur2.rowcount}** power row(s) for **{week}** ({week_range_text(week)}).",
            ephemeral=True,
        )


# =========================
# Lifecycle
# =========================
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
    bot.tree.add_command(cog.week_group)


async def main():
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is not set.")
    await setup()
    await bot.start(TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
