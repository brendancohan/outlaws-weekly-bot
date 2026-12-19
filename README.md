# Outlaws Weekly Submissions Bot

A Discord bot for tracking weekly player progress in Species War.

This bot helps alliance leadership collect structured weekly submissions from players, including:

- Species War Power (in millions)
- Leadership
- Backup Minions
- Boss participation (boss level, hits, casualties, damage)

It also provides officer tools to identify missing submissions, post reminders, and export reports.

---

## ✅ Features

### Player Commands

| Command | Purpose |
|--------|---------|
| `/swstats` | Submit weekly stats (Power, Leadership, Backup Minions) |
| `/boss` | Submit boss performance (up to 2 bosses per week) |
| `/mysubmission` | View your current week's submissions |
| `/resetmystats` | Clear your stats submission for the week |
| `/resetmybosses` | Clear all boss entries for the week |
| `/help` | Show available commands |

---

### Officer Commands (Managers Only)

Officer commands are restricted to members with the role:

**Outlaws Managers**

| Command | Purpose |
|--------|---------|
| `/week current` | Show the current game week ID (Saturday–Friday cycle) |
| `/week status kind:[stats\|boss\|both]` | Show who is missing submissions |
| `/week remind kind:[stats\|boss\|both]` | Ping missing players in a channel |
| `/week reminders` | Configure automatic reminders (channel + DM), roster roles, and Friday Wall of Shame |
| `/week report` | Boss totals + per-player breakdown |
| `/week statsreport` | Stats-only report sorted by power + missing list |
| `/week export` | Export all weekly data to CSV |
| `/week wipe` | Wipe all data for a given week |

---

## 📅 Game Week Definition

Species War weeks run on a **Saturday → Friday** schedule.

- New week begins **Saturday 00:00 America/New_York** (configurable via `TIMEZONE`)
- Default automatic reminders (`America/New_York`, configurable via `/week reminders`):
  - **First Reminder:** Thursday 09:00 (channel ping + DM)
  - **Last Reminder:** Thursday 20:00 (channel ping + DM)
  - **Wall of Shame:** Friday 09:00 (channel ping only, no DM)
- Week ID is stored as the Saturday start date:

Example:

