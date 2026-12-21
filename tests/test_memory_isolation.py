"""
多用户记忆隔离测试（真实数据库）

验证：
  1. 不同 user_id 的偏好、对话、查询历史互不串号
  2. switch_user 切换后加载的是目标用户的数据
  3. clear 一个用户不会影响另一个用户

用测试专用用户（前缀 __test_user_），结束后清理，不污染种子数据。
"""
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SVC = os.path.dirname(_HERE)
_PARENT = os.path.dirname(_SVC)
for _p in (_PARENT, _SVC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config import Config
import mysql.connector


class TestMemoryIsolation(unittest.TestCase):
    U1 = "__test_user_alice__"
    U2 = "__test_user_bob__"

    @classmethod
    def setUpClass(cls):
        conf = Config()
        # 用连接池，与生产保持一致
        cls.pool = mysql.connector.pooling.MySQLConnectionPool(
            pool_name="test_mem_pool", pool_size=3,
            host=conf.host, user=conf.user, password=conf.password, database=conf.database
        )
        cls._cleanup()

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    @classmethod
    def _cleanup(cls):
        conn = cls.pool.get_connection()
        cur = conn.cursor()
        for table in ('user_profiles', 'query_history', 'short_term_messages'):
            cur.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s)", (cls.U1, cls.U2))
        conn.commit()
        cur.close()
        conn.close()

    def _make_memory(self, user_id):
        from memory import ConversationMemory
        m = ConversationMemory(user_id=user_id)
        m.set_db_connection(self.pool)
        return m

    def test_profiles_isolated(self):
        alice = self._make_memory(self.U1)
        bob = self._make_memory(self.U2)
        alice.update_profile({"座位喜好": "二等座"})
        bob.update_profile({"座位喜好": "商务座", "舱位": "头等舱"})

        # 各自重新加载，验证互不串号
        alice2 = self._make_memory(self.U1)
        alice2.load_profile_from_db()
        bob2 = self._make_memory(self.U2)
        bob2.load_profile_from_db()

        self.assertEqual(alice2.user_profile.get("座位喜好"), "二等座")
        self.assertNotIn("舱位", alice2.user_profile)
        self.assertEqual(bob2.user_profile.get("座位喜好"), "商务座")
        self.assertEqual(bob2.user_profile.get("舱位"), "头等舱")

    def test_messages_isolated(self):
        alice = self._make_memory(self.U1)
        alice.add_message("user", "Alice 的问题")
        bob = self._make_memory(self.U2)
        bob.add_message("user", "Bob 的问题")

        alice2 = self._make_memory(self.U1)
        alice2.load_messages_from_db()
        bob2 = self._make_memory(self.U2)
        bob2.load_messages_from_db()

        alice_texts = [m["content"] for m in alice2.short_term_messages]
        bob_texts = [m["content"] for m in bob2.short_term_messages]
        self.assertIn("Alice 的问题", alice_texts)
        self.assertNotIn("Bob 的问题", alice_texts)
        self.assertIn("Bob 的问题", bob_texts)
        self.assertNotIn("Alice 的问题", bob_texts)

    def test_switch_user_loads_correct_memory(self):
        fresh_user = "__test_user_fresh__"
        m = self._make_memory(self.U1)
        m.add_message("user", "Alice 专属消息")
        m.update_profile({"key": "alice-value"})

        # 切到一个从未使用过的新用户，应为干净空记忆
        m.switch_user(fresh_user)
        self.assertEqual(m.user_id, fresh_user)
        self.assertEqual(m.user_profile, {})
        self.assertEqual(m.short_term_messages, [])

        # 切回 Alice，数据应恢复
        m.switch_user(self.U1)
        self.assertEqual(m.user_profile.get("key"), "alice-value")
        self.assertTrue(any(msg["content"] == "Alice 专属消息" for msg in m.short_term_messages))

        # 清理新用户数据
        conn = self.pool.get_connection()
        cur = conn.cursor()
        for table in ('user_profiles', 'query_history', 'short_term_messages'):
            cur.execute(f"DELETE FROM {table} WHERE user_id = %s", (fresh_user,))
        conn.commit()
        cur.close()
        conn.close()

    def test_clear_one_user_keeps_other(self):
        alice = self._make_memory(self.U1)
        bob = self._make_memory(self.U2)
        alice.update_profile({"a": "1"})
        bob.update_profile({"b": "2"})

        alice.clear()  # 只清 Alice

        alice2 = self._make_memory(self.U1)
        alice2.load_profile_from_db()
        bob2 = self._make_memory(self.U2)
        bob2.load_profile_from_db()
        self.assertEqual(alice2.user_profile, {})
        self.assertEqual(bob2.user_profile.get("b"), "2")


if __name__ == "__main__":
    unittest.main(verbosity=2)
