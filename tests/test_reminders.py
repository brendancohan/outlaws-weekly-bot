import asyncio
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, MagicMock


def _install_stubs():
    # Minimal aiosqlite stub backed by sqlite3
    aiosqlite_mod = types.ModuleType("aiosqlite")

    class _CursorWrapper:
        def __init__(self, cur):
            self._cur = cur

        @property
        def rowcount(self):
            return self._cur.rowcount

        async def fetchone(self):
            return self._cur.fetchone()

        async def fetchall(self):
            return self._cur.fetchall()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def __await__(self):
            async def _coro():
                return self

            return _coro().__await__()

    class _ConnWrapper:
        def __init__(self, path):
            self._conn = sqlite3.connect(path)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self._conn.close()

        def execute(self, sql, params=()):
            cur = self._conn.execute(sql, params)
            return _CursorWrapper(cur)

        async def executescript(self, sql):
            self._conn.executescript(sql)

        async def commit(self):
            self._conn.commit()

    aiosqlite_mod.connect = lambda path: _ConnWrapper(path)
    sys.modules["aiosqlite"] = aiosqlite_mod

    # Minimal discord stub
    discord_mod = types.ModuleType("discord")

    class _Forbidden(Exception):
        pass

    class _HTTPException(Exception):
        pass

    class _TextChannel:
        pass

    class _ChannelType:
        text = "text"

    class _SelectOption:
        def __init__(self, **kwargs):
            pass

    class _ButtonStyle:
        success = 1
        danger = 2
        secondary = 3

    class _Color:
        @staticmethod
        def green():
            return 0x00FF00

        @staticmethod
        def orange():
            return 0xFFA500

    class _Embed:
        def __init__(self, **kwargs):
            self.fields = []

        def add_field(self, **kwargs):
            self.fields.append(kwargs)

    class _Intents:
        @staticmethod
        def default():
            return types.SimpleNamespace(message_content=False, members=False)

    discord_mod.Forbidden = _Forbidden
    discord_mod.HTTPException = _HTTPException
    discord_mod.TextChannel = _TextChannel
    discord_mod.ChannelType = _ChannelType
    discord_mod.SelectOption = _SelectOption
    discord_mod.ButtonStyle = _ButtonStyle
    discord_mod.Color = _Color
    discord_mod.Embed = _Embed
    discord_mod.Intents = _Intents
    discord_mod.Interaction = object
    discord_mod.Guild = object
    discord_mod.File = object

    ui_mod = types.ModuleType("discord.ui")

    class _Modal:
        def __init_subclass__(cls, **kwargs):
            pass

        def __init__(self, **kwargs):
            pass

    class _View:
        def __init__(self, **kwargs):
            pass

    class _TextInput:
        def __init__(self, **kwargs):
            self.default = None

    ui_mod.Modal = _Modal
    ui_mod.View = _View
    ui_mod.TextInput = _TextInput
    ui_mod.channel_select = lambda **kwargs: (lambda fn: fn)
    ui_mod.role_select = lambda **kwargs: (lambda fn: fn)
    ui_mod.select = lambda **kwargs: (lambda fn: fn)
    ui_mod.button = lambda **kwargs: (lambda fn: fn)
    discord_mod.ui = ui_mod

    app_cmds = types.ModuleType("discord.app_commands")
    app_cmds.command = lambda **kwargs: (lambda fn: fn)
    app_cmds.describe = lambda **kwargs: (lambda fn: fn)
    app_cmds.AppCommandError = Exception

    class _Group:
        def __init__(self, **kwargs):
            pass

        def command(self, **kwargs):
            return lambda fn: fn

    app_cmds.Group = _Group
    discord_mod.app_commands = app_cmds

    ext_mod = types.ModuleType("discord.ext")
    cmds_mod = types.ModuleType("discord.ext.commands")

    class _Cog:
        pass

    class _Bot:
        def __init__(self, **kwargs):
            self.tree = types.SimpleNamespace(error=lambda fn: fn)

        def event(self, fn):
            return fn

    cmds_mod.Cog = _Cog
    cmds_mod.Bot = _Bot

    tasks_mod = types.ModuleType("discord.ext.tasks")

    def _loop(**kwargs):
        def decorator(fn):
            fn.before_loop = lambda bfn: bfn
            fn.is_running = lambda: False
            fn.start = lambda: None
            return fn

        return decorator

    tasks_mod.loop = _loop
    ext_mod.commands = cmds_mod
    ext_mod.tasks = tasks_mod

    sys.modules["discord"] = discord_mod
    sys.modules["discord.ui"] = ui_mod
    sys.modules["discord.app_commands"] = app_cmds
    sys.modules["discord.ext"] = ext_mod
    sys.modules["discord.ext.commands"] = cmds_mod
    sys.modules["discord.ext.tasks"] = tasks_mod


