# Outlaws Weekly Bot

## Overview
- **Purpose:** Discord bot for tracking weekly Species War player stats, boss performance, automated reminders (channel pings + DMs), and a Friday Wall of Shame for alliance leadership.
- **Primary Stack:** Python 3.11 (Discloud), `discord.py==2.4.0`, `aiosqlite==0.20.0`, `python-dotenv==1.0.1`, SQLite.

## Commands
- **Install / Setup:** `pip install -r requirements.txt` (copy `.env.example` to `.env` and set `DISCORD_TOKEN`)
- **Run / Dev:** `python3 bot.py`
- **Hosting Setup:** `python3 setup_host.py`
- **Syntax Check:** `python3 -m py_compile bot.py setup_host.py`
- **Test:** `python3 -m unittest discover -s tests -v` (uses lightweight `discord`/`aiosqlite` stubs so tests run without external deps installed)

## Repository Layout
- `bot.py` — Single-file Discord bot, SQLite schema/queries, slash commands, reminder scheduler (`reminder_loop`), and manager UI (`ReminderConfigView`).
- `setup_host.py` — Interactive hosting setup CLI for generating `.env` and config files for Discloud, `systemd`, Docker, or local dev.
- `tests/test_reminders.py` — Unit tests for schedule parsing, timezone rollover, DB persistence, multi-role roster resolution, and reminder/Wall of Shame delivery.
- `tests/test_setup_host.py` — Unit tests for `setup_host.py` target generation.
- `discloud.config` — Discloud deployment manifest (`TYPE=bot`, `MAIN=bot.py`, `RAM=100`, `VERSION=latest`).
- `requirements.txt` — Pinned runtime dependencies.
- `.env.example` — Environment variable template (`DISCORD_TOKEN`, `DB_PATH`, `PLAYER_ROLE_PREFIXES`, `OFFICER_ROLE_NAME`, `TIMEZONE`).
- `README.md` — Player and officer command reference.
- `TODO.md` — Tracked backlog of planned features, deferred work, and open decisions.

## Project-Specific Conventions & Guardrails
- **Secrets & Local State:** Never commit `.env`, `*.db` (`submissions.db`), or `data/`. Keep runtime dependencies lean in `requirements.txt` (dev/QA tools belong in a separate dev file if added).
- **Discord Intents & Permissions:** Keep `intents.members = True` (required for `guild.fetch_members`) and `intents.message_content = False`. All `/week ...` commands and UI callbacks must enforce `is_officer(interaction)` (`OFFICER_ROLE_NAME`).
- **Interaction Timeouts:** Call `await interaction.response.defer(...)` before `guild.fetch_members()` or multi-query DB work to avoid Discord's 3-second timeout.
- **Roster Single Source of Truth:** Always resolve expected submitters through `get_expected_roster(guild)` (uses configured `role_ids` from `/week reminders`, falling back to `PLAYER_ROLE_PREFIXES`).
- **Reminder Rules:** Default timezone is `America/New_York` (`TIMEZONE`). Slots `first` and `last` post channel pings and send DMs (catching `discord.Forbidden`/`discord.HTTPException` with a `0.5s` rate-limit delay); slot `shame` (Wall of Shame) posts channel pings only and **never** sends DMs. Always record runs in `reminder_runs` for idempotency across restarts.
- **SQLite Safety:** Use parameterized queries only. Any new column added to an existing table must include a backwards-compatible `PRAGMA table_info` / `ALTER TABLE` migration in `init_db()`.
- **Verification:** Run `python3 -m py_compile bot.py setup_host.py` and `python3 -m unittest discover -s tests -v` after any code change.
