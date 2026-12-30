import asyncio
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Optional

try:
    import fcntl
except ImportError:
    fcntl = None

from .final_cutoff import (
    FinalCutoffSample,
    get_stable_final_cutoff_sample,
)

RANKING_NAME_LEN_LIMIT = 32

SEKAI_DATA_DIR = "data/sekai"
DB_PATH = SEKAI_DATA_DIR + "/db/sk_{region}/{event_id}_ranking.db"

_LOCAL_LOCK_GUARD = threading.Lock()
_LOCAL_PATH_LOCKS: dict[str, threading.Lock] = {}


def ranking_db_path(region: str, event_id: int) -> Path:
    """返回指定区服与活动追踪编号对应的榜线数据库路径。"""
    return Path(DB_PATH.format(region=region, event_id=event_id))


def _get_local_path_lock(lock_key: str) -> threading.Lock:
    with _LOCAL_LOCK_GUARD:
        lock = _LOCAL_PATH_LOCKS.get(lock_key)
        if lock is None:
            lock = threading.Lock()
            _LOCAL_PATH_LOCKS[lock_key] = lock
        return lock


@contextmanager
def ranking_db_lock(path: Path, *, archive: bool = False):
    """跨进程协调榜线库读写与归档；读写可并发，归档独占直至源库清理完成。"""
    lock_path = Path(f"{path}.lock")
    if fcntl is not None:
        # 锁文件持续保留，避免删除重建导致不同进程锁住不同 inode。
        with lock_path.open("ab") as lock_file:
            mode = (fcntl.LOCK_EX | fcntl.LOCK_NB) if archive else fcntl.LOCK_SH
            try:
                fcntl.flock(lock_file, mode)
            except BlockingIOError:
                if not archive:
                    raise
                yield False
            else:
                yield True
        return

    # 非 POSIX 环境（如本机 Windows 测试）回退到进程内路径锁。
    lock = _get_local_path_lock(os.path.normcase(os.path.abspath(str(lock_path))))
    if archive:
        acquired = lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                lock.release()
    else:
        with lock:
            yield True


