import asyncio
from collections import OrderedDict
from datetime import datetime
import hashlib
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ...utils import *
from ..asset import *
from ..common import *
from ..draw import *
from ..handler import *
from . import honor as honor_mod
from .profile import (
    PlayerAvatarInfo,
    assert_self_bound_account_only,
    get_detailed_profile,
    get_detailed_profile_card,
    get_detailed_profile_card_filter,
)
from .resbox import get_res_icon


# ================================ 视觉常量与配置 ================================ #

RM_PANEL_W = 1040
RM_GAP = 14
RM_LEFT_COL_W = 336
RM_RIGHT_COL_W = RM_PANEL_W - RM_LEFT_COL_W - RM_GAP  # 690

# 个人排位战绩双列主体布局尺寸（主体高 608px）
RM_R1_H = 188
RM_R2_H = 266
RM_R3_H = 126
RM_BODY_H = RM_R1_H + RM_GAP + RM_R2_H + RM_GAP + RM_R3_H  # 608
RM_CHART_H = 202
RM_TROPHY_SZ = 166

RM_INK_PRIMARY = (20, 24, 34, 255)
RM_INK_BODY = (38, 46, 60, 255)
RM_INK_MUTED = (62, 72, 90, 255)
RM_INK_ZERO = (96, 106, 124, 255)

RM_FOCUS_ROW_TINT = (255, 255, 255, 108)
RM_TRACK_BG = (76, 90, 112, 82)

# 分层语义色板：高饱和色用于图形与色标填充，深色阶用于高对比度文字。
RM_WIN_FILL = (26, 168, 108, 255)
RM_WIN_TEXT = (14, 134, 82, 255)
RM_WIN_MID_BLUE = (28, 96, 206, 255)
RM_WIN_LOW_SLATE = (84, 96, 114, 255)
RM_DRAW_FILL = (244, 174, 28, 255)
RM_LOSS_FILL = (228, 82, 100, 255)
RM_LOSS_TEXT = (196, 52, 72, 255)
RM_BONUS_BLUE = (38, 132, 224, 255)

RM_NORMAL_DIFF_BG = (220, 230, 244, 230)
RM_NORMAL_DIFF_FG = (52, 68, 94, 255)
RM_APPEND_DIFF_BG = (238, 218, 252, 234)
RM_APPEND_DIFF_FG = (134, 42, 182, 255)

# 7 大段位语义色板：(文字/主色, 浅底标签色, 走势图横带色)
RM_GRADE_PALETTE: Dict[int, Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int], Tuple[int, int, int, int]]] = {
    1: ((64, 84, 108, 255), (226, 234, 244, 218), (110, 134, 162, 18)),
    2: ((152, 82, 36, 255), (248, 232, 218, 222), (186, 116, 66, 18)),
    3: ((64, 90, 124, 255), (224, 236, 248, 222), (104, 132, 168, 18)),
    4: ((176, 108, 8, 255), (254, 240, 204, 228), (218, 152, 34, 22)),
    5: ((12, 124, 136, 255), (212, 244, 246, 228), (22, 158, 172, 20)),
    6: ((28, 88, 204, 255), (220, 236, 255, 228), (46, 116, 226, 22)),
    7: ((114, 48, 194, 255), (236, 224, 254, 230), (138, 72, 218, 26)),
}

RM_STATUS_PILL_STYLES: Dict[str, Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]] = {
    "active": ((210, 244, 222, 228), (18, 112, 54, 255)),
    "aggregating": ((254, 238, 204, 230), (168, 102, 8, 255)),
    "settled": ((222, 230, 242, 224), (58, 70, 90, 255)),
    "upcoming": ((218, 234, 254, 228), (28, 86, 196, 255)),
    "penalty": ((254, 224, 226, 228), (184, 42, 52, 255)),
}

RM_REGION_LABELS = {
    "cn": "国服",
    "jp": "日服",
    "en": "国际服",
    "tw": "台服",
    "kr": "韩服",
}

# 客户端 RankIconView 600x600 画布中的底座阶级星位置与常驻星芒色调。
RM_UNITY_CLASS_STAR_SLOTS = (
    (300 - 63, 600 - 116),
    (300 - 24, 600 - 102),
    (300 + 24, 600 - 102),
    (300 + 63, 600 - 116),
)
RM_UNITY_KIRA_COLORS = (
    (232, 211, 255),
    (176, 126, 255),
    (255, 158, 209),
)

RANK_MATCH_SUITE_FILTER = get_detailed_profile_card_filter("userRankMatchSeasons")

# 按区服缓存 MasterData 衍生索引，表对象更新时自动失效。
_RM_MD_CACHE: Dict[str, Tuple[Tuple[int, ...], dict]] = {}

# 赛季 Logo 与底座背景解析结果短 TTL 缓存，有效图缓存 10 分钟，空结果仅负缓存 60 秒以兼顾新赛季首开时效。
_RM_SEASON_ASSET_CACHE_TTL_SECS = 600.0
_RM_SEASON_ASSET_NEG_TTL_SECS = 60.0
_RM_SEASON_ASSET_CACHE: Dict[Tuple[str, int, str, str, str], Tuple[float, Optional[Image.Image]]] = {}

# 段位奖杯成品内存 LRU 缓存与胜负环形图极坐标网格缓存。
_RM_TROPHY_LRU_MAX = 64
_RM_TROPHY_LRU: OrderedDict[tuple, Image.Image] = OrderedDict()
_RM_TROPHY_LRU_LOCK = threading.Lock()
_RM_DONUT_GRID_CACHE: Dict[int, Tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
_RM_DONUT_GRID_LOCK = threading.Lock()

# 公开排位赛季页成品图磁盘缓存目录与版本号，布局变更时递增版本号自动失效旧缓存。
RANK_MATCH_PUBLIC_CACHE_DIR = Path(SEKAI_DATA_DIR) / "rank_match_public_cache"
RANK_MATCH_PUBLIC_CACHE_VERSION = "v1"
RANK_MATCH_PUBLIC_CACHE_MAX_FILES = 64
RANK_MATCH_PUBLIC_CACHE_PRUNE_MIN_AGE_SECS = 600

RANK_MATCH_HELP_TEXT = """【Sekai 排位赛】

个人战绩（需抓包，仅限自查）：
/排位  当前或最近赛季战绩与近 8 季走势（别名 /rank、/rm）
/排位 2025秋  指定历史赛季（支持 25秋、12、-1、季前）
/排位 全部  展开历届赛季明细（可组合，如 /排位 12 全部）

公开赛季页（免抓包）：
/排位赛季  当期全段位匹配难度、结算奖励与称号（别名 /rank season、/rms）
/排位赛季 2025秋  指定赛季规则与奖励
更多别名：/排位战绩、/排位赛、/排位奖励、/排位规则、/rankmatch（可加区服前缀如 /jp排位、/jprank）""".strip()


# ================================ MasterData 索引与赛季解析 ================================ #

async def get_rank_match_md_index(ctx: SekaiHandlerContext) -> dict:
    """读取并缓存当前区服的排位赛主数据衍生索引，上游主数据更新后自动重建。"""
    seasons_list, grades_list, classes_list, tiers_list, bonus_list, rboxes = await asyncio.gather(
        ctx.md.rank_match_seasons.get(),
        ctx.md.rank_match_grades.get(),
        ctx.md.rank_match_classes.get(),
        ctx.md.rank_match_tiers.get(),
        ctx.md.rank_match_tier_bonus_points.get(),
        ctx.md.resource_boxes.get(),
    )
    sig = (
        id(seasons_list),
        id(grades_list),
        id(classes_list),
        id(tiers_list),
        id(bonus_list),
        id(rboxes),
    )
    cached = _RM_MD_CACHE.get(ctx.region)
    if cached and cached[0] == sig:
        return cached[1]

    seasons = {int(x["id"]): x for x in (seasons_list or [])}
    grades = {int(x["id"]): str(x.get("name") or f"G{x['id']}") for x in (grades_list or [])}
    classes = {int(x["id"]): str(x.get("name") or "") for x in (classes_list or [])}
    tiers = {int(x["id"]): x for x in (tiers_list or [])}
    bonus = {int(x["rankMatchTierId"]): x for x in (bonus_list or [])}
    tier_rboxes = (rboxes or {}).get("rank_match_season_tier_reward", {})

    # 预先按大段位整理有序 tier ID 列表，便于快速换算底座星数。
    grade_tier_ids: Dict[int, List[int]] = {}
    for tid, row in tiers.items():
        gid = int(row.get("rankMatchGradeId") or 1)
        grade_tier_ids.setdefault(gid, []).append(tid)
    for gid in grade_tier_ids:
        grade_tier_ids[gid].sort()

    fp_raw = (
        f"{ctx.region}:{len(seasons)}:{len(grades)}:{len(classes)}:{len(tiers)}:"
        f"{len(bonus)}:{len(tier_rboxes)}:{max(seasons.keys(), default=0)}"
    )
    md_fingerprint = hashlib.sha1(fp_raw.encode("utf-8")).hexdigest()[:12]

    index = {
        "md_fingerprint": md_fingerprint,
        "seasons": seasons,
        "grades": grades,
        "classes": classes,
        "tiers": tiers,
        "bonus": bonus,
        "tier_rboxes": tier_rboxes,
        "grade_tier_ids": grade_tier_ids,
    }
    _RM_MD_CACHE[ctx.region] = (sig, index)
    return index


def resolve_season_status(season: dict, now_ms: Optional[int] = None) -> Tuple[str, str]:
    """根据当前时间戳判断赛季处于未开始、进行中、结算中或已结算。"""
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    start_at = int(season.get("startAt") or 0)
    agg_at = int(season.get("aggregatedAt") or season.get("closedAt") or 0)
    pub_at = int(season.get("rankingPublishedAt") or agg_at)
    if start_at and now < start_at:
        return "upcoming", "未开始"
    if agg_at and now < agg_at:
        return "active", "进行中"
    if pub_at and now < pub_at:
        return "aggregating", "结算中"
    return "settled", "已结算"


def pick_default_public_season_id(md: dict, now_ms: Optional[int] = None) -> Optional[int]:
    """为公开赛季页选择默认赛季：优先进行中赛季，其次最近已开启赛季。"""
    seasons = list(md["seasons"].values())
    if not seasons:
        return None
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)

    active = [
        s for s in seasons
        if int(s.get("startAt") or 0) <= now < int(s.get("aggregatedAt") or s.get("closedAt") or 0)
    ]
    if active:
        return int(max(active, key=lambda s: (int(s.get("startAt") or 0), int(s["id"])))["id"])

    started = [s for s in seasons if int(s.get("startAt") or 0) <= now]
    if started:
        return int(max(started, key=lambda s: (int(s.get("startAt") or 0), int(s["id"])))["id"])

    return int(min(seasons, key=lambda s: (int(s.get("startAt") or 0), int(s["id"])))["id"])


def parse_season_selector(
    md: dict,
    raw_query: str,
    *,
    candidate_ids: Optional[List[int]] = None,
    now_ms: Optional[int] = None,
) -> Optional[int]:
    """将用户输入的赛季编号、负数倒序索引或年份季节名称解析为赛季 ID。

    未命中任何赛季时返回 None。负数索引按 candidate_ids（缺省时按已开启赛季）降序定位。
    """
    q = (raw_query or "").strip()
    if not q:
        return None
    seasons: Dict[int, dict] = md["seasons"]
    if not seasons:
        return None

    # 1. 负数倒序索引（如 -1 表示最新一季，-2 表示上一季）
    if re.fullmatch(r"-\d+", q):
        offset = int(q)
        if candidate_ids is not None:
            ordered = sorted(set(int(x) for x in candidate_ids), reverse=True)
        else:
            now = int(time.time() * 1000) if now_ms is None else int(now_ms)
            started = [int(s["id"]) for s in seasons.values() if int(s.get("startAt") or 0) <= now]
            ordered = sorted(started or list(seasons.keys()), reverse=True)
        idx = abs(offset) - 1
        return ordered[idx] if 0 <= idx < len(ordered) else None

    # 2. 正整数赛季编号（支持 12、s12、S12、第12季、第12赛季）
    m_id = re.fullmatch(r"(?:s|第)?\s*(\d+)\s*(?:赛季|季)?", q, re.I)
    if m_id:
        sid = int(m_id.group(1))
        return sid if sid in seasons else None

    low = re.sub(r"[\s_\-]+", "", q.lower())

    # 3. 季前赛关键词
    if low in ("季前", "季前赛", "pre", "preseason", "プレ", "プレシーズン"):
        for sid, s in sorted(seasons.items()):
            sname = str(s.get("name") or "").lower()
            ab = str(s.get("assetbundleName") or "").lower()
            if "プレ" in sname or "pre" in sname or "pre" in ab or "季前" in sname:
                return sid

    # 4. 年份加季节匹配（如 2025秋、25秋、2025autumn、2025fall）
    m_ys = re.fullmatch(
        r"(?:20)?(\d{2})年?(春|夏|秋|冬|spring|summer|autumn|fall|winter)(?:季|赛|赛季)?",
        low,
        re.I,
    )
    if m_ys:
        yy = m_ys.group(1)
        year_full = f"20{yy}"
        token = m_ys.group(2).lower()
        season_en = {
            "春": "spring",
            "夏": "summer",
            "秋": "autumn",
            "冬": "winter",
            "spring": "spring",
            "summer": "summer",
            "autumn": "autumn",
            "fall": "autumn",
            "winter": "winter",
        }[token]
        # 优先精确匹配显示名（如 CN 赛季名可能比 assetbundleName 领先一年）。
        for sid, s in sorted(seasons.items()):
            norm_name = re.sub(r"[\s_\-]+", "", str(s.get("name") or "").lower())
            if norm_name == f"{year_full}{season_en}" or norm_name == f"{yy}{season_en}":
                return sid
        for sid, s in sorted(seasons.items()):
            norm_ab = re.sub(r"[\s_\-]+", "", str(s.get("assetbundleName") or "").lower())
            if norm_ab == f"{year_full}{season_en}":
                return sid

    # 5. 兜底：对赛季原名或资源名进行大小写不敏感子串匹配（优先较新赛季）
    for sid, s in sorted(seasons.items(), reverse=True):
        norm_name = re.sub(r"[\s_\-]+", "", str(s.get("name") or "").lower())
        norm_ab = re.sub(r"[\s_\-]+", "", str(s.get("assetbundleName") or "").lower())
        if low and (low in norm_name or low in norm_ab):
            return sid

    return None


