import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import setup_host  # noqa: E402


class TestSetupHost(unittest.TestCase):
    def test_discloud_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            written = setup_host.apply_target(
                "discloud",
                root,
                {"name": "my-bot", "ram": 100, "autorestart": True, "token": "abc"},
            )
            self.assertIn(root / "discloud.config", written)
            self.assertIn(root / ".env", written)
            dc = (root / "discloud.config").read_text(encoding="utf-8")
            self.assertIn("NAME=my-bot", dc)
            self.assertIn("TYPE=bot", dc)
            self.assertIn("RAM=100", dc)
            self.assertIn("VERSION=latest", dc)
            self.assertIn("AUTORESTART=true", dc)
            self.assertIn("DISCORD_TOKEN=abc", (root / ".env").read_text(encoding="utf-8"))

    def test_systemd_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setup_host.apply_target(
                "systemd",
                root,
                {"user": "ubuntu", "workdir": "/opt/bot", "python_bin": "/opt/bot/.venv/bin/python"},
            )
            svc = (root / "deploy" / "outlaws-weekly-bot.service").read_text(encoding="utf-8")
            self.assertIn("User=ubuntu", svc)
            self.assertIn("Restart=always", svc)
            self.assertIn("ExecStart=/opt/bot/.venv/bin/python /opt/bot/bot.py", svc)

    def test_docker_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setup_host.apply_target("docker", root)
            df = (root / "Dockerfile").read_text(encoding="utf-8")
            compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
            env = (root / ".env").read_text(encoding="utf-8")
            self.assertIn("FROM python:3.11-slim", df)
            self.assertIn("./data:/app/data", compose)
            self.assertIn("DB_PATH=/app/data/submissions.db", env)

    def test_local_target_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc = setup_host.main(["--target", "local", "--non-interactive", "--root", tmp])
            self.assertEqual(rc, 0)
            env = (Path(tmp) / ".env").read_text(encoding="utf-8")
            self.assertIn("TIMEZONE=America/New_York", env)


if __name__ == "__main__":
    unittest.main()