def open_existing_db(
    path: Path,
    mode: str,
    *,
    timeout: float = 10.0,
    isolation_level: Optional[str] = "",
) -> sqlite3.Connection:
    """以显式 URI 模式打开已存在的榜线库，并设置忙等待超时。"""
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode={mode}",
        uri=True,
        timeout=timeout,
        isolation_level=isolation_level,
    )
    conn.execute("PRAGMA busy_timeout = 10000;").close()
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """按需初始化 WAL 模式及榜线、观测时间、结榜确认样本三张表。"""
    conn.execute("PRAGMA busy_timeout = 10000;").close()
    mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
    if not mode_row or str(mode_row[0]).lower() != "wal":
        conn.execute("PRAGMA journal_mode=WAL;").close()
    existing_tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('ranking', 'ranking_observation', 'final_cutoff_sample')"
        ).fetchall()
    }
    if len(existing_tables) == 3:
        return
    # 分数记录只在变化时追加；独立观测表记录接口最后一次成功返回该档位的时间，
    # 供结榜固化区分“分数稳定”与“接口长期未返回该档位”。
    # 每个固定检查槽只保留首次完整响应，配置变更时由写入逻辑清理旧间隔样本。
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ranking (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT,
            name TEXT,
            score INTEGER,
            rank INTEGER,
            ts INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_ranking_rank_ts
        ON ranking (rank, ts);
        CREATE INDEX IF NOT EXISTS idx_ranking_uid_ts
        ON ranking (uid, ts);
        CREATE INDEX IF NOT EXISTS idx_ranking_name_ts
        ON ranking (name, ts);
        CREATE TABLE IF NOT EXISTS ranking_observation (
            rank INTEGER PRIMARY KEY,
            observed_ts REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS final_cutoff_sample (
            interval_seconds INTEGER NOT NULL,
            slot INTEGER NOT NULL,
            observed_ts REAL NOT NULL,
            complete INTEGER NOT NULL,
            scores_json TEXT NOT NULL,
            PRIMARY KEY (interval_seconds, slot)
        );
        """
    )


def _is_missing_table_error(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


async def close_conn(region: str) -> None:
    """兼容旧调用入口；短连接模式在每次读写后自动释放，无需手动关闭。"""
    return None


@dataclass
class Ranking:
    uid: str
    name: str
    score: int
    rank: int
    time: datetime
    id: Optional[int] = None

    @classmethod
    def from_row(cls, row):
        return cls(
            id=row[0],
            uid=row[1],
            name=row[2],
            score=row[3],
            rank=row[4],
            time=datetime.fromtimestamp(row[5]),
        )

    @classmethod
    def from_sk(cls, data: dict, time: datetime = None):
        return cls(
            uid=data["userId"],
            name=data["name"],
            score=data["score"],
            rank=data["rank"],
            time=time or datetime.now(),
        )


def _insert_rankings_sync(
    path: Path,
    rankings: list[Ranking],
    *,
    observed_rankings: Optional[list[Ranking]] = None,
    update_observation_times: bool = True,
    final_cutoff_sample_slot: Optional[int] = None,
    final_cutoff_sample_interval_seconds: Optional[int] = None,
    final_cutoff_expected_ranks: Optional[list[int]] = None,
    record_until: Optional[datetime] = None,
) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    with ranking_db_lock(path):
        # 归档 ZIP 发布后不再重建已清理的源数据库。
        if Path(f"{path}.zip").is_file():
            return False
        if record_until is not None and datetime.now() > record_until:
            return False

        with closing(sqlite3.connect(path, timeout=10.0)) as conn:
            _ensure_schema(conn)
            with conn:
                if rankings:
                    rows = []
                    for ranking in rankings:
                        ranking.name = ranking.name[:RANKING_NAME_LEN_LIMIT]
                        rows.append((
                            ranking.uid,
                            ranking.name,
                            ranking.score,
                            ranking.rank,
                            ranking.time.timestamp(),
                        ))
                    conn.executemany(
                        "INSERT INTO ranking (uid, name, score, rank, ts) VALUES (?, ?, ?, ?, ?)",
                        rows,
                    )

                observations = observed_rankings if observed_rankings is not None else rankings
                if update_observation_times:
                    latest_observed_by_rank: dict[int, float] = {}
                    for ranking in observations:
                        observed_ts = ranking.time.timestamp()
                        latest_observed_by_rank[ranking.rank] = max(
                            observed_ts,
                            latest_observed_by_rank.get(ranking.rank, observed_ts),
                        )
                    if latest_observed_by_rank:
                        conn.executemany(
                            """
                            INSERT INTO ranking_observation (rank, observed_ts)
                            VALUES (?, ?)
                            ON CONFLICT(rank) DO UPDATE SET observed_ts = excluded.observed_ts
                            """,
                            sorted(latest_observed_by_rank.items()),
                        )

                if final_cutoff_sample_slot is not None:
                    if not final_cutoff_sample_interval_seconds:
                        raise ValueError("结榜确认样本缺少采样间隔")
                    expected_ranks = {
                        int(rank)
                        for rank in (final_cutoff_expected_ranks or [])
                    }
                    if not expected_ranks:
                        raise ValueError("结榜确认样本缺少预期档位")
                    observed_by_rank = {
                        int(ranking.rank): ranking
                        for ranking in observations
                        if int(ranking.rank) in expected_ranks
                    }
                    scores = {
                        rank: int(observed_by_rank[rank].score)
                        for rank in sorted(observed_by_rank)
                    }
                    observed_ts = max(
                        (ranking.time.timestamp() for ranking in observed_by_rank.values()),
                        default=datetime.now().timestamp(),
                    )
                    interval_seconds = int(final_cutoff_sample_interval_seconds)
                    # 间隔配置改变后必须重新累计，不能把不同采样计划的槽位拼成三次一致。
                    conn.execute(
                        "DELETE FROM final_cutoff_sample WHERE interval_seconds != ?",
                        (interval_seconds,),
                    )
                    conn.execute(
                        """
                        INSERT INTO final_cutoff_sample (
                            interval_seconds,
                            slot,
                            observed_ts,
                            complete,
                            scores_json
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(interval_seconds, slot) DO UPDATE SET
                            observed_ts = excluded.observed_ts,
                            complete = excluded.complete,
                            scores_json = excluded.scores_json
                        WHERE final_cutoff_sample.complete = 0
                          AND final_cutoff_sample.scores_json = '{}'
                        """,
                        (
                            interval_seconds,
                            int(final_cutoff_sample_slot),
                            observed_ts,
                            int(expected_ranks.issubset(scores)),
                            json.dumps(scores, ensure_ascii=False, separators=(",", ":")),
                        ),
                    )
        return True


async def insert_rankings(
    region: str,
    event_id: int,
    rankings: list[Ranking],
    *,
    observed_rankings: Optional[list[Ranking]] = None,
    update_observation_times: bool = True,
    final_cutoff_sample_slot: Optional[int] = None,
    final_cutoff_sample_interval_seconds: Optional[int] = None,
    final_cutoff_expected_ranks: Optional[list[int]] = None,
    record_until: Optional[datetime] = None,
) -> bool:
    """追加变化记录，并更新本轮接口实际观测到的各档时间。

    指定 final_cutoff_sample_slot 时在同一事务中保存一份结榜确认样本；
    若目标库已归档或已超过常规记录截止时间则跳过写入并返回 False。
    """
    return await asyncio.to_thread(
        _insert_rankings_sync,
        ranking_db_path(region, event_id),
        rankings,
        observed_rankings=observed_rankings,
        update_observation_times=update_observation_times,
        final_cutoff_sample_slot=final_cutoff_sample_slot,
        final_cutoff_sample_interval_seconds=final_cutoff_sample_interval_seconds,
        final_cutoff_expected_ranks=final_cutoff_expected_ranks,
        record_until=record_until,
    )


# ================================ 结榜确认样本 ================================ #

def _final_cutoff_sample_from_row(row) -> FinalCutoffSample:
    """把 SQLite 行解析为共享确认样本。"""
    interval_seconds, slot, observed_ts, complete, scores_json = row
    scores = {
        int(rank): int(score)
        for rank, score in json.loads(scores_json).items()
    }
    return FinalCutoffSample(
        interval_seconds=int(interval_seconds),
        slot=int(slot),
        observed_at_ms=int(float(observed_ts) * 1000),
        complete=bool(complete),
        scores=scores,
    )


def _reserve_final_cutoff_sample_sync(
    path: Path,
    interval_seconds: int,
    slot: int,
    attempted_at: datetime,
) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    with ranking_db_lock(path):
        if Path(f"{path}.zip").is_file():
            return False
        interval_seconds = int(interval_seconds)
        with closing(sqlite3.connect(path, timeout=10.0)) as conn:
            _ensure_schema(conn)
            with conn:
                conn.execute(
                    "DELETE FROM final_cutoff_sample WHERE interval_seconds != ?",
                    (interval_seconds,),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO final_cutoff_sample (
                        interval_seconds,
                        slot,
                        observed_ts,
                        complete,
                        scores_json
                    ) VALUES (?, ?, ?, 0, '{}')
                    """,
                    (
                        interval_seconds,
                        int(slot),
                        attempted_at.timestamp(),
                    ),
                )
        return True


async def reserve_final_cutoff_sample(
    region: str,
    event_id: int,
    interval_seconds: int,
    slot: int,
    attempted_at: datetime,
) -> bool:
    """在请求上游前占用固定检查槽；若目标库已归档则返回 False。"""
    return await asyncio.to_thread(
        _reserve_final_cutoff_sample_sync,
        ranking_db_path(region, event_id),
        interval_seconds,
        slot,
        attempted_at,
    )


def _has_final_cutoff_sample_sync(path: Path, interval_seconds: int, slot: int) -> bool:
    if not path.is_file():
        return False
    with ranking_db_lock(path):
        if not path.is_file():
            return False
        with closing(open_existing_db(path, "ro")) as conn:
            try:
                row = conn.execute(
                    """
                    SELECT 1
                    FROM final_cutoff_sample
                    WHERE interval_seconds = ? AND slot = ?
                    LIMIT 1
                    """,
                    (int(interval_seconds), int(slot)),
                ).fetchone()
                return row is not None
            except sqlite3.OperationalError as exc:
                if _is_missing_table_error(exc):
                    return False
                raise


async def has_final_cutoff_sample(
    region: str,
    event_id: int,
    interval_seconds: int,
    slot: int,
) -> bool:
    """判断指定固定检查槽是否已经落盘。"""
    return await asyncio.to_thread(
        _has_final_cutoff_sample_sync,
        ranking_db_path(region, event_id),
        interval_seconds,
        slot,
    )


def _query_latest_final_cutoff_sample_sync(
    path: Path,
    interval_seconds: int,
) -> Optional[FinalCutoffSample]:
    if not path.is_file():
        return None
    with ranking_db_lock(path):
        if not path.is_file():
            return None
        with closing(open_existing_db(path, "ro")) as conn:
            try:
                row = conn.execute(
                    """
                    SELECT interval_seconds, slot, observed_ts, complete, scores_json
                    FROM final_cutoff_sample
                    WHERE interval_seconds = ?
                    ORDER BY slot DESC
                    LIMIT 1
                    """,
                    (int(interval_seconds),),
                ).fetchone()
                return _final_cutoff_sample_from_row(row) if row else None
            except sqlite3.OperationalError as exc:
                if _is_missing_table_error(exc):
                    return None
                raise


async def query_latest_final_cutoff_sample(
    region: str,
    event_id: int,
    interval_seconds: int,
) -> Optional[FinalCutoffSample]:
    """读取当前采样计划最后一次已经尝试的检查槽。"""
    return await asyncio.to_thread(
        _query_latest_final_cutoff_sample_sync,
        ranking_db_path(region, event_id),
        interval_seconds,
    )


def _query_stable_final_cutoff_sample_sync(
    path: Path,
    interval_seconds: int,
    required_count: int,
) -> Optional[FinalCutoffSample]:
    if not path.is_file():
        return None
    with ranking_db_lock(path):
        if not path.is_file():
            return None
        with closing(open_existing_db(path, "ro")) as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT interval_seconds, slot, observed_ts, complete, scores_json
                    FROM final_cutoff_sample
                    WHERE interval_seconds = ?
                    ORDER BY slot DESC
                    LIMIT ?
                    """,
                    (int(interval_seconds), int(required_count)),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                if _is_missing_table_error(exc):
                    return None
                raise
    return get_stable_final_cutoff_sample(
        (_final_cutoff_sample_from_row(row) for row in rows),
        int(required_count),
    )


async def query_stable_final_cutoff_sample(
    region: str,
    event_id: int,
    interval_seconds: int,
    required_count: int,
) -> Optional[FinalCutoffSample]:
    """读取最近检查槽，并返回已满足连续一致条件的最后一份样本。"""
    return await asyncio.to_thread(
        _query_stable_final_cutoff_sample_sync,
        ranking_db_path(region, event_id),
        interval_seconds,
        required_count,
    )