def _extract_personal_args(raw_args: str) -> Tuple[bool, str]:
    """提取个人战绩参数中的全部展开标记，返回 (是否展开历届明细, 剩余赛季参数)。"""
    show_all = False
    rem_tokens: List[str] = []
    for tok in (raw_args or "").strip().split():
        if tok.lower() in ("全部", "all", "明细", "历史", "历届", "full"):
            show_all = True
        else:
            rem_tokens.append(tok)
    return show_all, " ".join(rem_tokens).strip()


def _is_help_arg(raw_args: str) -> bool:
    return (raw_args or "").strip().lower() in ("help", "帮助", "?", "？", "-h")


# ================================ 数据提取与格式化 ================================ #

def _format_tier_parts(md: dict, tier_id: int) -> Tuple[str, str, str, int, int, dict]:
    """解析段位档位元数据，返回 (完整名称, 大段位名, 阶位名, 大段位ID, 底座星数, 原始记录)。"""
    t = md["tiers"].get(tier_id) or {
        "rankMatchGradeId": 1,
        "rankMatchClassId": 1,
        "point": 5,
        "gradeAssetbundleName": "grade_01",
        "tierAssetbundleName": "tier_01",
    }
    gid = int(t.get("rankMatchGradeId") or 1)
    gname = md["grades"].get(gid, "未知")
    cname = "" if gid == 7 else md["classes"].get(int(t.get("rankMatchClassId") or 0), "")
    full_label = gname if gid == 7 or not cname else f"{gname} {cname}"
    if gid == 7:
        star_cnt = 0
    else:
        same_grade = md["grade_tier_ids"].get(gid, [])
        star_cnt = (same_grade.index(tier_id) + 1) if tier_id in same_grade else 1
    return full_label, gname, cname, gid, star_cnt, t


def _format_season_period(season: dict, with_time: bool = False) -> str:
    st = season.get("startAt")
    ed = season.get("aggregatedAt") or season.get("closedAt")
    if not st or not ed:
        return ""
    fmt = "%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d"
    return f"{datetime.fromtimestamp(st / 1000).strftime(fmt)} 至 {datetime.fromtimestamp(ed / 1000).strftime(fmt)}"


def _format_playable_time(season: dict) -> str:
    pts = season.get("rankMatchSeasonPlayableTimes") or season.get("rankMatchSeasonPlayableTime") or []
    if not pts:
        return ""
    st = str(pts[0].get("startTime") or "")[:5]
    ed = str(pts[0].get("endTime") or "")[:5]
    if not st or not ed:
        return ""
    if st == "04:00" and ed == "03:59":
        return "全天开放"
    return f"每日 {st} 至次日 {ed}" if ed < st else f"每日 {st} 至 {ed}"


def _resolve_tier_reward(md: dict, season: dict, tier_id: int) -> Tuple[int, int, Optional[int]]:
    rewards = season.get("rankMatchSeasonTierRewards") or season.get("rankMatchSeasonTierReward") or []
    row = next((r for r in rewards if int(r.get("rankMatchTierId") or 0) == tier_id), None)
    if not row:
        return 0, 0, None
    box = md["tier_rboxes"].get(row.get("resourceBoxId"))
    if not box:
        return 0, 0, None
    jewel, coin, honor_id = 0, 0, None
    for d in box.get("details") or []:
        rt = d.get("resourceType")
        if rt == "jewel":
            jewel += int(d.get("resourceQuantity") or 0)
        elif rt == "coin":
            coin += int(d.get("resourceQuantity") or 0)
        elif rt == "honor" and honor_id is None and d.get("resourceId") is not None:
            honor_id = int(d["resourceId"])
    return jewel, coin, honor_id


def _resolve_tier_play_levels(
    season: dict,
    tier_id: int,
) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
    rows = season.get("rankMatchSeasonTierMusicPlayLevels") or season.get("rankMatchSeasonTierMusicPlayLevel") or []
    row = next((r for r in rows if int(r.get("rankMatchTierId") or 0) == tier_id), None)
    if not row:
        return None, None
    normal = (int(row["fromPlayLevel"]), int(row["toPlayLevel"]))
    apd_from = row.get("fromPlayLevelForAppend")
    apd_to = row.get("toPlayLevelForAppend")
    append = (int(apd_from), int(apd_to)) if apd_from and apd_to else None
    return normal, append


def _short_season_label(season_name: str, sid: int) -> str:
    raw = str(season_name or "").strip()
    m = re.match(r"^(20)?(\d{2})\s*(SPRING|SUMMER|AUTUMN|WINTER)$", raw, re.I)
    if m:
        s_map = {"SPRING": "春", "SUMMER": "夏", "AUTUMN": "秋", "WINTER": "冬"}
        return f"{m.group(2)}{s_map[m.group(3).upper()]}"
    if "プレ" in raw or "pre" in raw.lower() or "季前" in raw:
        return "季前"
    return raw[:6] if raw else f"S{sid}"


def _pick_trailing_window(sorted_desc_records: List[dict], focus_sid: int, limit: int = 8) -> List[dict]:
    """选取截至当前聚焦赛季的最近 limit 季滑动窗口。"""
    up_to = [r for r in sorted_desc_records if int(r["rankMatchSeasonId"]) <= int(focus_sid)]
    return list(up_to[:limit]) if up_to else list(sorted_desc_records[:limit])


def _winrate_color(wr: float):
    if wr >= 60.0:
        return RM_WIN_TEXT
    if wr >= 50.0:
        return RM_WIN_MID_BLUE
    return RM_WIN_LOW_SLATE


def _grade_color(gid: int):
    return RM_GRADE_PALETTE.get(gid, RM_GRADE_PALETTE[1])[0]


def _grade_pill_bg(gid: int):
    return RM_GRADE_PALETTE.get(gid, RM_GRADE_PALETTE[1])[1]


def _grade_band_bg(gid: int):
    return RM_GRADE_PALETTE.get(gid, RM_GRADE_PALETTE[1])[2]


# ================================ 资源加载与奖杯合成 ================================ #

RM_OPTIONAL_STATIC_FALLBACK_HINTS: Dict[str, str] = {
    "rank_match/rankicon_class.png": "已跳过底座阶级星",
    "rank_match/tex_rank_icon_01.png": "已跳过星芒特效",
    "rank_match/icon_rankpoint_active.png": "已回退默认点数图标",
    "rank_match/icon_rankpoint_noActive.png": "已回退默认点数图标",
    "jewel.png": "已跳过水晶图标",
}

# 记录已输出过缺失告警的静态素材路径，避免单次查询或高频调用重复刷屏；文件补齐后自动清除记录。
_RM_MISSING_STATIC_WARNED: set[str] = set()


def _load_static_img_optional(ctx: SekaiHandlerContext, rel_path: str) -> Optional[Image.Image]:
    """读取 static_images 下的可选图片，缺失时按路径去重输出 WARNING 并返回 None。"""
    try:
        img = ctx.static_imgs.get(rel_path, allow_error=False)
        _RM_MISSING_STATIC_WARNED.discard(rel_path)
        return img
    except Exception as e:
        if rel_path not in _RM_MISSING_STATIC_WARNED:
            _RM_MISSING_STATIC_WARNED.add(rel_path)
            base_dir = getattr(ctx.static_imgs, "dir", DEFAULT_STATIC_IMAGE_DIR)
            expected_path = pjoin(base_dir, rel_path)
            fallback_hint = RM_OPTIONAL_STATIC_FALLBACK_HINTS.get(rel_path, "已跳过该装饰图")
            if isinstance(e, FileNotFoundError):
                logger.warning(f"排位赛缺少静态素材 {expected_path}，{fallback_hint}")
            else:
                logger.warning(f"排位赛静态素材读取失败 {expected_path}（{get_exc_desc(e)}），{fallback_hint}")
        return None


async def _load_rip_with_jp_fallback(ctx: SekaiHandlerContext, path: str) -> Optional[Image.Image]:
    """优先从当前区服读取解包图，缺失时回退日服并启用内存缓存与缺失短期缓存。"""
    img = await ctx.rip.img(
        path,
        default=None,
        use_img_cache=True,
        decode_in_pool=True,
        cache_missing_secs=300,
    )
    if img is None and ctx.region != "jp":
        img = await SekaiHandlerContext.from_region("jp").rip.img(
            path,
            default=None,
            use_img_cache=True,
            decode_in_pool=True,
            cache_missing_secs=300,
        )
    return img


def _get_optional_static_mtime(ctx: SekaiHandlerContext, rel_path: str) -> int:
    """获取可选静态素材的文件修改时间戳（毫秒），缺失时返回 0。"""
    base_dir = getattr(ctx.static_imgs, "dir", DEFAULT_STATIC_IMAGE_DIR)
    fullpath = pjoin(base_dir, rel_path)
    try:
        return int(os.path.getmtime(fullpath) * 1000)
    except OSError:
        return 0


async def _load_season_logo(ctx: SekaiHandlerContext, season: dict) -> Optional[Image.Image]:
    """读取赛季 Logo，非日服缺失时按赛季名回退日服并缓存解析结果。"""
    sid = int(season.get("id") or 0)
    ab = str(season.get("assetbundleName") or "")
    sname = str(season.get("name") or "")
    cache_key = (ctx.region, sid, ab, sname, "logo")
    now_mono = time.monotonic()
    cached = _RM_SEASON_ASSET_CACHE.get(cache_key)
    if cached is not None and now_mono < cached[0]:
        return cached[1]

    img: Optional[Image.Image] = None
    if ab:
        img = await ctx.rip.img(
            f"rank_live/logo/{ab}/main.png",
            default=None,
            use_img_cache=True,
            decode_in_pool=True,
            cache_missing_secs=300,
        )
    if img is None and ctx.region != "jp":
        jp_ctx = SekaiHandlerContext.from_region("jp")
        m = re.match(r"^\s*(20\d{2})\s*(SPRING|SUMMER|AUTUMN|WINTER)\s*$", sname, re.I)
        if m:
            by_name = f"{m.group(1)}_{m.group(2).lower()}"
            img = await jp_ctx.rip.img(
                f"rank_live/logo/{by_name}/main.png",
                default=None,
                use_img_cache=True,
                decode_in_pool=True,
                cache_missing_secs=300,
            )
        if img is None and ab:
            img = await jp_ctx.rip.img(
                f"rank_live/logo/{ab}/main.png",
                default=None,
                use_img_cache=True,
                decode_in_pool=True,
                cache_missing_secs=300,
            )

    ttl = _RM_SEASON_ASSET_CACHE_TTL_SECS if img is not None else _RM_SEASON_ASSET_NEG_TTL_SECS
    _RM_SEASON_ASSET_CACHE[cache_key] = (now_mono + ttl, img)
    return img


async def _load_season_grade_bg(ctx: SekaiHandlerContext, season: dict) -> Optional[Image.Image]:
    """读取赛季段位底座背景图，兼容国服赛季名与资源名年份错位并缓存解析结果。"""
    sid = int(season.get("id") or 0)
    ab = str(season.get("assetbundleName") or "")
    sname = str(season.get("name") or "")
    cache_key = (ctx.region, sid, ab, sname, "bg")
    now_mono = time.monotonic()
    cached = _RM_SEASON_ASSET_CACHE.get(cache_key)
    if cached is not None and now_mono < cached[0]:
        return cached[1]

    bg: Optional[Image.Image] = None
    if ab:
        bg = await ctx.rip.img(
            f"rank_live/icon/{ab}_grade_background/bg.png",
            default=None,
            use_img_cache=True,
            decode_in_pool=True,
            cache_missing_secs=300,
        )
    if bg is None and ctx.region != "jp":
        jp_ctx = SekaiHandlerContext.from_region("jp")
        m = re.match(r"^\s*(20\d{2})\s*(SPRING|SUMMER|AUTUMN|WINTER)\s*$", sname, re.I)
        if m:
            by_name = f"{m.group(1)}_{m.group(2).lower()}"
            bg = await jp_ctx.rip.img(
                f"rank_live/icon/{by_name}_grade_background/bg.png",
                default=None,
                use_img_cache=True,
                decode_in_pool=True,
                cache_missing_secs=300,
            )
        if bg is None and ab:
            bg = await jp_ctx.rip.img(
                f"rank_live/icon/{ab}_grade_background/bg.png",
                default=None,
                use_img_cache=True,
                decode_in_pool=True,
                cache_missing_secs=300,
            )

    ttl = _RM_SEASON_ASSET_CACHE_TTL_SECS if bg is not None else _RM_SEASON_ASSET_NEG_TTL_SECS
    _RM_SEASON_ASSET_CACHE[cache_key] = (now_mono + ttl, bg)
    return bg


