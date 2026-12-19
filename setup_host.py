#!/usr/bin/env python3
"""Interactive hosting setup CLI for outlaws-weekly-bot."""

import argparse
import getpass
from pathlib import Path
from typing import Dict, List, Optional


TARGETS = ("discloud", "systemd", "docker", "local")


def render_env(
    token: str = "your_token_here",
    db_path: str = "submissions.db",
    player_role_prefixes: str = "Vanguard-B",
    officer_role_name: str = "Outlaws Managers",
    timezone: str = "America/New_York",
) -> str:
    return (
        f"DISCORD_TOKEN={token}\n"
        f"DB_PATH={db_path}\n"
        f"PLAYER_ROLE_PREFIXES={player_role_prefixes}\n"
        f"OFFICER_ROLE_NAME={officer_role_name}\n"
        f"TIMEZONE={timezone}\n"
    )


def render_discloud_config(
    name: str = "outlaws-weekly-bot",
    ram: int = 100,
    version: str = "latest",
    autorestart: bool = False,
) -> str:
    lines = [
        f"NAME={name}",
        "TYPE=bot",
        "MAIN=bot.py",
        f"RAM={ram}",
        f"VERSION={version}",
    ]
    if autorestart:
        lines.append("AUTORESTART=true")
    return "\n".join(lines) + "\n"


