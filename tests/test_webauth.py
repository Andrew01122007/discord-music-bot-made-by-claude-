import asyncio
import types
import unittest
from unittest import mock

from core import updater, webauth


def _req(remote="127.0.0.1", headers=None, cookies=None, path="/api/state", query=None):
    return types.SimpleNamespace(remote=remote, headers=headers or {}, cookies=cookies or {},
                                 path=path, query=query or {})


class LocalTrustTests(unittest.TestCase):
    def test_direct_local(self):
        self.assertTrue(webauth.is_local(_req()))
        self.assertTrue(webauth.is_local(_req("::1")))

    def test_through_tunnel_or_remote(self):
        self.assertFalse(webauth.is_local(_req(headers={"Cf-Connecting-Ip": "1.2.3.4"})))
        self.assertFalse(webauth.is_local(_req(headers={"X-Forwarded-For": "1.2.3.4"})))
        self.assertFalse(webauth.is_local(_req("192.168.1.20")))

    def test_disabled(self):
        with mock.patch.object(webauth, "TRUST_LOCAL", False):
            self.assertFalse(webauth.is_local(_req()))


class SessionTests(unittest.TestCase):
    def test_cookie_bearer_and_ws_query(self):
        sid = webauth.create_session("42", "Amy", "")
        self.assertEqual(webauth.session_user(_req(cookies={webauth.COOKIE: sid}))["id"], "42")
        self.assertEqual(webauth.session_user(_req(headers={"Authorization": "Bearer " + sid}))["id"], "42")
        self.assertEqual(webauth.session_user(_req(path="/ws", query={"sid": sid}))["id"], "42")
        self.assertIsNone(webauth.session_user(_req(query={"sid": sid})))   # 只有 /ws 接受網址參數
        webauth.drop_session(sid)
        self.assertIsNone(webauth.session_user(_req(cookies={webauth.COOKIE: sid})))


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.bot_vc = types.SimpleNamespace(id=10, name="音樂")
        self.other_vc = types.SimpleNamespace(id=11, name="聊天")

        def member(voice=None, manage=False):
            return types.SimpleNamespace(
                voice=types.SimpleNamespace(channel=voice) if voice else None,
                guild_permissions=types.SimpleNamespace(manage_guild=manage))
        self.members = {1: member(self.bot_vc), 2: member(self.other_vc), 3: member(None, manage=True)}
        self.guild = types.SimpleNamespace(
            get_member=lambda uid: self.members.get(uid),
            voice_client=types.SimpleNamespace(channel=self.bot_vc))
        self.bot = types.SimpleNamespace(is_owner=self._is_owner)

    async def _is_owner(self, obj):
        return obj.id == 99

    def err(self, actor):
        return asyncio.run(webauth.control_error(self.bot, actor, self.guild))

    def test_rules(self):
        self.assertIsNone(self.err(webauth.Actor(True, None)))          # 本機
        self.assertIsNone(self.err(webauth.Actor(False, "1")))          # 同語音頻道
        self.assertIn("音樂", self.err(webauth.Actor(False, "2")))      # 不同語音頻道
        self.assertIsNone(self.err(webauth.Actor(False, "3")))          # 管理伺服器權限
        self.assertIsNone(self.err(webauth.Actor(False, "99")))         # 擁有者
        self.assertIn("成員", self.err(webauth.Actor(False, "5")))
        self.assertIn("登入", self.err(webauth.Actor(False, None)))

    def test_idle_bot_lets_members_control(self):
        self.guild.voice_client = None
        self.assertIsNone(self.err(webauth.Actor(False, "2")))

    def test_view(self):
        view = lambda a: asyncio.run(webauth.can_view(self.bot, a, self.guild))
        self.assertTrue(view(webauth.Actor(False, "2")))
        self.assertFalse(view(webauth.Actor(False, "5")))
        self.assertFalse(view(webauth.Actor(False, None)))


class UpdaterVersionTests(unittest.TestCase):
    def test_compare(self):
        self.assertTrue(updater.is_newer("2026.11.23", "2026.10.26"))
        self.assertFalse(updater.is_newer("2026.10.26", "2026.10.26"))
        self.assertTrue(updater.is_newer("2026.11.23.1", "2026.11.23"))
        self.assertFalse(updater.is_newer(None, "2026.10.26"))


if __name__ == "__main__":
    unittest.main()
