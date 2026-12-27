import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageFont

from ...utils import *
from ..asset import *
from ..common import *
from ..draw import *
from ..handler import *
# 显式放在星号导入之后，避免被 utils 中的自定义 Counter 类覆盖。
from collections import Counter
from . import event as event_mod
from .honor import HONOR_DIFF_SCORE_MAP, compose_full_honor_image
from .profile import (
    PlayerAvatarInfo,
    assert_self_bound_account_only,
    get_basic_profile,
    get_detailed_profile,
    get_detailed_profile_card,
    get_detailed_profile_card_filter,
    get_player_avatar_info_by_detailed_profile,
    get_player_frame_image,
    get_player_frames,
    get_selected_custom_avatar_frame,
)
from .wl_args import (
    build_world_bloom_turn_index,
    extract_wl_turn_selector,
    get_world_bloom_finale_turn,
    is_world_bloom_finale,
    remove_matched_text,
)


# ================================ 视觉常量与排版参数 ================================ #

HONOR_INK_PRIMARY = (22, 22, 22, 255)
HONOR_INK_BODY = (48, 48, 48, 255)
HONOR_INK_MUTED = (76, 76, 76, 255)
HONOR_INK_ZERO = (128, 128, 128, 255)

HONOR_STAT_TILE_BG = (255, 255, 255, 140)

HONOR_ACCENT_GOLD = (206, 126, 12, 255)
HONOR_ACCENT_PURPLE = (134, 68, 206, 255)
HONOR_ACCENT_BLUE = (42, 112, 214, 255)
HONOR_ACCENT_TEAL = (28, 142, 120, 255)
HONOR_ACCENT_BRONZE = (142, 96, 58, 255)

HONOR_TAG_STYLES: Dict[str, Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]] = {
    "ban": ((228, 234, 244, 235), (46, 62, 88, 255)),
    "mixed": ((222, 240, 236, 235), (26, 98, 86, 255)),
    "memories": ((236, 230, 250, 240), (92, 56, 152, 255)),
    "wl1": ((218, 235, 252, 240), (26, 86, 166, 255)),
    "wl2": ((236, 226, 252, 240), (104, 52, 176, 255)),
    "wl3": ((224, 228, 252, 240), (58, 66, 172, 255)),
    "wl_finale": ((252, 236, 206, 245), (156, 88, 10, 255)),
    "season": ((250, 228, 234, 235), (156, 48, 82, 255)),
}

HONOR_MEMORIES_UNIT_CODE_MAP = {
    "lon": "light_sound",
    "ln": "light_sound",
    "mmj": "idol",
    "vbs": "street",
    "wds": "theme_park",
    "ws": "theme_park",
    "nig": "school_refusal",
    "vs": "piapro",
}

HONOR_UNIT_SHORT = {
    "light_sound": "LN",
    "idol": "MMJ",
    "street": "VBS",
    "theme_park": "WS",
    "school_refusal": "25h",
    "piapro": "VS",
}
HONOR_UNIT_DISPLAY_NAME = {
    "light_sound": "Leo/need",
    "idol": "MORE MORE JUMP!",
    "street": "Vivid BAD SQUAD",
    "theme_park": "Wonderlands×Showtime",
    "school_refusal": "25点，Nightcord见。",
    "piapro": "虚拟歌手",
}
HONOR_UNIT_GROUP_KEYWORDS = {
    "light_sound": ("Leo/need",),
    "idol": ("MORE MORE JUMP",),
    "street": ("Vivid BAD SQUAD",),
    "theme_park": ("Wonderlands", "Wondershow", "ワンダーランズ"),
    "school_refusal": ("25点", "25時", "Nightcord", "ナイトコード"),
    "piapro": ("虚拟歌手", "バーチャル・シンガー"),
}
HONOR_UNIT_EXTRA_ALIASES = {
    "leo/need": "light_sound",
    "leoneed": "light_sound",
    "moremorejump": "idol",
    "moremorejump!": "idol",
    "vividbadsquad": "street",
    "wonderlands×showtime": "theme_park",
    "wonderlandsshowtime": "theme_park",
    "nightcord": "school_refusal",
    "25点": "school_refusal",
    "虚拟歌手": "piapro",
    "初音未来": None,
}

HONOR_OUTER_W = 1152
HONOR_PANEL_W = 1120
HONOR_INNER_W = 1080

# 3 列标准大款式：3 × 342 + 2 × 27 = 1080
HONOR_MAIN_COLS = 3
HONOR_MAIN_GAP = 27
HONOR_MAIN_ROW_GAP = 18
HONOR_MAIN_CELL_W = 342
HONOR_MAIN_BADGE_W = 342
HONOR_MAIN_BADGE_H = 72

# 4 列单行进阶大款式（普通 / 羽牌 / 花牌 / 星牌）：4 × 258 + 3 × 16 = 1080
HONOR_TIER4_COLS = 4
HONOR_TIER4_GAP = 16
HONOR_TIER4_CELL_W = 258
HONOR_TIER4_BADGE_W = 258
HONOR_TIER4_BADGE_H = 54

# 5 列小款式（副称号 180×80 原生 1:1）：5 × 192 + 4 × 30 = 1080
HONOR_SUB_COLS = 5
HONOR_SUB_GAP = 30
HONOR_SUB_ROW_GAP = 18
HONOR_SUB_CELL_W = 192
HONOR_SUB_BADGE_W = 180
HONOR_SUB_BADGE_H = 80

# 4 列小款式（4 档小款式样式居中排布）：4 × 240 + 3 × 40 = 1080
HONOR_SUB4_GAP = 40
HONOR_SUB4_CELL_W = 240

HONOR_RARITY_ORDER = {"low": 1, "middle": 2, "high": 3, "highest": 4}
HONOR_RARITY_LABEL = {"low": "普通", "middle": "羽牌", "high": "花牌", "highest": "星牌"}

# 普通分页与“全部”模式单图上限；超出单图上限时自动拆分为多页并合并转发，
# 避免画布触及 4096×4096 像素硬上限或被聊天客户端过度压缩模糊。
HONOR_DEFAULT_PAGE_SIZE_MAIN = 24
HONOR_DEFAULT_PAGE_SIZE_SUB = 30
HONOR_ALL_PAGE_LIMIT_MAIN = 120
HONOR_ALL_PAGE_LIMIT_SUB = 180

HONOR_COMPOSE_CONCURRENCY = 8

HONOR_FCAP_IDS = set(HONOR_DIFF_SCORE_MAP.keys())
HONOR_MULTI_EVENT_ACH_KEYWORDS = (
    "多人演出", "好友", "限定称号", "充值", "MVP", "表情", "应援", "登录奖励", "公测",
    "みんなでライブ", "フレンド", "スタンプ", "応援", "ログイン",
)

# userMusicDifficultyClearCount 属于基础 Profile 字段而非 Suite 字段，不可放入 Suite key 裁剪参数，
# 否则上游返回 400 回退全量 Suite 后反而缺失 userGamedata。
HONOR_SUITE_FILTER = get_detailed_profile_card_filter(
    "userHonors",
    "userBonds",
    "userBondsHonors",
)

# 按区服缓存 MasterData 衍生索引，表对象变化时自动失效。
_HONOR_MD_CACHE: Dict[str, Tuple[Tuple[int, ...], dict]] = {}

# 样式目录成品图磁盘缓存目录与版本号；样式排版变更时递增版本号即可使旧缓存自然失效。
HONOR_STYLE_CACHE_DIR = Path(SEKAI_DATA_DIR) / "honor_style_cache"
HONOR_STYLE_CACHE_VERSION = "v4"
HONOR_STYLE_CACHE_MAX_FILES = 200
HONOR_STYLE_CACHE_PRUNE_MIN_AGE_SECS = 600

HONOR_WALL_HELP_TEXT = """【Sekai 称号查询与样式图鉴】

个人称号查询（需绑定账号并拥有 Suite 抓包数据，仅限自查）：
/称号  查看个人称号总览
/活动称号  查看前 10000 活动排名称号（默认大款式）
/活动称号 全部  查看全部活动排名称号（超长自动分页合并转发）
/活动称号 wl  查看 World Link 活动排名称号（支持 wl1 / wl2 / wl3 / 终章）
/活动称号 时间  按获得时间排序（支持 p2 等页码与“小”切换小款式）
/羁绊称号  查看已解锁羁绊称号（支持加角色名筛选、全部、时间、小、页码）
/角色称号  查看已解锁角色粉丝称号与限定应援称号（支持“小”）
/成就称号  查看成就称号（支持“全部”“小”）
/生日称号  查看历年生日称号（支持“小”）

公开称号样式查询（免抓包，任意玩家可查，不显示持有状态，可用 /称号样式 或 /称号预览）：
/称号样式 活动简称或ID  查看该活动全部排名档位（如 knd1、ena5、knd混3、26、-1）
/称号样式 wl2 角色名  查看指定 WL 角色章节全档位（也支持 wl2 25h、wl2 终章）
/称号样式 角色名  查看角色粉丝、限定应援与历年生日称号样式
/称号样式 团体名  查看团体限定节日应援、应援团与演唱会纪念样式（如 25h、ln、mmj）
/称号样式 角色1 角色2  查看羁绊组合稀有度与全部文案样式
以上样式指令均可在末尾附加“小”切换小款式视图。""".strip()


# ================================ 文字与基础绘制工具 ================================ #

def _tx(size: int = 16, bold: bool = False, color=HONOR_INK_PRIMARY) -> TextStyle:
    return TextStyle(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size, color)


def _otext(text: str, size: int = 16, bold: bool = False, color=HONOR_INK_PRIMARY) -> TextBox:
    return TextBox(text, _tx(size, bold, color), optical_center=True)


def _get_pil_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    # 必须走 painter.get_font 解析字体别名与缓存，避免在 Linux 容器内直接传逻辑名给 ImageFont.truetype 报错。
    return get_font(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size)


def _text_px(text: str, size: int, bold: bool = False) -> float:
    """按 TextBox 同口径计算文字渲染宽度，避免与容器宽度不一致。"""
    if not text:
        return 0.0
    w, _ = get_text_size(_get_pil_font(size, bold), text)
    return float(w)


def _truncate_by_px(text: str, max_px: float, size: int, bold: bool = False) -> str:
    """按 TextBox 实际占位宽度（含左右默认 4px 内边距）安全截断单行文字。"""
    # TextBox 默认左右各带 2px 内边距，预留 4px 防止固定宽度 HSplit 触发 Content size is too large。
    content_limit = max_px - 4
    if content_limit <= 16 or _text_px(text, size, bold) <= content_limit:
        return text
    font = _get_pil_font(size, bold)
    out = []
    for ch in text:
        cand = "".join(out) + ch + "…"
        w, _ = get_text_size(font, cand)
        if w > content_limit:
            break
        out.append(ch)
    return "".join(out).rstrip() + "…"


def _fmt_date(ts_ms: Optional[int]) -> str:
    if not ts_ms:
        return ""
    try:
        return datetime.fromtimestamp(ts_ms / 1000).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _cap_first_nick(cid: int) -> str:
    nick = get_character_first_nickname(cid)
    if not nick:
        return f"C{cid}"
    return nick[0].upper() + nick[1:]


