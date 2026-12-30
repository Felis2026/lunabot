from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from typing import Dict, List, Optional
import zipfile

from src.services.event_tracker.final_cutoff import (
    FinalCutoffSample,
    get_stable_final_cutoff_sample,
)
from src.services.event_tracker.sql import (
    DB_PATH,
    RANKING_NAME_LEN_LIMIT,
    Ranking,
    open_existing_db,
    ranking_db_lock,
    ranking_db_path,
)
from ...utils import get_exc_desc, run_in_pool
from ..common import logger


@dataclass(frozen=True)
class ArchiveResult:
    """SQLite 归档前检查结果；success=False 时调用方绝不能继续压缩或删除。"""

    success: bool
    db_path: str
    journal_mode: str = ""
    wal_exists: bool = False
    shm_exists: bool = False
    integrity: str = ""
    row_count: int = 0
    max_id: Optional[int] = None
    max_ts: Optional[float] = None
    error: Optional[str] = None


def _is_missing_table_error(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def _verify_ranking_zip(
    zip_file_path: Path,
    member_name: str,
    expected_stats: tuple[int, Optional[int], Optional[float]],
) -> None:
    """复检榜线 ZIP 的 CRC、数据库完整性与记录统计，任一项不符抛出异常。"""
    with zipfile.ZipFile(zip_file_path, "r") as archive:
        bad_member = archive.testzip()
        if bad_member:
            raise RuntimeError(f"ZIP CRC校验失败: {bad_member}")
        with tempfile.TemporaryDirectory(prefix="sekai-ranking-archive-") as temp_dir:
            archive.extract(member_name, temp_dir)
            extracted_path = Path(temp_dir) / member_name
            with closing(
                sqlite3.connect(
                    f"{extracted_path.resolve().as_uri()}?mode=ro&immutable=1",
                    uri=True,
                )
            ) as conn:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                stats = conn.execute(
                    "SELECT COUNT(*), MAX(id), MAX(ts) FROM ranking"
                ).fetchone()

    if str(integrity).lower() != "ok":
        raise RuntimeError(f"ZIP内数据库integrity_check失败: {integrity}")
    if tuple(stats) != expected_stats:
        raise RuntimeError(
            f"ZIP内数据库统计不一致: expected={expected_stats} actual={stats}"
        )


def _fsync_directory(dir_path: Path) -> None:
    """在支持目录同步的 POSIX 平台上刷盘目录项，保证原子替换持久化。"""
    if not hasattr(os, "O_DIRECTORY"):
        return
    dir_fd = os.open(dir_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def publish_verified_ranking_zip(
    db_path: Path,
    zip_path: Path,
    archive_result: ArchiveResult,
    *,
    unlink_source: bool = False,
) -> None:
    """生成并复检榜线 ZIP，全部通过后原子替换正式文件。

    在 POSIX 平台下保持源文件句柄打开直至 unlink 完成，避免提前关闭同 inode FD
    导致进程持有的 SQLite 独占锁释放。
    """
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    expected_stats = (
        archive_result.row_count,
        archive_result.max_id,
        archive_result.max_ts,
    )
    try:
        with db_path.open("rb") as source:
            with tempfile.NamedTemporaryFile(
                dir=zip_path.parent,
                prefix=f".{zip_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                with zipfile.ZipFile(
                    tmp,
                    "w",
                    compression=zipfile.ZIP_DEFLATED,
                    compresslevel=9,
                ) as zf:
                    with zf.open(db_path.name, "w", force_zip64=True) as member:
                        shutil.copyfileobj(source, member)
                tmp.flush()
                os.fsync(tmp.fileno())

            _verify_ranking_zip(tmp_path, db_path.name, expected_stats)
            tmp_path.replace(zip_path)
            tmp_path = None
            _fsync_directory(zip_path.parent)
            if unlink_source and os.name == "posix":
                db_path.unlink()
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _archive_database_sync(
    path: Path,
    zip_path: Optional[Path] = None,
) -> ArchiveResult:
    """在跨进程独占锁内执行 WAL 合并、整理、完整性检查以及可选原子打包删库。"""
    if not path.is_file():
        return ArchiveResult(
            success=False,
            db_path=str(path),
            error="数据库文件不存在",
        )

    wal_path = Path(f"{path}-wal")
    shm_path = Path(f"{path}-shm")

    with ranking_db_lock(path, archive=True) as locked:
        if not locked:
            return ArchiveResult(
                success=False,
                db_path=str(path),
                error="榜线数据库正在读写，稍后重试归档",
            )
        if not path.is_file():
            return ArchiveResult(
                success=False,
                db_path=str(path),
                error="数据库文件不存在",
            )
        if zip_path is not None and zip_path.is_file():
            return ArchiveResult(
                success=False,
                db_path=str(path),
                error="目标归档ZIP已存在",
            )

        journal_mode = ""
        integrity = ""
        row_count = 0
        max_id = None
        max_ts = None
        stage = "打开数据库"
        try:
            logger.info(f"尝试安全归档数据库 {path} ...")
            with closing(open_existing_db(path, "rw", isolation_level=None)) as conn:
                stage = "合并 WAL"
                checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
                # wal_checkpoint 返回 (busy, log_frames, checkpointed_frames)。
                if checkpoint and int(checkpoint[0]) != 0:
                    raise RuntimeError(f"WAL checkpoint仍被占用: {checkpoint}")

                stage = "切换日志模式"
                row = conn.execute("PRAGMA journal_mode = DELETE;").fetchone()
                journal_mode = str(row[0]).lower() if row else ""
                if journal_mode != "delete":
                    raise RuntimeError(f"无法切换到DELETE日志模式: {row}")

                stage = "整理数据库"
                conn.execute("VACUUM;").close()

                stage = "完整性检查"
                row = conn.execute("PRAGMA integrity_check;").fetchone()
                integrity = str(row[0]) if row else ""
                if integrity.lower() != "ok":
                    raise RuntimeError(f"integrity_check失败: {integrity}")

                stage = "统计记录"
                row_count, max_id, max_ts = conn.execute(
                    "SELECT COUNT(*), MAX(id), MAX(ts) FROM ranking"
                ).fetchone()

                stage = "获取 SQLite 独占锁"
                conn.execute("BEGIN EXCLUSIVE;").close()

                wal_exists = wal_path.exists() and wal_path.stat().st_size > 0
                shm_exists = shm_path.exists()
                if wal_exists or shm_exists:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;").close()
                    return ArchiveResult(
                        success=False,
                        db_path=str(path),
                        journal_mode=journal_mode,
                        wal_exists=wal_exists,
                        shm_exists=shm_exists,
                        integrity=integrity,
                        row_count=int(row_count or 0),
                        max_id=max_id,
                        max_ts=max_ts,
                        error="checkpoint后仍残留非空WAL或SHM，可能有其他进程占用",
                    )

                result = ArchiveResult(
                    success=True,
                    db_path=str(path),
                    journal_mode=journal_mode,
                    wal_exists=False,
                    shm_exists=False,
                    integrity=integrity,
                    row_count=int(row_count or 0),
                    max_id=max_id,
                    max_ts=max_ts,
                )

                if zip_path is not None:
                    stage = "打包并复检ZIP"
                    publish_verified_ranking_zip(
                        path,
                        zip_path,
                        result,
                        unlink_source=(os.name == "posix"),
                    )
                if conn.in_transaction:
                    conn.execute("ROLLBACK;").close()
        except Exception as exc:
            wal_exists = wal_path.exists() and wal_path.stat().st_size > 0
            shm_exists = shm_path.exists()
            return ArchiveResult(
                success=False,
                db_path=str(path),
                journal_mode=journal_mode,
                wal_exists=wal_exists,
                shm_exists=shm_exists,
                integrity=integrity,
                row_count=int(row_count or 0),
                max_id=max_id,
                max_ts=max_ts,
                error=f"{stage}失败: {get_exc_desc(exc)}",
            )

        # 非 POSIX 平台需在关闭 SQLite 连接后再删除源文件，过程仍由路径锁保护。
        if zip_path is not None and os.name != "posix" and path.exists():
            path.unlink()
        if zip_path is not None:
            for auxiliary_path in (wal_path, shm_path):
                if auxiliary_path.exists():
                    auxiliary_path.unlink(missing_ok=True)
            logger.info(f"已安全归档并删除榜线数据库 {path}: rows={result.row_count}")
        else:
            logger.info(f"数据库 {path} 安全归档检查完成。")
        return result


async def archive_database(
    region: str,
    event_id: int,
    *,
    zip_path: Optional[str | Path] = None,
) -> ArchiveResult:
    """为压缩准备数据库；传入 zip_path 时在同一独占锁内完成打包复检与删库。"""
    target_zip = Path(zip_path) if zip_path is not None else None
    return await run_in_pool(
        _archive_database_sync,
        ranking_db_path(region, event_id),
        target_zip,
    )


def _query_rows_sync(path: Path, sql: str, args=(), *, missing_table_ok: bool = True) -> list:
    if not path.is_file():
        return []
    with ranking_db_lock(path):
        if not path.is_file():
            return []
        with closing(open_existing_db(path, "ro")) as conn:
            try:
                return conn.execute(sql, args).fetchall()
            except sqlite3.OperationalError as exc:
                if missing_table_ok and _is_missing_table_error(exc):
                    return []
                raise


def _has_rank_ts_index(conn: sqlite3.Connection) -> bool:
    """检查 ranking 表是否存在以 (rank, ts) 为前导列的完整索引。"""
    for row in conn.execute("PRAGMA index_list('ranking')").fetchall():
        # 跳过带 WHERE 条件的部分索引，避免漏查全表档位。
        if len(row) > 4 and row[4]:
            continue
        escaped_name = str(row[1]).replace('"', '""')
        cols = [
            col_row[2]
            for col_row in conn.execute(f'PRAGMA index_info("{escaped_name}")').fetchall()
        ]
        if len(cols) >= 2 and cols[0] == "rank" and cols[1] == "ts":
            return True
    return False


def _list_distinct_ranks_skip_scan(conn: sqlite3.Connection) -> list[int]:
    """利用 (rank, ts) 索引跳扫枚举全部不同档位，避免扫描整张榜线表。"""
    rows = conn.execute(
        """
        WITH RECURSIVE distinct_ranks(rank) AS (
            SELECT MIN(rank) FROM ranking
            UNION ALL
            SELECT (
                SELECT MIN(rank) FROM ranking WHERE rank > distinct_ranks.rank
            )
            FROM distinct_ranks
            WHERE distinct_ranks.rank IS NOT NULL
        )
        SELECT rank FROM distinct_ranks
        WHERE rank IS NOT NULL
        ORDER BY rank
        """
    ).fetchall()
    return [int(row[0]) for row in rows]


def _query_latest_ranking_sync(path: Path, ranks: Optional[List[int]] = None) -> list:
    if not path.is_file():
        return []
    with ranking_db_lock(path):
        if not path.is_file():
            return []
        with closing(open_existing_db(path, "ro")) as conn:
            try:
                if _has_rank_ts_index(conn):
                    target_ranks = (
                        sorted({int(r) for r in ranks})
                        if ranks
                        else _list_distinct_ranks_skip_scan(conn)
                    )
                    rows = []
                    for rank in target_ranks:
                        row = conn.execute(
                            "SELECT * FROM ranking WHERE rank = ? ORDER BY ts DESC, id DESC LIMIT 1",
                            (rank,),
                        ).fetchone()
                        if row is not None:
                            rows.append(row)
                    return rows

                # 历史无索引旧库回退单次扫描，避免按档位循环触发多次全表扫描。
                if ranks:
                    unique_ranks = sorted({int(r) for r in ranks})
                    placeholders = ", ".join("?" for _ in unique_ranks)
                    return conn.execute(
                        f"""
                        SELECT * FROM (
                            SELECT
                                *,
                                ROW_NUMBER() OVER (PARTITION BY rank ORDER BY ts DESC, id DESC) as rn
                            FROM ranking
                            WHERE rank IN ({placeholders})
                        )
                        WHERE rn = 1
                        ORDER BY rank
                        """,
                        unique_ranks,
                    ).fetchall()
                return conn.execute(
                    """
                    SELECT * FROM ranking WHERE id IN (
                        SELECT MAX(id) FROM ranking GROUP BY rank
                    ) ORDER BY rank
                    """
                ).fetchall()
            except sqlite3.OperationalError as exc:
                if _is_missing_table_error(exc):
                    return []
                raise


def _query_first_ranking_after_sync(
    path: Path,
    after_ts: float,
    ranks: Optional[List[int]] = None,
) -> list:
    if not path.is_file():
        return []
    with ranking_db_lock(path):
        if not path.is_file():
            return []
        with closing(open_existing_db(path, "ro")) as conn:
            try:
                if _has_rank_ts_index(conn):
                    target_ranks = (
                        sorted({int(r) for r in ranks})
                        if ranks
                        else _list_distinct_ranks_skip_scan(conn)
                    )
                    rows = []
                    for rank in target_ranks:
                        row = conn.execute(
                            "SELECT * FROM ranking WHERE rank = ? AND ts > ? ORDER BY ts ASC, id ASC LIMIT 1",
                            (rank, after_ts),
                        ).fetchone()
                        if row is not None:
                            rows.append(row)
                    return rows

                if ranks:
                    unique_ranks = sorted({int(r) for r in ranks})
                    placeholders = ", ".join("?" for _ in unique_ranks)
                    return conn.execute(
                        f"""
                        SELECT * FROM (
                            SELECT
                                *,
                                ROW_NUMBER() OVER (PARTITION BY rank ORDER BY ts ASC, id ASC) as rn
                            FROM ranking
                            WHERE rank IN ({placeholders}) AND ts > ?
                        )
                        WHERE rn = 1
                        ORDER BY rank
                        """,
                        unique_ranks + [after_ts],
                    ).fetchall()
                return conn.execute(
                    """
                    SELECT * FROM ranking WHERE id IN (
                        SELECT MIN(id) FROM ranking WHERE ts > ? GROUP BY rank
                    ) ORDER BY rank
                    """,
                    (after_ts,),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                if _is_missing_table_error(exc):
                    return []
                raise


def _query_rankings_by_uids_sync(
    path: Path,
    uids: List[str],
    start_ts: Optional[float] = None,
    end_ts: Optional[float] = None,
    order_by: Optional[str] = None,
) -> list:
    if not uids or not path.is_file():
        return []
    with ranking_db_lock(path):
        if not path.is_file():
            return []
        with closing(open_existing_db(path, "ro")) as conn:
            try:
                rows = []
                # 分批避免 SQLite 占位符数量超限，复用同一短连接和读锁。
                for idx in range(0, len(uids), 500):
                    chunk = uids[idx:idx + 500]
                    placeholders = ", ".join("?" for _ in chunk)
                    sql = f"SELECT * FROM ranking WHERE uid IN ({placeholders})"
                    args: list = list(chunk)
                    if start_ts is not None:
                        sql += " AND ts >= ?"
                        args.append(start_ts)
                    if end_ts is not None:
                        sql += " AND ts <= ?"
                        args.append(end_ts)
                    if order_by is not None:
                        sql += f" ORDER BY {order_by}"
                    rows.extend(conn.execute(sql, args).fetchall())
                return rows
            except sqlite3.OperationalError as exc:
                if _is_missing_table_error(exc):
                    return []
                raise


async def _query_rankings(region: str, event_id: int, sql: str, args=()) -> List[Ranking]:
    rows = await run_in_pool(_query_rows_sync, ranking_db_path(region, event_id), sql, args)
    return [Ranking.from_row(row) for row in rows]


def query_update_time(
    region: str,
    event_id: int,
) -> Optional[datetime]:
    """检查表更新时间。"""
    path = ranking_db_path(region, event_id)
    try:
        ts = path.stat().st_mtime
    except FileNotFoundError:
        return None
    try:
        wal = Path(f"{path}-wal").stat()
        if wal.st_size > 0:
            ts = max(ts, wal.st_mtime)
    except FileNotFoundError:
        pass
    return datetime.fromtimestamp(ts)


async def query_ranking(
    region: str,
    event_id: int,
    uid: str = None,
    name: str = None,
    rank: int = None,
    start_time: datetime = None,
    end_time: datetime = None,
    limit: int = None,
    order_by: str = None,
) -> List[Ranking]:
    sql = "SELECT * FROM ranking WHERE 1=1"
    args = []

    if uid is not None:
        sql += " AND uid = ?"
        args.append(uid)

    if name is not None:
        name = name[:RANKING_NAME_LEN_LIMIT]
        sql += " AND name = ?"
        args.append(name)

    if rank is not None:
        sql += " AND rank = ?"
        args.append(rank)

    if start_time is not None:
        sql += " AND ts >= ?"
        args.append(start_time.timestamp())

    if end_time is not None:
        sql += " AND ts <= ?"
        args.append(end_time.timestamp())

    if order_by is not None:
        sql += f" ORDER BY {order_by}"

    if limit is not None:
        sql += " LIMIT ?"
        args.append(int(limit))

    return await _query_rankings(region, event_id, sql, args)


async def query_rankings_by_uids(
    region: str,
    event_id: int,
    uids: List[str],
    start_time: datetime = None,
    end_time: datetime = None,
    order_by: str = None,
) -> Dict[str, List[Ranking]]:
    """按多个 UID 一次查回榜线记录，并按 UID 分组返回。"""
    unique_uids = list(dict.fromkeys(str(uid) for uid in uids if uid is not None))
    if not unique_uids:
        return {}
    rows = await run_in_pool(
        _query_rankings_by_uids_sync,
        ranking_db_path(region, event_id),
        unique_uids,
        start_time.timestamp() if start_time is not None else None,
        end_time.timestamp() if end_time is not None else None,
        order_by,
    )
    grouped: Dict[str, List[Ranking]] = {uid: [] for uid in unique_uids}
    for row in rows:
        item = Ranking.from_row(row)
        grouped.setdefault(str(item.uid), []).append(item)
    if order_by is None:
        # 省去 SQL 临时排序，在内存中按各玩家记录时间与自增编号排序。
        for items in grouped.values():
            items.sort(key=lambda item: (item.time, item.id or 0))
    return grouped


async def query_latest_ranking(region: str, event_id: int, ranks: List[int] = None) -> List[Ranking]:
    rows = await run_in_pool(
        _query_latest_ranking_sync,
        ranking_db_path(region, event_id),
        ranks,
    )
    return [Ranking.from_row(row) for row in rows]


async def query_ranking_observation_times(
    region: str,
    event_id: int,
    ranks: List[int],
) -> Dict[int, datetime]:
    """读取各档最后一次被接口成功观测到的时间；旧库无记录时返回空字典。"""
    if not ranks:
        return {}
    placeholders = ", ".join("?" for _ in ranks)
    rows = await run_in_pool(
        _query_rows_sync,
        ranking_db_path(region, event_id),
        f"""
        SELECT rank, observed_ts
        FROM ranking_observation
        WHERE rank IN ({placeholders})
        """,
        list(ranks),
    )
    return {
        int(rank): datetime.fromtimestamp(float(observed_ts))
        for rank, observed_ts in rows
    }


# ================================ 结榜确认样本 ================================ #

def _final_cutoff_sample_from_row(row) -> FinalCutoffSample:
    """把榜线数据库中的确认采样行转换为共享结构。"""
    interval_seconds, slot, observed_ts, complete, scores_json = row
    return FinalCutoffSample(
        interval_seconds=int(interval_seconds),
        slot=int(slot),
        observed_at_ms=int(float(observed_ts) * 1000),
        complete=bool(complete),
        scores={
            int(rank): int(score)
            for rank, score in json.loads(scores_json).items()
        },
    )


async def query_stable_final_cutoff_sample(
    region: str,
    event_id: int,
    interval_seconds: int,
    required_count: int,
) -> Optional[FinalCutoffSample]:
    """返回最近连续 N 个检查槽中已经确认一致的最后一份完整快照。"""
    rows = await run_in_pool(
        _query_rows_sync,
        ranking_db_path(region, event_id),
        """
        SELECT interval_seconds, slot, observed_ts, complete, scores_json
        FROM final_cutoff_sample
        WHERE interval_seconds = ?
        ORDER BY slot DESC
        LIMIT ?
        """,
        (int(interval_seconds), int(required_count)),
    )
    if not rows:
        return None
    return get_stable_final_cutoff_sample(
        (_final_cutoff_sample_from_row(row) for row in rows),
        int(required_count),
    )


async def query_first_ranking_after(
    region: str,
    event_id: int,
    after_time: datetime,
    ranks: List[int] = None,
) -> List[Ranking]:
    rows = await run_in_pool(
        _query_first_ranking_after_sync,
        ranking_db_path(region, event_id),
        after_time.timestamp(),
        ranks,
    )
    return [Ranking.from_row(row) for row in rows]


async def query_ranks_with_interval(
    region: str,
    event_id: int,
    ranks: list[int],
    sample_interval_seconds: int,
) -> List[Ranking]:
    """以一定间隔采样 ranks 的记录。"""
    if not ranks:
        return []
    placeholders = ",".join("?" for _ in ranks)
    sql = f"""
        SELECT id, uid, name, score, rank, MIN(ts) as ts
        FROM ranking
        WHERE rank IN ({placeholders})
        GROUP BY rank, (ts / ?)
        ORDER BY ts ASC
    """
    args = list(ranks) + [sample_interval_seconds]
    return await _query_rankings(region, event_id, sql, args)