def _add_blend_roi_inplace(
    stage_f: np.ndarray,
    overlay_rgba: np.ndarray,
    pos: Tuple[int, int],
) -> None:
    """在浮点 RGBA 画布的局部重叠区域原地执行加法混合，避免整图分配与格式转换。"""
    bh, bw = stage_f.shape[:2]
    oh, ow = overlay_rgba.shape[:2]
    px, py = pos
    bx0 = max(0, px)
    by0 = max(0, py)
    bx1 = min(bw, px + ow)
    by1 = min(bh, py + oh)
    if bx0 >= bx1 or by0 >= by1:
        return
    ox0 = bx0 - px
    oy0 = by0 - py
    ox1 = ox0 + (bx1 - bx0)
    oy1 = oy0 + (by1 - by0)

    b = stage_f[by0:by1, bx0:bx1]
    l = overlay_rgba[oy0:oy1, ox0:ox1]
    b_rgb, b_a = b[:, :, :3], b[:, :, 3:4]
    l_rgb, l_a = l[:, :, :3], l[:, :, 3:4]
    out_pre = np.clip(b_rgb * b_a + l_rgb * l_a, 0.0, 1.0)
    out_a = np.clip(b_a + l_a * (1.0 - b_a), 0.0, 1.0)
    safe = np.where(out_a > 1e-5, out_a, 1.0)
    out_rgb = np.where(out_a > 1e-5, np.clip(out_pre / safe, 0.0, 1.0), 0.0)
    stage_f[by0:by1, bx0:bx1, :3] = out_rgb
    stage_f[by0:by1, bx0:bx1, 3:4] = out_a


def _add_blend_onto(base: Image.Image, overlay: Image.Image, pos: Tuple[int, int]) -> Image.Image:
    """以加法混合叠加星芒贴图，仅对重叠局部区域计算以复刻客户端粒子发光效果。"""
    bw, bh = base.size
    ow, oh = overlay.size
    px, py = pos
    bx0 = max(0, px)
    by0 = max(0, py)
    bx1 = min(bw, px + ow)
    by1 = min(bh, py + oh)
    if bx0 >= bx1 or by0 >= by1:
        return base.copy()
    ox0 = bx0 - px
    oy0 = by0 - py
    ox1 = ox0 + (bx1 - bx0)
    oy1 = oy0 + (by1 - by0)

    out = base.copy()
    b_roi = np.array(out.crop((bx0, by0, bx1, by1)).convert("RGBA"), dtype=np.float32) / 255.0
    l_roi = np.asarray(overlay.crop((ox0, oy0, ox1, oy1)).convert("RGBA"), dtype=np.float32) / 255.0
    _add_blend_roi_inplace(b_roi, l_roi, (0, 0))
    blended = Image.fromarray((b_roi * 255.0).astype(np.uint8), "RGBA")
    out.paste(blended, (bx0, by0))
    return out


def _multiply_tint_f32(img: Image.Image, rgb: Tuple[int, int, int], alpha_scale: float = 1.0) -> np.ndarray:
    arr = np.array(img.convert("RGBA"), dtype=np.float32) / 255.0
    arr[:, :, 0] *= rgb[0] / 255.0
    arr[:, :, 1] *= rgb[1] / 255.0
    arr[:, :, 2] *= rgb[2] / 255.0
    arr[:, :, 3] = np.clip(arr[:, :, 3] * alpha_scale, 0.0, 1.0)
    return arr


def _compose_rankicon_sync(
    bg: Optional[Image.Image],
    trophy: Optional[Image.Image],
    class_star: Optional[Image.Image],
    tex_rank: Optional[Image.Image],
    gid: int,
    class_star_count: int,
    size: int,
    with_sparkles: bool,
) -> Image.Image:
    """同步合成单枚段位奖杯（底图、奖杯、底座星与局部 ROI 星芒叠加），适合在线程池执行。"""
    stage = Image.new("RGBA", (600, 600), (0, 0, 0, 0))
    if bg is not None:
        bg_rgba = bg if bg.mode == "RGBA" else bg.convert("RGBA")
        if bg_rgba.size != (600, 600):
            bg_rgba = bg_rgba.resize((600, 600), Image.Resampling.LANCZOS)
        stage.alpha_composite(bg_rgba)

    if trophy is not None:
        tr_rgba = trophy if trophy.mode == "RGBA" else trophy.convert("RGBA")
        if tr_rgba.size != (600, 600):
            tr_rgba = tr_rgba.resize((600, 600), Image.Resampling.LANCZOS)
        stage.alpha_composite(tr_rgba)

    if gid < 7 and class_star_count > 0 and class_star is not None:
        star_40 = class_star.resize((40, 40), Image.Resampling.LANCZOS)
        for slot_idx in range(min(class_star_count, 4)):
            cx, cy = RM_UNITY_CLASS_STAR_SLOTS[slot_idx]
            stage.alpha_composite(star_40, (cx - 20, cy - 20))

    if with_sparkles and tex_rank is not None and tex_rank.width >= 256 and tex_rank.height >= 256:
        kira_little = tex_rank.crop((0, 128, 128, 256))
        kira_cross = tex_rank.crop((128, 128, 256, 256))
        c_white, c_violet, c_pink = RM_UNITY_KIRA_COLORS
        sparkles = [
            (kira_cross, 456, 174, 116, c_white, 0.96),
            (kira_little, 146, 224, 68, c_violet, 0.92),
            (kira_little, 474, 344, 54, c_pink, 0.90),
            (kira_cross, 158, 384, 74, c_white, 0.84),
        ]
        if gid >= 5:
            sparkles.append((kira_little, 396, 112, 46, c_white, 0.86))
        if gid >= 6:
            sparkles.append((kira_little, 212, 124, 42, c_pink, 0.84))
        if gid >= 7:
            sparkles.append((kira_cross, 496, 254, 64, c_violet, 0.88))

        stage_f = np.array(stage, dtype=np.float32) / 255.0
        for sp_img, sx, sy, ssz, col, a_scale in sparkles:
            sp_arr = _multiply_tint_f32(sp_img.resize((ssz, ssz), Image.Resampling.LANCZOS), col, a_scale)
            _add_blend_roi_inplace(stage_f, sp_arr, (sx - ssz // 2, sy - ssz // 2))
        stage = Image.fromarray((stage_f * 255.0).astype(np.uint8), "RGBA")

    return stage.resize((size, size), Image.Resampling.LANCZOS)


async def _compose_authentic_rankicon(
    ctx: SekaiHandlerContext,
    grade_asset: str,
    season: dict,
    gid: int,
    class_star_count: int,
    size: int = RM_TROPHY_SZ,
    *,
    season_bg_cache: Optional[Image.Image] = None,
    with_sparkles: bool = True,
) -> Image.Image:
    """按客户端 RankIconView 图层顺序合成段位奖杯，并按参数与素材签名缓存成品。"""
    star_sig = _get_optional_static_mtime(ctx, "rank_match/rankicon_class.png") if (gid < 7 and class_star_count > 0) else 0
    spark_sig = _get_optional_static_mtime(ctx, "rank_match/tex_rank_icon_01.png") if with_sparkles else 0
    cache_key = (
        ctx.region,
        int(season.get("id") or 0),
        str(season.get("assetbundleName") or ""),
        str(season.get("name") or ""),
        grade_asset,
        gid,
        class_star_count,
        size,
        bool(with_sparkles),
        star_sig,
        spark_sig,
    )
    with _RM_TROPHY_LRU_LOCK:
        cached = _RM_TROPHY_LRU.get(cache_key)
        if cached is not None:
            _RM_TROPHY_LRU.move_to_end(cache_key)
            return cached

    if season_bg_cache is not None:
        bg = season_bg_cache
        trophy = await _load_rip_with_jp_fallback(ctx, f"rank_live/icon/{grade_asset}/main.png")
    else:
        bg, trophy = await asyncio.gather(
            _load_season_grade_bg(ctx, season),
            _load_rip_with_jp_fallback(ctx, f"rank_live/icon/{grade_asset}/main.png"),
        )

    class_star = _load_static_img_optional(ctx, "rank_match/rankicon_class.png") if (gid < 7 and class_star_count > 0) else None
    tex_rank = _load_static_img_optional(ctx, "rank_match/tex_rank_icon_01.png") if with_sparkles else None

    result = await run_in_pool_until_complete(
        _compose_rankicon_sync,
        bg,
        trophy,
        class_star,
        tex_rank,
        gid,
        class_star_count,
        size,
        with_sparkles,
    )
    # 仅在主奖杯素材成功加载时写入缓存，避免临时网络异常污染缓存。
    if trophy is not None:
        with _RM_TROPHY_LRU_LOCK:
            _RM_TROPHY_LRU[cache_key] = result
            _RM_TROPHY_LRU.move_to_end(cache_key)
            while len(_RM_TROPHY_LRU) > _RM_TROPHY_LRU_MAX:
                _RM_TROPHY_LRU.popitem(last=False)
    return result


# ================================ 基础组件与矢量图表绘制 ================================ #

def _tx(size: int = 15, bold: bool = False, color=RM_INK_PRIMARY) -> TextStyle:
    return TextStyle(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size, color)


def _otext(text: str, size: int = 15, bold: bool = False, color=RM_INK_PRIMARY) -> TextBox:
    return TextBox(text, _tx(size, bold, color), overflow="clip", optical_center=True).set_omit_parent_bg(True)


def _pil_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return get_font(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size)


def _cell_text(
    text: str,
    width: int,
    height: int,
    align: str = "l",
    size: int = 14,
    bold: bool = False,
    color=RM_INK_PRIMARY,
) -> TextBox:
    return (
        TextBox(text, _tx(size, bold, color), overflow="clip", optical_center=False)
        .set_padding(0)
        .set_text_offset((0, -1))
        .set_size((width, height))
        .set_content_align(align)
        .set_omit_parent_bg(True)
    )


def _draw_wld_cell(wins: int, loses: int, draws: int, width: int, height: int):
    with HSplit().set_size((width, height)).set_padding(0).set_sep(4).set_item_align("c").set_content_align("c"):
        TextBox(str(wins), _tx(14, False, RM_INK_BODY), overflow="clip", optical_center=False).set_padding(0).set_text_offset((0, -1)).set_omit_parent_bg(True)
        TextBox("/", _tx(13, False, RM_INK_ZERO), overflow="clip", optical_center=False).set_padding(0).set_text_offset((0, -1)).set_omit_parent_bg(True)
        TextBox(str(loses), _tx(14, False, RM_INK_BODY), overflow="clip", optical_center=False).set_padding(0).set_text_offset((0, -1)).set_omit_parent_bg(True)
        TextBox("/", _tx(13, False, RM_INK_ZERO), overflow="clip", optical_center=False).set_padding(0).set_text_offset((0, -1)).set_omit_parent_bg(True)
        TextBox(str(draws), _tx(14, False, RM_INK_BODY if draws > 0 else RM_INK_ZERO), overflow="clip", optical_center=False).set_padding(0).set_text_offset((0, -1)).set_omit_parent_bg(True)


def _draw_pill(text: str, bg_rgba, fg_rgba, font_size: int = 12, pad: Tuple[int, int] = (8, 3)):
    return (
        TextBox(text, _tx(font_size, True, fg_rgba), overflow="clip", optical_center=True)
        .set_bg(RoundRectBg(bg_rgba, 6))
        .set_padding(pad)
    )


def _draw_fixed_diff_tag(text: str, bg_rgba, fg_rgba, width: int = 58, height: int = 20):
    with Frame().set_size((width, height)).set_content_align("c").set_bg(RoundRectBg(bg_rgba, 5)):
        _otext(text, 12, True, fg_rgba)


def _draw_section_header(title: str, right_text: str = "", width: int = 646):
    with Frame().set_size((width, 24)).set_content_align("l"):
        with HSplit().set_size((width, 24)).set_item_align("c").set_content_align("l"):
            _otext(title, 18, True, RM_INK_PRIMARY)
        if right_text:
            with HSplit().set_size((width, 24)).set_item_align("c").set_content_align("r"):
                _otext(right_text, 12, False, RM_INK_MUTED)


def _draw_footer_panel(text: str):
    with HSplit().set_w(RM_PANEL_W).set_padding((22, 13)).set_item_align("c").set_content_align("l").set_bg(roundrect_bg()):
        _otext(text, 14, False, RM_INK_BODY)


def _make_ticked_bar_img(ratio: float, width: int, height: int, fill_rgba, ticks: int = 5) -> Image.Image:
    scale = 2
    w, h = width * scale, height * scale
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r = h // 2
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=RM_TRACK_BG)
    clamped = max(0.0, min(1.0, ratio))
    if clamped > 0:
        fw = max(h, int(round(w * clamped)))
        draw.rounded_rectangle((0, 0, min(fw, w) - 1, h - 1), radius=r, fill=fill_rgba)
    for idx in range(1, ticks):
        tx = int(round(w * idx / ticks))
        tick_col = (255, 255, 255, 145) if (idx / ticks) <= clamped else (255, 255, 255, 72)
        draw.rectangle((tx, 2 * scale, tx + scale - 1, h - 2 * scale - 1), fill=tick_col)
    return img.resize((width, height), Image.Resampling.LANCZOS)


def _make_swatch_img(color, width: int = 10, height: int = 10) -> Image.Image:
    scale = 3
    w, h = width * scale, height * scale
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, w - 1, h - 1), radius=3 * scale, fill=color)
    return img.resize((width, height), Image.Resampling.LANCZOS)


