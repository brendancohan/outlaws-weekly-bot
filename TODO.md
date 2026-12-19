# TODO

## Planned Features
- Add clickable **Submit Stats** / **Submit Boss** buttons directly onto reminder messages.
- Add previous-week grace period or officer proxy submission (`/week submitstats`, `/week submitboss`).
- Pre-fill `StatsModal` inputs with the player's prior week values.
- Optional separate channel selector for the Wall of Shame vs. regular reminders.
- Auto-updating pinned weekly progress dashboard.

## Hardening / Tech Debt
- Add `await interaction.response.defer(...)` to `/week status`, `/week statsreport`, and `/week export` to prevent 3-second timeouts on larger servers.
- Add baseline dev-only QA tooling (`ruff`, `basedpyright`, `pytest` + `pytest-cov`, `pip-audit`) and a GitHub Actions CI workflow (`.github/workflows/ci.yml` with `gitleaks`).

## Open Decisions
- Should `/resetmystats` and `/week wipe` also clear `weekly_stats_history`?
- Should players have an opt-out command (e.g., `/dmreminders off`) for DM reminders?
