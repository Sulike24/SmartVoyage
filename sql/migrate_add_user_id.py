"""
迁移脚本：为记忆三表增加 user_id，实现多用户隔离

特性：
  - 幂等：可重复执行，已有列会跳过
  - 兼容旧数据：ALTER 时 DEFAULT 'default'，旧记录自动归入 default 用户
  - 不改业务数据，只调整结构

用法：
  cd SmartVoyage
  python sql/migrate_add_user_id.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import mysql.connector
from config import Config


def column_exists(cur, table, column):
    cur.execute(
        "SELECT COUNT(*) FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND COLUMN_NAME=%s",
        (Config().database, table, column)
    )
    return cur.fetchone()[0] > 0


def main():
    conf = Config()
    conn = mysql.connector.connect(
        host=conf.host, user=conf.user, password=conf.password, database=conf.database
    )
    cur = conn.cursor()

    # ---- 1. user_profiles: 加 user_id + 改联合主键 ----
    if not column_exists(cur, 'user_profiles', 'user_id'):
        cur.execute(
            "ALTER TABLE user_profiles "
            "ADD COLUMN user_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '用户标识' AFTER profile_value"
        )
        # 把原主键 profile_key 换成 (user_id, profile_key)
        cur.execute("ALTER TABLE user_profiles DROP PRIMARY KEY")
        cur.execute("ALTER TABLE user_profiles ADD PRIMARY KEY (user_id, profile_key)")
        print("[迁移] user_profiles: 加 user_id + 联合主键完成")
    else:
        print("[跳过] user_profiles.user_id 已存在")

    # ---- 2. query_history: 加 user_id + 索引 ----
    if not column_exists(cur, 'query_history', 'user_id'):
        cur.execute(
            "ALTER TABLE query_history "
            "ADD COLUMN user_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '用户标识' AFTER id"
        )
        cur.execute("ALTER TABLE query_history ADD INDEX idx_user_time (user_id, query_time)")
        print("[迁移] query_history: 加 user_id + 索引完成")
    else:
        print("[跳过] query_history.user_id 已存在")

    # ---- 3. short_term_messages: 加 user_id + 索引 ----
    if not column_exists(cur, 'short_term_messages', 'user_id'):
        cur.execute(
            "ALTER TABLE short_term_messages "
            "ADD COLUMN user_id VARCHAR(64) NOT NULL DEFAULT 'default' COMMENT '用户标识' AFTER id"
        )
        cur.execute("ALTER TABLE short_term_messages ADD INDEX idx_user_order (user_id, message_order)")
        print("[迁移] short_term_messages: 加 user_id + 索引完成")
    else:
        print("[跳过] short_term_messages.user_id 已存在")

    conn.commit()

    # ---- 验证 ----
    print("\n=== 迁移后表结构 ===")
    for table in ('user_profiles', 'query_history', 'short_term_messages'):
        cur.execute(f"SHOW COLUMNS FROM {table} LIKE 'user_id'")
        row = cur.fetchone()
        print(f"  {table}.user_id:", "OK" if row else "缺失")

    cur.close()
    conn.close()
    print("\n迁移完成。旧数据已归入 'default' 用户。")


if __name__ == '__main__':
    main()