def _resolve_personal_footer_hint(
    *,
    show_all_history: bool,
    is_latest: bool,
    total_records: int,
) -> str:
    """按当前视图状态返回语义化底部引导文案，避免硬编码过期年份或引导无效操作。"""
    if show_all_history:
        return "发送“/排位 赛季名或编号”查看对应赛季详情，发送“/排位赛季”查看全段位难度与奖励"
    if total_records <= 1:
        return "发送“/排位赛季”查看全段位难度与奖励，发送“/排位 help”查看全部用法"
    if is_latest:
        return "发送“/排位 赛季名或编号”查看历史赛季，发送“/排位 全部”展开历届明细，发送“/排位赛季”查看全段位奖励"
    return "发送“/排位”返回最新赛季，发送“/排位 全部”展开历届明细"


def _make_fallback_point_gem(active: bool, accent_rgba, size: int = 26) -> Image.Image:
    """静态音符宝石贴图缺失时的回退菱形宝石绘制。"""
    scale = 2
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    c = s / 2.0
    r = s * 0.42
    pts = [(c, c - r), (c + r, c), (c, c + r), (c - r, c)]
    fill = accent_rgba if active else (130, 142, 162, 130)
    outline = (255, 255, 255, 210) if active else (255, 255, 255, 95)
    draw.polygon(pts, fill=fill, outline=outline)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _get_donut_polar_grid(size: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """按尺寸缓存胜负环形图的 4x 极坐标距离、角度与环带覆盖率网格。"""
    with _RM_DONUT_GRID_LOCK:
        cached = _RM_DONUT_GRID_CACHE.get(size)
        if cached is not None:
            return cached

    scale = 4
    s = size * scale
    cx = cy = (s - 1) / 2.0
    yy, xx = np.mgrid[0:s, 0:s].astype(np.float32)
    dx = xx - cx
    dy = yy - cy
    dist = np.hypot(dx, dy)
    # 顺时针角度：12 点钟为 0 度，范围 [0, 360)
    ang = (np.degrees(np.arctan2(dy, dx)) + 90.0) % 360.0

    stroke = 11.0 * scale
    r_outer = (size / 2.0 - 3.5) * scale
    r_inner = r_outer - stroke
    ring_cov = np.clip(r_outer + 0.6 - dist, 0.0, 1.0) * np.clip(dist - (r_inner - 0.6), 0.0, 1.0)

    grid = (dist, ang, ring_cov)
    with _RM_DONUT_GRID_LOCK:
        _RM_DONUT_GRID_CACHE[size] = grid
    return grid


def _make_seamless_donut(
    wins: int,
    draws: int,
    loses: int,
    size: int = 118,
    play_count: Optional[int] = None,
) -> Image.Image:
    """绘制 4x 解析抗锯齿的无缝径向直切三色胜负环形图。"""
    scale = 4
    s = size * scale
    dist, ang, ring_cov = _get_donut_polar_grid(size)

    total = wins + draws + loses
    active_segs = [(cnt, col) for cnt, col in (
        (wins, RM_WIN_FILL),
        (draws, RM_DRAW_FILL),
        (loses, RM_LOSS_FILL),
    ) if cnt > 0]

    ring_arr = np.zeros((s, s, 4), dtype=np.float32)
    if total <= 0 or not active_segs:
        ring_arr[:, :, 0] = 76.0
        ring_arr[:, :, 1] = 90.0
        ring_arr[:, :, 2] = 112.0
        ring_arr[:, :, 3] = ring_cov * 0.28 * 255.0
    else:
        k = len(active_segs)
        # 极小占比的非零平局保底 6 度，保持清晰可见的径向直切色块。
        min_deg = 6.0 if k > 1 else 360.0
        spans = [max(min_deg, 360.0 * cnt / total) for cnt, _ in active_segs]
        diff = sum(spans) - 360.0
        if abs(diff) > 1e-4:
            max_i = max(range(k), key=lambda i: spans[i])
            spans[max_i] -= diff

        boundaries = [0.0]
        acc = 0.0
        for sp in spans[:-1]:
            acc += sp
            boundaries.append(acc)

        seg_idx = np.zeros((s, s), dtype=np.int32)
        cursor = 0.0
        for i, sp in enumerate(spans):
            mask = (ang >= cursor) if i == k - 1 else ((ang >= cursor) & (ang < cursor + sp))
            seg_idx[mask] = i
            cursor += sp

        cols_arr = np.array([col[:3] for _, col in active_segs], dtype=np.float32)
        seg_rgb = cols_arr[seg_idx]

        # 对每条径向分界线做 1.2px 跨色抗锯齿，杜绝直切边界锯齿与灰边。
        if k > 1:
            for b_idx, b_deg in enumerate(boundaries):
                left_col = cols_arr[(b_idx - 1) % k]
                right_col = cols_arr[b_idx]
                d_deg = ((ang - b_deg + 180.0) % 360.0) - 180.0
                d_px = np.radians(d_deg) * dist
                t = np.clip(d_px / 1.2 + 0.5, 0.0, 1.0)
                near = np.abs(d_px) < 1.2
                for c in range(3):
                    blended = left_col[c] * (1.0 - t) + right_col[c] * t
                    seg_rgb[:, :, c] = np.where(near, blended, seg_rgb[:, :, c])

        ring_arr[:, :, :3] = seg_rgb
        ring_arr[:, :, 3] = ring_cov * 255.0

    s2 = size * 2
    ring_2x = Image.fromarray(np.clip(ring_arr, 0, 255).astype(np.uint8), "RGBA").resize((s2, s2), Image.Resampling.LANCZOS)
    base_2x = Image.new("RGBA", (s2, s2), (0, 0, 0, 0))

    sh_alpha = ring_2x.getchannel("A").point(lambda a: int(a * 0.14))
    shadow = Image.new("RGBA", (s2, s2), (18, 32, 58, 0))
    shadow.putalpha(sh_alpha)
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=3))
    base_2x.alpha_composite(shadow, (0, 2))
    base_2x.alpha_composite(ring_2x, (0, 0))

    draw = ImageDraw.Draw(base_2x)
    wr_denom = play_count if (play_count is not None and play_count > 0) else total
    if wr_denom > 0:
        wr = wins / wr_denom * 100.0
        wr_text = f"{wr:.1f}%"
        wr_col = _winrate_color(wr)
        f_big = _pil_font(22 * 2, bold=True)
        f_sub = _pil_font(12 * 2, bold=False)
        bb1 = draw.textbbox((0, 0), wr_text, font=f_big)
        bb2 = draw.textbbox((0, 0), "胜率", font=f_sub)
        tw1, th1 = bb1[2] - bb1[0], bb1[3] - bb1[1]
        tw2, th2 = bb2[2] - bb2[0], bb2[3] - bb2[1]
        gap_txt = 4 * 2
        total_h = th1 + gap_txt + th2
        y1 = (s2 - total_h) / 2.0 - bb1[1]
        y2 = y1 + bb1[1] + th1 + gap_txt - bb2[1]
        draw.text(((s2 - tw1) / 2.0 - bb1[0], y1), wr_text, font=f_big, fill=wr_col)
        draw.text(((s2 - tw2) / 2.0 - bb2[0], y2), "胜率", font=f_sub, fill=RM_INK_MUTED)
    else:
        f_empty = _pil_font(14 * 2, bold=True)
        bb = draw.textbbox((0, 0), "未出战", font=f_empty)
        draw.text(
            ((s2 - (bb[2] - bb[0])) / 2.0 - bb[0], (s2 - (bb[3] - bb[1])) / 2.0 - bb[1]),
            "未出战",
            font=f_empty,
            fill=RM_INK_ZERO,
        )

    return base_2x.resize((size, size), Image.Resampling.LANCZOS)


def _paste_icon_with_contour_shadow(
    canvas: Image.Image,
    icon: Image.Image,
    cx: float,
    cy: float,
    icon_sz: int,
    *,
    alpha_scale: float = 1.0,
    glow_rgb: Optional[Tuple[int, int, int]] = None,
    shadow_alpha: float = 0.28,
):
    """按官方段位徽章轮廓绘制投影与可选聚焦光晕并贴至画布。"""
    ic = icon.convert("RGBA").resize((icon_sz, icon_sz), Image.Resampling.LANCZOS)
    if alpha_scale < 0.999:
        arr = np.array(ic, dtype=np.float32)
        arr[:, :, 3] *= alpha_scale
        ic = Image.fromarray(arr.astype(np.uint8), "RGBA")

    pad = 16
    box_s = icon_sz + pad * 2
    ox = int(round(cx - box_s / 2.0))
    oy = int(round(cy - box_s / 2.0))
    a_chan = ic.getchannel("A")

    if glow_rgb is not None:
        glow = Image.new("RGBA", (box_s, box_s), (*glow_rgb, 0))
        mask = Image.new("L", (box_s, box_s), 0)
        mask.paste(a_chan, (pad, pad))
        glow.putalpha(mask.point(lambda a: int(a * 0.45)))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=7))
        canvas.alpha_composite(glow, (ox, oy))

    sh = Image.new("RGBA", (box_s, box_s), (22, 36, 62, 0))
    mask_sh = Image.new("L", (box_s, box_s), 0)
    mask_sh.paste(a_chan, (pad, pad + 2))
    sh.putalpha(mask_sh.point(lambda a: int(a * shadow_alpha)))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=4))
    canvas.alpha_composite(sh, (ox, oy))
    canvas.alpha_composite(ic, (int(round(cx - icon_sz / 2.0)), int(round(cy - icon_sz / 2.0))))