def _normalize_query_key(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").strip()).lower()


def _is_birthday_group_name(name: str) -> bool:
    raw = name or ""
    if "连线演唱会" in raw or "コネクトライブ" in raw:
        return False
    upper = raw.upper()
    return (
        "HAPPY BIRTHDAY" in upper
        or "HAPPY ANNIVERSARY" in upper
        or "生日派对" in raw
        or "バースデー" in raw
    )


def _extract_festival_short_label(desc: str) -> str:
    """从应援活动称号描述中提取活动短名称，优先匹配外层中文双引号。"""
    text = desc or ""
    m = re.search(r"“([^”]+)”", text)
    if not m:
        m = re.search(r"「([^」]+)」", text)
    if not m:
        return "限定应援"
    return m.group(1)


def _format_rank_range(from_rank: int, to_rank: int, compact: bool = False) -> str:
    if from_rank == to_rank:
        return f"第 {from_rank} 名"
    return f"{from_rank:,}–{to_rank:,} 名" if compact else f"第 {from_rank:,}–{to_rank:,} 名"


def _format_level_rank_range(
    levels: Optional[List[dict]],
    prefix: str,
    default: str,
    *,
    open_ended: bool = False,
) -> str:
    """从称号各阶描述中提取起止等级区间，避免与主数据实装上限脱节。"""
    ranks: List[int] = []
    for lv in levels or []:
        nums = re.findall(r"\d+", str(lv.get("description") or ""))
        if nums:
            ranks.append(int(nums[-1]))
    if not ranks:
        return default
    lo, hi = min(ranks), max(ranks)
    if open_ended:
        return f"{prefix}{lo} 以上"
    if lo == hi:
        return f"{prefix}{lo}"
    return f"{prefix}{lo}–{hi}"


# ================================ MasterData 索引构建与缓存 ================================ #

_EMPTY_OPTIONAL_MD: Tuple[dict, ...] = ()


async def _safe_get_optional_md(wrapper: RegionMasterDataWrapper):
    """读取仅部分区服存在的 MasterData 表，缺失时返回共享空元组以保持缓存键稳定。"""
    try:
        data = await wrapper.get()
        return data if isinstance(data, list) else _EMPTY_OPTIONAL_MD
    except Exception:
        return _EMPTY_OPTIONAL_MD


async def _get_empty_optional_md():
    return _EMPTY_OPTIONAL_MD


async def get_honor_md_index(ctx: SekaiHandlerContext) -> dict:
    """构建并按区服缓存称号功能所需的 MasterData 衍生索引。

    缓存键记录全部底层表对象标识与角色昵称文件修改时间，热更新换表后自动重建。
    """
    # supportHonorGroups 仅国服提供，与其他表并发加载，非国服返回共享空元组。
    support_coro = (
        _safe_get_optional_md(ctx.md.support_honor_groups)
        if ctx.region == "cn"
        else _get_empty_optional_md()
    )
    (
        events_list,
        wbs,
        wb_rr,
        rboxes_map,
        honors_list,
        groups_list,
        bhonors_list,
        bwords_list,
        units_list,
        characters_list,
        ev_musics_list,
        ev_cards_list,
        cards_list,
        supplies_list,
        ev_stories_list,
        support_honor_groups,
    ) = await asyncio.gather(
        ctx.md.events.get(),
        ctx.md.world_blooms.get(),
        _safe_get_optional_md(ctx.md.world_bloom_chapter_ranking_reward_ranges),
        ctx.md.resource_boxes.get(),
        ctx.md.honors.get(),
        ctx.md.honor_groups.get(),
        ctx.md.bonds_honnors.get(),
        ctx.md.bonds_honor_words.get(),
        ctx.md.game_character_units.get(),
        ctx.md.game_characters.get(),
        ctx.md.event_musics.get(),
        ctx.md.event_cards.get(),
        ctx.md.cards.get(),
        ctx.md.card_supplies.get(),
        ctx.md.event_stories.get(),
        support_coro,
    )

    nick_mtime = int(get_character_nickname_data().mtime * 1000)
    table_key = (
        id(events_list),
        id(wbs),
        id(wb_rr),
        id(rboxes_map),
        id(honors_list),
        id(groups_list),
        id(bhonors_list),
        id(bwords_list),
        id(units_list),
        id(characters_list),
        id(ev_musics_list),
        id(ev_cards_list),
        id(cards_list),
        id(supplies_list),
        id(ev_stories_list),
        id(support_honor_groups),
        nick_mtime,
    )

    cached = _HONOR_MD_CACHE.get(ctx.region)
    if cached and cached[0] == table_key:
        return cached[1]

    honors = {x["id"]: x for x in honors_list}
    groups = {x["id"]: x for x in groups_list}
    bhonors = {x["id"]: x for x in bhonors_list}
    units = {x["id"]: x for x in units_list}
    characters = {
        x["id"]: (x.get("firstName", "") + x.get("givenName", ""))
        for x in characters_list
    }
    given_names = {x["id"]: x.get("givenName", "") for x in characters_list}
    ev_musics = {x["eventId"] for x in ev_musics_list}
    ev_musics.add(74)
    cards = {x["id"]: x for x in cards_list}
    supplies = {x["id"]: x["cardSupplyType"] for x in supplies_list}
    ev_stories = {x["eventId"]: x for x in ev_stories_list}

    ev_cards_by_event: Dict[int, List[int]] = {}
    for ec in ev_cards_list:
        ev_cards_by_event.setdefault(ec["eventId"], []).append(ec["cardId"])

    wl_timelines = build_world_bloom_turn_index(events_list, wbs)
    wl_event_turn: Dict[int, int] = {}
    for _cid, ev_tuple in wl_timelines.items():
        for turn_idx, ev in enumerate(ev_tuple, 1):
            wl_event_turn[ev["id"]] = turn_idx

    ban_counter: Dict[int, int] = {}
    mix_counter: Dict[int, int] = {}
    memories_counter: Dict[str, int] = {}
    wl3_part_counter = 0
    event_meta: Dict[int, dict] = {}
    short_to_event: Dict[str, int] = {}
    wl_unit_to_event: Dict[Tuple[int, str], int] = {}
    wl_finale_by_turn: Dict[int, int] = {}

    for ev in sorted(events_list, key=lambda x: (x.get("startAt", 0), x["id"])):
        eid = ev["id"]
        # 日服团体总集篇（Memories）活动使用 marathon 类型且无新卡/新曲，
        # 须在箱活与混活计数之前单独识别，避免误标成角色混活并污染混活序号。
        m_mem = re.match(
            r"^event_memories_(lon|ln|mmj|vbs|wds|ws|nig|vs)_",
            ev.get("assetbundleName") or "",
            re.I,
        )
        if m_mem:
            u_key = HONOR_MEMORIES_UNIT_CODE_MAP[m_mem.group(1).lower()]
            memories_counter[u_key] = memories_counter.get(u_key, 0) + 1
            m_idx = memories_counter[u_key]
            u_short = HONOR_UNIT_SHORT.get(u_key, m_mem.group(1).upper())
            short = f"Memories {u_short}" if m_idx == 1 else f"Memories{m_idx} {u_short}"
            event_meta[eid] = {
                "short": short,
                "tag_kind": "memories",
                "wl_turn": None,
                "is_finale": False,
                "unit": u_key,
            }
            unit_aliases = next((list(ns[1:]) for ns in UNIT_NAMES if ns[0] == u_key), [u_short.lower()])
            idx_suffix = "" if m_idx == 1 else str(m_idx)
            for ua in unit_aliases:
                for kw in ("memories", "mem", "回忆", "总集篇", "总集编", "总集"):
                    short_to_event[_normalize_query_key(f"{kw}{idx_suffix}{ua}")] = eid
                    short_to_event[_normalize_query_key(f"{ua}{kw}{idx_suffix}")] = eid
            continue

        if ev.get("eventType") == "world_bloom":
            if is_world_bloom_finale(eid, wbs):
                fturn = get_world_bloom_finale_turn(events_list, wbs, eid)
                short = f"WL{fturn} 终章"
                event_meta[eid] = {
                    "short": short,
                    "tag_kind": "wl_finale",
                    "wl_turn": fturn,
                    "is_finale": True,
                    "unit": None,
                }
                wl_finale_by_turn[fturn] = eid
                short_to_event[_normalize_query_key(short)] = eid
                short_to_event[f"wl{fturn}finale"] = eid
            else:
                turn = wl_event_turn.get(eid, 1)
                unit = ev.get("unit")
                if not unit or unit == "none":
                    chs = [w for w in wbs if w["eventId"] == eid and w.get("gameCharacterId")]
                    u_set = {CID_UNIT_MAP.get(w["gameCharacterId"]) for w in chs}
                    unit = next(iter(u_set)) if len(u_set) == 1 else "none"
                u_short = HONOR_UNIT_SHORT.get(unit, "")
                if u_short:
                    short = f"WL{turn} {u_short}"
                    wl_unit_to_event[(turn, unit)] = eid
                else:
                    wl3_part_counter += 1
                    short = f"WL{turn} P{wl3_part_counter}"
                event_meta[eid] = {
                    "short": short,
                    "tag_kind": f"wl{min(turn, 3)}",
                    "wl_turn": turn,
                    "is_finale": False,
                    "unit": unit if unit != "none" else None,
                }
                short_to_event[_normalize_query_key(short)] = eid
            continue

        ec_ids = ev_cards_by_event.get(eid, [])
        ev_c = sorted([cards[cid] for cid in ec_ids if cid in cards], key=lambda c: c["id"])
        bc = next((c for c in ev_c if "festival_limited" not in supplies.get(c.get("cardSupplyId"), "normal")), None)
        if eid in ev_musics and bc:
            cid = bc["characterId"]
            ban_counter[cid] = ban_counter.get(cid, 0) + 1
            idx_num = ban_counter[cid]
            short = f"{_cap_first_nick(cid)}{idx_num}"
            event_meta[eid] = {
                "short": short,
                "tag_kind": "ban",
                "wl_turn": None,
                "is_finale": False,
                "unit": CID_UNIT_MAP.get(cid),
            }
            for nick in get_nicknames_by_chara_id(cid):
                short_to_event[_normalize_query_key(f"{nick}{idx_num}")] = eid
                short_to_event[_normalize_query_key(f"{nick}箱{idx_num}")] = eid
        else:
            es = ev_stories.get(eid, {})
            b_cuid = es.get("bannerGameCharacterUnitId")
            b_cid = units.get(b_cuid, {}).get("gameCharacterId") if b_cuid else (bc["characterId"] if bc else None)
            if b_cid:
                mix_counter[b_cid] = mix_counter.get(b_cid, 0) + 1
                idx_num = mix_counter[b_cid]
                short = f"{_cap_first_nick(b_cid)}混{idx_num}"
                event_meta[eid] = {
                    "short": short,
                    "tag_kind": "mixed",
                    "wl_turn": None,
                    "is_finale": False,
                    "unit": None,
                }
                for nick in get_nicknames_by_chara_id(b_cid):
                    short_to_event[_normalize_query_key(f"{nick}混{idx_num}")] = eid
            else:
                short = f"活动{eid}"
                event_meta[eid] = {
                    "short": short,
                    "tag_kind": "mixed",
                    "wl_turn": None,
                    "is_finale": False,
                    "unit": None,
                }

    # resourceBoxes 已由 MasterDataManager.map_function 按 [purpose][id] 分层。
    ev_rank_rboxes = rboxes_map.get("event_ranking_reward", {}) if isinstance(rboxes_map, dict) else {}
    wb_rank_rboxes = rboxes_map.get("world_bloom_chapter_ranking_reward", {}) if isinstance(rboxes_map, dict) else {}

    honor_to_event: Dict[int, dict] = {}
    for ev in events_list:
        eid = ev["id"]
        for rr in ev.get("eventRankingRewardRanges", []):
            for rew in rr.get("eventRankingRewards", []):
                rb = ev_rank_rboxes.get(rew["resourceBoxId"])
                if not rb:
                    continue
                for d in rb.get("details", []):
                    if d.get("resourceType") == "honor":
                        honor_to_event[d["resourceId"]] = {
                            "eventId": eid,
                            "kind": "overall",
                            "fromRank": rr["fromRank"],
                            "toRank": rr["toRank"],
                            "cid": None,
                        }

    for row in wb_rr:
        rb = wb_rank_rboxes.get(row["resourceBoxId"])
        if not rb:
            continue
        for d in rb.get("details", []):
            if d.get("resourceType") == "honor":
                honor_to_event[d["resourceId"]] = {
                    "eventId": row["eventId"],
                    "kind": "wl_chapter",
                    "fromRank": row["fromRank"],
                    "toRank": row["toRank"],
                    "cid": row.get("gameCharacterId"),
                }

    # 按称号组记录归属活动，用于兜底未直接出现在奖励表中的同组排名词条。
    group_to_event: Dict[int, dict] = {}
    for hid, link in honor_to_event.items():
        h_obj = honors.get(hid)
        if h_obj and h_obj["groupId"] not in group_to_event:
            group_to_event[h_obj["groupId"]] = {
                "eventId": link["eventId"],
                "kind": link["kind"],
                "cid": link["cid"],
            }

    bwords_by_group: Dict[int, List[dict]] = {}
    for w in bwords_list:
        bwords_by_group.setdefault(w["bondsGroupId"], []).append(w)

    # 轻量数据指纹供样式目录磁盘缓存键使用，MasterData 变动后自动失效。
    fp_raw = (
        f"{ctx.region}:{len(events_list)}:{len(honors_list)}:{len(groups_list)}:"
        f"{len(bhonors_list)}:{len(bwords_list)}:{len(wb_rr)}:{len(support_honor_groups)}:"
        f"{max((e['id'] for e in events_list), default=0)}:{max(honors.keys(), default=0)}"
    )
    md_fingerprint = hashlib.sha1(fp_raw.encode("utf-8")).hexdigest()[:12]

    index = {
        "region": ctx.region,
        "md_fingerprint": md_fingerprint,
        "events": {e["id"]: e for e in events_list},
        "events_list": events_list,
        "wbs": wbs,
        "wb_rr": wb_rr,
        "ev_rank_rboxes": ev_rank_rboxes,
        "wb_rank_rboxes": wb_rank_rboxes,
        "honors": honors,
        "groups": groups,
        "bhonors": bhonors,
        "bwords": bwords_list,
        "bwords_by_group": bwords_by_group,
        "units": units,
        "characters": characters,
        "given_names": given_names,
        "event_meta": event_meta,
        "short_to_event": short_to_event,
        "wl_timelines": wl_timelines,
        "wl_unit_to_event": wl_unit_to_event,
        "wl_finale_by_turn": wl_finale_by_turn,
        "honor_to_event": honor_to_event,
        "group_to_event": group_to_event,
        "support_honor_groups": support_honor_groups,
    }
    _HONOR_MD_CACHE[ctx.region] = (table_key, index)
    return index


@async_task("预热称号MasterData索引", logger, delay=18)
async def _warmup_default_honor_md_index():
    """启动后延迟加载国服称号衍生索引，降低首次查询的冷启动耗时。"""
    try:
        await get_honor_md_index(SekaiHandlerContext.from_region("cn"))
    except Exception as exc:
        logger.warning(f"预热国服称号MasterData索引失败: {get_exc_desc(exc)}")


# ================================ 通用排版组件 ================================ #

def _draw_pill(label: str, kind: str, font_size: int = 12):
    bg_col, fg_col = HONOR_TAG_STYLES.get(kind, HONOR_TAG_STYLES["ban"])
    _otext(label, font_size, True, fg_col).set_padding((6, 3)).set_bg(RoundRectBg(bg_col, 5))


def _draw_section_header(title: str, right_text: str, left_icon: Optional[Image.Image] = None):
    row_h = 32
    with Frame().set_size((HONOR_INNER_W, row_h)).set_content_align("l"):
        with HSplit().set_h(row_h).set_sep(10).set_item_align("c").set_content_align("l"):
            if left_icon is not None:
                ImageBox(left_icon, size=(28, 28), use_alphablend=True)
            _otext(title, 22, True, HONOR_INK_PRIMARY)
        if right_text:
            with HSplit().set_size((HONOR_INNER_W, row_h)).set_item_align("c").set_content_align("r"):
                _otext(right_text, 15, False, HONOR_INK_MUTED)


def _draw_lr_caption(
    width: int,
    left_fn,
    right_text: str = "",
    right_size: int = 13,
    right_bold: bool = False,
    right_color=HONOR_INK_MUTED,
    row_h: int = 22,
):
    with Frame().set_size((width, row_h)).set_content_align("l"):
        with HSplit().set_h(row_h).set_sep(6).set_item_align("c").set_content_align("l"):
            left_fn()
        if right_text:
            with HSplit().set_size((width, row_h)).set_item_align("c").set_content_align("r"):
                _otext(right_text, right_size, right_bold, right_color)


def _draw_stat_tiles(items: List[Tuple[str, str, Tuple[int, int, int, int]]]):
    n = len(items)
    gap = 12
    tile_w = (HONOR_INNER_W - gap * (n - 1)) // n
    with HSplit().set_w(HONOR_INNER_W).set_sep(gap).set_item_align("c").set_content_align("l"):
        for label, val, col in items:
            with VSplit().set_w(tile_w).set_padding((12, 12)).set_sep(4).set_content_align("c").set_item_align("c").set_bg(RoundRectBg(HONOR_STAT_TILE_BG, 10)):
                _otext(label, 14, False, HONOR_INK_MUTED)
                _otext(val, 21, True, col)


def _draw_footer_panel(text: str):
    with HSplit().set_w(HONOR_PANEL_W).set_padding((20, 14)).set_item_align("c").set_content_align("l").set_bg(roundrect_bg()):
        _otext(text, 17, False, HONOR_INK_BODY)


def _draw_tier4_row(items: List[Tuple[Image.Image, str, str]]):
    """4 档进阶大款式单行 4 列排布，避免 3+1 孤儿行。"""
    with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_TIER4_GAP).set_item_align("t").set_content_align("l"):
        for img, left_txt, right_txt in items:
            with VSplit().set_w(HONOR_TIER4_CELL_W).set_sep(6).set_item_align("l"):
                ImageBox(img, size=(HONOR_TIER4_BADGE_W, HONOR_TIER4_BADGE_H), use_alphablend=True, shadow=True)
                _draw_lr_caption(
                    HONOR_TIER4_BADGE_W,
                    lambda lt=left_txt: _otext(lt, 13, True, HONOR_INK_PRIMARY),
                    right_text=right_txt,
                    right_size=12,
                    right_color=HONOR_INK_MUTED,
                    row_h=20,
                )


def _draw_sub4_row(items: List[Tuple[Image.Image, str, str]]):
    """4 档小款式单行 4 列居中排布（180×80 原生 1:1）。"""
    with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_SUB4_GAP).set_item_align("t").set_content_align("l"):
        for img, title_txt, sub_txt in items:
            with VSplit().set_w(HONOR_SUB4_CELL_W).set_sep(5).set_item_align("c"):
                ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)
                with HSplit().set_size((HONOR_SUB4_CELL_W, 18)).set_item_align("c").set_content_align("c"):
                    _otext(title_txt, 13, True, HONOR_INK_PRIMARY)
                if sub_txt:
                    with HSplit().set_size((HONOR_SUB4_CELL_W, 16)).set_item_align("c").set_content_align("c"):
                        _otext(sub_txt, 12, False, HONOR_INK_MUTED)


def _draw_event_cell_main(rec: dict, img: Image.Image):
    date_txt = _fmt_date(rec["obtainedAt"])
    date_w = _text_px(date_txt, 13, False) if date_txt else 0
    short = rec["short"]
    pill_w = (_text_px(short, 12, True) + 12) if short else 0
    gap_px = (6 if short else 0) + (16 if date_txt else 0)
    avail = HONOR_MAIN_BADGE_W - pill_w - date_w - gap_px
    title_txt = _truncate_by_px(rec["display_title"], avail, 14, True)

    with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
        ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)

        def left():
            if short:
                _draw_pill(short, rec["tag_kind"], font_size=12)
            _otext(title_txt, 14, True, HONOR_INK_BODY)

        _draw_lr_caption(HONOR_MAIN_BADGE_W, left, right_text=date_txt, right_size=13, right_color=HONOR_INK_MUTED, row_h=22)


def _draw_event_cell_sub(rec: dict, img: Image.Image):
    date_txt = _fmt_date(rec["obtainedAt"])
    short = rec["short"]
    title_txt = _truncate_by_px(rec["display_title"], HONOR_SUB_CELL_W, 13, True)

    with VSplit().set_w(HONOR_SUB_CELL_W).set_sep(5).set_item_align("c"):
        ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)

        def left():
            if short:
                _draw_pill(short, rec["tag_kind"], font_size=11)

        _draw_lr_caption(HONOR_SUB_CELL_W, left, right_text=date_txt, right_size=12, right_color=HONOR_INK_MUTED, row_h=20)
        with HSplit().set_size((HONOR_SUB_CELL_W, 18)).set_item_align("c").set_content_align("l"):
            _otext(title_txt, 13, True, HONOR_INK_BODY)


def _draw_bond_cell_main(rec: dict, img: Image.Image):
    lv_col = (
        HONOR_ACCENT_GOLD if rec["rarity"] in ("high", "highest")
        else (HONOR_ACCENT_BLUE if rec["rarity"] == "middle" else HONOR_INK_PRIMARY)
    )
    with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
        ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)

        def left():
            _otext(rec["pair_name"], 14, True, HONOR_INK_PRIMARY)
            _otext(f"{HONOR_RARITY_LABEL[rec['rarity']]} {rec['level']}阶", 13, False, HONOR_INK_MUTED)

        _draw_lr_caption(
            HONOR_MAIN_BADGE_W,
            left,
            right_text=f"Lv.{rec['bond_rank']}",
            right_size=14,
            right_bold=True,
            right_color=lv_col,
            row_h=22,
        )


def _draw_bond_cell_sub(rec: dict, img: Image.Image):
    lv_col = (
        HONOR_ACCENT_GOLD if rec["rarity"] in ("high", "highest")
        else (HONOR_ACCENT_BLUE if rec["rarity"] == "middle" else HONOR_INK_PRIMARY)
    )
    with VSplit().set_w(HONOR_SUB_CELL_W).set_sep(5).set_item_align("c"):
        ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)

        def left():
            _otext(_truncate_by_px(rec["pair_name"], HONOR_SUB_CELL_W - 48, 13, True), 13, True, HONOR_INK_PRIMARY)

        _draw_lr_caption(
            HONOR_SUB_CELL_W,
            left,
            right_text=f"Lv.{rec['bond_rank']}",
            right_size=13,
            right_bold=True,
            right_color=lv_col,
            row_h=20,
        )
        with HSplit().set_size((HONOR_SUB_CELL_W, 16)).set_item_align("c").set_content_align("l"):
            _otext(f"{HONOR_RARITY_LABEL[rec['rarity']]} {rec['level']}阶", 12, False, HONOR_INK_MUTED)


def _draw_simple_cell_main(rec: dict, img: Image.Image, tag_text: str = "", tag_kind: str = "ban"):
    d_txt = _fmt_date(rec.get("obtainedAt"))
    d_w = _text_px(d_txt, 13, False) if d_txt else 0
    pill_w = (_text_px(tag_text, 12, True) + 12) if tag_text else 0
    gap_px = (6 if tag_text else 0) + (16 if d_txt else 0)
    avail = HONOR_MAIN_BADGE_W - pill_w - d_w - gap_px
    t_txt = _truncate_by_px(rec.get("display_name") or rec.get("name") or rec.get("group_name") or "", avail, 14, True)

    with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
        ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)

        def left():
            if tag_text:
                _draw_pill(tag_text, tag_kind, font_size=12)
            _otext(t_txt, 14, True, HONOR_INK_BODY)

        _draw_lr_caption(HONOR_MAIN_BADGE_W, left, right_text=d_txt, right_size=13, right_color=HONOR_INK_MUTED, row_h=22)


def _draw_simple_cell_sub(rec: dict, img: Image.Image, tag_text: str = "", tag_kind: str = "ban"):
    d_txt = _fmt_date(rec.get("obtainedAt"))
    t_txt = _truncate_by_px(rec.get("display_name") or rec.get("name") or rec.get("group_name") or "", HONOR_SUB_CELL_W, 13, True)

    with VSplit().set_w(HONOR_SUB_CELL_W).set_sep(5).set_item_align("c"):
        ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)
        if tag_text or d_txt:
            def left():
                if tag_text:
                    _draw_pill(tag_text, tag_kind, font_size=11)
            _draw_lr_caption(HONOR_SUB_CELL_W, left, right_text=d_txt, right_size=12, right_color=HONOR_INK_MUTED, row_h=20)
        with HSplit().set_size((HONOR_SUB_CELL_W, 18)).set_item_align("c").set_content_align("c"):
            _otext(t_txt, 13, True, HONOR_INK_BODY)


# ================================ 称号池化合成封装 ================================ #

async def _safe_compose_honor(
    ctx: SekaiHandlerContext,
    spec: dict,
    is_main: bool = True,
    profile: dict | None = None,
) -> Optional[Image.Image]:
    try:
        return await compose_full_honor_image(ctx, spec, is_main=is_main, profile=profile, quiet=True)
    except Exception as exc:
        logger.warning(f"合成称号失败 spec={spec} is_main={is_main}: {get_exc_desc(exc)}")
        return None


