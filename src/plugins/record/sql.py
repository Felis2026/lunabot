from ..utils import *
import aiosqlite

config = Config('record')
logger = get_logger("Record")


DB_PATH = "data/record/record.sqlite"
MSG_TABLE_NAME  = "msg_{}"

_conn: aiosqlite.Connection = None         # 连接
_created_table_group_ids = set()             # 是否已建表并校验过索引
_db_lock = asyncio.Lock()                    # 保护单连接上的 DDL 与写事务边界


async def _ensure_group_table_and_indexes(conn: aiosqlite.Connection, gid: int) -> None:
    """确保指定群的消息表及时间、成员、消息 ID 索引已建立。"""
    table = MSG_TABLE_NAME.format(gid)
    await conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            time INTEGER,
            msg_id INTEGER,
            user_id INTEGER,
            nickname TEXT,
            content TEXT
        )
    """)
    await conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_time ON {table}(time)")
    await conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_user_time ON {table}(user_id, time)")
    await conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_msg_id ON {table}(msg_id)")


# 获得连接
async def get_conn(group_id: int | list[int]):
    global _conn, _created_table_group_ids
    gids = [int(group_id)] if isinstance(group_id, (int, str)) else [int(g) for g in group_id]
    if _conn is not None and all(gid in _created_table_group_ids for gid in gids):
        return _conn

    async with _db_lock:
        if _conn is None:
            create_parent_folder(DB_PATH)
            _conn = await aiosqlite.connect(DB_PATH)
            logger.info(f"连接sqlite数据库 {DB_PATH} 成功")

        newly_ready: list[int] = []
        for gid in gids:
            if gid not in _created_table_group_ids:
                await _ensure_group_table_and_indexes(_conn, gid)
                newly_ready.append(gid)
        if newly_ready:
            await _conn.commit()
            # 事务提交后再登记就绪状态，避免异常回滚后跳过建表或建索引。
            _created_table_group_ids.update(newly_ready)

    return _conn


# 插入到消息表
async def insert_msg(group_id, time: datetime, msg_id: int, user_id: int, nickname: str, msg: dict):
    gid = int(group_id)
    ts = time.timestamp()
    content = dumps_json(msg)

    conn = await get_conn(gid)
    insert_query = f'''
        INSERT INTO {MSG_TABLE_NAME.format(gid)} (time, msg_id, user_id, nickname, content)
        VALUES (?, ?, ?, ?, ?)
    '''
    async with _db_lock:
        await conn.execute(insert_query, (ts, msg_id, user_id, nickname, content))
        await conn.commit()
    logger.debug(f"插入消息 {msg_id} 到 {MSG_TABLE_NAME.format(gid)} 表")


# 插入多条消息到消息表
async def insert_msgs(msgs: list):
    group_id_msgs = {}
    for msg in msgs:
        gid = int(msg['group_id'])
        group_id_msgs.setdefault(gid, []).append(msg)

    conn = await get_conn(list(group_id_msgs.keys()))

    async with _db_lock:
        for gid, group_msgs in group_id_msgs.items():
            insert_query = f'''
                INSERT INTO {MSG_TABLE_NAME.format(gid)} (time, msg_id, user_id, nickname, content)
                VALUES (?, ?, ?, ?, ?)
            '''
            values = []
            for msg in group_msgs:
                values.append((
                    msg['time'].timestamp(),
                    msg['msg_id'],
                    msg['user_id'],
                    msg['nickname'],
                    dumps_json(msg['msg']),
                ))
            await conn.executemany(insert_query, values)
        await conn.commit()


async def rollback_conn():
    global _conn
    async with _db_lock:
        if _conn is not None:
            await _conn.rollback()


# 消息表row转换为返回值
def msg_row_to_ret(row):
    return {
        "id": row[0],
        "time": datetime.fromtimestamp(row[1]),
        "msg_id": row[2],
        "user_id": row[3],
        "nickname": row[4],
        "msg": loads_json(row[5])
    }

# 获取消息表中的所有消息
async def query_all_msg(group_id: int):
    conn = await get_conn(group_id)
    query = f'''
        SELECT * FROM {MSG_TABLE_NAME.format(group_id)}
    '''
    cursor = await conn.execute(query)
    rows = await cursor.fetchall()
    await cursor.close()
    logger.debug(f"获取 {MSG_TABLE_NAME.format(group_id)} 表中的所有消息 {len(rows)} 条")
    return [msg_row_to_ret(row) for row in rows]

# 按时间范围获取消息表中的消息 None则不限制
async def query_msg_by_range(group_id: int, start_time: datetime, end_time: datetime):
    if start_time is None: start_time = datetime.fromtimestamp(0)
    if end_time is None: end_time = datetime.fromtimestamp(9999999999)
    conn = await get_conn(group_id)
    query = f'''
        SELECT * FROM {MSG_TABLE_NAME.format(group_id)}
        WHERE time >= ? AND time <= ?
    '''
    cursor = await conn.execute(query, (start_time.timestamp(), end_time.timestamp()))
    rows = await cursor.fetchall()
    await cursor.close()
    logger.debug(f"获取 {MSG_TABLE_NAME.format(group_id)} 表中的 从 {start_time} 到 {end_time} 的消息 {len(rows)} 条")
    return [msg_row_to_ret(row) for row in rows]

# 获取最近的若干条消息
async def query_recent_msg(group_id: int, limit: int):
    conn = await get_conn(group_id)
    query = f'''
        SELECT * FROM {MSG_TABLE_NAME.format(group_id)}
        ORDER BY time DESC
        LIMIT ?
    '''
    cursor = await conn.execute(query, (limit,))
    rows = await cursor.fetchall()
    await cursor.close()
    logger.debug(f"获取 {MSG_TABLE_NAME.format(group_id)} 表中的 最近 {limit} 条消息 {len(rows)} 条")
    return [msg_row_to_ret(row) for row in rows]


async def query_msg_by_id(group_id: int, msg_id: int):
    """按 OneBot 消息 ID 精确获取一条群消息。"""

    conn = await get_conn(group_id)
    query = f'''
        SELECT * FROM {MSG_TABLE_NAME.format(group_id)}
        WHERE msg_id = ?
        ORDER BY id DESC
        LIMIT 1
    '''
    cursor = await conn.execute(query, (msg_id,))
    row = await cursor.fetchone()
    await cursor.close()
    return msg_row_to_ret(row) if row else None

# 按时间范围计数
async def query_msg_count(group_id: int, start_time: datetime, end_time: datetime, user_id: int=None):
    if start_time is None: start_time = datetime.fromtimestamp(0)
    if end_time is None: end_time = datetime.fromtimestamp(9999999999)
    conn = await get_conn(group_id)
    if user_id is None:
        query = f'''
            SELECT COUNT(*) FROM {MSG_TABLE_NAME.format(group_id)}
            WHERE time >= ? AND time <= ?
        '''
        cursor = await conn.execute(query, (start_time.timestamp(), end_time.timestamp()))
    else:
        query = f'''
            SELECT COUNT(*) FROM {MSG_TABLE_NAME.format(group_id)}
            WHERE time >= ? AND time <= ? AND user_id = ?
        '''
        cursor = await conn.execute(query, (start_time.timestamp(), end_time.timestamp(), user_id))
    rows = await cursor.fetchall()
    await cursor.close()
    logger.debug(f"获取 {MSG_TABLE_NAME.format(group_id)} 表中的 从 {start_time} 到 {end_time} 的消息数")
    return rows[0][0]

# 按用户名获取消息表中的消息
async def query_msg_by_user_id(group_id: int, user_id: int):
    conn = await get_conn(group_id)
    query = f'''
        SELECT * FROM {MSG_TABLE_NAME.format(group_id)}
        WHERE user_id = ?
    '''
    cursor = await conn.execute(query, (user_id,))
    rows = await cursor.fetchall()
    await cursor.close()
    logger.debug(f"获取 {MSG_TABLE_NAME.format(group_id)} 表中的 用户 {user_id} 的消息 {len(rows)} 条")
    return [msg_row_to_ret(row) for row in rows]

# 获取指定时间之前的若干条消息
async def query_msg_before(group_id: int, time: datetime, limit: int):
    conn = await get_conn(group_id)
    query = f'''
        SELECT * FROM {MSG_TABLE_NAME.format(group_id)}
        WHERE time <= ?
        ORDER BY time DESC
        LIMIT ?
    '''
    cursor = await conn.execute(query, (time.timestamp(), limit))
    rows = await cursor.fetchall()
    await cursor.close()
    logger.debug(f"获取 {MSG_TABLE_NAME.format(group_id)} 表中的 时间在 {time} 之前的 {limit} 条消息 {len(rows)} 条")
    return [msg_row_to_ret(row) for row in rows]


def _build_json_like_pattern(keyword: str) -> str:
    """将关键词转为匹配 JSON 文本列的 LIKE 模式，保留引号和反斜杠转义并转义通配符。"""
    json_literal = orjson.dumps(keyword).decode("utf-8")[1:-1]
    escaped = (
        json_literal.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    return f"%{escaped}%"


async def query_msg_daily_counts(
    group_id: int,
    start_time: datetime,
    end_time: datetime,
    user_id: int | None = None,
) -> dict[str, tuple[int, int]]:
    """按本地日期聚合区间内每日群总消息数，传入 user_id 时同步聚合该成员每日消息数。"""
    gid = int(group_id)
    conn = await get_conn(gid)
    table = MSG_TABLE_NAME.format(gid)
    start_ts, end_ts = start_time.timestamp(), end_time.timestamp()

    if user_id is None:
        query = f'''
            SELECT date(time, 'unixepoch', 'localtime') AS day, COUNT(*)
            FROM {table}
            WHERE time >= ? AND time <= ?
            GROUP BY day
        '''
        cursor = await conn.execute(query, (start_ts, end_ts))
        rows = await cursor.fetchall()
        await cursor.close()
        return {row[0]: (int(row[1]), 0) for row in rows if row[0]}

    query = f'''
        SELECT date(time, 'unixepoch', 'localtime') AS day,
               COUNT(*),
               SUM(CASE WHEN user_id = ? THEN 1 ELSE 0 END)
        FROM {table}
        WHERE time >= ? AND time <= ?
        GROUP BY day
    '''
    cursor = await conn.execute(query, (int(user_id), start_ts, end_ts))
    rows = await cursor.fetchall()
    await cursor.close()
    return {row[0]: (int(row[1]), int(row[2] or 0)) for row in rows if row[0]}


async def query_msg_by_range_filtered(
    group_id: int,
    start_time: datetime,
    end_time: datetime,
    keywords: list[str] | tuple[str, ...],
) -> list[dict]:
    """按时间范围结合关键词 LIKE 粗筛消息，降低长周期词频统计的 JSON 解析开销。"""
    clean_keywords = [kw for kw in keywords if kw]
    if not clean_keywords:
        return []
    gid = int(group_id)
    conn = await get_conn(gid)
    table = MSG_TABLE_NAME.format(gid)
    like_clauses = " OR ".join("content LIKE ? ESCAPE '\\'" for _ in clean_keywords)
    params = [
        start_time.timestamp(),
        end_time.timestamp(),
        *(_build_json_like_pattern(kw) for kw in clean_keywords),
    ]
    query = f'''
        SELECT * FROM {table}
        WHERE time >= ? AND time <= ? AND ({like_clauses})
    '''
    cursor = await conn.execute(query, params)
    rows = await cursor.fetchall()
    await cursor.close()
    return [msg_row_to_ret(row) for row in rows]