def _make_trajectory_chart_img(
    md: dict,
    display_rows: List[dict],
    focus_sid: int,
    row_icons: Dict[int, Optional[Image.Image]],
    width: int = 646,
    height: int = RM_CHART_H,
) -> Image.Image:
    """绘制近数季单调保形段位走势图（贯通段位横带与轮廓投影徽章节点）。"""
    scale = 2
    W, H = width * scale, height * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    chron = sorted(display_rows, key=lambda r: int(r["rankMatchSeasonId"]))
    if not chron:
        return img.resize((width, height), Image.Resampling.LANCZOS)

    pts_meta = []
    for rec in chron:
        sid = int(rec["rankMatchSeasonId"])
        tid = int(rec["rankMatchTierId"])
        _fl, _gn, _cn, gid, star_cnt, _meta = _format_tier_parts(md, tid)
        sub_frac = 0.50 if gid == 7 else (0.18 + (max(1, min(4, star_cnt)) - 1) * 0.213)
        pts_meta.append({
            "sid": sid,
            "tid": tid,
            "gid": gid,
            "y_val": gid + sub_frac,
            "season_name": md["seasons"].get(sid, {}).get("name", f"S{sid}"),
            "is_focus": sid == int(focus_sid),
            "plays": int(rec.get("playCount") or 0),
        })

    gids = [p["gid"] for p in pts_meta]
    min_g = max(1, min(gids))
    max_g = min(7, max(gids))
    if max_g < 7 and (max_g - min_g + 1) < 5:
        max_g += 1
    if min_g > 1 and (max_g - min_g + 1) < 4:
        min_g -= 1
    while (max_g - min_g + 1) < 4:
        if max_g < 7:
            max_g += 1
        elif min_g > 1:
            min_g -= 1
        else:
            break

    n_bands = max_g - min_g + 1
    f_axis = _pil_font(12 * scale, bold=True)
    f_x_season = _pil_font(12 * scale, bold=True)

    # 按当前区服可见段位名动态预留纵轴宽度，避免日服“ダイヤモンド”或国际服英文段位左侧被裁切。
    max_label_w = 0
    for g in range(min_g, max_g + 1):
        g_txt = md["grades"].get(g, f"G{g}")
        bb = draw.textbbox((0, 0), g_txt, font=f_axis)
        max_label_w = max(max_label_w, bb[2] - bb[0])
    y_axis_w = max(56 * scale, int(math.ceil(max_label_w)) + 8 * scale)

    plot_l = y_axis_w + 8 * scale
    plot_r = W - 8 * scale
    plot_t = 12 * scale
    plot_b = (height - 34) * scale
    plot_h = plot_b - plot_t
    band_h = plot_h / n_bands

    for idx, g in enumerate(range(max_g, min_g - 1, -1)):
        by0 = plot_t + idx * band_h
        by1 = by0 + band_h
        band_col = _grade_band_bg(g) if idx % 2 == 0 else (255, 255, 255, 22)
        draw.rounded_rectangle(
            (plot_l, by0 + 1 * scale, plot_r, by1 - 1 * scale),
            radius=6 * scale,
            fill=band_col,
        )
        g_txt = md["grades"].get(g, f"G{g}")
        bb = draw.textbbox((0, 0), g_txt, font=f_axis)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        draw.text(
            (y_axis_w - tw - 2 * scale - bb[0], (by0 + by1 - th) / 2.0 - bb[1]),
            g_txt,
            font=f_axis,
            fill=_grade_color(g),
        )

    n_pts = len(pts_meta)
    slot_w = (plot_r - plot_l) / max(1, n_pts)

    def y_to_px(y_val: float) -> float:
        frac = (max_g + 1.0 - y_val) / n_bands
        return plot_t + max(0.07, min(0.93, frac)) * plot_h

    coords = [(plot_l + slot_w * (idx + 0.5), y_to_px(pm["y_val"])) for idx, pm in enumerate(pts_meta)]

    # Fritsch-Carlson 单调保形三次 Hermite 插值，平段不产生过冲凹陷。
    if len(coords) >= 2:
        n_c = len(coords)
        xs = [c[0] for c in coords]
        ys = [c[1] for c in coords]
        dxs = [xs[i + 1] - xs[i] for i in range(n_c - 1)]
        slopes = [(ys[i + 1] - ys[i]) / max(1e-6, dxs[i]) for i in range(n_c - 1)]
        tangents = [0.0] * n_c
        tangents[0] = slopes[0]
        tangents[-1] = slopes[-1]
        for i in range(1, n_c - 1):
            tangents[i] = 0.0 if slopes[i - 1] * slopes[i] <= 0 else 2.0 / (1.0 / slopes[i - 1] + 1.0 / slopes[i])
        for i in range(n_c - 1):
            if abs(slopes[i]) < 1e-6:
                tangents[i] = tangents[i + 1] = 0.0
            else:
                a, b = tangents[i] / slopes[i], tangents[i + 1] / slopes[i]
                h_norm = math.hypot(a, b)
                if h_norm > 3.0:
                    tau = 3.0 / h_norm
                    tangents[i] = tau * a * slopes[i]
                    tangents[i + 1] = tau * b * slopes[i]

        smooth_pts = []
        for i in range(n_c - 1):
            x0, x1, y0, y1, h_dx, m0, m1 = xs[i], xs[i + 1], ys[i], ys[i + 1], dxs[i], tangents[i], tangents[i + 1]
            for st in range(20):
                t = st / 20.0
                t2, t3 = t * t, t * t * t
                sx = x0 + h_dx * t
                sy = (
                    (2 * t3 - 3 * t2 + 1) * y0
                    + (t3 - 2 * t2 + t) * h_dx * m0
                    + (-2 * t3 + 3 * t2) * y1
                    + (t3 - t2) * h_dx * m1
                )
                smooth_pts.append((sx, sy))
        smooth_pts.append(coords[-1])

        draw.line(smooth_pts, fill=(255, 255, 255, 165), width=5 * scale, joint="curve")
        draw.line(smooth_pts, fill=(56, 126, 224, 224), width=3 * scale, joint="curve")

    for idx, pm in enumerate(pts_meta):
        px, py = coords[idx]
        g_col = _grade_color(pm["gid"])
        g_pill = _grade_pill_bg(pm["gid"])
        is_focus = pm["is_focus"]
        plays = pm["plays"]

        icon = row_icons.get(pm["tid"])
        if icon is not None:
            if is_focus:
                _paste_icon_with_contour_shadow(
                    img, icon, px, py, 36 * scale, alpha_scale=1.0, glow_rgb=g_col[:3], shadow_alpha=0.34
                )
            else:
                icon_sz = (28 if n_bands >= 7 else 30) * scale
                _paste_icon_with_contour_shadow(
                    img,
                    icon,
                    px,
                    py,
                    icon_sz,
                    alpha_scale=1.0 if plays > 0 else 0.56,
                    glow_rgb=None,
                    shadow_alpha=0.26 if plays > 0 else 0.14,
                )
            draw = ImageDraw.Draw(img)
        else:
            r_dot = (8 if is_focus else 6) * scale
            draw.ellipse((px - r_dot, py - r_dot, px + r_dot, py + r_dot), fill=g_col)

        s_txt = _short_season_label(pm["season_name"], pm["sid"])
        bb1 = draw.textbbox((0, 0), s_txt, font=f_x_season)
        tw1, th1 = bb1[2] - bb1[0], bb1[3] - bb1[1]
        y_center = (height - 16) * scale
        if is_focus:
            pad_x, pad_y = 8 * scale, 4 * scale
            draw.rounded_rectangle(
                (px - tw1 / 2.0 - pad_x, y_center - th1 / 2.0 - pad_y, px + tw1 / 2.0 + pad_x, y_center + th1 / 2.0 + pad_y),
                radius=6 * scale,
                fill=g_pill,
            )
            draw.text((px - tw1 / 2.0 - bb1[0], y_center - th1 / 2.0 - bb1[1]), s_txt, font=f_x_season, fill=g_col)
        else:
            draw.text(
                (px - tw1 / 2.0 - bb1[0], y_center - th1 / 2.0 - bb1[1]),
                s_txt,
                font=f_x_season,
                fill=RM_INK_PRIMARY if plays > 0 else RM_INK_ZERO,
            )

    return img.resize((width, height), Image.Resampling.LANCZOS)


# ================================ 页面合成 ================================ #