async def _batch_compose_honors(
    ctx: SekaiHandlerContext,
    pairs: List[Tuple[Any, dict]],
    *,
    is_main: bool = True,
    profile: dict | None = None,
    concurrency: int = HONOR_COMPOSE_CONCURRENCY,
) -> List[Tuple[Any, Image.Image]]:
    """在池化资源准备作用域内并发合成一批称号图，降低主事件循环卡顿。"""
    if not pairs:
        return []
    sem = asyncio.Semaphore(concurrency)

    async def render_one(rec, spec):
        async with sem:
            im = await _safe_compose_honor(ctx, spec, is_main=is_main, profile=profile)
            return rec, im

    async with resource_prepare_scope():
        results = await asyncio.gather(*(render_one(rec, spec) for rec, spec in pairs))
    return [(rec, im) for rec, im in results if im is not None]


# ================================ 数据整理与分页切分 ================================ #

def _pick_best_bond_word(bwords_by_group: dict, gid: int, bond_rank: int) -> Tuple[int, str]:
    words = bwords_by_group.get(gid, [])
    custom = sorted([w for w in words if "_default_" not in (w.get("assetbundleName") or "")], key=lambda w: w["id"])
    default = [w for w in words if "_default_" in (w.get("assetbundleName") or "")]
    tier_idx = 3 if bond_rank >= 46 else (2 if bond_rank >= 26 else 1)
    picked = None
    for w in custom:
        if (w["id"] % 100) <= tier_idx:
            picked = w
    if picked is None:
        picked = custom[0] if custom else (default[0] if default else None)
    return (picked["id"], picked.get("name", "")) if picked else (0, "")


def collect_event_rank_honors(prof: dict, md: dict) -> Tuple[List[dict], Counter]:
    """从玩家抓包数据中提取全部活动排名称号（含常规活动、World Link 与国服心愿榜）。"""
    honors_md, groups_md, events_md = md["honors"], md["groups"], md["events"]
    event_meta, honor_to_event = md["event_meta"], md["honor_to_event"]
    group_to_event = md.get("group_to_event", {})
    records = []
    tier_counter: Counter = Counter()

    for row in prof.get("userHonors", []):
        hid = row["honorId"]
        h = honors_md.get(hid)
        if not h:
            continue
        g = groups_md.get(h["groupId"], {})
        if g.get("honorType") not in ("event", "sekai_echo"):
            continue
        lv = row.get("level", 1)
        lv_obj = next((x for x in h.get("levels", []) if x["level"] == lv), None)
        asset = (lv_obj or {}).get("assetbundleName") or h.get("assetbundleName") or ""
        rarity = (lv_obj or {}).get("honorRarity") or h.get("honorRarity") or "low"
        bg = g.get("backgroundAssetbundleName") or ""

        link = honor_to_event.get(hid)
        if link:
            eid = link["eventId"]
            ev = events_md[eid]
            em = event_meta[eid]
            tier_num = link["toRank"]
            if link["kind"] == "wl_chapter" and link["cid"]:
                turn = em["wl_turn"] or 1
                short = f"WL{turn} {_cap_first_nick(link['cid'])}"
                tag_kind = f"wl{min(turn, 3)}"
                wl_turn = turn
                is_finale = False
            else:
                short = em["short"]
                tag_kind = em["tag_kind"]
                wl_turn = em["wl_turn"]
                is_finale = em["is_finale"]
            display_title = ev["name"]
        else:
            m = re.search(r"(?:TOP|前|第)\s*(\d+)", h.get("name", ""), re.I)
            if not (m or "top" in asset.lower()):
                continue
            tier_num = int(m.group(1)) if m else 999999
            g_link = group_to_event.get(h["groupId"])
            if g_link and g_link["eventId"] in events_md:
                eid = g_link["eventId"]
                ev = events_md[eid]
                em = event_meta[eid]
                if g_link["kind"] == "wl_chapter" and g_link["cid"]:
                    turn = em["wl_turn"] or 1
                    short = f"WL{turn} {_cap_first_nick(g_link['cid'])}"
                    tag_kind = f"wl{min(turn, 3)}"
                    wl_turn = turn
                    is_finale = False
                else:
                    short = em["short"]
                    tag_kind = em["tag_kind"]
                    wl_turn = em["wl_turn"]
                    is_finale = em["is_finale"]
                display_title = ev["name"]
            elif "season_ranking" in bg:
                m_idx = re.search(r"season_ranking(\d+)", bg)
                idx = m_idx.group(1) if m_idx else "1"
                short = f"心愿榜{idx}期"
                tag_kind = "season"
                display_title = g.get("name") or h.get("name")
                eid, wl_turn, is_finale = None, None, False
            else:
                short = ""
                tag_kind = "ban"
                display_title = g.get("name") or h.get("name")
                eid, wl_turn, is_finale = None, None, False

        records.append({
            "honorId": hid,
            "level": lv,
            "tier": tier_num,
            "rarity": rarity,
            "name": h.get("name", ""),
            "display_title": display_title,
            "short": short,
            "tag_kind": tag_kind,
            "eventId": eid,
            "wl_turn": wl_turn,
            "is_finale": is_finale,
            "obtainedAt": row.get("obtainedAt") or 0,
        })
        if tier_num <= 100:
            tier_counter["T100"] += 1
        elif tier_num <= 500:
            tier_counter["T200-500"] += 1
        elif tier_num <= 1000:
            tier_counter["T1000"] += 1
        elif tier_num <= 5000:
            tier_counter["T1500-5000"] += 1
        elif tier_num <= 10000:
            tier_counter["T7000-10000"] += 1
        else:
            tier_counter["T20000+"] += 1

    records.sort(key=lambda r: (r["tier"], -r["obtainedAt"]))
    return records, tier_counter


def collect_bond_items(
    prof: dict,
    md: dict,
    *,
    filter_cid: Optional[int] = None,
    sort_by_time: bool = False,
) -> Tuple[List[dict], dict]:
    """提取已解锁羁绊称号，同组合仅保留当前最高阶。"""
    bhonors_md, units_md = md["bhonors"], md["units"]
    bwords_by_group = md["bwords_by_group"]
    ubonds = {x["bondsGroupId"]: x.get("rank", 0) for x in prof.get("userBonds", [])}

    by_pair = {}
    total_raw = len(prof.get("userBondsHonors", []))
    for row in prof.get("userBondsHonors", []):
        bh = bhonors_md.get(row["bondsHonorId"])
        if not bh:
            continue
        gid = bh["bondsGroupId"]
        c1 = units_md.get(bh["gameCharacterUnitId1"], {}).get("gameCharacterId", bh["gameCharacterUnitId1"])
        c2 = units_md.get(bh["gameCharacterUnitId2"], {}).get("gameCharacterId", bh["gameCharacterUnitId2"])
        if filter_cid is not None and filter_cid not in (c1, c2):
            continue
        key = (HONOR_RARITY_ORDER.get(bh["honorRarity"], 0), row.get("level", 1), row["bondsHonorId"])
        if gid not in by_pair or key > by_pair[gid][0]:
            by_pair[gid] = (key, row, bh, c1, c2)

    items = []
    rarity_counts: Counter = Counter()
    for gid, (_, row, bh, _c1, _c2) in by_pair.items():
        brank = ubonds.get(gid, 0)
        word_id, _ = _pick_best_bond_word(bwords_by_group, gid, brank)
        rarity = bh["honorRarity"]
        rarity_counts[rarity] += 1
        items.append({
            "gid": gid,
            "honorId": row["bondsHonorId"],
            "level": row.get("level", 1),
            "rarity": rarity,
            "pair_name": bh.get("name", ""),
            "bond_rank": brank,
            "word_id": word_id,
            "obtainedAt": row.get("obtainedAt") or 0,
        })

    max_item = max(
        items,
        key=lambda x: (x["bond_rank"], HONOR_RARITY_ORDER.get(x["rarity"], 0), x["level"], -x["gid"]),
    ) if items else None

    if sort_by_time:
        items.sort(key=lambda x: (-x["obtainedAt"], -x["bond_rank"], x["gid"]))
    else:
        items.sort(key=lambda x: (-x["bond_rank"], -HONOR_RARITY_ORDER.get(x["rarity"], 0), -x["level"], x["gid"]))

    return items, {
        "total_raw": total_raw,
        "unique_pairs": len(items),
        "rarity_counts": rarity_counts,
        "max_item": max_item,
    }


def collect_categorized_honors(prof: dict, md: dict) -> dict:
    """整理角色、限定应援、成就与生日称号，按系列去重取当前最高阶。"""
    honors_md, groups_md = md["honors"], md["groups"]
    char_best: Dict[int, Tuple[tuple, dict]] = {}
    ach_best: Dict[int, Tuple[tuple, dict]] = {}
    support_best: Dict[int, Tuple[tuple, dict]] = {}
    birthdays: List[dict] = []

    for row in prof.get("userHonors", []):
        hid = row["honorId"]
        h = honors_md.get(hid)
        if not h:
            continue
        gid = h["groupId"]
        g = groups_md.get(gid, {})
        gt = g.get("honorType")
        gname = g.get("name", "")

        is_bday_memorial = (
            gt == "event"
            and not g.get("backgroundAssetbundleName")
            and _is_birthday_group_name(gname)
        )
        if gt not in ("character", "achievement", "birthday", "limitevent", "limitevent_v2") and not is_bday_memorial:
            continue

        lv = row.get("level", 1)
        lv_obj = next((x for x in h.get("levels", []) if x["level"] == lv), None)
        rarity = (lv_obj or {}).get("honorRarity") or h.get("honorRarity") or "low"
        desc = (lv_obj or {}).get("description") or ""
        rec = {
            "honorId": hid,
            "groupId": gid,
            "honorType": "birthday" if is_bday_memorial else gt,
            "level": lv,
            "rarity": rarity,
            "name": h.get("name", ""),
            "group_name": gname,
            "desc": desc,
            "obtainedAt": row.get("obtainedAt") or 0,
        }
        key = (HONOR_RARITY_ORDER.get(rarity, 0), lv, rec["obtainedAt"])
        if gt == "character":
            if gid not in char_best or key > char_best[gid][0]:
                char_best[gid] = (key, rec)
        elif gt == "achievement":
            if gid not in ach_best or key > ach_best[gid][0]:
                ach_best[gid] = (key, rec)
        elif gt in ("limitevent", "limitevent_v2"):
            rec["display_name"] = _extract_festival_short_label(desc) if gt == "limitevent" else rec["name"]
            if gid not in support_best or key > support_best[gid][0]:
                support_best[gid] = (key, rec)
        elif gt == "birthday" or is_bday_memorial:
            birthdays.append(rec)

    characters = sorted(
        [v[1] for v in char_best.values()],
        key=lambda r: (-HONOR_RARITY_ORDER.get(r["rarity"], 0), -r["level"], -r["obtainedAt"]),
    )
    supports = sorted(
        [v[1] for v in support_best.values()],
        key=lambda r: (0 if r["honorType"] == "limitevent_v2" else 1, -HONOR_RARITY_ORDER.get(r["rarity"], 0), -r["level"], -r["obtainedAt"]),
    )
    achievements = [v[1] for v in ach_best.values()]
    birthdays.sort(key=lambda r: (-r["obtainedAt"], -HONOR_RARITY_ORDER.get(r["rarity"], 0), -r["level"]))

    ach_growth, ach_skill, ach_multi = [], [], []
    for a in achievements:
        if a["honorId"] in HONOR_FCAP_IDS:
            ach_skill.append(a)
        elif any(kw in (a["desc"] + a["group_name"] + a["name"]) for kw in HONOR_MULTI_EVENT_ACH_KEYWORDS):
            ach_multi.append(a)
        else:
            ach_growth.append(a)

    for lst in (ach_growth, ach_skill, ach_multi):
        lst.sort(key=lambda r: (-HONOR_RARITY_ORDER.get(r["rarity"], 0), -r["level"], -r["obtainedAt"]))

    recent_pool = [r for r in (birthdays + supports + ach_growth + ach_multi + characters) if r["obtainedAt"] > 0]
    recent_pool.sort(key=lambda r: -r["obtainedAt"])

    return {
        "character": characters,
        "support": supports,
        "achievement_all": achievements,
        "ach_growth": ach_growth,
        "ach_skill": ach_skill,
        "ach_multi": ach_multi,
        "birthday": birthdays,
        "recent": recent_pool,
    }


def _chunk_list(items: list, chunk_size: int) -> List[list]:
    if not items:
        return []
    return [items[i:i + chunk_size] for i in range(0, len(items), chunk_size)]


# ================================ 个人视图渲染 ================================ #

async def _prepare_profile_card_avatar(
    ctx: SekaiHandlerContext,
    prof: Optional[dict],
) -> Optional[PlayerAvatarInfo]:
    """在画布外并发预热资料卡所需的队长头像与装备头像框缓存，禁止创建任何绘图组件。"""
    if (
        not isinstance(prof, dict)
        or not prof.get("userGamedata")
        or not prof.get("userDecks")
        or not prof.get("userCards")
    ):
        return None
    uid = (prof.get("userGamedata") or {}).get("userId")
    frame_coro = None
    if uid is not None and not get_selected_custom_avatar_frame(ctx.region, uid):
        frames = get_player_frames(ctx, uid, prof)
        equipped = find_by(frames, "playerFrameAttachStatus", "first")
        if equipped and equipped.get("playerFrameId"):
            frame_coro = get_player_frame_image(ctx, equipped["playerFrameId"], 85)

    tasks = [get_player_avatar_info_by_detailed_profile(ctx, prof)]
    if frame_coro is not None:
        tasks.append(frame_coro)
    results = await asyncio.gather(*tasks, return_exceptions=True)
    avatar_res = results[0]
    if isinstance(avatar_res, BaseException):
        # 异常交由画布内的 get_detailed_profile_card 按原有路径统一报错。
        return None
    return avatar_res


