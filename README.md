# Outlaws Weekly Submissions Bot

A Discord bot for tracking weekly player progress in **Species War**.

It collects structured weekly submissions from players—**Species War Power (in millions)**, **Leadership**, **Backup Minions**, and up to **2 Boss entries** (level, hits, casualties, damage)—and gives alliance managers automated reminders, a Friday Wall of Shame, status dashboards, and CSV exports.

---

## Commands

### Player Commands

All player commands respond ephemerally (only visible to the caller).

| Command | Purpose |
|---|---|
| `/swstats` | Submit weekly stats (Species War Power, Leadership, Backup Minions) |
| `/swstatscompare` | Compare your stats against a prior week or your original submission |
| `/boss [slot]` | Submit boss performance (up to 2 bosses per week; auto-picks next slot) |
| `/mysubmission` | View your stats and boss entries for the current week |
| `/resetmystats` | Clear your stats submission for the current week |
| `/resetmybosses` | Clear all boss entries for the current week |
| `/help` | Show available commands |

### Officer Commands (Managers Only)

Restricted to members with `OFFICER_ROLE_NAME` (default: **`Outlaws Managers`**).

| Command | Purpose |
|---|---|
| `/week current` | Show the current game week ID (Saturday–Friday cycle) |
| `/week dashboard` | At-a-glance status board (submitted/missing counts, mentions, boss totals) |
| `/week status kind:[stats\|boss\|both]` | Show who is missing submissions |
| `/week remind kind:[stats\|boss\|both]` | Manually ping missing players in a channel |
| `/week reminders` | Interactive UI to configure automatic reminders, roster roles, and Wall of Shame |
| `/week report` | Boss totals + per-player breakdown |
| `/week statsreport` | Stats-only report sorted by power + missing list |
| `/week export` | Export all weekly stats and boss data to CSV |
| `/week wipe` | Wipe all stats and boss data for a given week |

---

## Game Week & Automatic Reminders

- **Week Cycle:** **Saturday 00:00 → Friday** in `TIMEZONE` (default: `America/New_York`).
- **Week ID:** Stored as the Saturday start date in `YYYY-MM-DD` format (for example, `2026-12-19`).

### Default Automatic Schedule (`America/New_York`)

| Slot | Default Time | Behavior |
|---|---|---|
| **First Reminder** | Thursday `09:00` | Pings missing players in the configured channel **and** sends each a DM |
| **Last Reminder** | Thursday `20:00` | Pings missing players in the configured channel **and** sends each a DM |
| **Wall of Shame** | Friday `09:00` | Pings missing players in the configured channel **only** (no DMs) |

### Configuring `/week reminders`

1. Run `/week reminders` in your server.
2. **Select reminder channel** from the channel dropdown.
3. **Select roster roles** (multi-select) to define which Discord roles are required to submit. If none are selected, the bot falls back to roles matching `PLAYER_ROLE_PREFIXES` (default: `Vanguard-B*`).
4. **Select submission kind** (`Both`, `Stats only`, or `Boss only`).
5. Click **Edit First**, **Edit Last**, or **Edit Wall of Shame** to change any day/time (accepts formats like `Thursday` / `Thu` and `09:00` / `8:00 PM` / `2000`).
6. Click **Enable** to turn on the automatic schedule.

---

## Discord Bot Prerequisites

In the [Discord Developer Portal](https://discord.com/developers/applications):
1. Create an application and a **Bot**, then copy the **Bot Token**.
2. Under **Bot → Privileged Gateway Intents**, enable **Server Members Intent** (required to enumerate roster roles).
3. Under **OAuth2 → URL Generator**, select scopes `bot` and `applications.commands`, and grant **View Channels** and **Send Messages** permissions.

---

## Hosting Setup (`setup_host.py`)

Run the interactive setup script to generate `.env` and deployment files for your chosen host:

```bash
python3 setup_host.py
```

You can also run it non-interactively with `--target <discloud|systemd|docker|local> --non-interactive`.

### Hosting Options

- **Linux VM / Self-Host (`systemd`)** *(Recommended for free 24/7 hosting — e.g. Oracle Cloud Always Free, GCP `e2-micro`, or Raspberry Pi)*
  1. Run `python3 setup_host.py` and choose **Linux VM / Self-Host (systemd)**.
  2. Install dependencies: `pip install -r requirements.txt`.
  3. Install and start the generated service:
     ```bash
     sudo cp deploy/outlaws-weekly-bot.service /etc/systemd/system/outlaws-weekly-bot.service
     sudo systemctl daemon-reload && sudo systemctl enable --now outlaws-weekly-bot
     ```
- **Docker / Docker Compose**
  1. Run `python3 setup_host.py` and choose **Docker / Docker Compose**.
  2. Start the container (persists SQLite in `./data:/app/data`):
     ```bash
     docker compose up -d --build
     ```
- **Discloud**
  1. Run `python3 setup_host.py` and choose **Discloud** (updates `discloud.config` with `TYPE=bot`, `MAIN=bot.py`, `RAM=100`, `VERSION=latest`).
  2. Zip `bot.py`, `requirements.txt`, `discloud.config` (and `.env` if not using dashboard env vars) and upload to Discloud.
  > **Note on Discloud Free Tier:** Limited to **100 MB RAM** and does **not** include auto-restart on crash (`AUTORESTART=true`) or automated backups for `submissions.db`. Export data periodically with `/week export`.
- **Local Development**
  ```bash
  python3 setup_host.py --target local
  pip install -r requirements.txt
  python3 bot.py
  ```

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DISCORD_TOKEN` | *(required)* | Discord bot token |
| `DB_PATH` | `submissions.db` | Path to SQLite database file |
| `PLAYER_ROLE_PREFIXES` | `Vanguard-B` | Comma-separated role prefixes used when no roles are selected in `/week reminders` |
| `OFFICER_ROLE_NAME` | `Outlaws Managers` | Exact Discord role name required for `/week ...` commands |
| `TIMEZONE` | `America/New_York` | IANA timezone for week rollover and reminder schedules |

---

## Development & Testing

```bash
python3 -m py_compile bot.py setup_host.py
python3 -m unittest discover -s tests -v
```