async def compose_rank_match_personal_image(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    md: dict,
    records: List[dict],
    focus_season_id: int,
    *,
    show_all_history: bool = False,
    avatar_info: Optional[PlayerAvatarInfo] = None,
    bg: Any = None,
    now_ms: Optional[int] = None,
) -> Image.Image:
    """合成个人排位战绩图（双列主展台、胜负三色环与近 8 季段位走势）。

    Args:
        ctx: 当前区服与用户上下文。
        prof: 个人 Suite 资料字典。
        pmsg: 资料卡附加提示或告警文本。
        md: 排位赛主数据衍生索引。
        records: Suite 中的 `userRankMatchSeasons` 列表，不能为空。
        focus_season_id: 当前聚焦展示的赛季 ID。
        show_all_history: 为 True 时在底部展开全部历届赛季明细表。
        avatar_info: 可选预加载头像，缺省由资料卡自动解析。
        bg: 可选自定义画布背景，缺省使用随昼夜切换的 SEKAI_BLUE_BG。
        now_ms: 可选当前毫秒时间戳，供测试固定赛季状态。
    """
    sorted_records = sorted(records, key=lambda x: int(x["rankMatchSeasonId"]), reverse=True)
    focus = next(
        (r for r in sorted_records if int(r["rankMatchSeasonId"]) == int(focus_season_id)),
        sorted_records[0],
    )
    focus_sid = int(focus["rankMatchSeasonId"])
    season = md["seasons"].get(
        focus_sid,
        {"id": focus_sid, "name": f"Season {focus_sid}", "assetbundleName": ""},
    )
    status_key, status_label = resolve_season_status(season, now_ms=now_ms)
    is_active = status_key == "active"
    is_latest = focus_sid == int(sorted_records[0]["rankMatchSeasonId"])

    tier_id = int(focus["rankMatchTierId"])
    _tier_label, gname, cname, gid, star_cnt, tier_meta = _format_tier_parts(md, tier_id)
    g_col = _grade_color(gid)
    g_pill_bg = _grade_pill_bg(gid)

    play_cnt = int(focus.get("playCount") or 0)
    win_cnt = int(focus.get("winCount") or 0)
    lose_cnt = int(focus.get("loseCount") or 0)
    draw_cnt = int(focus.get("drawCount") or 0)
    max_streak = int(focus.get("maxConsecutiveWinCount") or 0)
    cur_streak = int(focus.get("consecutiveWinCount") or 0)
    net_wins = win_cnt - lose_cnt
    tier_pt = int(focus.get("tierPoint") or 0)
    max_tier_pt = tier_meta.get("point")
    total_pt = int(focus.get("totalTierPoint") or 0)
    bonus_pt = int(focus.get("bonusPoint") or 0)
    max_bonus_pt = int((md["bonus"].get(tier_id) or {}).get("maxBonusPoint") or 100)
    rank_val = focus.get("rank")
    penalty_cnt = int(focus.get("penaltyCount") or 0)

    reward_jewel, reward_coin, tier_honor_id = _resolve_tier_reward(md, season, tier_id)
    lv_normal, lv_append = _resolve_tier_play_levels(season, tier_id)

    played_seasons = [r for r in sorted_records if int(r.get("playCount") or 0) > 0]
    best_record = max(sorted_records, key=lambda r: (int(r["rankMatchTierId"]), int(r.get("totalTierPoint") or 0)))
    best_label, _, _, best_gid, _, best_meta = _format_tier_parts(md, int(best_record["rankMatchTierId"]))
    career_plays = sum(int(r.get("playCount") or 0) for r in played_seasons)
    career_wins = sum(int(r.get("winCount") or 0) for r in played_seasons)
    career_wr = (career_wins / career_plays * 100.0) if career_plays > 0 else None
    career_best_streak = max((int(r.get("maxConsecutiveWinCount") or 0) for r in sorted_records), default=0)

    chart_rows = _pick_trailing_window(sorted_records, focus_sid, limit=8)
    table_rows = sorted_records if show_all_history else []

    # 收集并并发加载所需解包图标与称号图，减少串行网络与解码等待。
    unique_tids: List[int] = []
    seen_tids = set()
    for rec in (chart_rows + table_rows):
        tid = int(rec["rankMatchTierId"])
        if tid not in seen_tids:
            seen_tids.add(tid)
            unique_tids.append(tid)

    async def _load_tier_small_icon(tid: int) -> Tuple[int, Optional[Image.Image]]:
        _, _, _, _, _, rm = _format_tier_parts(md, tid)
        ic = await _load_rip_with_jp_fallback(ctx, f"rank_live/icon/{rm['tierAssetbundleName']}/main_s.png")
        return tid, ic

    async def _load_honor_safe() -> Optional[Image.Image]:
        if not tier_honor_id:
            return None
        try:
            return await honor_mod.compose_full_honor_image(
                ctx,
                {"honorId": tier_honor_id, "honorLevel": 1, "profileHonorType": "normal"},
                is_main=True,
                quiet=True,
            )
        except Exception as e:
            logger.warning(f"排位赛称号合成失败 honor_id={tier_honor_id}: {get_exc_desc(e)}")
            return None

    async def _load_coin_safe() -> Optional[Image.Image]:
        try:
            return await get_res_icon(ctx, "coin")
        except Exception:
            return None

    season_logo, medallion, season_honor_img, best_icon, coin_icon, icon_pairs, donut_img = await asyncio.gather(
        _load_season_logo(ctx, season),
        _compose_authentic_rankicon(ctx, tier_meta["gradeAssetbundleName"], season, gid, star_cnt, size=RM_TROPHY_SZ),
        _load_honor_safe(),
        _load_rip_with_jp_fallback(ctx, f"rank_live/icon/{best_meta['tierAssetbundleName']}/main_s.png"),
        _load_coin_safe(),
        asyncio.gather(*[_load_tier_small_icon(tid) for tid in unique_tids]),
        run_in_pool_until_complete(_make_seamless_donut, win_cnt, draw_cnt, lose_cnt, 118, play_cnt),
    )
    row_icons = dict(icon_pairs)
    jewel_icon = _load_static_img_optional(ctx, "jewel.png")
    pt_active_icon = _load_static_img_optional(ctx, "rank_match/icon_rankpoint_active.png") or _make_fallback_point_gem(True, g_col, 26)
    pt_inactive_icon = _load_static_img_optional(ctx, "rank_match/icon_rankpoint_noActive.png") or _make_fallback_point_gem(False, g_col, 26)

    traj_chart_img = await run_in_pool_until_complete(
        _make_trajectory_chart_img,
        md,
        chart_rows,
        focus_sid,
        row_icons,
        646,
        RM_CHART_H,
    )

    period_text = _format_season_period(season, with_time=False)
    play_time_text = _format_playable_time(season) if is_active else ""
    st_bg, st_fg = RM_STATUS_PILL_STYLES.get(status_key, RM_STATUS_PILL_STYLES["settled"])
    region_label = RM_REGION_LABELS.get(ctx.region, ctx.region.upper())

    if len(sorted_records) > len(chart_rows):
        traj_hint = (
            f"近 {len(chart_rows)} 季  共记录 {len(sorted_records)} 季"
            if is_latest
            else f"截至本季近 {len(chart_rows)} 季  共记录 {len(sorted_records)} 季"
        )
    else:
        traj_hint = f"共记录 {len(sorted_records)} 季  有效出战 {len(played_seasons)} 季"

    footer_hint = _resolve_personal_footer_hint(
        show_all_history=show_all_history,
        is_latest=is_latest,
        total_records=len(sorted_records),
    )

    canvas_bg = bg if bg is not None else SEKAI_BLUE_BG

    with Canvas(bg=canvas_bg).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(RM_PANEL_W).set_sep(RM_GAP).set_content_align("lt").set_item_align("lt"):
            # 1. 顶栏：左侧原生资料卡与全宽赛季横幅条
            await get_detailed_profile_card(ctx, prof, pmsg, avatar_info=avatar_info)

            with Frame().set_w(RM_PANEL_W).set_padding((22, 13)).set_bg(roundrect_bg()).set_content_align("l"):
                with HSplit().set_size((RM_PANEL_W - 44, 44)).set_sep(14).set_item_align("c").set_content_align("l"):
                    if season_logo is not None:
                        ImageBox(season_logo, size=(None, 38), use_alphablend=True)
                    with HSplit().set_sep(8).set_item_align("c"):
                        _otext(str(season.get("name") or f"Season {focus_sid}"), 21, True, RM_INK_PRIMARY)
                        _draw_pill(status_label, st_bg, st_fg, font_size=12)
                        if penalty_cnt > 0:
                            p_bg, p_fg = RM_STATUS_PILL_STYLES["penalty"]
                            _draw_pill(f"惩罚 {penalty_cnt} 次", p_bg, p_fg, font_size=12)
                    _otext(f"{region_label}第 {focus_sid} 赛季", 13, False, RM_INK_MUTED)

                with VSplit().set_size((RM_PANEL_W - 44, 44)).set_sep(3).set_content_align("r").set_item_align("r"):
                    if period_text:
                        _otext(period_text, 13, True, RM_INK_BODY)
                    if play_time_text:
                        _otext(play_time_text, 12, False, RM_INK_MUTED)

            # 2. 主体双列布局（左段位主展台 336x608，右三卡分析 690x608）
            with HSplit().set_w(RM_PANEL_W).set_sep(RM_GAP).set_item_align("t").set_content_align("l"):
                left_inner_w = RM_LEFT_COL_W - 44
                has_rules_section = bool(lv_normal or lv_append or reward_jewel > 0 or reward_coin > 0)
                # 通过留白纵向划分展台内的四个信息分区。
                if max_tier_pt and lv_append:
                    left_zone_sep = 20
                elif max_tier_pt:
                    left_zone_sep = 22
                else:
                    left_zone_sep = 24

                with VSplit().set_size((RM_LEFT_COL_W, RM_BODY_H)).set_padding((22, 22)).set_sep(left_zone_sep).set_content_align("c").set_item_align("c").set_bg(roundrect_bg()):
                    # 分区 1：奖杯与双行居中标题
                    with VSplit().set_sep(10).set_item_align("c").set_content_align("c"):
                        ImageBox(medallion, size=(RM_TROPHY_SZ, RM_TROPHY_SZ), use_alphablend=True)
                        with VSplit().set_sep(6).set_item_align("c").set_content_align("c"):
                            _otext(gname, 24, True, g_col)
                            if cname or rank_val or play_cnt == 0:
                                with HSplit().set_sep(8).set_item_align("c").set_content_align("c"):
                                    if cname:
                                        _draw_pill(cname, g_pill_bg, g_col, font_size=13, pad=(10, 2))
                                    if rank_val:
                                        _draw_pill(f"排名 #{int(rank_val):,}", g_pill_bg, g_col, font_size=12, pad=(10, 2))
                                    elif play_cnt == 0:
                                        _otext("未出战（定级继承）", 12, False, RM_INK_MUTED)

                    # 分区 2：官方赛季称号
                    if season_honor_img is not None:
                        ImageBox(season_honor_img, size=(258, 54), use_alphablend=True, shadow=True)

                    # 分区 3：个人段位进度（段位点数 / 大师积分 + 奖励加成槽）
                    with VSplit().set_w(left_inner_w).set_sep(16 if max_tier_pt else 18).set_item_align("l"):
                        if max_tier_pt:
                            with VSplit().set_w(left_inner_w).set_sep(8).set_item_align("l"):
                                with Frame().set_size((left_inner_w, 20)).set_content_align("l"):
                                    with HSplit().set_size((left_inner_w, 20)).set_item_align("c").set_content_align("l"):
                                        _otext("段位点数", 13, True, RM_INK_BODY)
                                    with HSplit().set_size((left_inner_w, 20)).set_item_align("c").set_content_align("r"):
                                        _otext(f"{tier_pt} / {max_tier_pt}", 15, True, g_col)
                                with HSplit().set_size((left_inner_w, 26)).set_item_align("c").set_content_align("c"):
                                    with HSplit().set_sep(16).set_item_align("c"):
                                        for i in range(int(max_tier_pt)):
                                            ImageBox(pt_active_icon if i < tier_pt else pt_inactive_icon, size=(26, 26), use_alphablend=True)
                        else:
                            with Frame().set_size((left_inner_w, 24)).set_content_align("l"):
                                with HSplit().set_size((left_inner_w, 24)).set_item_align("c").set_content_align("l"):
                                    _otext("大师段位积分", 13, True, RM_INK_BODY)
                                with HSplit().set_size((left_inner_w, 24)).set_sep(6).set_item_align("c").set_content_align("r"):
                                    ImageBox(pt_active_icon, size=(22, 22), use_alphablend=True)
                                    _otext(f"{tier_pt} Pt", 19, True, g_col)

                        with VSplit().set_w(left_inner_w).set_sep(7).set_item_align("l"):
                            with Frame().set_size((left_inner_w, 20)).set_content_align("l"):
                                with HSplit().set_size((left_inner_w, 20)).set_item_align("c").set_content_align("l"):
                                    _otext("奖励加成槽", 13, True, RM_INK_BODY)
                                with HSplit().set_size((left_inner_w, 20)).set_item_align("c").set_content_align("r"):
                                    _otext(f"{bonus_pt} / {max_bonus_pt}", 14, True, RM_BONUS_BLUE)
                            ImageBox(
                                _make_ticked_bar_img(bonus_pt / max(1, max_bonus_pt), left_inner_w, 10, RM_BONUS_BLUE, 5),
                                size=(left_inner_w, 10),
                                use_alphablend=True,
                            )

                    # 分区 4：赛季规则与结算奖励
                    if has_rules_section:
                        with VSplit().set_w(left_inner_w).set_sep(18).set_item_align("l"):
                            if lv_normal or lv_append:
                                row_h = 48 if (lv_normal and lv_append) else 24
                                with Frame().set_size((left_inner_w, row_h)).set_content_align("l"):
                                    with HSplit().set_size((left_inner_w, row_h)).set_item_align("c").set_content_align("l"):
                                        _otext("匹配曲目", 13, False, RM_INK_MUTED)
                                    with VSplit().set_size((left_inner_w, row_h)).set_sep(6).set_content_align("r").set_item_align("r"):
                                        if lv_normal:
                                            with HSplit().set_sep(8).set_item_align("c"):
                                                _draw_fixed_diff_tag("常规", RM_NORMAL_DIFF_BG, RM_NORMAL_DIFF_FG)
                                                _otext(f"Lv.{lv_normal[0]}–{lv_normal[1]}", 13, True, RM_INK_PRIMARY)
                                        if lv_append:
                                            with HSplit().set_sep(8).set_item_align("c"):
                                                _draw_fixed_diff_tag("APPEND", RM_APPEND_DIFF_BG, RM_APPEND_DIFF_FG)
                                                _otext(f"Lv.{lv_append[0]}–{lv_append[1]}", 13, True, RM_APPEND_DIFF_FG)

                            if reward_jewel > 0 or reward_coin > 0:
                                with Frame().set_size((left_inner_w, 24)).set_content_align("l"):
                                    with HSplit().set_size((left_inner_w, 24)).set_item_align("c").set_content_align("l"):
                                        _otext("当前奖励" if is_active else "结算奖励", 13, False, RM_INK_MUTED)
                                    with HSplit().set_size((left_inner_w, 24)).set_sep(12).set_item_align("c").set_content_align("r"):
                                        if reward_jewel > 0:
                                            with HSplit().set_sep(4).set_item_align("c"):
                                                if jewel_icon is not None:
                                                    ImageBox(jewel_icon, size=(None, 18), use_alphablend=True)
                                                _otext(f"{reward_jewel:,}", 14, True, RM_INK_PRIMARY)
                                        if reward_coin > 0:
                                            with HSplit().set_sep(4).set_item_align("c"):
                                                if coin_icon is not None:
                                                    ImageBox(coin_icon, size=(None, 18), use_alphablend=True)
                                                _otext(f"{reward_coin:,}", 14, False, RM_INK_BODY)

                # 右列：三卡分析区
                right_inner_w = RM_RIGHT_COL_W - 44
                with VSplit().set_w(RM_RIGHT_COL_W).set_sep(RM_GAP).set_item_align("l"):
                    # 卡片 1：本季战绩总览（胜负三色环形图、同序图例与四宫格数据）
                    with VSplit().set_size((RM_RIGHT_COL_W, RM_R1_H)).set_padding((22, 16)).set_sep(12).set_item_align("l").set_bg(roundrect_bg()):
                        _draw_section_header("本季战绩总览", width=right_inner_w)
                        with HSplit().set_size((right_inner_w, 120)).set_sep(22).set_item_align("c").set_content_align("l"):
                            with HSplit().set_size((296, 120)).set_sep(20).set_item_align("c").set_content_align("l"):
                                ImageBox(donut_img, size=(118, 118), use_alphablend=True)
                                with VSplit().set_w(152).set_sep(12).set_item_align("l"):
                                    for swatch_col, label, cnt_val in (
                                        (RM_WIN_FILL, "胜场", win_cnt),
                                        (RM_DRAW_FILL, "平局", draw_cnt),
                                        (RM_LOSS_FILL, "负场", lose_cnt),
                                    ):
                                        cnt_col = RM_INK_PRIMARY if cnt_val > 0 else RM_INK_ZERO
                                        with Frame().set_size((152, 22)).set_content_align("l"):
                                            with HSplit().set_size((152, 22)).set_sep(9).set_item_align("c").set_content_align("l"):
                                                ImageBox(_make_swatch_img(swatch_col, 10, 10), size=(10, 10), use_alphablend=True)
                                                _otext(label, 14, False, RM_INK_BODY if cnt_val > 0 else RM_INK_ZERO)
                                            with HSplit().set_size((152, 22)).set_item_align("c").set_content_align("r"):
                                                _otext(f"{cnt_val} 场", 16, True, cnt_col)

                            k_w = (right_inner_w - 296 - 22) // 2
                            with VSplit().set_size((right_inner_w - 296 - 22, 112)).set_sep(14).set_content_align("c").set_item_align("l"):
                                with HSplit().set_size((right_inner_w - 296 - 22, 48)).set_sep(0).set_item_align("c"):
                                    for lb, val, col in (
                                        ("总场次", f"{play_cnt} 场" if play_cnt > 0 else "未出战", RM_INK_PRIMARY if play_cnt > 0 else RM_INK_ZERO),
                                        ("赛季最高连胜", f"{max_streak} 连胜" if max_streak > 0 else "—", RM_INK_PRIMARY if max_streak > 0 else RM_INK_ZERO),
                                    ):
                                        with VSplit().set_size((k_w, 48)).set_sep(3).set_content_align("c").set_item_align("c"):
                                            _otext(lb, 12, False, RM_INK_MUTED)
                                            _otext(val, 22, True, col)
                                with HSplit().set_size((right_inner_w - 296 - 22, 48)).set_sep(0).set_item_align("c"):
                                    if is_active:
                                        k3_l = "当前连胜"
                                        k3_v = f"{cur_streak} 连胜" if cur_streak > 0 else "—"
                                        k3_c = RM_WIN_TEXT if cur_streak >= 3 else (RM_INK_PRIMARY if cur_streak > 0 else RM_INK_ZERO)
                                    else:
                                        k3_l = "赛季净胜"
                                        if play_cnt == 0:
                                            k3_v, k3_c = "—", RM_INK_ZERO
                                        else:
                                            k3_v = f"{net_wins:+d} 场" if net_wins != 0 else "0 场"
                                            k3_c = RM_WIN_TEXT if net_wins > 0 else (RM_LOSS_TEXT if net_wins < 0 else RM_INK_MUTED)
                                    for lb, val, col in (
                                        (k3_l, k3_v, k3_c),
                                        ("累计段位分", f"{total_pt} Pt", RM_INK_PRIMARY),
                                    ):
                                        with VSplit().set_size((k_w, 48)).set_sep(3).set_content_align("c").set_item_align("c"):
                                            _otext(lb, 12, False, RM_INK_MUTED)
                                            _otext(val, 22, True, col)

                    # 卡片 2：段位走势曲线
                    with VSplit().set_size((RM_RIGHT_COL_W, RM_R2_H)).set_padding((22, 16)).set_sep(8).set_item_align("l").set_bg(roundrect_bg()):
                        _draw_section_header("段位走势曲线", traj_hint, width=right_inner_w)
                        ImageBox(traj_chart_img, size=(right_inner_w, RM_CHART_H), use_alphablend=True)

                    # 卡片 3：生涯排位档案（四列居中汇总）
                    best_w = 184 if ctx.region == "cn" else 238
                    other_w = (right_inner_w - best_w) // 3
                    with VSplit().set_size((RM_RIGHT_COL_W, RM_R3_H)).set_padding((22, 16)).set_sep(14).set_item_align("l").set_bg(roundrect_bg()):
                        _draw_section_header("生涯排位档案", f"有效出战 {len(played_seasons)} / {len(sorted_records)} 季", width=right_inner_w)
                        with HSplit().set_size((right_inner_w, 54)).set_sep(0).set_item_align("c").set_content_align("l"):
                            with VSplit().set_size((best_w, 54)).set_sep(8).set_content_align("c").set_item_align("c"):
                                _otext("最高段位", 12, False, RM_INK_MUTED)
                                with HSplit().set_size((best_w, 26)).set_sep(6).set_item_align("c").set_content_align("c"):
                                    if best_icon is not None:
                                        ImageBox(best_icon, size=(24, 24), use_alphablend=True)
                                    _otext(best_label, 19, True, _grade_color(best_gid))
                            for lb, val, col in (
                                ("总场次", f"{career_plays:,} 场", RM_INK_PRIMARY),
                                ("总胜率", f"{career_wr:.1f}%" if career_wr is not None else "—", _winrate_color(career_wr) if career_wr is not None else RM_INK_ZERO),
                                ("最高连胜", f"{career_best_streak} 连胜" if career_best_streak > 0 else "—", RM_INK_PRIMARY if career_best_streak > 0 else RM_INK_ZERO),
                            ):
                                with VSplit().set_size((other_w, 54)).set_sep(8).set_content_align("c").set_item_align("c"):
                                    _otext(lb, 12, False, RM_INK_MUTED)
                                    with HSplit().set_size((other_w, 26)).set_item_align("c").set_content_align("c"):
                                        _otext(val, 20, True, col)

            # 3. 显式“全部 / all”参数时展开完整历届赛季明细表
            if show_all_history and table_rows:
                table_inner_w = RM_PANEL_W - 44
                col_ws = (200, 156, 108, 148, 110, 114, 100) if ctx.region == "cn" else (196, 196, 98, 140, 102, 104, 100)

                with VSplit().set_w(RM_PANEL_W).set_padding((22, 16)).set_sep(6).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header("历届赛季明细", f"共 {len(table_rows)} 季完整记录", width=table_inner_w)

                    with HSplit().set_size((table_inner_w, 24)).set_padding((12, 0)).set_sep(6).set_item_align("c").set_content_align("l"):
                        _cell_text("赛季", col_ws[0], 24, "l", 12, True, RM_INK_MUTED)
                        _cell_text("最终段位", col_ws[1], 24, "l", 12, True, RM_INK_MUTED)
                        _cell_text("场次", col_ws[2], 24, "c", 12, True, RM_INK_MUTED)
                        _cell_text("胜 / 负 / 平", col_ws[3], 24, "c", 12, True, RM_INK_MUTED)
                        _cell_text("胜率", col_ws[4], 24, "c", 12, True, RM_INK_MUTED)
                        _cell_text("最高连胜", col_ws[5], 24, "c", 12, True, RM_INK_MUTED)
                        _cell_text("排名 / 段位分", col_ws[6], 24, "r", 12, True, RM_INK_MUTED)

                    with VSplit().set_w(table_inner_w).set_sep(3).set_item_align("l"):
                        for rec in table_rows:
                            r_sid = int(rec["rankMatchSeasonId"])
                            r_season = md["seasons"].get(r_sid, {"name": f"Season {r_sid}"})
                            r_tid = int(rec["rankMatchTierId"])
                            r_label, _, _, r_gid, _, _ = _format_tier_parts(md, r_tid)
                            r_icon = row_icons.get(r_tid)
                            r_plays = int(rec.get("playCount") or 0)
                            r_wins = int(rec.get("winCount") or 0)
                            r_loses = int(rec.get("loseCount") or 0)
                            r_draws = int(rec.get("drawCount") or 0)
                            r_streak = int(rec.get("maxConsecutiveWinCount") or 0)
                            r_rank = rec.get("rank")
                            r_tpt = int(rec.get("totalTierPoint") or 0)
                            is_focus_row = r_sid == focus_sid
                            row_h = 40

                            focus_pill_txt = "本季" if is_active else "查看中"
                            row_box = HSplit().set_size((table_inner_w, row_h)).set_padding((12, 0)).set_sep(6).set_item_align("c").set_content_align("l")
                            if is_focus_row:
                                row_box.set_bg(RoundRectBg(RM_FOCUS_ROW_TINT, 8))

                            with row_box:
                                with HSplit().set_size((col_ws[0], row_h)).set_padding(0).set_sep(8).set_item_align("c").set_content_align("l"):
                                    TextBox(
                                        str(r_season.get("name") or f"S{r_sid}"),
                                        _tx(14, True, RM_INK_PRIMARY if r_plays > 0 or is_focus_row else RM_INK_MUTED),
                                        overflow="clip",
                                        optical_center=False,
                                    ).set_padding(0).set_text_offset((0, -1)).set_h(row_h).set_content_align("l").set_omit_parent_bg(True)
                                    if is_focus_row:
                                        _draw_pill(focus_pill_txt, _grade_pill_bg(r_gid), _grade_color(r_gid), font_size=12, pad=(7, 2))

                                with HSplit().set_size((col_ws[1], row_h)).set_padding(0).set_sep(8).set_item_align("c").set_content_align("l"):
                                    with Frame().set_size((25, 25)).set_content_align("c"):
                                        if r_icon is not None:
                                            ImageBox(r_icon, size=(24, 24), use_alphablend=True)
                                    _cell_text(
                                        r_label,
                                        col_ws[1] - 33,
                                        row_h,
                                        "l",
                                        14,
                                        True,
                                        _grade_color(r_gid) if r_plays > 0 or is_focus_row else RM_INK_MUTED,
                                    )

                                if r_plays > 0:
                                    _cell_text(f"{r_plays} 场", col_ws[2], row_h, "c", 14, False, RM_INK_BODY)
                                    _draw_wld_cell(r_wins, r_loses, r_draws, col_ws[3], row_h)
                                    r_wr = r_wins / r_plays * 100.0
                                    _cell_text(f"{r_wr:.1f}%", col_ws[4], row_h, "c", 14, True, _winrate_color(r_wr))
                                else:
                                    _cell_text("未出战", col_ws[2], row_h, "c", 13, False, RM_INK_ZERO)
                                    _cell_text("定级继承", col_ws[3], row_h, "c", 13, False, RM_INK_ZERO)
                                    _cell_text("—", col_ws[4], row_h, "c", 14, False, RM_INK_ZERO)

                                st_txt = f"{r_streak} 连胜" if r_streak > 0 else "—"
                                _cell_text(st_txt, col_ws[5], row_h, "c", 14, False, RM_INK_BODY if r_streak > 0 else RM_INK_ZERO)

                                tail_txt = f"#{int(r_rank):,}" if r_rank else f"{r_tpt} Pt"
                                _cell_text(
                                    tail_txt,
                                    col_ws[6],
                                    row_h,
                                    "r",
                                    14,
                                    bool(r_rank),
                                    _grade_color(r_gid) if r_rank else RM_INK_MUTED,
                                )

            _draw_footer_panel(footer_hint)

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