async def compose_honor_overview_image(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    md: dict,
) -> Image.Image:
    """渲染个人称号总览图（汇总瓦片与各分类代表条目）。"""
    ev_records, _ = collect_event_rank_honors(prof, md)
    bond_items, bond_meta = collect_bond_items(prof, md)
    cats = collect_categorized_honors(prof, md)

    total_all = len(prof.get("userHonors", [])) + bond_meta["total_raw"]
    if total_all == 0:
        raise ReplyException("当前账号暂未查到已获得的称号记录，发送“/称号样式 活动简称 / 角色名 / 团体名”可查看公开样式")

    top_ev = ev_records[:6]
    top_bonds = bond_items[:6]
    top_char = cats["character"][:3]
    top_recent = cats["recent"][:3]

    specs: List[Tuple[Tuple[str, dict], dict]] = []
    for r in top_ev:
        specs.append((("ev", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"}))
    for r in top_bonds:
        specs.append((
            ("bond", r),
            {
                "honorId": r["honorId"],
                "honorLevel": r["level"],
                "profileHonorType": "bonds",
                "bondsHonorWordId": r["word_id"],
            },
        ))
    for r in top_char:
        specs.append((("char", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"}))
    for r in top_recent:
        specs.append((("recent", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"}))

    rendered_all, avatar_info = await asyncio.gather(
        _batch_compose_honors(ctx, specs, is_main=True, profile=prof),
        _prepare_profile_card_avatar(ctx, prof),
    )
    ev_rendered = [(r, im) for (tag, r), im in rendered_all if tag == "ev"]
    bond_rendered = [(r, im) for (tag, r), im in rendered_all if tag == "bond"]
    char_rendered = [(r, im) for (tag, r), im in rendered_all if tag == "char"]
    recent_rendered = [(r, im) for (tag, r), im in rendered_all if tag == "recent"]

    stat_items = [
        ("活动排名", f"{len(ev_records)} 枚", HONOR_ACCENT_GOLD if ev_records else HONOR_INK_ZERO),
        ("羁绊称号", f"{bond_meta['unique_pairs']} 组", HONOR_ACCENT_PURPLE if bond_meta["unique_pairs"] else HONOR_INK_ZERO),
        ("角色称号", f"{len(cats['character'])} 枚", HONOR_ACCENT_BLUE if cats["character"] else HONOR_INK_ZERO),
        ("成就称号", f"{len(cats['achievement_all'])} 项", HONOR_INK_PRIMARY if cats["achievement_all"] else HONOR_INK_ZERO),
        ("生日称号", f"{len(cats['birthday'])} 枚", HONOR_ACCENT_TEAL if cats["birthday"] else HONOR_INK_ZERO),
    ]
    recent_type_tag = {
        "birthday": ("生日", "season"),
        "achievement": ("成就", "mixed"),
        "character": ("角色", "wl1"),
        "limitevent": ("限定", "wl_finale"),
        "limitevent_v2": ("应援", "wl2"),
    }

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(16).set_content_align("lt").set_item_align("lt"):
            await get_detailed_profile_card(ctx, prof, pmsg, avatar_info=avatar_info)

            with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header("称号总览", f"累计已获得 {total_all} 枚称号（含纪念与进阶）")
                    _draw_stat_tiles(stat_items)

                if ev_rendered:
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header("活动排名称号", f"共 {len(ev_records)} 枚  发送“/活动称号”查看全部")
                        with VSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_ROW_GAP).set_item_align("l"):
                            for rs in range(0, len(ev_rendered), HONOR_MAIN_COLS):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                                    for rec, img in ev_rendered[rs:rs + HONOR_MAIN_COLS]:
                                        _draw_event_cell_main(rec, img)

                if bond_rendered:
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header("羁绊称号", f"共 {bond_meta['unique_pairs']} 组  发送“/羁绊称号”查看全部")
                        with VSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_ROW_GAP).set_item_align("l"):
                            for rs in range(0, len(bond_rendered), HONOR_MAIN_COLS):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                                    for rec, img in bond_rendered[rs:rs + HONOR_MAIN_COLS]:
                                        _draw_bond_cell_main(rec, img)

                if char_rendered:
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header("角色称号", f"共 {len(cats['character'])} 枚  发送“/角色称号”查看全部")
                        with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                            for rec, img in char_rendered:
                                _draw_simple_cell_main(rec, img)

                if recent_rendered:
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header("近期获得", "发送“/成就称号”“/生日称号”查看对应完整分类")
                        with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                            for rec, img in recent_rendered:
                                t_label, t_kind = recent_type_tag.get(rec["honorType"], ("", "ban"))
                                _draw_simple_cell_main(rec, img, tag_text=t_label, tag_kind=t_kind)

                _draw_footer_panel("发送“/称号样式 活动简称 / 角色名 / 团体名”查询公开称号样式，发送“/称号 help”查看完整用法")

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


async def _render_event_honors_single_canvas(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    page_items: List[dict],
    *,
    is_main: bool,
    show_header: bool,
    sec1_title: str,
    sec1_right: str,
    stat_items: List[Tuple[str, str, Tuple[int, int, int, int]]],
    sec2_title: str,
    sec2_right: str,
    footer_txt: Optional[str],
    compact_row_gap: bool = False,
) -> Image.Image:
    pairs = [
        (r, {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"})
        for r in page_items
    ]
    if show_header:
        rendered, avatar_info = await asyncio.gather(
            _batch_compose_honors(ctx, pairs, is_main=is_main, profile=prof),
            _prepare_profile_card_avatar(ctx, prof),
        )
    else:
        rendered = await _batch_compose_honors(ctx, pairs, is_main=is_main, profile=prof)
        avatar_info = None
    cols = HONOR_MAIN_COLS if is_main else HONOR_SUB_COLS
    col_gap = HONOR_MAIN_GAP if is_main else HONOR_SUB_GAP
    row_gap = 14 if compact_row_gap else (HONOR_MAIN_ROW_GAP if is_main else HONOR_SUB_ROW_GAP)

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(16).set_content_align("lt").set_item_align("lt"):
            if show_header:
                await get_detailed_profile_card(ctx, prof, pmsg, avatar_info=avatar_info)

            with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                if show_header:
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header(sec1_title, sec1_right)
                        _draw_stat_tiles(stat_items)

                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header(sec2_title, sec2_right)
                    with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                        for rs in range(0, len(rendered), cols):
                            with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                for rec, img in rendered[rs:rs + cols]:
                                    if is_main:
                                        _draw_event_cell_main(rec, img)
                                    else:
                                        _draw_event_cell_sub(rec, img)

                if footer_txt:
                    _draw_footer_panel(footer_txt)

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


async def compose_event_honors_images(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    md: dict,
    *,
    is_main: bool = True,
    wl_only: bool = False,
    wl_turn: Optional[int] = None,
    finale_only: bool = False,
    show_all: bool = False,
    sort_by_time: bool = False,
    page: int = 1,
) -> Tuple[List[Image.Image], Optional[str]]:
    """渲染个人活动排名称号图片列表。

    普通模式返回单张分页图；“全部”模式在数量超过单图安全上限时自动拆分为多页，
    由调用方以合并转发发送。
    """
    records, tier_counter = collect_event_rank_honors(prof, md)
    all_uh_cnt = len(prof.get("userHonors", []))

    if sort_by_time:
        records = sorted(records, key=lambda r: (-r["obtainedAt"], r["tier"]))
    sort_desc = "按获得时间排序" if sort_by_time else "按排名档位排序"

    if wl_only or wl_turn is not None or finale_only:
        wl_recs = [r for r in records if r["wl_turn"] is not None]
        if finale_only:
            filtered = [r for r in wl_recs if r["is_finale"] and (wl_turn is None or r["wl_turn"] == wl_turn)]
        elif wl_turn is not None:
            filtered = [r for r in wl_recs if r["wl_turn"] == wl_turn]
        else:
            filtered = wl_recs

        if not filtered:
            raise ReplyException("当前账号暂未查到符合条件的 World Link 排名称号，可发送“/称号样式 wl2 角色名”查看公开样式")

        wl1_cnt = sum(1 for r in wl_recs if r["wl_turn"] == 1)
        wl2_cnt = sum(1 for r in wl_recs if r["wl_turn"] == 2 and not r["is_finale"])
        wl2_fin_cnt = sum(1 for r in wl_recs if r["wl_turn"] == 2 and r["is_finale"])
        wl3_cnt = sum(1 for r in wl_recs if (r["wl_turn"] or 0) >= 3)
        sec1_title = "World Link 活动排名称号"
        sec1_right = f"WL 称号共 {len(wl_recs)} 枚  终章自 WL2 起开放"
        stat_items = [
            ("WL2 终章", f"{wl2_fin_cnt} 枚", HONOR_ACCENT_GOLD if wl2_fin_cnt else HONOR_INK_ZERO),
            ("WL2 章节与综合", f"{wl2_cnt} 枚", HONOR_ACCENT_PURPLE if wl2_cnt else HONOR_INK_ZERO),
            ("WL1 章节与综合", f"{wl1_cnt} 枚", HONOR_ACCENT_BLUE if wl1_cnt else HONOR_INK_ZERO),
            ("WL3 及以后", f"{wl3_cnt} 枚", HONOR_ACCENT_TEAL if wl3_cnt else HONOR_INK_ZERO),
        ]
        if finale_only:
            base_sec2 = f"WL{wl_turn} 终章排名称号" if wl_turn else "World Link 终章排名称号"
        elif wl_turn is not None:
            base_sec2 = f"WL{wl_turn} 活动排名称号"
        else:
            base_sec2 = "已获得 World Link 排名称号"
        if not is_main:
            base_sec2 += "（小款式）"
        footer_txt = "发送“/称号样式 活动简称”查看对应活动全档位，发送“/活动称号 help”查看全部筛选参数"
        target_records = filtered
    else:
        if not records:
            raise ReplyException("当前账号暂未查到活动排名称号，可发送“/称号样式 活动简称”查看公开样式")

        top10k_records = [r for r in records if r["tier"] <= 10000]
        sec1_title = "活动排名称号"
        stat_items = [
            ("TOP 100", f"{tier_counter['T100']} 枚", HONOR_ACCENT_GOLD if tier_counter["T100"] else HONOR_INK_ZERO),
            ("TOP 200–500", f"{tier_counter['T200-500']} 枚", HONOR_ACCENT_PURPLE if tier_counter["T200-500"] else HONOR_INK_ZERO),
            ("TOP 1000", f"{tier_counter['T1000']} 枚", HONOR_ACCENT_BLUE if tier_counter["T1000"] else HONOR_INK_ZERO),
            ("TOP 1500–5000", f"{tier_counter['T1500-5000']} 枚", HONOR_ACCENT_TEAL if tier_counter["T1500-5000"] else HONOR_INK_ZERO),
            ("TOP 7000–10000", f"{tier_counter['T7000-10000']} 枚", HONOR_INK_PRIMARY if tier_counter["T7000-10000"] else HONOR_INK_ZERO),
            ("其余档位", f"{tier_counter['T20000+']} 枚", HONOR_INK_MUTED if tier_counter["T20000+"] else HONOR_INK_ZERO),
        ]
        if show_all:
            sec1_right = f"全部排名称号 {len(records)} 枚  累计持有 {all_uh_cnt} 枚"
            base_sec2 = "全部活动排名称号" if is_main else "全部活动排名称号（小款式）"
            footer_txt = "发送“/称号样式 活动简称”查看对应活动全档位"
            target_records = records
        else:
            # 账号仅持有前 10000 之外的排名称号时，回退展示全部排名称号以免返回空页。
            target_records = top10k_records if top10k_records else records
            sec1_right = f"排名称号 {len(records)} 枚  前 10000 共 {len(top10k_records)} 枚  累计持有 {all_uh_cnt} 枚"
            if top10k_records:
                base_sec2 = "前 10000 活动排名称号" if is_main else "前 10000 活动排名称号（小款式）"
            else:
                base_sec2 = "全部活动排名称号" if is_main else "全部活动排名称号（小款式）"
            footer_txt = (
                "发送“/活动称号 全部”查看全部排名称号，发送“/称号样式 活动简称”查看对应活动全档位"
                if is_main
                else "发送“/活动称号”切回大款式，发送“/称号样式 活动简称”查看对应活动全档位"
            )

    if show_all:
        chunk_limit = HONOR_ALL_PAGE_LIMIT_MAIN if is_main else HONOR_ALL_PAGE_LIMIT_SUB
        chunks = _chunk_list(target_records, chunk_limit)
        total_pages = len(chunks)
        images: List[Image.Image] = []
        # 逐页渲染保持内存峰值可控，避免同时持有多张超长 RGBA 画布。
        for idx, chunk in enumerate(chunks, 1):
            is_first = idx == 1
            is_last = idx == total_pages
            sec2_title = base_sec2 if is_first else f"{base_sec2}（续 第 {idx} / {total_pages} 页）"
            sec2_right = (
                f"共 {len(target_records)} 枚  {sort_desc}"
                if total_pages == 1
                else f"第 {idx} / {total_pages} 页  本页 {len(chunk)} 枚  共 {len(target_records)} 枚"
            )
            img = await _render_event_honors_single_canvas(
                ctx,
                prof,
                pmsg,
                chunk,
                is_main=is_main,
                show_header=is_first,
                sec1_title=sec1_title,
                sec1_right=sec1_right,
                stat_items=stat_items,
                sec2_title=sec2_title,
                sec2_right=sec2_right,
                footer_txt=footer_txt if is_last else None,
                compact_row_gap=True,
            )
            images.append(img)
        fold_summary = (
            f"共持有 {len(target_records)} 枚活动排名称号，已按每页 {chunk_limit} 枚拆分为 {total_pages} 页合并发送"
            if total_pages > 1
            else None
        )
        return images, fold_summary

    page_limit = HONOR_DEFAULT_PAGE_SIZE_MAIN if is_main else HONOR_DEFAULT_PAGE_SIZE_SUB
    total_pages = max(1, math.ceil(len(target_records) / page_limit))
    if page < 1 or page > total_pages:
        raise ReplyException(f"页码超出范围，当前共 {total_pages} 页")
    start = (page - 1) * page_limit
    page_items = target_records[start:start + page_limit]
    sec2_right = (
        f"共 {len(target_records)} 枚  {sort_desc}"
        if total_pages == 1
        else f"{sort_desc}  第 {page} / {total_pages} 页"
    )
    img = await _render_event_honors_single_canvas(
        ctx,
        prof,
        pmsg,
        page_items,
        is_main=is_main,
        show_header=True,
        sec1_title=sec1_title,
        sec1_right=sec1_right,
        stat_items=stat_items,
        sec2_title=base_sec2,
        sec2_right=sec2_right,
        footer_txt=footer_txt,
        compact_row_gap=False,
    )
    return [img], None


async def compose_bonds_honors_images(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    md: dict,
    *,
    filter_cid: Optional[int] = None,
    is_main: bool = True,
    show_all: bool = False,
    sort_by_time: bool = False,
    page: int = 1,
) -> Tuple[List[Image.Image], Optional[str]]:
    """渲染个人羁绊称号图片列表，“全部”超上限时自动分页合并转发。"""
    items, meta = collect_bond_items(prof, md, filter_cid=filter_cid, sort_by_time=sort_by_time)
    if not items:
        if filter_cid is not None:
            cname = md["characters"].get(filter_cid, "该角色")
            raise ReplyException(f"当前账号暂未解锁与 {cname} 相关的羁绊称号")
        raise ReplyException("当前账号暂未解锁羁绊称号，可发送“/称号样式 角色1 角色2”查看公开样式")

    rc = meta["rarity_counts"]
    high_cnt = rc["high"] + rc["highest"]
    top_item = meta["max_item"]
    top_desc = f"{top_item['pair_name']} Lv.{top_item['bond_rank']}" if top_item else "—"

    filter_name = md["characters"].get(filter_cid) if filter_cid else None
    filter_icon = get_chara_icon_by_chara_id(filter_cid).convert("RGBA") if filter_cid else None
    sec1_title = f"{filter_name} 羁绊称号" if filter_name else "羁绊称号"
    sec1_right = (
        f"已解锁 {meta['unique_pairs']} 组  同组合仅展示当前最高阶"
        if filter_name
        else f"已解锁 {meta['unique_pairs']} 组"
    )
    stat_items = [
        ("花牌（80 级以上）", f"{high_cnt} 组", HONOR_ACCENT_GOLD if high_cnt else HONOR_INK_ZERO),
        ("羽牌（30–75 级）", f"{rc['middle']} 组", HONOR_ACCENT_BLUE if rc["middle"] else HONOR_INK_ZERO),
        ("普通（5–25 级）", f"{rc['low']} 组", HONOR_ACCENT_BRONZE if rc["low"] else HONOR_INK_ZERO),
        ("最高羁绊组合", top_desc, HONOR_ACCENT_PURPLE),
    ]

    sort_desc = "按获得时间降序" if sort_by_time else "按羁绊等级降序"
    base_sec2 = (
        f"{filter_name} 相关羁绊称号"
        if filter_name
        else ("已解锁羁绊称号" if is_main else "已解锁羁绊称号（小款式）")
    )
    footer_txt = (
        "发送“/羁绊称号”查看全角色列表，发送“/称号样式 角色1 角色2”查看组合全部文案与样式"
        if filter_cid
        else (
            "发送“/羁绊称号 角色名”按角色筛选，发送“/称号样式 角色1 角色2”查看组合全部文案与样式"
            if is_main
            else "发送“/羁绊称号”切回大款式，发送“/称号样式 角色1 角色2”查看组合全部文案与样式"
        )
    )

    cols = HONOR_MAIN_COLS if is_main else HONOR_SUB_COLS
    col_gap = HONOR_MAIN_GAP if is_main else HONOR_SUB_GAP
    row_gap = 14 if show_all else (HONOR_MAIN_ROW_GAP if is_main else HONOR_SUB_ROW_GAP)

    async def render_page(chunk: List[dict], idx: int, total_pages: int, compact_mode: bool) -> Image.Image:
        pairs = [
            (
                rec,
                {
                    "honorId": rec["honorId"],
                    "honorLevel": rec["level"],
                    "profileHonorType": "bonds",
                    "bondsHonorWordId": rec["word_id"],
                },
            )
            for rec in chunk
        ]
        is_first = (idx == 1) or (not compact_mode)
        is_last = (idx == total_pages) or (not compact_mode)
        if is_first:
            rendered, avatar_info = await asyncio.gather(
                _batch_compose_honors(ctx, pairs, is_main=is_main, profile=prof),
                _prepare_profile_card_avatar(ctx, prof),
            )
        else:
            rendered = await _batch_compose_honors(ctx, pairs, is_main=is_main, profile=prof)
            avatar_info = None
        sec2_title = base_sec2 if is_first else f"{base_sec2}（续 第 {idx} / {total_pages} 页）"
        sec2_right = (
            f"共 {len(items)} 组  {sort_desc}"
            if total_pages == 1
            else f"{sort_desc}  第 {idx} / {total_pages} 页"
        )
        with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
            with VSplit().set_sep(16).set_content_align("lt").set_item_align("lt"):
                if is_first:
                    await get_detailed_profile_card(ctx, prof, pmsg, avatar_info=avatar_info)
                with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    if is_first:
                        with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align("l"):
                            _draw_section_header(sec1_title, sec1_right, left_icon=filter_icon)
                            _draw_stat_tiles(stat_items)

                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header(sec2_title, sec2_right)
                        with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                            for rs in range(0, len(rendered), cols):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                    for rec, img in rendered[rs:rs + cols]:
                                        if is_main:
                                            _draw_bond_cell_main(rec, img)
                                        else:
                                            _draw_bond_cell_sub(rec, img)

                    if is_last:
                        _draw_footer_panel(footer_txt)

        add_watermark(canvas, get_redesigned_watermark())
        return await canvas.get_img()

    if show_all:
        chunk_limit = HONOR_ALL_PAGE_LIMIT_MAIN if is_main else HONOR_ALL_PAGE_LIMIT_SUB
        chunks = _chunk_list(items, chunk_limit)
        total_pages = len(chunks)
        images = [await render_page(ch, i, total_pages, True) for i, ch in enumerate(chunks, 1)]
        fold_summary = (
            f"共解锁 {len(items)} 组羁绊称号，已按每页 {chunk_limit} 组拆分为 {total_pages} 页合并发送"
            if total_pages > 1
            else None
        )
        return images, fold_summary

    page_limit = HONOR_DEFAULT_PAGE_SIZE_MAIN if is_main else HONOR_DEFAULT_PAGE_SIZE_SUB
    total_pages = max(1, math.ceil(len(items) / page_limit))
    if page < 1 or page > total_pages:
        raise ReplyException(f"页码超出范围，当前共 {total_pages} 页")
    start = (page - 1) * page_limit
    img = await render_page(items[start:start + page_limit], page, total_pages, False)
    return [img], None


async def compose_character_honors_image(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    md: dict,
    *,
    is_main: bool = True,
) -> Image.Image:
    """渲染个人角色粉丝称号与限定应援称号。"""
    cats = collect_categorized_honors(prof, md)
    items = cats["character"]
    supports = cats["support"]
    if not items and not supports:
        raise ReplyException("当前账号暂未解锁角色称号，可发送“/称号样式 角色名”查看公开样式")

    rc = Counter(r["rarity"] for r in items)
    specs = [
        (("char", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"})
        for r in items
    ] + [
        (("support", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"})
        for r in supports
    ]
    rendered_all, avatar_info = await asyncio.gather(
        _batch_compose_honors(ctx, specs, is_main=is_main, profile=prof),
        _prepare_profile_card_avatar(ctx, prof),
    )
    rendered = [(r, im) for (tag, r), im in rendered_all if tag == "char"]
    rendered_supports = [(r, im) for (tag, r), im in rendered_all if tag == "support"]

    stat_items = [
        ("星牌", f"{rc['highest']} 枚", HONOR_ACCENT_GOLD if rc["highest"] else HONOR_INK_ZERO),
        ("花牌", f"{rc['high']} 枚", HONOR_ACCENT_PURPLE if rc["high"] else HONOR_INK_ZERO),
        ("羽牌", f"{rc['middle']} 枚", HONOR_ACCENT_BLUE if rc["middle"] else HONOR_INK_ZERO),
        ("普通", f"{rc['low']} 枚", HONOR_ACCENT_BRONZE if rc["low"] else HONOR_INK_ZERO),
    ]
    if supports:
        stat_items.append(("限定应援", f"{len(supports)} 枚", HONOR_ACCENT_TEAL))

    cols = HONOR_MAIN_COLS if is_main else HONOR_SUB_COLS
    col_gap = HONOR_MAIN_GAP if is_main else HONOR_SUB_GAP
    row_gap = HONOR_MAIN_ROW_GAP if is_main else HONOR_SUB_ROW_GAP
    size_suffix = "" if is_main else "（小款式）"

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(16).set_content_align("lt").set_item_align("lt"):
            await get_detailed_profile_card(ctx, prof, pmsg, avatar_info=avatar_info)

            with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header(f"角色称号{size_suffix}", f"已解锁 {len(items)} / 26 名角色  每位仅展示当前最高阶")
                    _draw_stat_tiles(stat_items)

                if rendered:
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header("角色粉丝称号", "按稀有度与阶级降序")
                        with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                            for rs in range(0, len(rendered), cols):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                    for rec, img in rendered[rs:rs + cols]:
                                        if is_main:
                                            d_txt = _fmt_date(rec["obtainedAt"])
                                            with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
                                                ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)

                                                def left(r=rec):
                                                    _otext(r["name"], 14, True, HONOR_INK_PRIMARY)
                                                    _otext(f"{HONOR_RARITY_LABEL[r['rarity']]} {r['level']}阶", 13, False, HONOR_INK_MUTED)

                                                _draw_lr_caption(HONOR_MAIN_BADGE_W, left, right_text=d_txt, right_size=13, right_color=HONOR_INK_MUTED, row_h=22)
                                        else:
                                            with VSplit().set_w(HONOR_SUB_CELL_W).set_sep(5).set_item_align("c"):
                                                ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)
                                                with HSplit().set_size((HONOR_SUB_CELL_W, 18)).set_item_align("c").set_content_align("c"):
                                                    _otext(_truncate_by_px(rec["name"], HONOR_SUB_CELL_W, 13, True), 13, True, HONOR_INK_PRIMARY)
                                                with HSplit().set_size((HONOR_SUB_CELL_W, 16)).set_item_align("c").set_content_align("c"):
                                                    _otext(f"{HONOR_RARITY_LABEL[rec['rarity']]} {rec['level']}阶", 12, False, HONOR_INK_MUTED)

                if rendered_supports:
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header("限定应援称号", f"共 {len(rendered_supports)} 枚  同系列仅展示当前最高阶")
                        with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                            for rs in range(0, len(rendered_supports), cols):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                    for rec, img in rendered_supports[rs:rs + cols]:
                                        tag_l = "个人应援" if rec["honorType"] == "limitevent_v2" else "团体应援"
                                        tag_k = "wl2" if rec["honorType"] == "limitevent_v2" else "wl_finale"
                                        if is_main:
                                            _draw_simple_cell_main(rec, img, tag_text=tag_l, tag_kind=tag_k)
                                        else:
                                            _draw_simple_cell_sub(rec, img, tag_text=tag_l, tag_kind=tag_k)

                footer_txt = (
                    "发送“/称号样式 角色名”查看对应角色的粉丝、限定应援与历年生日称号样式"
                    if is_main
                    else "发送“/角色称号”切回大款式，发送“/称号样式 角色名”查看公开样式"
                )
                _draw_footer_panel(footer_txt)

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


async def compose_achievement_honors_images(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    md: dict,
    *,
    is_main: bool = True,
    show_all: bool = False,
) -> Tuple[List[Image.Image], Optional[str]]:
    """渲染个人成就称号（按综合与养成、演出技巧、多人与限定分组展示）。"""
    cats = collect_categorized_honors(prof, md)
    if not cats["achievement_all"]:
        raise ReplyException("当前账号暂未查到成就称号记录")

    stat_items = [
        ("综合与养成", f"{len(cats['ach_growth'])} 项", HONOR_ACCENT_BLUE if cats["ach_growth"] else HONOR_INK_ZERO),
        ("演出技巧", f"{len(cats['ach_skill'])} 项", HONOR_ACCENT_GOLD if cats["ach_skill"] else HONOR_INK_ZERO),
        ("多人与限定", f"{len(cats['ach_multi'])} 项", HONOR_ACCENT_TEAL if cats["ach_multi"] else HONOR_INK_ZERO),
        ("累计去重总计", f"{len(cats['achievement_all'])} 项", HONOR_INK_PRIMARY),
    ]
    cols = HONOR_MAIN_COLS if is_main else HONOR_SUB_COLS
    col_gap = HONOR_MAIN_GAP if is_main else HONOR_SUB_GAP
    row_gap = HONOR_MAIN_ROW_GAP if is_main else HONOR_SUB_ROW_GAP
    size_suffix = "" if is_main else "（小款式）"

    growth_list = cats["ach_growth"] if show_all else cats["ach_growth"][:12]
    skill_list = cats["ach_skill"]
    multi_list = cats["ach_multi"] if show_all else cats["ach_multi"][:9]

    render_prof = prof
    if skill_list and not prof.get("userMusicDifficultyClearCount"):
        uid = prof.get("_requested_uid") or (prof.get("userGamedata") or {}).get("userId")
        if uid:
            try:
                basic_prof = await get_basic_profile(ctx, str(uid), use_cache=True, use_remote_cache=True)
                if isinstance(basic_prof, dict) and basic_prof.get("userMusicDifficultyClearCount"):
                    render_prof = dict(prof)
                    render_prof["userMusicDifficultyClearCount"] = basic_prof["userMusicDifficultyClearCount"]
            except Exception as exc:
                logger.warning(f"补充成就称号 FC/AP 计数失败: {get_exc_desc(exc)}")

    specs = [
        (("growth", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"})
        for r in growth_list
    ] + [
        (("skill", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"})
        for r in skill_list
    ] + [
        (("multi", r), {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"})
        for r in multi_list
    ]

    rendered_all, avatar_info = await asyncio.gather(
        _batch_compose_honors(ctx, specs, is_main=is_main, profile=render_prof),
        _prepare_profile_card_avatar(ctx, prof),
    )
    r_growth = [(r, im) for (tag, r), im in rendered_all if tag == "growth"]
    r_skill = [(r, im) for (tag, r), im in rendered_all if tag == "skill"]
    r_multi = [(r, im) for (tag, r), im in rendered_all if tag == "multi"]

    sections = [
        ("综合与养成成就", r_growth, len(cats["ach_growth"])),
        ("演出技巧称号", r_skill, len(cats["ach_skill"])),
        ("多人与限定成就", r_multi, len(cats["ach_multi"])),
    ]
    footer_txt = (
        "发送“/称号 help”查看其他分类与参数"
        if show_all
        else "发送“/成就称号 全部”查看全部成就称号，发送“/称号 help”查看其他分类与参数"
    )

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(16).set_content_align("lt").set_item_align("lt"):
            await get_detailed_profile_card(ctx, prof, pmsg, avatar_info=avatar_info)

            with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header(f"成就称号{size_suffix}", f"同系列仅展示当前最高阶  共 {len(cats['achievement_all'])} 项")
                    _draw_stat_tiles(stat_items)

                for sec_title, rows, total in sections:
                    if not rows:
                        continue
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        right_str = f"共 {total} 项" if len(rows) == total else f"展示前 {len(rows)} / {total} 项"
                        _draw_section_header(sec_title, right_str)
                        with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                            for rs in range(0, len(rows), cols):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                    for rec, img in rows[rs:rs + cols]:
                                        if is_main:
                                            _draw_simple_cell_main(rec, img)
                                        else:
                                            _draw_simple_cell_sub(rec, img)

                _draw_footer_panel(footer_txt)

    add_watermark(canvas, get_redesigned_watermark())
    return [await canvas.get_img()], None


async def compose_birthday_honors_images(
    ctx: SekaiHandlerContext,
    prof: dict,
    pmsg: str,
    md: dict,
    *,
    is_main: bool = True,
) -> Tuple[List[Image.Image], Optional[str]]:
    """渲染个人已获得的生日称号，超上限时自动分页合并转发。"""
    cats = collect_categorized_honors(prof, md)
    items = cats["birthday"]
    if not items:
        raise ReplyException("当前账号暂未查到生日称号，可发送“/称号样式 角色名”查看历年生日称号样式")

    cols = HONOR_MAIN_COLS if is_main else HONOR_SUB_COLS
    col_gap = HONOR_MAIN_GAP if is_main else HONOR_SUB_GAP
    row_gap = HONOR_MAIN_ROW_GAP if is_main else HONOR_SUB_ROW_GAP
    size_suffix = "" if is_main else "（小款式）"
    chunk_limit = HONOR_ALL_PAGE_LIMIT_MAIN if is_main else HONOR_ALL_PAGE_LIMIT_SUB
    chunks = _chunk_list(items, chunk_limit)
    total_pages = len(chunks)

    images: List[Image.Image] = []
    for idx, chunk in enumerate(chunks, 1):
        pairs = [
            (r, {"honorId": r["honorId"], "honorLevel": r["level"], "profileHonorType": "normal"})
            for r in chunk
        ]
        is_first = idx == 1
        is_last = idx == total_pages
        if is_first:
            rendered, avatar_info = await asyncio.gather(
                _batch_compose_honors(ctx, pairs, is_main=is_main, profile=prof),
                _prepare_profile_card_avatar(ctx, prof),
            )
        else:
            rendered = await _batch_compose_honors(ctx, pairs, is_main=is_main, profile=prof)
            avatar_info = None
        sec_title = f"生日称号{size_suffix}" if is_first else f"生日称号{size_suffix}（续 第 {idx} / {total_pages} 页）"
        sec_right = (
            f"共 {len(items)} 枚  按获得时间降序"
            if total_pages == 1
            else f"第 {idx} / {total_pages} 页  本页 {len(chunk)} 枚  共 {len(items)} 枚"
        )
        with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
            with VSplit().set_sep(16).set_content_align("lt").set_item_align("lt"):
                if is_first:
                    await get_detailed_profile_card(ctx, prof, pmsg, avatar_info=avatar_info)

                with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                        _draw_section_header(sec_title, sec_right)
                        with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                            for rs in range(0, len(rendered), cols):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                    for rec, img in rendered[rs:rs + cols]:
                                        if is_main:
                                            _draw_simple_cell_main(rec, img)
                                        else:
                                            _draw_simple_cell_sub(rec, img)

                    if is_last:
                        _draw_footer_panel("发送“/生日浇水”查看当期生日活动进度，发送“/称号样式 角色名”查看历年生日称号样式")

        add_watermark(canvas, get_redesigned_watermark())
        images.append(await canvas.get_img())

    fold_summary = (
        f"共持有 {len(items)} 枚生日称号，已按每页 {chunk_limit} 枚拆分为 {total_pages} 页合并发送"
        if total_pages > 1
        else None
    )
    return images, fold_summary


# ================================ 公开称号样式图鉴渲染 ================================ #

async def compose_event_style_catalog_image(
    ctx: SekaiHandlerContext,
    md: dict,
    event_id: int,
    *,
    chapter_cid: Optional[int] = None,
    is_main: bool = True,
) -> Image.Image:
    """渲染指定活动（或 WL 角色章节）的全部排名档位与纪念称号样式。"""
    ev = md["events"].get(event_id)
    assert_and_reply(ev is not None, f"未找到活动 #{event_id}")
    em = md["event_meta"][event_id]
    honors_md = md["honors"]
    ev_rank_rboxes = md["ev_rank_rboxes"]
    wb_rank_rboxes = md["wb_rank_rboxes"]

    banner_img = None
    try:
        banner_img = await event_mod.get_event_banner_img(ctx, ev)
    except Exception:
        pass

    ranking_items: List[dict] = []
    extra_items: List[dict] = []
    seen_hids = set()
    is_cn_echo = False

    if chapter_cid is not None:
        ch_obj = next((w for w in md["wbs"] if w["eventId"] == event_id and w.get("gameCharacterId") == chapter_cid), None)
        start_ms = (ch_obj or {}).get("chapterStartAt") or ev["startAt"]
        end_ms = (ch_obj or {}).get("chapterEndAt") or ev["aggregateAt"]
        turn = em["wl_turn"] or 1
        short_label = f"WL{turn} {_cap_first_nick(chapter_cid)}"
        tag_kind = f"wl{min(turn, 3)}"
        chara_name = md["characters"].get(chapter_cid, "")
        ch_no = (ch_obj or {}).get("chapterNo")
        ch_prefix = f"第 {ch_no} 章节  " if ch_no else ""
        subtitle_txt = f"{ch_prefix}{chara_name}  {_fmt_date(start_ms)} 至 {_fmt_date(end_ms)}"
        chara_icon = get_chara_icon_by_chara_id(chapter_cid).convert("RGBA")

        rows = sorted(
            [r for r in md["wb_rr"] if r["eventId"] == event_id and r.get("gameCharacterId") == chapter_cid],
            key=lambda r: (r["fromRank"], r["toRank"]),
        )
        for row in rows:
            rb = wb_rank_rboxes.get(row["resourceBoxId"])
            if not rb:
                continue
            for d in rb.get("details", []):
                if d.get("resourceType") == "honor" and d["resourceId"] not in seen_hids:
                    h = honors_md.get(d["resourceId"])
                    if not h:
                        continue
                    seen_hids.add(d["resourceId"])
                    ranking_items.append({
                        "honorId": h["id"],
                        "level": d.get("resourceLevel", 1),
                        "name": h.get("name", ""),
                        "rarity": h.get("honorRarity") or "low",
                        "rank_desc": _format_rank_range(row["fromRank"], row["toRank"], compact=not is_main),
                    })
        footer_txt = f"发送“/称号样式 {event_id}”查看该活动综合榜全档位，或替换角色名切换其他章节"
    else:
        start_ms, end_ms = ev["startAt"], ev["aggregateAt"]
        short_label, tag_kind = em["short"], em["tag_kind"]
        subtitle_txt = f"活动 #{event_id}  {_fmt_date(start_ms)} 至 {_fmt_date(end_ms)}"
        chara_icon = None

        for rr in sorted(ev.get("eventRankingRewardRanges", []), key=lambda x: (x["fromRank"], x["toRank"])):
            for rew in rr.get("eventRankingRewards", []):
                rb = ev_rank_rboxes.get(rew["resourceBoxId"])
                if not rb:
                    continue
                for d in rb.get("details", []):
                    if d.get("resourceType") == "honor" and d["resourceId"] not in seen_hids:
                        h = honors_md.get(d["resourceId"])
                        if not h:
                            continue
                        seen_hids.add(d["resourceId"])
                        ranking_items.append({
                            "honorId": h["id"],
                            "level": d.get("resourceLevel", 1),
                            "name": h.get("name", ""),
                            "rarity": h.get("honorRarity") or "low",
                            "rank_desc": _format_rank_range(rr["fromRank"], rr["toRank"], compact=not is_main),
                        })

        if ranking_items:
            gid = honors_md[ranking_items[0]["honorId"]]["groupId"]
            is_cn_echo = ctx.region == "cn" and md["groups"].get(gid, {}).get("honorType") == "sekai_echo"
            for h in sorted([x for x in honors_md.values() if x["groupId"] == gid and x["id"] not in seen_hids], key=lambda x: x["id"]):
                nm = h.get("name", "")
                asset = h.get("assetbundleName") or ""
                # 国服部分活动在 honors 中保留了日服模板的 TOP70000/TOP100000 词条，但实际排名奖励表未发放，不计入样式档位。
                if re.fullmatch(r"TOP\s*\d+", nm.strip(), re.I) or asset.startswith("honor_top_"):
                    continue
                extra_items.append({
                    "honorId": h["id"],
                    "level": 1,
                    "name": nm,
                    "rarity": h.get("honorRarity") or "low",
                    "rank_desc": HONOR_RARITY_LABEL.get(h.get("honorRarity") or "low", "普通"),
                })

        footer_txt = (
            "发送“/称号样式 活动ID或简称”切换其他活动，也支持查询角色、团体与羁绊组合样式"
            if is_main
            else f"发送“/称号样式 {short_label.lower().replace(' ', '')}”切回大款式"
        )

    assert_and_reply(bool(ranking_items or extra_items), f"活动 #{event_id} 暂未查到可用的称号奖励配置")

    specs = [
        (("rank", rec), {"honorId": rec["honorId"], "honorLevel": rec["level"], "profileHonorType": "normal"})
        for rec in ranking_items
    ] + [
        (("extra", rec), {"honorId": rec["honorId"], "honorLevel": rec["level"], "profileHonorType": "normal"})
        for rec in extra_items
    ]
    rendered_all = await _batch_compose_honors(ctx, specs, is_main=is_main)
    ranking_rendered = [(rec, im) for (tag, rec), im in rendered_all if tag == "rank"]
    extra_rendered = [(rec, im) for (tag, rec), im in rendered_all if tag == "extra"]

    rc = Counter(r["rarity"] for r in ranking_items)
    cols = HONOR_MAIN_COLS if is_main else HONOR_SUB_COLS
    col_gap = HONOR_MAIN_GAP if is_main else HONOR_SUB_GAP
    row_gap = HONOR_MAIN_ROW_GAP if is_main else HONOR_SUB_ROW_GAP

    def draw_style_cell(rec: dict, img: Image.Image, is_extra: bool = False):
        same_label = rec["name"].replace(" ", "") == rec["rank_desc"].replace(" ", "")
        sub_txt = HONOR_RARITY_LABEL[rec["rarity"]] if (is_extra or same_label) else rec["rank_desc"]
        if is_main:
            with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
                ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)
                _draw_lr_caption(
                    HONOR_MAIN_BADGE_W,
                    lambda rn=rec["name"]: _otext(rn, 14, True, HONOR_INK_PRIMARY),
                    right_text=sub_txt,
                    right_size=13,
                    right_color=HONOR_INK_MUTED,
                    row_h=22,
                )
        else:
            with VSplit().set_w(HONOR_SUB_CELL_W).set_sep(5).set_item_align("c"):
                ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)
                with HSplit().set_size((HONOR_SUB_CELL_W, 18)).set_item_align("c").set_content_align("c"):
                    _otext(_truncate_by_px(rec["name"], HONOR_SUB_CELL_W, 13, True), 13, True, HONOR_INK_PRIMARY)
                with HSplit().set_size((HONOR_SUB_CELL_W, 16)).set_item_align("c").set_content_align("c"):
                    _otext(sub_txt, 12, False, HONOR_INK_MUTED)

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
            with HSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(18).set_item_align("c").set_content_align("l").set_bg(roundrect_bg()):
                if banner_img is not None:
                    ImageBox(banner_img, size=(230, 96), image_size_mode="fit", use_alphablend=True, shadow=True)
                with VSplit().set_sep(8).set_item_align("l"):
                    with HSplit().set_sep(10).set_item_align("c"):
                        if chara_icon is not None:
                            ImageBox(chara_icon, size=(30, 30), use_alphablend=True)
                        _draw_pill(short_label, tag_kind, font_size=14)
                        title_max_w = HONOR_INNER_W - (248 if banner_img is not None else 0) - (40 if chara_icon is not None else 0) - 120
                        _otext(_truncate_by_px(ev["name"], title_max_w, 24, True), 24, True, HONOR_INK_PRIMARY)
                    with HSplit().set_sep(8).set_item_align("c"):
                        _otext(subtitle_txt, 15, False, HONOR_INK_MUTED)
                        if is_cn_echo:
                            _draw_pill("国服未曾开启", "season", font_size=12)
                    parts = [
                        "大款式" if is_main else "小款式",
                        f"排名档位 {len(ranking_items)} 枚",
                        f"星牌 {rc['highest']}",
                        f"花牌 {rc['high']}",
                        f"羽牌 {rc['middle']}",
                        f"普通 {rc['low']}",
                    ]
                    if extra_items:
                        parts.append(f"纪念与特殊 {len(extra_items)} 枚")
                    _otext("  ".join(parts), 14, False, HONOR_INK_BODY)

            if ranking_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    if chapter_cid is not None:
                        sec_title = "章节排名称号样式" if is_main else "章节排名称号样式（小款式）"
                    elif is_cn_echo:
                        sec_title = "活动排名称号样式（国服未曾开启）" if is_main else "活动排名称号样式（小款式，国服未曾开启）"
                    else:
                        sec_title = "活动排名称号样式" if is_main else "活动排名称号样式（小款式）"
                    _draw_section_header(sec_title, f"共 {len(ranking_rendered)} 档  按名次从高到低排列")
                    with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                        for rs in range(0, len(ranking_rendered), cols):
                            with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                for rec, img in ranking_rendered[rs:rs + cols]:
                                    draw_style_cell(rec, img, is_extra=False)

            if extra_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header("活动纪念与特殊称号", f"共 {len(extra_rendered)} 枚")
                    with VSplit().set_w(HONOR_INNER_W).set_sep(row_gap).set_item_align("l"):
                        for rs in range(0, len(extra_rendered), cols):
                            with HSplit().set_w(HONOR_INNER_W).set_sep(col_gap).set_item_align("t").set_content_align("l"):
                                for rec, img in extra_rendered[rs:rs + cols]:
                                    draw_style_cell(rec, img, is_extra=True)

            _draw_footer_panel(footer_txt)

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


async def compose_bonds_style_catalog_image(
    ctx: SekaiHandlerContext,
    md: dict,
    cid1: int,
    cid2: int,
    *,
    is_main: bool = True,
) -> Image.Image:
    """渲染指定双角色羁绊组合的稀有度样式与可解锁文案。"""
    units_md = md["units"]
    pair_honors = []
    for bh in md["bhonors"].values():
        c1 = units_md.get(bh["gameCharacterUnitId1"], {}).get("gameCharacterId", bh["gameCharacterUnitId1"])
        c2 = units_md.get(bh["gameCharacterUnitId2"], {}).get("gameCharacterId", bh["gameCharacterUnitId2"])
        if {c1, c2} == {cid1, cid2}:
            pair_honors.append(bh)
    assert_and_reply(bool(pair_honors), f"未找到 {md['characters'].get(cid1, cid1)} 与 {md['characters'].get(cid2, cid2)} 的羁绊称号数据")

    pair_honors.sort(key=lambda b: HONOR_RARITY_ORDER.get(b["honorRarity"], 0))
    gid = pair_honors[0]["bondsGroupId"]

    words = md["bwords_by_group"].get(gid, [])
    default_words = sorted([w for w in words if "_default_" in (w.get("assetbundleName") or "")], key=lambda w: w["id"])
    custom_words = sorted([w for w in words if "_default_" not in (w.get("assetbundleName") or "")], key=lambda w: w["id"])
    showcase_word = custom_words[-1] if custom_words else (default_words[0] if default_words else {"id": 0, "name": ""})

    rarity_lv_fallback = {
        "low": ("普通", "Lv.5–25", 5),
        "middle": ("羽牌", "Lv.30–75", 5),
        "high": ("花牌", "Lv.80 以上", 5),
        "highest": ("星牌", "Lv.130 以上", 5),
    }
    tier_specs = []
    for idx, bh in enumerate(pair_honors):
        r_key = bh.get("honorRarity", "low")
        r_label, default_range, slv = rarity_lv_fallback.get(r_key, ("普通", "", 1))
        lv_range = _format_level_rank_range(
            bh.get("levels"),
            "Lv.",
            default_range,
            open_ended=(idx == len(pair_honors) - 1),
        )
        tier_specs.append((bh, r_label, lv_range, slv))

    word_base_bh = pair_honors[min(1, len(pair_honors) - 1)]
    word_specs = []
    word_unlock_desc = {1: "羁绊 Lv.5 解锁", 2: "羁绊 Lv.26 解锁", 3: "羁绊 Lv.46 解锁"}
    for idx, w in enumerate(custom_words, 1):
        nums = re.findall(r"\d+", str(w.get("description") or ""))
        unlock_txt = f"羁绊 Lv.{nums[-1]} 解锁" if nums else word_unlock_desc.get(idx, "专属文案")
        word_specs.append((w, unlock_txt, "normal"))
    for idx, w in enumerate(default_words):
        word_specs.append((w, "默认文案（正向）" if idx == 0 else "默认文案（反向）", "reverse" if idx == 1 else "normal"))

    specs: List[Tuple[Tuple[str, Any], dict]] = []
    for bh, r_label, lv_range, slv in tier_specs:
        specs.append((
            ("tier", (bh, r_label, lv_range)),
            {
                "honorId": bh["id"],
                "honorLevel": slv,
                "profileHonorType": "bonds",
                "bondsHonorWordId": showcase_word["id"],
            },
        ))
    if is_main:
        for w, unlock_desc, vt in word_specs:
            specs.append((
                ("word", (w, unlock_desc)),
                {
                    "honorId": word_base_bh["id"],
                    "honorLevel": 5,
                    "profileHonorType": "bonds",
                    "bondsHonorWordId": w["id"],
                    "bondsHonorViewType": vt,
                },
            ))
    else:
        # 小款式没有文案字样，额外展示反向站位样式。
        for bh, r_label, lv_range, slv in tier_specs:
            specs.append((
                ("tier_rev", (bh, r_label, lv_range)),
                {
                    "honorId": bh["id"],
                    "honorLevel": slv,
                    "profileHonorType": "bonds",
                    "bondsHonorWordId": showcase_word["id"],
                    "bondsHonorViewType": "reverse",
                },
            ))

    rendered_all = await _batch_compose_honors(ctx, specs, is_main=is_main)
    tier_rendered = [(meta, im) for (tag, meta), im in rendered_all if tag == "tier"]
    tier_rev_rendered = [(meta, im) for (tag, meta), im in rendered_all if tag == "tier_rev"]
    word_rendered = [(meta, im) for (tag, meta), im in rendered_all if tag == "word"]

    icon1 = get_chara_icon_by_chara_id(cid1).convert("RGBA")
    icon2 = get_chara_icon_by_chara_id(cid2).convert("RGBA")
    size_suffix = "" if is_main else "（小款式）"

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
            with HSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(14).set_item_align("c").set_content_align("l").set_bg(roundrect_bg()):
                with HSplit().set_sep(6).set_item_align("c"):
                    ImageBox(icon1, size=(52, 52), use_alphablend=True)
                    ImageBox(icon2, size=(52, 52), use_alphablend=True)
                with VSplit().set_sep(6).set_item_align("l"):
                    with HSplit().set_sep(10).set_item_align("c"):
                        _draw_pill("羁绊样式", "wl2", font_size=14)
                        _otext(f"{md['characters'][cid1]} 与 {md['characters'][cid2]}{size_suffix}", 24, True, HONOR_INK_PRIMARY)
                    if is_main:
                        _otext(f"共 {len(tier_specs)} 档稀有度样式  {len(custom_words)} 条专属文案  {len(default_words)} 条默认文案", 15, False, HONOR_INK_MUTED)
                    else:
                        _otext(f"小款式  共 {len(tier_specs)} 档稀有度样式  含正反向角色站位", 15, False, HONOR_INK_MUTED)

            with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                _draw_section_header("稀有度样式" if is_main else "正向站位样式", "按羁绊等级解锁进阶")
                if is_main:
                    if len(tier_rendered) == 4:
                        _draw_tier4_row([(im, r_label, lv_range) for (_bh, r_label, lv_range), im in tier_rendered])
                    else:
                        with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                            for (_bh, r_label, lv_range), img in tier_rendered:
                                with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
                                    ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)
                                    _draw_lr_caption(HONOR_MAIN_BADGE_W, lambda rl=r_label: _otext(rl, 14, True, HONOR_INK_PRIMARY), right_text=lv_range, right_size=13, right_color=HONOR_INK_MUTED, row_h=22)
                else:
                    _draw_sub4_row([(im, r_label, lv_range) for (_bh, r_label, lv_range), im in tier_rendered])

            if is_main and word_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header("可解锁羁绊文案", f"共 {len(word_rendered)} 条")
                    with VSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_ROW_GAP).set_item_align("l"):
                        for rs in range(0, len(word_rendered), HONOR_MAIN_COLS):
                            with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                                for (w, unlock_desc), img in word_rendered[rs:rs + HONOR_MAIN_COLS]:
                                    with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
                                        ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)
                                        _draw_lr_caption(HONOR_MAIN_BADGE_W, lambda wn=w["name"]: _otext(wn, 14, True, HONOR_INK_PRIMARY), right_text=unlock_desc, right_size=13, right_color=HONOR_INK_MUTED, row_h=22)

            if not is_main and tier_rev_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header("反向站位样式", "按羁绊等级解锁进阶")
                    _draw_sub4_row([(im, r_label, lv_range) for (_bh, r_label, lv_range), im in tier_rev_rendered])

            _draw_footer_panel("发送“/称号样式 角色1 角色2”切换其他组合，或发送“/羁绊称号 角色名”查看个人已解锁羁绊")

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


async def compose_character_style_catalog_image(
    ctx: SekaiHandlerContext,
    md: dict,
    cid: int,
    *,
    is_main: bool = True,
) -> Image.Image:
    """渲染指定角色的粉丝、限定应援与历年生日称号样式（大小款式彻底分离）。"""
    given = md["given_names"].get(cid, "")
    full_name = md["characters"].get(cid, f"角色 #{cid}")
    honors_md, groups_md = md["honors"], md["groups"]

    char_honors = sorted(
        [h for h in honors_md.values() if groups_md.get(h["groupId"], {}).get("honorType") == "character" and h["groupId"] == cid],
        key=lambda h: HONOR_RARITY_ORDER.get(h.get("honorRarity"), 0),
    )

    support_gids = []
    for sg in md.get("support_honor_groups", []):
        for row in sg.get("supportHonors", []):
            if row.get("characterId") == cid and row.get("honorGroupId") in groups_md:
                support_gids.append(row["honorGroupId"])
    support_series = []
    for gid in support_gids:
        g = groups_md[gid]
        ghs = sorted([h for h in honors_md.values() if h["groupId"] == gid], key=lambda h: HONOR_RARITY_ORDER.get(h.get("honorRarity"), 0))
        if ghs:
            support_series.append((g, ghs))

    bday_groups = []
    for gid, g in groups_md.items():
        nm = g.get("name") or ""
        if g.get("honorType") == "birthday" and ((given and given in nm) or (full_name and full_name in nm)):
            ghs = sorted([h for h in honors_md.values() if h["groupId"] == gid], key=lambda h: HONOR_RARITY_ORDER.get(h.get("honorRarity"), 0))
            if ghs:
                bday_groups.append((g, ghs))
    bday_groups.sort(key=lambda x: x[0]["id"])

    bday_memorials = []
    for gid, g in groups_md.items():
        nm = g.get("name") or ""
        if g.get("honorType") == "event" and _is_birthday_group_name(nm) and ((given and given in nm) or (full_name and full_name in nm)):
            for h in sorted([h for h in honors_md.values() if h["groupId"] == gid], key=lambda h: h["id"]):
                bday_memorials.append((g, h))
    bday_memorials.sort(key=lambda x: x[1]["id"])

    # 仅在当前区服角色星牌已扩展至 11 阶（CR 180）以上时查询新样式底图与字样表，避免未实装区服多余请求。
    has_cr180 = any(len(h.get("levels", [])) >= 11 for h in char_honors)
    style2_bg = None
    style2_word = None
    if has_cr180:
        bgs_wrapper = getattr(ctx.md, "honor_backgrounds", None)
        words_wrapper = getattr(ctx.md, "honor_words", None)
        bgs_list, words_list = await asyncio.gather(
            _safe_get_optional_md(bgs_wrapper) if bgs_wrapper is not None else _get_empty_optional_md(),
            _safe_get_optional_md(words_wrapper) if words_wrapper is not None else _get_empty_optional_md(),
        )
        c_bgs = sorted([r for r in bgs_list if r.get("honorGroupId") == cid and r.get("seq", 0) >= 2], key=lambda r: r.get("seq", 0))
        c_words = sorted([r for r in words_list if r.get("honorGroupId") == cid and r.get("seq", 0) >= 2], key=lambda r: r.get("seq", 0))
        if c_bgs and c_words:
            style2_bg = c_bgs[-1]
            style2_word = c_words[-1]

    specs: List[Tuple[Tuple[str, Any], dict]] = []
    for h in char_honors:
        specs.append((("char", h), {"honorId": h["id"], "honorLevel": min(5, len(h.get("levels", [])) or 1), "profileHonorType": "normal"}))
    if style2_bg is not None and style2_word is not None:
        for h in char_honors:
            lvs_cnt = len(h.get("levels", [])) or 1
            # 星牌以 11+ 阶（CR 180 以上）展示带金色勋章形态，其余三档展示 CR 180 解锁切换后的新立绘与字样。
            s2_lv = min(15, lvs_cnt) if lvs_cnt >= 11 else min(5, lvs_cnt)
            specs.append((
                ("char_s2", h),
                {
                    "honorId": h["id"],
                    "honorLevel": s2_lv,
                    "profileHonorType": "normal",
                    "honorBackgroundId": style2_bg["id"],
                    "honorWordId": style2_word["id"],
                },
            ))
    for idx, (_g, ghs) in enumerate(support_series):
        for h in ghs:
            specs.append((("support", (idx, h)), {"honorId": h["id"], "honorLevel": len(h.get("levels", [])) or 1, "profileHonorType": "normal"}))
    for idx, (_g, ghs) in enumerate(bday_groups):
        for h in ghs:
            specs.append((("bday", (idx, h)), {"honorId": h["id"], "honorLevel": len(h.get("levels", [])) or 1, "profileHonorType": "normal"}))
    for g, h in bday_memorials:
        specs.append((("mem", (g, h)), {"honorId": h["id"], "honorLevel": 1, "profileHonorType": "normal"}))

    rendered_all = await _batch_compose_honors(ctx, specs, is_main=is_main)

    char_rendered = [(h, im) for (tag, h), im in rendered_all if tag == "char"]
    char_s2_rendered = [(h, im) for (tag, h), im in rendered_all if tag == "char_s2"]
    support_map: Dict[int, List[Tuple[dict, Image.Image]]] = {}
    for (tag, payload), im in rendered_all:
        if tag == "support":
            idx, h = payload
            support_map.setdefault(idx, []).append((h, im))
    support_rendered = [(support_series[idx][0], support_map[idx]) for idx in sorted(support_map.keys())]

    bday_map: Dict[int, List[Tuple[dict, Image.Image]]] = {}
    for (tag, payload), im in rendered_all:
        if tag == "bday":
            idx, h = payload
            bday_map.setdefault(idx, []).append((h, im))
    bday_rendered = [(bday_groups[idx][0], bday_map[idx]) for idx in sorted(bday_map.keys())]

    mem_rendered = [(payload[0], payload[1], im) for (tag, payload), im in rendered_all if tag == "mem"]

    icon = get_chara_icon_by_chara_id(cid).convert("RGBA")
    cr_range_fallback = {"low": "CR 5–25", "middle": "CR 30–75", "high": "CR 80–125", "highest": "CR 130 以上"}
    unit_short = HONOR_UNIT_SHORT.get(CID_UNIT_MAP.get(cid), "对应团体")
    size_suffix = "" if is_main else "（小款式）"

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
            with HSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_item_align("c").set_content_align("l").set_bg(roundrect_bg()):
                ImageBox(icon, size=(56, 56), use_alphablend=True)
                with VSplit().set_sep(6).set_item_align("l"):
                    with HSplit().set_sep(10).set_item_align("c"):
                        _draw_pill("角色样式", "wl1", font_size=14)
                        _otext(f"{full_name} 称号样式{size_suffix}", 24, True, HONOR_INK_PRIMARY)
                    parts = [
                        "大款式" if is_main else "小款式",
                        f"粉丝称号 {len(char_honors)} 档（含 CR 180 新样式）" if char_s2_rendered else f"粉丝称号 {len(char_honors)} 档",
                    ]
                    if support_rendered:
                        parts.append(f"国服限定应援 {len(support_rendered)} 组")
                    if bday_rendered or mem_rendered:
                        parts.append(f"生日浇水 {len(bday_rendered)} 组 / 历年纪念 {len(mem_rendered)} 枚")
                    _otext("  ".join(parts), 15, False, HONOR_INK_MUTED)

            if char_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    sec_right = (
                        f"按角色等级解锁进阶  共 {len(char_rendered)} 档  CR 180 解锁新样式与勋章"
                        if char_s2_rendered
                        else f"按角色等级解锁进阶  共 {len(char_rendered)} 档"
                    )
                    _draw_section_header("角色粉丝称号", sec_right)
                    row_data = []
                    for h, im in char_rendered:
                        r_key = h.get("honorRarity", "low")
                        lvs = h.get("levels") or []
                        if char_s2_rendered and r_key == "highest" and len(lvs) >= 11:
                            cr_desc = _format_level_rank_range(lvs[:10], "CR ", "CR 130–175", open_ended=False)
                        else:
                            cr_desc = _format_level_rank_range(
                                lvs,
                                "CR ",
                                cr_range_fallback.get(r_key, ""),
                                open_ended=(r_key == "highest"),
                            )
                        row_data.append((im, HONOR_RARITY_LABEL[r_key], cr_desc))
                    if is_main:
                        _draw_tier4_row(row_data)
                    else:
                        _draw_sub4_row(row_data)

                    if char_s2_rendered:
                        s2_row_data = []
                        for h, im in char_s2_rendered:
                            r_key = h.get("honorRarity", "low")
                            lvs = h.get("levels") or []
                            if r_key == "highest" and len(lvs) >= 11:
                                s2_desc = _format_level_rank_range(lvs[10:], "CR ", "CR 180 以上", open_ended=True)
                            else:
                                s2_desc = "CR 180 可切换"
                            s2_row_data.append((im, f"{HONOR_RARITY_LABEL[r_key]}（推し）", s2_desc))
                        if is_main:
                            _draw_tier4_row(s2_row_data)
                        else:
                            _draw_sub4_row(s2_row_data)

            for g, pairs in support_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header(g["name"], f"国服限定应援活动  共 {len(pairs)} 档")
                    row_data = []
                    for h, im in pairs:
                        r = h.get("honorRarity", "low")
                        lvs = len(h.get("levels", [])) or 1
                        desc = f"共 {lvs} 阶" if lvs > 1 else ("最高档" if r == "highest" else "单阶")
                        row_data.append((im, HONOR_RARITY_LABEL[r], desc))
                    if is_main:
                        _draw_tier4_row(row_data)
                    else:
                        _draw_sub4_row(row_data)

            for g, pairs in bday_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header(g["name"], f"生日浇水称号  共 {len(pairs)} 档")
                    row_data = []
                    for h, im in pairs:
                        r = h.get("honorRarity", "low")
                        lvs = len(h.get("levels", [])) or 1
                        desc = f"共 {lvs} 阶" if lvs > 1 else ("最高档" if r == "highest" else "单阶")
                        row_data.append((im, HONOR_RARITY_LABEL[r], desc))
                    if is_main:
                        _draw_tier4_row(row_data)
                    else:
                        _draw_sub4_row(row_data)

            if mem_rendered:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header("历年生日纪念称号", f"共 {len(mem_rendered)} 枚")
                    if is_main:
                        with VSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_ROW_GAP).set_item_align("l"):
                            for rs in range(0, len(mem_rendered), HONOR_MAIN_COLS):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                                    for _g, h, img in mem_rendered[rs:rs + HONOR_MAIN_COLS]:
                                        r = h.get("honorRarity", "low")
                                        nm = _truncate_by_px(h["name"].strip(), HONOR_MAIN_BADGE_W - 44, 14, True)
                                        with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
                                            ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)
                                            _draw_lr_caption(HONOR_MAIN_BADGE_W, lambda t=nm: _otext(t, 14, True, HONOR_INK_PRIMARY), right_text=HONOR_RARITY_LABEL[r], right_size=13, right_color=HONOR_INK_MUTED, row_h=22)
                    else:
                        with VSplit().set_w(HONOR_INNER_W).set_sep(HONOR_SUB_ROW_GAP).set_item_align("l"):
                            for rs in range(0, len(mem_rendered), HONOR_SUB_COLS):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_SUB_GAP).set_item_align("t").set_content_align("l"):
                                    for _g, h, img in mem_rendered[rs:rs + HONOR_SUB_COLS]:
                                        r = h.get("honorRarity", "low")
                                        nm = _truncate_by_px(h["name"].strip(), HONOR_SUB_CELL_W, 12, True)
                                        with VSplit().set_w(HONOR_SUB_CELL_W).set_sep(5).set_item_align("c"):
                                            ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)
                                            with HSplit().set_size((HONOR_SUB_CELL_W, 18)).set_item_align("c").set_content_align("c"):
                                                _otext(nm, 12, True, HONOR_INK_PRIMARY)
                                            with HSplit().set_size((HONOR_SUB_CELL_W, 16)).set_item_align("c").set_content_align("c"):
                                                _otext(HONOR_RARITY_LABEL[r], 12, False, HONOR_INK_MUTED)

            footer_txt = (
                f"发送“/称号样式 {unit_short}”查看所属团体季度与节日活动称号，发送“/称号样式 角色1 角色2”查羁绊样式"
                if is_main
                else f"发送“/称号样式 {_cap_first_nick(cid).lower()}”切回大款式，发送“/称号样式 {unit_short}”查看所属团体样式"
            )
            _draw_footer_panel(footer_txt)

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


async def compose_unit_style_catalog_image(
    ctx: SekaiHandlerContext,
    md: dict,
    unit_key: str,
    *,
    is_main: bool = True,
) -> Image.Image:
    """渲染指定团体的节日应援、应援团与演唱会纪念称号样式。"""
    honors_md, groups_md = md["honors"], md["groups"]
    unit_name = HONOR_UNIT_DISPLAY_NAME[unit_key]
    unit_kws = HONOR_UNIT_GROUP_KEYWORDS[unit_key]

    fest_by_assets: Dict[Tuple[str, ...], Tuple[str, List[dict]]] = {}
    for gid in sorted(groups_md.keys()):
        g = groups_md[gid]
        if g.get("honorType") != "limitevent":
            continue
        if not any(kw in (g.get("name") or "") for kw in unit_kws):
            continue
        ghs = sorted([h for h in honors_md.values() if h["groupId"] == gid], key=lambda h: HONOR_RARITY_ORDER.get(h.get("honorRarity"), 0))
        if not ghs:
            continue
        assets = tuple(h.get("assetbundleName") or "" for h in ghs)
        if any(a.startswith("honor_top_") or not a for a in assets):
            continue
        desc = ghs[0].get("levels", [{}])[0].get("description", "")
        fest_by_assets[assets] = (_extract_festival_short_label(desc), ghs)

    fest_series = list(reversed(list(fest_by_assets.values())))

    other_unit_honors = []
    for gid in sorted(groups_md.keys()):
        g = groups_md[gid]
        nm = g.get("name") or ""
        if not any(kw in nm for kw in unit_kws):
            continue
        if g.get("honorType") == "achievement" and ("应援团" in nm or "応援隊" in nm):
            for h in sorted([h for h in honors_md.values() if h["groupId"] == gid], key=lambda h: HONOR_RARITY_ORDER.get(h.get("honorRarity"), 0)):
                other_unit_honors.append(("虚拟演唱会应援团", h))
        elif g.get("honorType") == "event" and ("连线演唱会" in nm or "コネクトライブ" in nm):
            for h in sorted([h for h in honors_md.values() if h["groupId"] == gid], key=lambda h: h["id"]):
                other_unit_honors.append(("连线演唱会纪念", h))

    assert_and_reply(bool(fest_series or other_unit_honors), f"当前区服暂未查到 {unit_name} 的团体称号样式")

    specs: List[Tuple[Tuple[str, Any], dict]] = []
    for idx, (_title, ghs) in enumerate(fest_series):
        for h in ghs:
            specs.append((("fest", (idx, h)), {"honorId": h["id"], "honorLevel": len(h.get("levels", [])) or 1, "profileHonorType": "normal"}))
    for cat, h in other_unit_honors:
        specs.append((("other", (cat, h)), {"honorId": h["id"], "honorLevel": len(h.get("levels", [])) or 1, "profileHonorType": "normal"}))

    rendered_all = await _batch_compose_honors(ctx, specs, is_main=is_main)

    fest_map: Dict[int, List[Tuple[dict, Image.Image]]] = {}
    for (tag, payload), im in rendered_all:
        if tag == "fest":
            idx, h = payload
            fest_map.setdefault(idx, []).append((h, im))
    rendered_fests = [(fest_series[idx][0], fest_map[idx]) for idx in sorted(fest_map.keys())]
    rendered_others = [(payload[0], payload[1], im) for (tag, payload), im in rendered_all if tag == "other"]

    u_icon = get_unit_icon(unit_key).convert("RGBA")
    size_suffix = "" if is_main else "（小款式）"
    sub_parts = ["大款式" if is_main else "小款式"]
    if rendered_fests:
        sub_parts.append(f"国服节日应援系列 {len(rendered_fests)} 期")
    if rendered_others:
        sub_parts.append(f"应援团与演唱会纪念 {len(rendered_others)} 枚")

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(HONOR_OUTER_W).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
            with HSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_item_align("c").set_content_align("l").set_bg(roundrect_bg()):
                ImageBox(u_icon, size=(54, 54), use_alphablend=True)
                with VSplit().set_sep(6).set_item_align("l"):
                    with HSplit().set_sep(10).set_item_align("c"):
                        _draw_pill("团体样式", "wl_finale", font_size=14)
                        _otext(f"{unit_name} 团体称号样式{size_suffix}", 24, True, HONOR_INK_PRIMARY)
                    _otext("  ".join(sub_parts), 15, False, HONOR_INK_MUTED)

            for title, pairs in rendered_fests:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header(title, f"阵营应援奖励  共 {len(pairs)} 档")
                    row_data = []
                    for h, im in pairs:
                        r = h.get("honorRarity", "low")
                        lvs = len(h.get("levels", [])) or 1
                        desc = f"共 {lvs} 阶" if lvs > 1 else ("最高档" if r == "highest" else "单阶")
                        row_data.append((im, HONOR_RARITY_LABEL[r], desc))
                    if is_main:
                        _draw_tier4_row(row_data)
                    else:
                        _draw_sub4_row(row_data)

            if rendered_others:
                with VSplit().set_w(HONOR_PANEL_W).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                    _draw_section_header("应援团与演唱会纪念称号", f"共 {len(rendered_others)} 枚")
                    if is_main:
                        with VSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_ROW_GAP).set_item_align("l"):
                            for rs in range(0, len(rendered_others), HONOR_MAIN_COLS):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_MAIN_GAP).set_item_align("t").set_content_align("l"):
                                    for _cat, h, img in rendered_others[rs:rs + HONOR_MAIN_COLS]:
                                        r = h.get("honorRarity", "low")
                                        nm = _truncate_by_px(h["name"], HONOR_MAIN_BADGE_W - 44, 14, True)
                                        with VSplit().set_w(HONOR_MAIN_CELL_W).set_sep(6).set_item_align("l"):
                                            ImageBox(img, size=(HONOR_MAIN_BADGE_W, HONOR_MAIN_BADGE_H), use_alphablend=True, shadow=True)
                                            _draw_lr_caption(HONOR_MAIN_BADGE_W, lambda t=nm: _otext(t, 14, True, HONOR_INK_PRIMARY), right_text=HONOR_RARITY_LABEL[r], right_size=13, right_color=HONOR_INK_MUTED, row_h=22)
                    else:
                        with VSplit().set_w(HONOR_INNER_W).set_sep(HONOR_SUB_ROW_GAP).set_item_align("l"):
                            for rs in range(0, len(rendered_others), HONOR_SUB_COLS):
                                with HSplit().set_w(HONOR_INNER_W).set_sep(HONOR_SUB_GAP).set_item_align("t").set_content_align("l"):
                                    for _cat, h, img in rendered_others[rs:rs + HONOR_SUB_COLS]:
                                        r = h.get("honorRarity", "low")
                                        nm = _truncate_by_px(h["name"], HONOR_SUB_CELL_W, 12, True)
                                        with VSplit().set_w(HONOR_SUB_CELL_W).set_sep(5).set_item_align("c"):
                                            ImageBox(img, size=(HONOR_SUB_BADGE_W, HONOR_SUB_BADGE_H), use_alphablend=True, shadow=True)
                                            with HSplit().set_size((HONOR_SUB_CELL_W, 18)).set_item_align("c").set_content_align("c"):
                                                _otext(nm, 12, True, HONOR_INK_PRIMARY)
                                            with HSplit().set_size((HONOR_SUB_CELL_W, 16)).set_item_align("c").set_content_align("c"):
                                                _otext(HONOR_RARITY_LABEL[r], 12, False, HONOR_INK_MUTED)

            _draw_footer_panel("发送“/称号样式 角色名”查看团内角色个人样式，发送“/称号样式 活动简称”查看对应活动全档位")

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


# ================================ 样式目录成品图磁盘缓存 ================================ #

def _prune_style_cache_dir(cache_dir: Path):
    try:
        files = [p for p in cache_dir.glob("*.jpg") if p.is_file()]
        if len(files) <= HONOR_STYLE_CACHE_MAX_FILES:
            return
        now = time.time()
        files.sort(key=lambda p: p.stat().st_mtime)
        excess = len(files) - HONOR_STYLE_CACHE_MAX_FILES
        for p in files[:excess]:
            if now - p.stat().st_mtime >= HONOR_STYLE_CACHE_PRUNE_MIN_AGE_SECS:
                p.unlink(missing_ok=True)
    except Exception:
        pass


def _write_style_cache_jpg(img: Image.Image, target_path: Path):
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(f".tmp.{os.getpid()}.{time.time_ns()}.jpg")
    try:
        with img.convert("RGB") as rgb:
            rgb.save(tmp_path, format="JPEG", quality=85, subsampling=2, optimize=False, progressive=False)
        os.replace(tmp_path, target_path)
        _prune_style_cache_dir(target_path.parent)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


async def _get_or_render_style_cq(
    ctx: SekaiHandlerContext,
    md: dict,
    style_kind: str,
    query_key: str,
    is_main: bool,
    render_coro_factory,
) -> str:
    """获取或渲染公开样式目录的 JPEG 成品消息段，命中磁盘缓存时跳过绘图与重编码。"""
    raw_key = f"{HONOR_STYLE_CACHE_VERSION}|{ctx.region}|{md['md_fingerprint']}|{style_kind}|{query_key}|{'m' if is_main else 's'}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
    cache_path = HONOR_STYLE_CACHE_DIR / ctx.region / f"{style_kind}_{digest}.jpg"

    if cache_path.exists() and cache_path.stat().st_size > 0:
        try:
            os.utime(cache_path, None)
        except OSError:
            pass
        return await get_image_cq(str(cache_path), send_url_as_is=True)

    img = await render_coro_factory()
    try:
        await run_in_pool_until_complete(_write_style_cache_jpg, img, cache_path)
        if cache_path.exists() and cache_path.stat().st_size > 0:
            return await get_image_cq(str(cache_path), send_url_as_is=True)
        return await get_image_cq(img, low_quality=True, quality=85, subsampling=2)
    finally:
        img.close()


# ================================ 参数解析与智能路由 ================================ #

@dataclass
class HonorStyleQuery:
    kind: str  # "event" | "bonds" | "character" | "unit"
    payload: Any
    is_main: bool = True


def _extract_size_flag(args: str) -> Tuple[bool, str]:
    tokens = args.strip().split()
    is_main = True
    kept = []
    for tok in tokens:
        low = tok.lower()
        if low in ("小", "小款", "小款式", "副", "副称号", "sub"):
            is_main = False
        elif low in ("大", "大款", "大款式", "主", "主称号", "main"):
            is_main = True
        else:
            kept.append(tok)
    return is_main, " ".join(kept)


def _extract_common_list_flags(args: str) -> Tuple[dict, str]:
    """提取个人列表通用参数（大小款式、全部、时间排序、页码）。"""
    tokens = args.strip().split()
    opts = {
        "is_main": True,
        "show_all": False,
        "sort_by_time": False,
        "page": 1,
    }
    kept = []
    for tok in tokens:
        low = tok.lower()
        if low in ("小", "小款", "小款式", "副", "副称号", "sub"):
            opts["is_main"] = False
            continue
        if low in ("大", "大款", "大款式", "主", "主称号", "main"):
            opts["is_main"] = True
            continue
        if low in ("全部", "all", "全", "全量"):
            opts["show_all"] = True
            continue
        if low in ("时间", "按时间", "最新", "time"):
            opts["sort_by_time"] = True
            continue
        m_page = re.fullmatch(r"(?:p|page)(\d+)", low) or re.fullmatch(r"第(\d+)页", tok)
        if m_page:
            opts["page"] = max(1, int(m_page.group(1)))
            continue
        kept.append(tok)
    return opts, " ".join(kept)


def _match_unit_exact(text: str) -> Optional[str]:
    norm = _normalize_query_key(text)
    if not norm:
        return None
    if norm in HONOR_UNIT_EXTRA_ALIASES:
        return HONOR_UNIT_EXTRA_ALIASES[norm]
    for names in UNIT_NAMES:
        for n in names:
            if norm == _normalize_query_key(n):
                return names[0]
    return None


def _try_parse_two_characters(text: str) -> Optional[Tuple[int, int]]:
    """尝试从参数中识别两位不同的角色，兼容空格分隔与紧邻中文名（如“奏绘名”）。"""
    cleaned = text.strip()
    if not cleaned or re.search(r"\d", cleaned):
        return None
    tokens = cleaned.split()
    if len(tokens) == 2:
        c1 = get_cid_by_nickname(tokens[0])
        c2 = get_cid_by_nickname(tokens[1])
        if c1 and c2 and c1 != c2:
            return (c1, c2)
        return None
    if len(tokens) == 1:
        # 仅在不匹配单一完整角色名且不匹配团名时，尝试切分为两个角色昵称。
        if get_cid_by_nickname(cleaned) or _match_unit_exact(cleaned):
            return None
        nick1, rest = extract_nickname_from_args(cleaned)
        if nick1 and rest:
            c1 = get_cid_by_nickname(nick1)
            c2 = get_cid_by_nickname(rest)
            if c1 and c2 and c1 != c2:
                return (c1, c2)
    return None


async def resolve_honor_style_query(
    ctx: SekaiHandlerContext,
    md: dict,
    raw_args: str,
    *,
    allow_default_current: bool = True,
) -> Optional[HonorStyleQuery]:
    """解析公开称号样式查询目标，支持活动、WL 章节、羁绊组合、角色与团体。"""
    is_main, args = _extract_size_flag(raw_args)
    args = args.strip()

    if not args:
        if not allow_default_current:
            return None
        ev = await event_mod.get_current_event(ctx, fallback="next_first")
        return HonorStyleQuery("event", (ev["id"], None), is_main=is_main)

    # 1. 双角色 -> 羁绊组合样式
    pair = _try_parse_two_characters(args)
    if pair is not None:
        return HonorStyleQuery("bonds", pair, is_main=is_main)

    # 2. WL 轮次 + 终章 / 团体 / 角色章节
    wl_sel = extract_wl_turn_selector(args)
    if wl_sel is not None:
        turn = wl_sel.turn
        rem = remove_matched_text(args, wl_sel.matched_text).strip()
        if rem in ("终章", "finale", "终"):
            eid = md["wl_finale_by_turn"].get(turn)
            if eid is None:
                raise ReplyException(f"未找到第 {turn} 轮 World Link 终章活动（终章自 WL2 起开放）")
            return HonorStyleQuery("event", (eid, None), is_main=is_main)
        unit_key = _match_unit_exact(rem)
        if unit_key:
            eid = md["wl_unit_to_event"].get((turn, unit_key))
            if eid is None:
                raise ReplyException(f"未找到 {HONOR_UNIT_SHORT[unit_key]} 的第 {turn} 轮 World Link 活动")
            return HonorStyleQuery("event", (eid, None), is_main=is_main)
        cid = get_cid_by_nickname(rem)
        if cid:
            ev_tuple = md["wl_timelines"].get(cid, ())
            if turn > len(ev_tuple):
                raise ReplyException(f"未找到 {md['characters'].get(cid, rem)} 的第 {turn} 轮 World Link 章节")
            eid = ev_tuple[turn - 1]["id"]
            return HonorStyleQuery("event", (eid, cid), is_main=is_main)

    # 3. 活动简称直查（含箱活 knd1、混活 knd混3、WL 简称等）
    norm = _normalize_query_key(args)
    if norm in md["short_to_event"]:
        return HonorStyleQuery("event", (md["short_to_event"][norm], None), is_main=is_main)

    # 4. 团体样式
    unit_key = _match_unit_exact(args)
    if unit_key:
        return HonorStyleQuery("unit", unit_key, is_main=is_main)

    # 5. 单角色样式
    cid = get_cid_by_nickname(args)
    if cid:
        return HonorStyleQuery("character", cid, is_main=is_main)

    # 6. 复用活动单查解析（数字活动 ID、-1 / +1 倒数索引、ban 名）
    try:
        ev = await event_mod.parse_search_single_event_args(ctx, args)
        return HonorStyleQuery("event", (ev["id"], None), is_main=is_main)
    except ReplyException:
        return None


async def _render_style_query_cq(ctx: SekaiHandlerContext, md: dict, query: HonorStyleQuery) -> str:
    if query.kind == "event":
        eid, chapter_cid = query.payload
        qkey = f"e{eid}_c{chapter_cid or 0}"
        return await _get_or_render_style_cq(
            ctx,
            md,
            "event",
            qkey,
            query.is_main,
            lambda: compose_event_style_catalog_image(ctx, md, eid, chapter_cid=chapter_cid, is_main=query.is_main),
        )
    if query.kind == "bonds":
        c1, c2 = sorted(query.payload)
        return await _get_or_render_style_cq(
            ctx,
            md,
            "bonds",
            f"b{c1}_{c2}",
            query.is_main,
            lambda: compose_bonds_style_catalog_image(ctx, md, c1, c2, is_main=query.is_main),
        )
    if query.kind == "character":
        cid = query.payload
        return await _get_or_render_style_cq(
            ctx,
            md,
            "character",
            f"c{cid}",
            query.is_main,
            lambda: compose_character_style_catalog_image(ctx, md, cid, is_main=query.is_main),
        )
    if query.kind == "unit":
        unit_key = query.payload
        return await _get_or_render_style_cq(
            ctx,
            md,
            "unit",
            f"u_{unit_key}",
            query.is_main,
            lambda: compose_unit_style_catalog_image(ctx, md, unit_key, is_main=query.is_main),
        )
    raise ReplyException("不支持的称号样式查询类型")


async def _send_images_or_fold(
    ctx: SekaiHandlerContext,
    images: List[Image.Image],
    fold_summary: Optional[str],
):
    """单张图片直接回复；多页结果转为消息段列表后合并转发。"""
    try:
        if len(images) == 1:
            cq = await get_image_cq(images[0], low_quality=True, quality=85, subsampling=2)
            return await ctx.asend_reply_msg(cq)

        contents: List[str] = []
        if fold_summary:
            contents.append(fold_summary)
        for img in images:
            contents.append(await get_image_cq(img, low_quality=True, quality=85, subsampling=2))
        return await ctx.asend_fold_msg(contents)
    finally:
        for img in images:
            try:
                img.close()
            except Exception:
                pass


async def _get_personal_profile_or_style_fallback(
    ctx: SekaiHandlerContext,
    md: dict,
    *,
    fallback_style_args: Optional[str] = None,
) -> Tuple[Optional[dict], str, Optional[str]]:
    """读取本人 Suite 数据；无抓包数据且参数指向有效样式目标时自动返回公开样式消息。

    Returns:
        (profile, pmsg, fallback_reply_msg):
        当 fallback_reply_msg 非空时，调用方直接发送该回复并结束处理。
    """
    assert_self_bound_account_only(ctx)
    profile, pmsg = await get_detailed_profile(
        ctx,
        ctx.user_id,
        raise_exc=False,
        filter=HONOR_SUITE_FILTER,
        strict=False,
    )
    if profile:
        return profile, pmsg, None

    if fallback_style_args:
        try:
            q = await resolve_honor_style_query(ctx, md, fallback_style_args, allow_default_current=False)
        except ReplyException:
            q = None
        if q is not None:
            cq = await _render_style_query_cq(ctx, md, q)
            return None, pmsg, f"未获取到当前账号的抓包数据，已为你展示对应的公开称号样式：\n{cq}"

    err = (pmsg or "未获取到当前账号的抓包数据").strip()
    raise ReplyException(f"{err}\n发送“/称号样式 活动简称 / 角色名 / 团体名”可免抓包直接查看公开称号样式")


async def _prepare_personal_profile_and_md(
    ctx: SekaiHandlerContext,
    *,
    fallback_style_args: Optional[str] = None,
) -> Tuple[dict, Optional[dict], str, Optional[str]]:
    """先校验本人账号限制，再并发加载称号衍生索引与本人抓包数据。"""
    assert_self_bound_account_only(ctx)
    md_res, prof_res = await asyncio.gather(
        get_honor_md_index(ctx),
        get_detailed_profile(
            ctx,
            ctx.user_id,
            raise_exc=False,
            filter=HONOR_SUITE_FILTER,
            strict=False,
        ),
        return_exceptions=True,
    )
    if isinstance(md_res, BaseException):
        raise md_res
    if isinstance(prof_res, BaseException):
        raise prof_res
    md = md_res
    profile, pmsg = prof_res
    if profile:
        return md, profile, pmsg, None

    if fallback_style_args:
        try:
            q = await resolve_honor_style_query(ctx, md, fallback_style_args, allow_default_current=False)
        except ReplyException:
            q = None
        if q is not None:
            cq = await _render_style_query_cq(ctx, md, q)
            return md, None, pmsg, f"未获取到当前账号的抓包数据，已为你展示对应的公开称号样式：\n{cq}"

    err = (pmsg or "未获取到当前账号的抓包数据").strip()
    raise ReplyException(f"{err}\n发送“/称号样式 活动简称 / 角色名 / 团体名”可免抓包直接查看公开称号样式")


def _is_help_arg(args: str) -> bool:
    low = args.strip().lower()
    return low in ("help", "帮助", "?", "？", "-h")


# ================================ 指令处理分发 ================================ #

async def _handle_event_honor_query(ctx: SekaiHandlerContext, raw_args: str):
    if _is_help_arg(raw_args):
        return await ctx.asend_fold_msg_adaptive(HONOR_WALL_HELP_TEXT, need_reply=True)

    opts, rem = _extract_common_list_flags(raw_args)

    wl_only = False
    wl_turn: Optional[int] = None
    finale_only = False

    wl_sel = extract_wl_turn_selector(rem)
    if wl_sel is not None:
        wl_turn = wl_sel.turn
        wl_only = True
        rem = remove_matched_text(rem, wl_sel.matched_text).strip()

    rem_tokens = []
    for tok in rem.split():
        low = tok.lower()
        if low in ("wl", "worldlink", "world_link"):
            wl_only = True
        elif low in ("终章", "finale"):
            wl_only = True
            finale_only = True
        elif tok.isdigit() and not opts["show_all"] and opts["page"] == 1:
            # 若数字大于常见页码（如活动 ID 26），保留给样式识别，避免误当页码。
            num = int(tok)
            if num <= 20:
                opts["page"] = num
            else:
                rem_tokens.append(tok)
        else:
            rem_tokens.append(tok)
    rem = " ".join(rem_tokens).strip()

    # 若携带了明确的活动标识（如 /活动称号 knd1 或 /活动称号 26），直接走公开样式查询。
    if rem:
        md = await get_honor_md_index(ctx)
        style_q = await resolve_honor_style_query(ctx, md, raw_args, allow_default_current=False)
        if style_q is not None and style_q.kind == "event":
            cq = await _render_style_query_cq(ctx, md, style_q)
            return await ctx.asend_reply_msg(cq)
        raise ReplyException(f"无法识别活动称号参数“{rem}”，发送“/活动称号 help”查看可用参数")

    md, prof, pmsg, fallback_msg = await _prepare_personal_profile_and_md(ctx)
    if fallback_msg:
        return await ctx.asend_reply_msg(fallback_msg)

    images, fold_summary = await compose_event_honors_images(
        ctx,
        prof,
        pmsg,
        md,
        is_main=opts["is_main"],
        wl_only=wl_only,
        wl_turn=wl_turn,
        finale_only=finale_only,
        show_all=opts["show_all"],
        sort_by_time=opts["sort_by_time"],
        page=opts["page"],
    )
    return await _send_images_or_fold(ctx, images, fold_summary)


async def _handle_bonds_honor_query(ctx: SekaiHandlerContext, raw_args: str):
    if _is_help_arg(raw_args):
        return await ctx.asend_fold_msg_adaptive(HONOR_WALL_HELP_TEXT, need_reply=True)

    opts, rem = _extract_common_list_flags(raw_args)

    rem_tokens = []
    for tok in rem.split():
        if tok.isdigit() and not opts["show_all"] and opts["page"] == 1:
            opts["page"] = max(1, int(tok))
        else:
            rem_tokens.append(tok)
    rem = " ".join(rem_tokens).strip()

    # 传入双角色时直接展示公开羁绊样式。
    pair = _try_parse_two_characters(rem) if rem else None
    if pair is not None:
        md = await get_honor_md_index(ctx)
        q = HonorStyleQuery("bonds", pair, is_main=opts["is_main"])
        cq = await _render_style_query_cq(ctx, md, q)
        return await ctx.asend_reply_msg(cq)

    filter_cid = None
    if rem:
        filter_cid = get_cid_by_nickname(rem)
        if not filter_cid:
            raise ReplyException(f"无法识别角色名称“{rem}”，发送“/羁绊称号 help”查看用法")

    fallback_args = f"{rem} {'小' if not opts['is_main'] else ''}".strip() if filter_cid else None
    md, prof, pmsg, fallback_msg = await _prepare_personal_profile_and_md(
        ctx,
        fallback_style_args=fallback_args,
    )
    if fallback_msg:
        return await ctx.asend_reply_msg(fallback_msg)

    images, fold_summary = await compose_bonds_honors_images(
        ctx,
        prof,
        pmsg,
        md,
        filter_cid=filter_cid,
        is_main=opts["is_main"],
        show_all=opts["show_all"],
        sort_by_time=opts["sort_by_time"],
        page=opts["page"],
    )
    return await _send_images_or_fold(ctx, images, fold_summary)


async def _handle_character_honor_query(ctx: SekaiHandlerContext, raw_args: str):
    if _is_help_arg(raw_args):
        return await ctx.asend_fold_msg_adaptive(HONOR_WALL_HELP_TEXT, need_reply=True)

    is_main, rem = _extract_size_flag(raw_args)
    rem = rem.strip()

    # 指定具体角色时直接展示该角色的公开完整称号样式（粉丝 + 限定应援 + 历年生日）。
    if rem:
        cid = get_cid_by_nickname(rem)
        if cid:
            md = await get_honor_md_index(ctx)
            q = HonorStyleQuery("character", cid, is_main=is_main)
            cq = await _render_style_query_cq(ctx, md, q)
            return await ctx.asend_reply_msg(cq)
        raise ReplyException(f"无法识别角色名称“{rem}”，发送“/角色称号”查看个人持有或发送“/称号样式 角色名”查看样式")

    md, prof, pmsg, fallback_msg = await _prepare_personal_profile_and_md(ctx)
    if fallback_msg:
        return await ctx.asend_reply_msg(fallback_msg)

    img = await compose_character_honors_image(ctx, prof, pmsg, md, is_main=is_main)
    return await _send_images_or_fold(ctx, [img], None)


async def _handle_achievement_honor_query(ctx: SekaiHandlerContext, raw_args: str):
    if _is_help_arg(raw_args):
        return await ctx.asend_fold_msg_adaptive(HONOR_WALL_HELP_TEXT, need_reply=True)

    opts, rem = _extract_common_list_flags(raw_args)
    if rem:
        raise ReplyException(f"不支持的参数“{rem}”，可发送“/成就称号”或“/成就称号 全部”")

    md, prof, pmsg, fallback_msg = await _prepare_personal_profile_and_md(ctx)
    if fallback_msg:
        return await ctx.asend_reply_msg(fallback_msg)

    images, fold_summary = await compose_achievement_honors_images(
        ctx,
        prof,
        pmsg,
        md,
        is_main=opts["is_main"],
        show_all=opts["show_all"],
    )
    return await _send_images_or_fold(ctx, images, fold_summary)


async def _handle_birthday_honor_query(ctx: SekaiHandlerContext, raw_args: str):
    if _is_help_arg(raw_args):
        return await ctx.asend_fold_msg_adaptive(HONOR_WALL_HELP_TEXT, need_reply=True)

    is_main, rem = _extract_size_flag(raw_args)
    rem = rem.strip()
    if rem:
        cid = get_cid_by_nickname(rem)
        if cid:
            md = await get_honor_md_index(ctx)
            q = HonorStyleQuery("character", cid, is_main=is_main)
            cq = await _render_style_query_cq(ctx, md, q)
            return await ctx.asend_reply_msg(cq)
        raise ReplyException(f"不支持的参数“{rem}”，可发送“/生日称号”或“/称号样式 角色名”")

    md, prof, pmsg, fallback_msg = await _prepare_personal_profile_and_md(ctx)
    if fallback_msg:
        return await ctx.asend_reply_msg(fallback_msg)

    images, fold_summary = await compose_birthday_honors_images(ctx, prof, pmsg, md, is_main=is_main)
    return await _send_images_or_fold(ctx, images, fold_summary)


async def _handle_style_catalog_query(ctx: SekaiHandlerContext, raw_args: str):
    if _is_help_arg(raw_args):
        return await ctx.asend_fold_msg_adaptive(HONOR_WALL_HELP_TEXT, need_reply=True)

    md = await get_honor_md_index(ctx)
    query = await resolve_honor_style_query(ctx, md, raw_args, allow_default_current=True)
    if query is None:
        raise ReplyException(
            f"未识别样式查询参数“{raw_args.strip()}”\n"
            "支持输入活动简称或ID（如 knd1、26、-1）、WL 章节（如 wl2 奏、wl2 终章）、角色名、团体名（如 25h）或双角色羁绊组合"
        )
    cq = await _render_style_query_cq(ctx, md, query)
    return await ctx.asend_reply_msg(cq)


# ================================ 指令注册 ================================ #

pjsk_honor_style = SekaiCmdHandler([
    "/称号样式", "/称号预览", "/查称号", "/称号图鉴", "/pjsk honor style",
])
pjsk_honor_style.check_cdrate(cd).check_wblist(gbl)
@pjsk_honor_style.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_style_catalog_query(ctx, ctx.get_args().strip())


pjsk_event_honor = SekaiCmdHandler([
    "/活动称号", "/排名称号", "/活动排名称号", "/pjsk event honor",
])
pjsk_event_honor.check_cdrate(cd).check_wblist(gbl)
@pjsk_event_honor.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_event_honor_query(ctx, ctx.get_args().strip())


pjsk_bonds_honor = SekaiCmdHandler([
    "/羁绊称号", "/牵绊称号", "/pjsk bonds honor",
])
pjsk_bonds_honor.check_cdrate(cd).check_wblist(gbl)
@pjsk_bonds_honor.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_bonds_honor_query(ctx, ctx.get_args().strip())


pjsk_chara_honor = SekaiCmdHandler([
    "/角色称号", "/pjsk chara honor",
])
pjsk_chara_honor.check_cdrate(cd).check_wblist(gbl)
@pjsk_chara_honor.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_character_honor_query(ctx, ctx.get_args().strip())


pjsk_ach_honor = SekaiCmdHandler([
    "/成就称号", "/pjsk achievement honor",
])
pjsk_ach_honor.check_cdrate(cd).check_wblist(gbl)
@pjsk_ach_honor.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_achievement_honor_query(ctx, ctx.get_args().strip())


pjsk_bday_honor = SekaiCmdHandler([
    "/生日称号", "/pjsk birthday honor",
])
pjsk_bday_honor.check_cdrate(cd).check_wblist(gbl)
@pjsk_bday_honor.handle()
async def _(ctx: SekaiHandlerContext):
    return await _handle_birthday_honor_query(ctx, ctx.get_args().strip())


pjsk_honor = SekaiCmdHandler([
    "/称号", "/我的称号", "/称号墙", "/称号总览", "/pjsk honor", "/pjsk honors",
])
pjsk_honor.check_cdrate(cd).check_wblist(gbl)
@pjsk_honor.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()
    if _is_help_arg(args):
        return await ctx.asend_fold_msg_adaptive(HONOR_WALL_HELP_TEXT, need_reply=True)

    # 兼容通过 /称号 附带分类子参数的调用方式，不优先展示但完整支持。
    if args:
        parts = args.split(None, 1)
        head = parts[0].lower()
        tail = parts[1].strip() if len(parts) > 1 else ""
        if head in ("活动", "排名", "event"):
            return await _handle_event_honor_query(ctx, tail)
        if head in ("羁绊", "牵绊", "bonds", "bond"):
            return await _handle_bonds_honor_query(ctx, tail)
        if head in ("角色", "chara", "character"):
            return await _handle_character_honor_query(ctx, tail)
        if head in ("成就", "achievement", "ach"):
            return await _handle_achievement_honor_query(ctx, tail)
        if head in ("生日", "birthday", "bd"):
            return await _handle_birthday_honor_query(ctx, tail)
        if head in ("样式", "图鉴", "style", "查"):
            return await _handle_style_catalog_query(ctx, tail)

        # 未命中分类关键字时，若参数可识别为公开样式目标（如 /称号 knd1、/称号 25h、/称号 宵崎奏），直接展示样式。
        md = await get_honor_md_index(ctx)
        style_q = await resolve_honor_style_query(ctx, md, args, allow_default_current=False)
        if style_q is not None:
            cq = await _render_style_query_cq(ctx, md, style_q)
            return await ctx.asend_reply_msg(cq)
        raise ReplyException(f"未识别参数“{args}”，发送“/称号 help”查看可用指令与参数")

    md, prof, pmsg, fallback_msg = await _prepare_personal_profile_and_md(ctx)
    if fallback_msg:
        return await ctx.asend_reply_msg(fallback_msg)

    img = await compose_honor_overview_image(ctx, prof, pmsg, md)
    return await _send_images_or_fold(ctx, [img], None)