def render_systemd_service(user: str, workdir: str, python_bin: str) -> str:
    return (
        "[Unit]\n"
        "Description=Outlaws Weekly Discord Bot\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"User={user}\n"
        f"WorkingDirectory={workdir}\n"
        f"EnvironmentFile={workdir}/.env\n"
        f"ExecStart={python_bin} {workdir}/bot.py\n"
        "Restart=always\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def render_dockerfile(python_version: str = "3.11") -> str:
    return (
        f"FROM python:{python_version}-slim\n\n"
        "WORKDIR /app\n\n"
        "COPY requirements.txt .\n"
        "RUN pip install --no-cache-dir -r requirements.txt\n\n"
        "COPY bot.py .\n"
        "RUN mkdir -p /app/data\n\n"
        'CMD ["python", "bot.py"]\n'
    )


def render_docker_compose() -> str:
    return (
        "services:\n"
        "  bot:\n"
        "    build: .\n"
        "    container_name: outlaws-weekly-bot\n"
        "    restart: unless-stopped\n"
        "    env_file:\n"
        "      - .env\n"
        "    environment:\n"
        "      - DB_PATH=/app/data/submissions.db\n"
        "    volumes:\n"
        "      - ./data:/app/data\n"
    )


def apply_target(target: str, root_dir: Path, config: Optional[Dict] = None) -> List[Path]:
    if target not in TARGETS:
        raise ValueError(f"Unsupported target: {target}. Must be one of {', '.join(TARGETS)}.")

    cfg = dict(config or {})
    written: List[Path] = []
    root_dir.mkdir(parents=True, exist_ok=True)

    if target == "discloud":
        dc_path = root_dir / "discloud.config"
        dc_path.write_text(
            render_discloud_config(
                name=cfg.get("name", "outlaws-weekly-bot"),
                ram=int(cfg.get("ram", 100)),
                version=cfg.get("version", "latest"),
                autorestart=bool(cfg.get("autorestart", False)),
            ),
            encoding="utf-8",
        )
        written.append(dc_path)

    elif target == "systemd":
        deploy_dir = root_dir / "deploy"
        deploy_dir.mkdir(parents=True, exist_ok=True)
        svc_path = deploy_dir / "outlaws-weekly-bot.service"
        svc_path.write_text(
            render_systemd_service(
                user=cfg.get("user", getpass.getuser()),
                workdir=cfg.get("workdir", str(root_dir)),
                python_bin=cfg.get("python_bin", "/usr/bin/python3"),
            ),
            encoding="utf-8",
        )
        written.append(svc_path)

    elif target == "docker":
        df_path = root_dir / "Dockerfile"
        df_path.write_text(
            render_dockerfile(python_version=cfg.get("python_version", "3.11")),
            encoding="utf-8",
        )
        written.append(df_path)

        dc_path = root_dir / "docker-compose.yml"
        dc_path.write_text(render_docker_compose(), encoding="utf-8")
        written.append(dc_path)

    if cfg.get("write_env", True):
        default_db = "/app/data/submissions.db" if target == "docker" else "submissions.db"
        env_path = root_dir / ".env"
        env_path.write_text(
            render_env(
                token=cfg.get("token", "your_token_here"),
                db_path=cfg.get("db_path", default_db),
                player_role_prefixes=cfg.get("player_role_prefixes", "Vanguard-B"),
                officer_role_name=cfg.get("officer_role_name", "Outlaws Managers"),
                timezone=cfg.get("timezone", "America/New_York"),
            ),
            encoding="utf-8",
        )
        written.append(env_path)

    return written


def _prompt(label: str, default: str) -> str:
    raw = input(f"{label} [{default}]: ").strip()
    return raw if raw else default


def _prompt_bool(label: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    raw = input(f"{label} ({hint}): ").strip().lower()
    if not raw:
        return default
    return raw in ("y", "yes", "1", "true")


def _print_next_steps(target: str, root_dir: Path) -> None:
    print("\nNext steps:")
    if target == "discloud":
        print("  1. Ensure .env has your DISCORD_TOKEN (or set env vars in the Discloud dashboard).")
        print("  2. Zip bot.py, requirements.txt, discloud.config (and .env if used) and upload to Discloud.")
    elif target == "systemd":
        svc = root_dir / "deploy" / "outlaws-weekly-bot.service"
        print(f"  1. Copy service file: sudo cp {svc} /etc/systemd/system/outlaws-weekly-bot.service")
        print("  2. Enable & start:    sudo systemctl daemon-reload && sudo systemctl enable --now outlaws-weekly-bot")
        print("  3. View logs:         journalctl -u outlaws-weekly-bot -f")
    elif target == "docker":
        print("  1. Ensure .env has your DISCORD_TOKEN.")
        print("  2. Start container:   docker compose up -d --build")
        print("  3. View logs:         docker compose logs -f")
    else:
        print("  1. Ensure .env has your DISCORD_TOKEN.")
        print("  2. Install deps:      pip install -r requirements.txt")
        print("  3. Run bot:           python3 bot.py")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Configure hosting files for outlaws-weekly-bot.")
    parser.add_argument("--target", choices=TARGETS, help="Hosting target to generate files for.")
    parser.add_argument("--non-interactive", action="store_true", help="Use defaults without prompting.")
    parser.add_argument("--root", default=".", help="Project root directory (default: current directory).")
    args = parser.parse_args(argv)

    root_dir = Path(args.root).resolve()
    target = args.target

    if not target and not args.non_interactive:
        print("Select hosting target:")
        print("  1) Discloud (discloud.config)")
        print("  2) Linux VM / Self-Host (systemd service)")
        print("  3) Docker / Docker Compose")
        print("  4) Local Development (.env only)")
        choice = input("Choice [1-4]: ").strip()
        mapping = {"1": "discloud", "2": "systemd", "3": "docker", "4": "local"}
        target = mapping.get(choice)
        if not target:
            print("Invalid choice.")
            return 1
    elif not target:
        target = "local"

    cfg: Dict = {}
    if args.non_interactive:
        cfg["write_env"] = True
    else:
        if target == "discloud":
            cfg["name"] = _prompt("Discloud app name", "outlaws-weekly-bot")
            cfg["ram"] = int(_prompt("RAM limit in MB (100 for free tier)", "100"))
            cfg["autorestart"] = _prompt_bool("Enable AUTORESTART=true (paid plans)", default=False)
        elif target == "systemd":
            cfg["user"] = _prompt("Linux user to run service", getpass.getuser())
            cfg["workdir"] = _prompt("Working directory", str(root_dir))
            cfg["python_bin"] = _prompt("Python executable path", "/usr/bin/python3")

        env_path = root_dir / ".env"
        write_env = True
        if env_path.exists():
            write_env = _prompt_bool(".env already exists. Overwrite it?", default=False)
        cfg["write_env"] = write_env
        if write_env:
            cfg["token"] = _prompt("DISCORD_TOKEN", "your_token_here")
            default_db = "/app/data/submissions.db" if target == "docker" else "submissions.db"
            cfg["db_path"] = _prompt("DB_PATH", default_db)
            cfg["player_role_prefixes"] = _prompt("PLAYER_ROLE_PREFIXES", "Vanguard-B")
            cfg["officer_role_name"] = _prompt("OFFICER_ROLE_NAME", "Outlaws Managers")
            cfg["timezone"] = _prompt("TIMEZONE", "America/New_York")

    written = apply_target(target, root_dir, cfg)
    print("\nGenerated:")
    for p in written:
        print(f"  - {p}")
    _print_next_steps(target, root_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