_install_stubs()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot  # noqa: E402
import discord  # noqa: E402


class TestReminders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        bot.DB_PATH = self.tmp.name
        asyncio.run(bot.init_db())

    def tearDown(self):
        if os.path.exists(self.tmp.name):
            os.unlink(self.tmp.name)

    def test_parse_weekday_and_time(self):
        self.assertEqual(bot.parse_weekday("Thursday"), 3)
        self.assertEqual(bot.parse_weekday("thurs"), 3)
        self.assertEqual(bot.parse_weekday("Fri"), 4)
        with self.assertRaises(ValueError):
            bot.parse_weekday("Funday")

        self.assertEqual(bot.parse_time_hm("09:00"), (9, 0))
        self.assertEqual(bot.parse_time_hm("2000"), (20, 0))
        self.assertEqual(bot.parse_time_hm("8:30 PM"), (20, 30))
        self.assertEqual(bot.parse_time_hm("12am"), (0, 0))
        with self.assertRaises(ValueError):
            bot.parse_time_hm("25:00")

    def test_scheduled_dt_for_week_eastern(self):
        # Week starting Sat 2026-12-19 -> Thu is 2026-12-24, Fri is 2026-12-25
        thu = bot.scheduled_dt_for_week("2026-12-19", 3, 9, 0)
        fri = bot.scheduled_dt_for_week("2026-12-19", 4, 9, 0)
        self.assertEqual(thu.strftime("%Y-%m-%d %H:%M"), "2026-12-24 09:00")
        self.assertEqual(fri.strftime("%Y-%m-%d %H:%M"), "2026-12-25 09:00")
        self.assertEqual(thu.tzinfo.key, "America/New_York")

    def test_reminder_config_and_runs_db(self):
        cfg = asyncio.run(bot.get_reminder_config(123))
        self.assertFalse(cfg["enabled"])
        self.assertEqual((cfg["first_day"], cfg["first_hour"], cfg["first_minute"]), (3, 9, 0))
        self.assertEqual((cfg["last_day"], cfg["last_hour"], cfg["last_minute"]), (3, 20, 0))
        self.assertEqual((cfg["shame_day"], cfg["shame_hour"], cfg["shame_minute"]), (4, 9, 0))

        cfg["enabled"] = True
        cfg["channel_id"] = 999
        asyncio.run(bot.upsert_reminder_config(cfg))
        enabled = asyncio.run(bot.get_all_enabled_reminder_configs())
        self.assertEqual(len(enabled), 1)
        self.assertEqual(enabled[0]["channel_id"], 999)

        self.assertFalse(asyncio.run(bot.has_reminder_run(123, "2026-12-19", "first")))

    def test_role_ids_persistence_and_roster_resolution(self):
        cfg = asyncio.run(bot.get_reminder_config(123))
        self.assertEqual(cfg["role_ids"], [])
        cfg["role_ids"] = [10, 20]
        asyncio.run(bot.upsert_reminder_config(cfg))
        reloaded = asyncio.run(bot.get_reminder_config(123))
        self.assertEqual(reloaded["role_ids"], [10, 20])

        role_a = types.SimpleNamespace(id=10, name="Alpha")
        role_b = types.SimpleNamespace(id=20, name="Beta")
        role_other = types.SimpleNamespace(id=30, name="Guest")
        role_prefix = types.SimpleNamespace(id=40, name="Vanguard-B1")

        members = [
            types.SimpleNamespace(id=1, bot=False, roles=[role_a]),
            types.SimpleNamespace(id=2, bot=False, roles=[role_b]),
            types.SimpleNamespace(id=3, bot=False, roles=[role_other]),
            types.SimpleNamespace(id=4, bot=True, roles=[role_a]),
            types.SimpleNamespace(id=5, bot=False, roles=[role_prefix]),
        ]

        class _FakeGuild:
            roles = [role_a, role_b, role_other, role_prefix]

            def get_role(self, rid):
                return {r.id: r for r in self.roles}.get(rid)

            async def fetch_members(self, limit=None):
                for m in members:
                    yield m

        guild = _FakeGuild()
        # Explicit multi-role selection
        expected = asyncio.run(bot.compute_expected_members(guild, ["Vanguard-B"], role_ids=[10, 20]))
        self.assertEqual(expected, {1, 2})

        # Fallback to prefix when role_ids is empty
        expected_fallback = asyncio.run(bot.compute_expected_members(guild, ["Vanguard-B"], role_ids=[]))
        self.assertEqual(expected_fallback, {5})
        asyncio.run(bot.mark_reminder_run(123, "2026-12-19", "first"))
        self.assertTrue(asyncio.run(bot.has_reminder_run(123, "2026-12-19", "first")))
        asyncio.run(bot.clear_reminder_run(123, "2026-12-19", "first"))
        self.assertFalse(asyncio.run(bot.has_reminder_run(123, "2026-12-19", "first")))

    def test_role_ids_persistence_and_roster_resolution(self):
        cfg = asyncio.run(bot.get_reminder_config(123))
        self.assertEqual(cfg["role_ids"], [])
        cfg["role_ids"] = [10, 20]
        asyncio.run(bot.upsert_reminder_config(cfg))
        reloaded = asyncio.run(bot.get_reminder_config(123))
        self.assertEqual(reloaded["role_ids"], [10, 20])

        role_a = types.SimpleNamespace(id=10, name="Alpha")
        role_b = types.SimpleNamespace(id=20, name="Beta")
        role_other = types.SimpleNamespace(id=30, name="Guest")
        role_prefix = types.SimpleNamespace(id=40, name="Vanguard-B1")

        members = [
            types.SimpleNamespace(id=1, bot=False, roles=[role_a]),
            types.SimpleNamespace(id=2, bot=False, roles=[role_b]),
            types.SimpleNamespace(id=3, bot=False, roles=[role_other]),
            types.SimpleNamespace(id=4, bot=True, roles=[role_a]),
            types.SimpleNamespace(id=5, bot=False, roles=[role_prefix]),
        ]

        class _FakeGuild:
            roles = [role_a, role_b, role_other, role_prefix]

            def get_role(self, rid):
                return {r.id: r for r in self.roles}.get(rid)

            async def fetch_members(self, limit=None):
                for m in members:
                    yield m

        guild = _FakeGuild()
        # Explicit multi-role selection
        expected = asyncio.run(bot.compute_expected_members(guild, ["Vanguard-B"], role_ids=[10, 20]))
        self.assertEqual(expected, {1, 2})

        # Fallback to prefix when role_ids is empty
        expected_fallback = asyncio.run(bot.compute_expected_members(guild, ["Vanguard-B"], role_ids=[]))
        self.assertEqual(expected_fallback, {5})

    def test_send_scheduled_reminder_dm_vs_shame(self):
        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock()

        m1 = MagicMock()
        m1.send = AsyncMock()
        m2 = MagicMock()
        m2.send = AsyncMock(side_effect=discord.Forbidden())

        guild = MagicMock()
        guild.id = 123
        guild.name = "Outlaws"
        guild.get_channel.return_value = channel
        guild.get_member.side_effect = lambda uid: {101: m1, 102: m2}.get(uid)

        cfg = bot.default_reminder_config(123)
        cfg["enabled"] = True
        cfg["channel_id"] = 555

        orig_compute = bot.compute_missing_for_kind
        bot.compute_missing_for_kind = AsyncMock(return_value=([101, 102], set(), set()))
        try:
            missing, dm_sent, dm_failed = asyncio.run(
                bot.send_scheduled_reminder(guild, cfg, "2026-12-19", "first")
            )
            self.assertEqual((missing, dm_sent, dm_failed), (2, 1, 1))
            self.assertEqual(channel.send.await_count, 1)
            self.assertIn("Weekly First Reminder", channel.send.await_args.args[0])
            self.assertIn("<@101>", channel.send.await_args.args[0])
            self.assertIn("<@102>", channel.send.await_args.args[0])

            channel.send.reset_mock()
            m1.send.reset_mock()
            m2.send.reset_mock()

            missing, dm_sent, dm_failed = asyncio.run(
                bot.send_scheduled_reminder(guild, cfg, "2026-12-19", "shame")
            )
            self.assertEqual((missing, dm_sent, dm_failed), (2, 0, 0))
            self.assertEqual(channel.send.await_count, 1)
            self.assertIn("Wall of Shame", channel.send.await_args.args[0])
            self.assertEqual(m1.send.await_count, 0)
            self.assertEqual(m2.send.await_count, 0)
        finally:
            bot.compute_missing_for_kind = orig_compute


if __name__ == "__main__":
    unittest.main()