async def compose_rank_match_public_season_image(
    ctx: SekaiHandlerContext,
    md: dict,
    season_id: int,
    *,
    bg: Any = None,
    now_ms: Optional[int] = None,
) -> Image.Image:
    """合成免抓包公开排位赛季页（大师殿堂独立横卡 + 6 段同轴阶梯）。"""
    season = md["seasons"][int(season_id)]
    status_key, status_label = resolve_season_status(season, now_ms=now_ms)

    async def _load_coin_safe() -> Optional[Image.Image]:
        try:
            return await get_res_icon(ctx, "coin")
        except Exception:
            return None

    season_logo, season_bg, coin_icon = await asyncio.gather(
        _load_season_logo(ctx, season),
        _load_season_grade_bg(ctx, season),
        _load_coin_safe(),
    )
    jewel_icon = _load_static_img_optional(ctx, "jewel.png")

    async def _build_grade_row(gid: int) -> Optional[dict]:
        ts = sorted([t for t in md["tiers"].values() if int(t.get("rankMatchGradeId") or 0) == gid], key=lambda x: int(x["id"]))
        if not ts:
            return None
        top_t = ts[-1]
        norm_lvs, apd_lvs = [], []
        for t in ts:
            n_lv, a_lv = _resolve_tier_play_levels(season, int(t["id"]))
            if n_lv is not None:
                norm_lvs.append(n_lv)
            if a_lv is not None:
                apd_lvs.append(a_lv)
        lv_min = min((x[0] for x in norm_lvs), default=None)
        lv_max = max((x[1] for x in norm_lvs), default=None)
        apd_min = min((x[0] for x in apd_lvs), default=None)
        apd_max = max((x[1] for x in apd_lvs), default=None)

        rew_list = [_resolve_tier_reward(md, season, int(t["id"])) for t in ts]
        jewels = sorted({r[0] for r in rew_list if r[0] > 0})
        coins = sorted({r[1] for r in rew_list if r[1] > 0})
        top_honor_id = rew_list[-1][2]

        trophy_sz = 88 if gid == 7 else 56

        async def _load_honor_safe() -> Optional[Image.Image]:
            if not top_honor_id:
                return None
            try:
                return await honor_mod.compose_full_honor_image(
                    ctx,
                    {"honorId": top_honor_id, "honorLevel": 1, "profileHonorType": "normal"},
                    is_main=True,
                    quiet=True,
                )
            except Exception as e:
                logger.warning(f"排位公开页称号合成失败 honor_id={top_honor_id}: {get_exc_desc(e)}")
                return None

        trophy_img, honor_img = await asyncio.gather(
            _compose_authentic_rankicon(
                ctx,
                top_t["gradeAssetbundleName"],
                season,
                gid,
                0 if gid == 7 else len(ts),
                size=trophy_sz,
                season_bg_cache=season_bg,
                with_sparkles=(gid >= 6),
            ),
            _load_honor_safe(),
        )
        return {
            "gid": gid,
            "name": md["grades"].get(gid, f"段位{gid}"),
            "tier_count": len(ts),
            "pt_need": top_t.get("point"),
            "lv_min": lv_min,
            "lv_max": lv_max,
            "apd_min": apd_min,
            "apd_max": apd_max,
            "jewels": jewels,
            "coins": coins,
            "trophy": trophy_img,
            "honor_img": honor_img,
        }

    built_rows = await asyncio.gather(*[_build_grade_row(gid) for gid in range(7, 0, -1)])
    grade_rows = [row for row in built_rows if row is not None]
    if not grade_rows:
        raise ReplyException("当前区服缺少排位段位数据")

    master_row = next((r for r in grade_rows if r["gid"] == 7), None)
    tiered_rows = [r for r in grade_rows if r["gid"] != 7]

    period_txt = _format_season_period(season, with_time=True)
    play_time_txt = _format_playable_time(season)
    st_bg, st_fg = RM_STATUS_PILL_STYLES.get(status_key, RM_STATUS_PILL_STYLES["settled"])
    region_label = RM_REGION_LABELS.get(ctx.region, ctx.region.upper())

    def fmt_range(vals: List[int]) -> str:
        if not vals:
            return "—"
        return f"{vals[0]:,}" if len(vals) == 1 else f"{vals[0]:,}–{vals[-1]:,}"

    col_w = (282, 212, 178, 320)
    canvas_bg = bg if bg is not None else SEKAI_BLUE_BG

    with Canvas(bg=canvas_bg).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(RM_PANEL_W).set_sep(RM_GAP).set_item_align("l"):
            with HSplit().set_w(RM_PANEL_W).set_padding((24, 15)).set_sep(14).set_item_align("c").set_content_align("l").set_bg(roundrect_bg()):
                if season_logo is not None:
                    ImageBox(season_logo, size=(None, 44), use_alphablend=True)
                with VSplit().set_sep(5).set_item_align("l"):
                    with HSplit().set_sep(8).set_item_align("c"):
                        _draw_pill(f"{region_label}排位赛季", (218, 234, 255, 228), (28, 86, 196, 255), font_size=12)
                        _otext(str(season.get("name") or f"Season {season_id}"), 22, True, RM_INK_PRIMARY)
                        _draw_pill(status_label, st_bg, st_fg, font_size=12)
                    line1 = [f"第 {season_id} 赛季"]
                    if period_txt:
                        line1.append(period_txt)
                    if play_time_txt:
                        line1.append(play_time_txt)
                    _otext("  ".join(line1), 13, False, RM_INK_MUTED)

            if master_row is not None:
                m_col = _grade_color(7)
                with Frame().set_w(RM_PANEL_W).set_padding((24, 15)).set_bg(roundrect_bg()).set_content_align("l"):
                    with HSplit().set_size((RM_PANEL_W - 48, 88)).set_sep(0).set_item_align("c").set_content_align("l"):
                        with HSplit().set_size((col_w[0], 88)).set_sep(14).set_item_align("c").set_content_align("l"):
                            ImageBox(master_row["trophy"], size=(88, 88), use_alphablend=True)
                            with VSplit().set_sep(5).set_item_align("l"):
                                _otext(master_row["name"], 24, True, m_col)
                                _otext("无上限积分排名", 13, False, RM_INK_MUTED)

                        with VSplit().set_size((col_w[1], 88)).set_sep(6).set_content_align("l").set_item_align("l"):
                            with HSplit().set_sep(8).set_item_align("c"):
                                _draw_fixed_diff_tag("常规", RM_NORMAL_DIFF_BG, RM_NORMAL_DIFF_FG, width=62, height=22)
                                lv_txt = f"Lv.{master_row['lv_min']}–{master_row['lv_max']}" if master_row["lv_min"] is not None else "—"
                                _otext(lv_txt, 17, True, RM_INK_PRIMARY)
                            if master_row["apd_min"] is not None and master_row["apd_max"] is not None:
                                with HSplit().set_sep(8).set_item_align("c"):
                                    _draw_fixed_diff_tag("APPEND", RM_APPEND_DIFF_BG, RM_APPEND_DIFF_FG, width=62, height=22)
                                    _otext(f"Lv.{master_row['apd_min']}–{master_row['apd_max']}", 16, True, RM_APPEND_DIFF_FG)

                        with VSplit().set_size((col_w[2], 88)).set_sep(6).set_content_align("l").set_item_align("l"):
                            with HSplit().set_sep(6).set_item_align("c"):
                                if jewel_icon is not None:
                                    ImageBox(jewel_icon, size=(20, 20), use_alphablend=True)
                                _otext(fmt_range(master_row["jewels"]), 17, True, RM_INK_PRIMARY)
                            with HSplit().set_sep(6).set_item_align("c"):
                                if coin_icon is not None:
                                    ImageBox(coin_icon, size=(20, 20), use_alphablend=True)
                                _otext(fmt_range(master_row["coins"]), 15, False, RM_INK_BODY)

                        with HSplit().set_size((col_w[3], 88)).set_item_align("c").set_content_align("r"):
                            if master_row["honor_img"] is not None:
                                ImageBox(master_row["honor_img"], size=(306, 64), use_alphablend=True, shadow=True)
                            else:
                                _otext("暂无对应称号", 13, False, RM_INK_ZERO)

            if tiered_rows:
                with VSplit().set_w(RM_PANEL_W).set_padding((24, 15)).set_sep(6).set_bg(roundrect_bg()).set_item_align("l"):
                    with HSplit().set_size((RM_PANEL_W - 48, 22)).set_sep(0).set_item_align("c").set_content_align("l"):
                        _cell_text("段位与阶数", col_w[0], 22, "l", 12, True, RM_INK_MUTED)
                        _cell_text("匹配曲目难度", col_w[1], 22, "l", 12, True, RM_INK_MUTED)
                        _cell_text("赛季结算奖励", col_w[2], 22, "l", 12, True, RM_INK_MUTED)
                        _cell_text("本季代表称号（最高阶）", col_w[3], 22, "r", 12, True, RM_INK_MUTED)

                    with VSplit().set_w(RM_PANEL_W - 48).set_sep(4).set_item_align("l"):
                        for row in tiered_rows:
                            gid = row["gid"]
                            g_col = _grade_color(gid)
                            row_h = 74

                            with HSplit().set_size((RM_PANEL_W - 48, row_h)).set_sep(0).set_item_align("c").set_content_align("l"):
                                with HSplit().set_size((col_w[0], row_h)).set_sep(12).set_item_align("c").set_content_align("l"):
                                    ImageBox(row["trophy"], size=(56, 56), use_alphablend=True)
                                    with VSplit().set_sep(4).set_item_align("l"):
                                        _otext(row["name"], 19, True, g_col)
                                        pt_txt = f"共 {row['tier_count']} 阶  每阶 {row['pt_need']} 点" if row["pt_need"] else f"共 {row['tier_count']} 阶"
                                        _otext(pt_txt, 12, False, RM_INK_MUTED)

                                with VSplit().set_size((col_w[1], row_h)).set_sep(6).set_content_align("l").set_item_align("l"):
                                    with HSplit().set_sep(8).set_item_align("c"):
                                        _draw_fixed_diff_tag("常规", RM_NORMAL_DIFF_BG, RM_NORMAL_DIFF_FG, width=62, height=21)
                                        lv_txt = f"Lv.{row['lv_min']}–{row['lv_max']}" if row["lv_min"] is not None else "—"
                                        _otext(lv_txt, 16, True, RM_INK_PRIMARY)
                                    if row["apd_min"] is not None and row["apd_max"] is not None:
                                        with HSplit().set_sep(8).set_item_align("c"):
                                            _draw_fixed_diff_tag("APPEND", RM_APPEND_DIFF_BG, RM_APPEND_DIFF_FG, width=62, height=21)
                                            _otext(f"Lv.{row['apd_min']}–{row['apd_max']}", 15, True, RM_APPEND_DIFF_FG)

                                with VSplit().set_size((col_w[2], row_h)).set_sep(5).set_content_align("l").set_item_align("l"):
                                    with HSplit().set_sep(6).set_item_align("c"):
                                        if jewel_icon is not None:
                                            ImageBox(jewel_icon, size=(19, 19), use_alphablend=True)
                                        _otext(fmt_range(row["jewels"]), 16, True, RM_INK_PRIMARY)
                                    with HSplit().set_sep(6).set_item_align("c"):
                                        if coin_icon is not None:
                                            ImageBox(coin_icon, size=(19, 19), use_alphablend=True)
                                        _otext(fmt_range(row["coins"]), 14, False, RM_INK_BODY)

                                with HSplit().set_size((col_w[3], row_h)).set_item_align("c").set_content_align("r"):
                                    if row["honor_img"] is not None:
                                        ImageBox(row["honor_img"], size=(306, 64), use_alphablend=True, shadow=True)
                                    else:
                                        _otext("暂无对应称号", 13, False, RM_INK_ZERO)

            _draw_footer_panel("发送“/排位赛季 赛季名或编号”切换其他赛季，发送“/排位”查看个人排位战绩")

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


# ================================ 公开赛季页成品图磁盘缓存 ================================ #

def _prune_public_cache_dir(cache_dir: Path):
    try:
        files = [p for p in cache_dir.glob("*.jpg") if p.is_file()]
        if len(files) <= RANK_MATCH_PUBLIC_CACHE_MAX_FILES:
            return
        now = time.time()
        files.sort(key=lambda p: p.stat().st_mtime)
        excess = len(files) - RANK_MATCH_PUBLIC_CACHE_MAX_FILES
        for p in files[:excess]:
            if now - p.stat().st_mtime >= RANK_MATCH_PUBLIC_CACHE_PRUNE_MIN_AGE_SECS:
                p.unlink(missing_ok=True)
    except Exception:
        pass


def _write_public_cache_jpg(img: Image.Image, target_path: Path):
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(f".tmp.{os.getpid()}.{time.time_ns()}.jpg")
    try:
        with img.convert("RGB") as rgb:
            rgb.save(tmp_path, format="JPEG", quality=85, subsampling=2, optimize=False, progressive=False)
        os.replace(tmp_path, target_path)
        _prune_public_cache_dir(target_path.parent)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


async def _get_or_render_public_season_cq(
    ctx: SekaiHandlerContext,
    md: dict,
    season_id: int,
    *,
    now_ms: Optional[int] = None,
) -> str:
    """获取或渲染公开排位赛季页的 JPEG 成品消息段，命中磁盘缓存时跳过绘图与重编码。"""
    season = md["seasons"][int(season_id)]
    status_key, _ = resolve_season_status(season, now_ms=now_ms)
    ts_sec = (now_ms / 1000.0) if now_ms is not None else time.time()
    # 按小时切分缓存键，确保随昼夜与节日变化的背景色自然切换。
    hour_bucket = datetime.fromtimestamp(ts_sec).strftime("%Y%m%d_%H")
    static_sig = (
        f"{_get_optional_static_mtime(ctx, 'rank_match/rankicon_class.png')}:"
        f"{_get_optional_static_mtime(ctx, 'rank_match/tex_rank_icon_01.png')}:"
        f"{_get_optional_static_mtime(ctx, 'jewel.png')}"
    )
    md_fp = md.get("md_fingerprint") or "nofp"
    raw_key = f"{RANK_MATCH_PUBLIC_CACHE_VERSION}|{ctx.region}|{md_fp}|{int(season_id)}|{status_key}|{hour_bucket}|{static_sig}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
    cache_path = RANK_MATCH_PUBLIC_CACHE_DIR / ctx.region / f"season_{int(season_id)}_{digest}.jpg"

    if cache_path.exists() and cache_path.stat().st_size > 0:
        try:
            os.utime(cache_path, None)
        except OSError:
            pass
        return await get_image_cq(str(cache_path), send_url_as_is=True)

    img = await compose_rank_match_public_season_image(ctx, md, season_id, now_ms=now_ms)
    try:
        await run_in_pool_until_complete(_write_public_cache_jpg, img, cache_path)
        if cache_path.exists() and cache_path.stat().st_size > 0:
            return await get_image_cq(str(cache_path), send_url_as_is=True)
        return await get_image_cq(img, low_quality=True, quality=85, subsampling=2)
    finally:
        try:
            img.close()
        except Exception:
            pass


# ================================ 指令处理分发 ================================ #

async def _handle_public_season_query(ctx: SekaiHandlerContext, raw_args: str):
    if _is_help_arg(raw_args):
        return await ctx.asend_fold_msg_adaptive(RANK_MATCH_HELP_TEXT, need_reply=True)

    md = await get_rank_match_md_index(ctx)
    q = raw_args.strip()
    if q:
        season_id = parse_season_selector(md, q)
        if season_id is None:
            raise ReplyException(f"未找到排位赛季“{q}”，请输入赛季名、编号、-1 或“季前”")
    else:
        season_id = pick_default_public_season_id(md)
        if season_id is None:
            raise ReplyException("当前区服暂无排位赛季数据")

    cq = await _get_or_render_public_season_cq(ctx, md, season_id)
    return await ctx.asend_reply_msg(cq)


async def _handle_personal_rank_match_query(ctx: SekaiHandlerContext, raw_args: str):
    args = raw_args.strip()
    if _is_help_arg(args):
        return await ctx.asend_fold_msg_adaptive(RANK_MATCH_HELP_TEXT, need_reply=True)

    # 兼容通过“/排位 赛季 [参数]”或“/排位 奖励 [参数]”直接访问公开赛季页。
    if args:
        parts = args.split(None, 1)
        if parts[0].lower() in ("赛季", "奖励", "规则", "season", "seasons", "reward", "rewards"):
            return await _handle_public_season_query(ctx, parts[1].strip() if len(parts) > 1 else "")

    assert_self_bound_account_only(ctx)
    show_all, season_arg = _extract_personal_args(args)

    md, (prof, pmsg) = await asyncio.gather(
        get_rank_match_md_index(ctx),
        get_detailed_profile(
            ctx,
            ctx.user_id,
            raise_exc=False,
            filter=RANK_MATCH_SUITE_FILTER,
            strict=False,
        ),
    )

    if not prof:
        err = (pmsg or "未获取到抓包数据").strip()
        hint = f"/排位赛季 {season_arg}" if season_arg else "/排位赛季"
        raise ReplyException(f"{err}\n发送“{hint}”可免抓包查看赛季规则与奖励")

    records = prof.get("userRankMatchSeasons") or []
    if not records:
        hint = f"/排位赛季 {season_arg}" if season_arg else "/排位赛季"
        raise ReplyException(f"暂无排位赛记录，发送“{hint}”可查看赛季规则与奖励")

    recorded_ids = [int(r["rankMatchSeasonId"]) for r in records]
    if season_arg:
        focus_sid = parse_season_selector(md, season_arg, candidate_ids=recorded_ids)
        if focus_sid is None:
            raise ReplyException(f"未找到排位赛季“{season_arg}”，请输入赛季名、编号或 -1，发送“/排位 help”查看用法")
        if focus_sid not in recorded_ids:
            sname = md["seasons"].get(focus_sid, {}).get("name", f"第 {focus_sid} 赛季")
            raise ReplyException(f"暂无 {sname} 的个人排位记录，可发送“/排位 全部”或“/排位赛季 {focus_sid}”")
    else:
        focus_sid = max(recorded_ids)

    img = await compose_rank_match_personal_image(
        ctx,
        prof,
        pmsg,
        md,
        records,
        focus_sid,
        show_all_history=show_all,
    )
    try:
        cq = await get_image_cq(img, low_quality=True, quality=85, subsampling=2)
        return await ctx.asend_reply_msg(cq)
    finally:
        try:
            img.close()
        except Exception:
            pass


# ================================ 指令注册 ================================ #

pjsk_rank_match_season = SekaiCmdHandler([
    "/排位赛季", "/排位奖励", "/排位规则",
    "/rank season", "/rankmatch season", "/rms",
    "/pjsk rank season", "/pjsk rankmatch season", "/pjsk rms",
])
pjsk_rank_match_season.check_cdrate(cd).check_wblist(gbl)
@pjsk_rank_match_season.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_public_season_query(ctx, ctx.get_args().strip())


pjsk_rank_match = SekaiCmdHandler([
    "/排位", "/排位战绩", "/排位赛", "/我的排位",
    "/rank", "/rankmatch", "/rank match", "/rm",
    "/pjsk rank match", "/pjsk rankmatch", "/pjsk rm",
])
pjsk_rank_match.check_cdrate(cd).check_wblist(gbl)
@pjsk_rank_match.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_personal_rank_match_query(ctx, ctx.get_args().strip())
