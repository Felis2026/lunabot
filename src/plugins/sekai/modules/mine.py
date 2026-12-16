import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
import math
import re
from PIL import Image, ImageChops, ImageDraw

from ...utils import *
from ..common import *
from ..handler import *
from ..asset import *
from ..draw import *
from .education import get_education_progress_color
from .music import (
    MUSIC_COMBO_REWARDS,
    MUSIC_RANK_REWARDS,
    get_music_diff_info,
    get_valid_musics,
)
from .profile import (
    assert_self_bound_account_only,
    get_detailed_profile,
    get_detailed_profile_card,
    get_detailed_profile_card_filter,
    to_unix_millis,
)
from .resbox import get_res_icon


# ================================ 常量与参数解析 ================================ #

# 外框 1232px 配 20px 画布边距得到 1272px 成品宽，与 /打歌奖励 和 /加成信息 比例一致。
MINE_OUTER_WIDTH = 1232
MINE_PANEL_WIDTH = 1200
MINE_HALF_WIDTH = 592
MINE_HALF_SEP = 16
MINE_INNER_WIDTH = 1160
MINE_HALF_INNER_WIDTH = 556

# 中性墨色层级与半透明子卡材质。
MINE_INK_PRIMARY = (22, 22, 22, 255)
MINE_INK_BODY = (48, 48, 48, 255)
MINE_INK_MUTED = (76, 76, 76, 255)
MINE_INK_ZERO = (128, 128, 128, 255)
MINE_INK_OK = (34, 132, 56, 255)
MINE_CARD_BG = (255, 255, 255, 140)
MINE_CARD_BG_EMPHASIS = (255, 255, 255, 175)

MINE_SOURCE_COLORS = {
    'music': (70, 165, 235, 255),
    'cr': (242, 154, 62, 255),
    'bonds': (165, 112, 228, 255),
    'card_ep': (235, 105, 148, 255),
    'talk': (58, 184, 138, 255),
    'challenge': (234, 194, 58, 255),
    'story': (104, 132, 232, 255),
}

CARD_EP1_JEWEL = 25
CARD_EP2_JEWEL = 50
AREA_TALK_JEWEL = 10
PAST_EVENT_STORY_JEWEL = 50
SHINING_MEDAL_MATERIAL_ID = 1000
WISH_PIECE_MATERIAL_ID = 15
MUSIC_CARD_MATERIAL_ID = 13

PRACTICE_TICKET_MEDIUM_EXP = 10000
PRACTICE_TICKET_LARGE_EXP = 50000

RARITY_ORDER = ('rarity_1', 'rarity_2', 'rarity_3', 'rarity_4', 'rarity_birthday')

DIFF_ORDER = ('easy', 'normal', 'hard', 'expert', 'master', 'append')
DIFF_LABELS = {
    'easy': 'EASY',
    'normal': 'NORMAL',
    'hard': 'HARD',
    'expert': 'EXPERT',
    'master': 'MASTER',
    'append': 'APPEND',
}

RESERVE_KEYWORDS = {'储备', '资产', '含储备', '含资产', 'reserve'}
DETAIL_KEYWORDS = {'详览', '详细', 'detail', 'full', '全览', '全部', 'all'}

MINE_LEVEL_TIER_COLORS = (
    (58, 184, 138, 255),
    (70, 165, 235, 255),
    (242, 154, 62, 255),
    (235, 105, 148, 255),
)

# 按区服缓存 MasterData 只读衍生索引，键中记录原始表对象标识，热更新换表后自动失效。
MINE_MD_CACHE: dict[tuple[str, str], tuple[tuple[int, ...], object]] = {}


@dataclass
class MineQueryOptions:
    """挖矿查询参数，默认仅统计剩余可挖资源。"""
    show_reserve: bool = False
    show_detail: bool = False
    cr_target: int | None = None
    bond_target: int | None = None
    challenge_cap: int | None = None
    challenge_full: bool = False


def _mine_style(size: int = 16, bold: bool = False, color=MINE_INK_PRIMARY) -> TextStyle:
    return TextStyle(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size, color)


def _parse_mine_args(args: str) -> MineQueryOptions:
    """解析 /挖矿 参数，支持储备展开、26 人详览及 CR、羁绊、挑战目标档位覆盖。"""
    opts = MineQueryOptions()
    raw_tokens = args.strip().split()
    prefix_tokens = {'cr', '角色等', '角色等级', '羁绊', '牵绊', 'bond', '挑战', 'cl'}

    idx = 0
    while idx < len(raw_tokens):
        raw = raw_tokens[idx]
        token = raw.strip().lower()
        idx += 1
        if not token:
            continue
        # 兼容“cr 60”“羁绊 12”“挑战 200w”“挑战 满”等带空格写法。
        if token in prefix_tokens and idx < len(raw_tokens):
            nxt_raw = raw_tokens[idx]
            nxt_token = nxt_raw.strip().lower()
            raw = f'{raw} {nxt_raw}'
            token = f'{token}{nxt_token}'
            idx += 1

        if token in RESERVE_KEYWORDS:
            opts.show_reserve = True
            continue
        if token in DETAIL_KEYWORDS:
            opts.show_detail = True
            continue
        if m := re.fullmatch(r'(?:cr|角色等级?)(\d+)', token):
            val = int(m.group(1))
            assert_and_reply(1 <= val <= 300, 'CR 目标须为 1～300 的整数')
            opts.cr_target = val
            continue
        if m := re.fullmatch(r'(?:羁绊|牵绊|bond)(\d+)', token):
            val = int(m.group(1))
            assert_and_reply(1 <= val <= 150, '羁绊目标须为 1～150 的整数')
            opts.bond_target = val
            continue
        if token in ('挑战满', '挑战上限', '挑战full', 'clmax', 'clfull'):
            opts.challenge_full = True
            opts.challenge_cap = None
            continue
        if m := re.fullmatch(r'(?:挑战|cl)(\d+(?:\.\d+)?)(w|万)?', token):
            num = float(m.group(1))
            unit = m.group(2)
            cap = int(round(num * 10000)) if (unit or num < 1000) else int(round(num))
            assert_and_reply(100000 <= cap <= 10000000, '挑战分数目标须在 10万～1000万 之间')
            opts.challenge_cap = cap
            opts.challenge_full = False
            continue
        raise ReplyException(
            f'无法解析的参数：“{raw}”\n'
            '可用参数：储备、详览、cr60、羁绊12、挑战200w、挑战满'
        )
    return opts


# ================================ 自动分级规则 ================================ #

def resolve_cr_auto_target(avg_rank: float, max_rank: int) -> int:
    """按 26 角色平均 CR 计算自动目标档位，保证随平均等级严格单调递增。

    40 级以下单级经验为 1~9，向前看 5~10 级；
    40 级起单级经验固定为 10 且养成边际成本陡增，严格取下一个 5 级整档。
    """
    if max_rank <= 0:
        return 1
    if avg_rank < 40:
        target = (int(max(0.0, avg_rank)) // 5 + 2) * 5
    else:
        target = (int(avg_rank) // 5 + 1) * 5
    return min(max_rank, max(5, target))


def resolve_bond_auto_target(avg_rank: float, max_rank: int) -> int:
    """按全 325 对羁绊的平均等级计算自动目标档位，兼顾水晶与心愿碎片性价比。

    Lv.5 仅需 2.9 万经验即可拿齐 Lv.2 的 50 水晶及 Lv.3~4 的 20 心愿碎片；
    更高阶段按经验陡增曲线依次对齐 Lv.12、Lv.22 及后续尾数为 2 的给石大档。
    """
    if max_rank <= 0:
        return 2
    if avg_rank < 4.0:
        target = 5
    elif avg_rank < 9.0:
        target = 12
    elif avg_rank < 17.0:
        target = 22
    else:
        target = ((int(avg_rank) + 5) // 10 + 1) * 10 + 2
    return min(max_rank, target)


def resolve_challenge_auto_cap(high_scores: list[int], max_reward_score: int) -> int:
    """按 26 角色挑战最高分中位数选择务实的分数目标档位。"""
    if not high_scores:
        return min(1000000, max_reward_score)
    ordered = sorted(high_scores)
    median = ordered[len(ordered) // 2]
    if median < 900000:
        cap = 1000000
    elif median < 1400000:
        cap = 1500000
    elif median < 1900000:
        cap = 2000000
    else:
        cap = max_reward_score
    return min(cap, max_reward_score)


# ================================ MasterData 与奖励箱辅助 ================================ #

async def _mine_table(ctx: SekaiHandlerContext, name: str):
    """按需读取当前区服 MasterData 表，缺失表返回空值不阻断主流程。"""
    try:
        return await ctx.md.get(name)
    except Exception as exc:
        logger.warning(f'[{ctx.region}] 挖矿总览读取 {name} 失败: {get_exc_desc(exc)}')
        return None


def _build_resource_box_index(boxes) -> dict[tuple[str, int], list[dict]]:
    """统一兼容列表与按用途分组的 resourceBoxes 结构。"""
    index: dict[tuple[str, int], list[dict]] = {}
    if isinstance(boxes, list):
        for box in boxes:
            purpose = box.get('resourceBoxPurpose')
            bid = box.get('id')
            if purpose is not None and bid is not None:
                index[(str(purpose), int(bid))] = box.get('details', []) or []
    elif isinstance(boxes, dict):
        for purpose, group in boxes.items():
            if not isinstance(group, dict):
                continue
            for bid, box in group.items():
                if isinstance(box, dict):
                    index[(str(purpose), int(bid))] = box.get('details', []) or []
    return index


def _sum_box_resources(
    box_index: dict[tuple[str, int], list[dict]],
    purpose: str,
    bid: int | None,
) -> tuple[int, int, int, int]:
    """返回指定资源箱中的 (水晶, 金币, 心愿碎片, 音乐卡)。"""
    if bid is None:
        return 0, 0, 0, 0
    jewel = coin = shard = music_card = 0
    for item in box_index.get((purpose, int(bid)), []):
        rt = item.get('resourceType')
        rid = item.get('resourceId')
        qty = int(item.get('resourceQuantity') or 0)
        if rt == 'jewel':
            jewel += qty
        elif rt == 'coin':
            coin += qty
        elif rt == 'material' and rid == WISH_PIECE_MATERIAL_ID:
            shard += qty
        elif rt == 'material' and rid == MUSIC_CARD_MATERIAL_ID:
            music_card += qty
    return jewel, coin, shard, music_card


# ================================ CN 闪耀商店预留 ================================ #

def _calc_shining_exchange_placeholder(
    region: str,
    profile: dict,
    shining_exchanges: list[dict] | None,
    box_index: dict[tuple[str, int], list[dict]],
) -> dict:
    """CN 闪耀商店周常水晶兑换预留逻辑。

    当前 Haruki Suite 公开接口与 OAuth 均未开放 userShiningExchanges 字段
    （显式按 key 请求返回 HTTP 400 Invalid request key），无法确认本周已兑换次数。
    因此该方法暂不计入挖矿汇总，仅保留表结构解析与闪耀徽章余额读取，待上游开放后直接启用。
    """
    if region != 'cn':
        return {'supported': False, 'reason': 'non_cn', 'medal_qty': 0, 'weekly_max_jewel': 0}

    medal_qty = 0
    for row in profile.get('userMaterials') or []:
        if row.get('materialId') == SHINING_MEDAL_MATERIAL_ID:
            medal_qty = int(row.get('quantity') or 0)
            break

    weekly_max_jewel = 0
    for item in shining_exchanges or []:
        if item.get('refreshCycle') != 'weekly':
            continue
        j, _, _, _ = _sum_box_resources(box_index, 'shining_exchange', item.get('resourceBoxId'))
        if j > 0:
            weekly_max_jewel += j * int(item.get('exchangeLimit') or 0)

    # 上游尚未提供本周已兑换记录，暂无法精确计算剩余库存。
    user_exchanges = profile.get('userShiningExchanges')
    if not isinstance(user_exchanges, list):
        return {
            'supported': False,
            'reason': 'missing_userShiningExchanges',
            'medal_qty': medal_qty,
            'weekly_max_jewel': weekly_max_jewel,
        }
    return {
        'supported': True,
        'reason': None,
        'medal_qty': medal_qty,
        'weekly_max_jewel': weekly_max_jewel,
    }


# ================================ 各获取方式纯计算层 ================================ #

def _calc_story_mining(
    profile: dict,
    unit_stories: list[dict] | None,
    event_stories: list[dict] | None,
    special_stories: list[dict] | None,
    events: list[dict] | None,
    box_index: dict[tuple[str, int], list[dict]],
    ref_time_ms: int,
) -> dict:
    """统计主线、当期活动、往期完全未读活动与有效特别剧情的剩余水晶。"""
    u_unit = profile.get('userUnitEpisodeStatuses')
    u_event = profile.get('userEventEpisodeStatuses')
    u_archive = profile.get('userArchiveEventEpisodeStatuses')
    u_special = profile.get('userSpecialEpisodeStatuses')

    # JP 旧抓包中剧情字段可能为空列表；若四项全空则视为未提供剧情进度，避免误报全未读。
    has_story_data = any(isinstance(arr, list) and len(arr) > 0 for arr in (u_unit, u_event, u_archive, u_special))
    if not has_story_data:
        return {
            'available': False,
            'jewel': 0,
            'music_card': 0,
            'unit_unread_eps': 0,
            'unit_jewel': 0,
            'current_event_name': None,
            'current_unread_eps': 0,
            'current_jewel': 0,
            'past_unread_events': 0,
            'past_jewel': 0,
            'special_unread_eps': 0,
            'special_jewel': 0,
        }

    unit_map = {row['episodeId']: row for row in (u_unit or []) if 'episodeId' in row}
    event_map = {row['episodeId']: row for row in (u_event or []) if 'episodeId' in row}
    archive_map = {row['episodeId']: row for row in (u_archive or []) if 'episodeId' in row}
    special_map = {row['episodeId']: row for row in (u_special or []) if 'episodeId' in row}
    events_by_id = {row['id']: row for row in (events or []) if 'id' in row}

    music_cards = 0

    # 1. 主线剧情：跳过同样给石，只判定 status != 'already_read'。
    unit_unread_eps = 0
    unit_jewel = 0
    for story in unit_stories or []:
        for chapter in story.get('chapters') or []:
            for ep in chapter.get('episodes') or []:
                status = unit_map.get(ep['id'], {}).get('status')
                if status == 'already_read':
                    continue
                j = mc = 0
                for bid in ep.get('rewardResourceBoxIds') or []:
                    bj, _, _, bmc = _sum_box_resources(box_index, 'episode_reward', bid)
                    j += bj
                    mc += bmc
                if j > 0:
                    unit_unread_eps += 1
                    unit_jewel += j
                music_cards += mc

    # 2. 当期进行中活动剧情 + 往期完全未读活动剧情，严格按 ref_time_ms 过滤未来活动。
    current_event_name = None
    current_unread_eps = 0
    current_jewel = 0
    past_unread_events = 0
    past_jewel = 0

    for story in event_stories or []:
        eid = story.get('eventId')
        ev = events_by_id.get(eid)
        if not ev:
            continue
        start_at = int(ev.get('startAt') or 0)
        aggregate_at = int(ev.get('aggregateAt') or 0)
        if start_at > ref_time_ms:
            continue

        eps = story.get('eventStoryEpisodes') or []
        if not eps:
            continue

        if start_at <= ref_time_ms <= aggregate_at:
            current_event_name = ev.get('name') or f'活动 #{eid}'
            for ep in eps:
                if event_map.get(ep['id'], {}).get('status') == 'already_read':
                    continue
                j = mc = 0
                for rew in ep.get('episodeRewards') or []:
                    bj, _, _, bmc = _sum_box_resources(box_index, 'episode_reward', rew.get('resourceBoxId'))
                    j += bj
                    mc += bmc
                if j > 0:
                    current_unread_eps += 1
                    current_jewel += j
                music_cards += mc
        elif aggregate_at < ref_time_ms:
            # 往期活动只统计整期完全未读的期数，避免把当期跳过已拿石的活动误算为可挖。
            any_read = any(
                event_map.get(ep['id'], {}).get('status') == 'already_read'
                or archive_map.get(ep['id'], {}).get('status') == 'already_read'
                for ep in eps
            )
            if not any_read:
                past_unread_events += 1
                past_jewel += PAST_EVENT_STORY_JEWEL
                music_cards += len(eps) * 2

    # 3. 特别剧情：仅统计当前有效期内且奖励含水晶的未读话数。
    special_unread_eps = 0
    special_jewel = 0
    for story in special_stories or []:
        start_at = int(story.get('startAt') or 0)
        end_at = int(story.get('endAt') or 0)
        if start_at and start_at > ref_time_ms:
            continue
        if end_at and end_at < ref_time_ms:
            continue
        for ep in story.get('episodes') or []:
            if special_map.get(ep['id'], {}).get('status') == 'already_read':
                continue
            j = mc = 0
            for bid in ep.get('rewardResourceBoxIds') or []:
                bj, _, _, bmc = _sum_box_resources(box_index, 'episode_reward', bid)
                j += bj
                mc += bmc
            if j > 0:
                special_unread_eps += 1
                special_jewel += j
            music_cards += mc

    total_jewel = unit_jewel + current_jewel + past_jewel + special_jewel
    return {
        'available': True,
        'jewel': total_jewel,
        'music_card': music_cards,
        'unit_unread_eps': unit_unread_eps,
        'unit_jewel': unit_jewel,
        'current_event_name': current_event_name,
        'current_unread_eps': current_unread_eps,
        'current_jewel': current_jewel,
        'past_unread_events': past_unread_events,
        'past_jewel': past_jewel,
        'special_unread_eps': special_unread_eps,
        'special_jewel': special_jewel,
    }


def _calc_area_talk_mining(
    profile: dict,
    action_sets: list[dict] | None,
    ref_time_ms: int,
) -> dict:
    """统计常驻区域对话的未读数与可得水晶，按发布时间过滤未实装条目。"""
    user_action_sets = profile.get('userActionSets')
    if not isinstance(user_action_sets, list) or len(user_action_sets) == 0 or not action_sets:
        return {
            'available': False,
            'jewel': 0,
            'total': 0,
            'read': 0,
            'unread': 0,
            'unlocked_unread': 0,
            'locked_unread': 0,
            'has_unlock_info': False,
        }

    read_ids = {row['id'] for row in user_action_sets if row.get('status') == 'already_read' and 'id' in row}
    user_rcs = profile.get('userReleaseConditions')
    has_unlock_info = isinstance(user_rcs, list) and len(user_rcs) > 0
    unlocked_rc_ids = {row['releaseConditionId'] for row in (user_rcs or []) if 'releaseConditionId' in row}

    total = read = unlocked_unread = locked_unread = 0
    for row in action_sets:
        if row.get('actionSetType') != 'normal':
            continue
        if row.get('archiveDisplayType') == 'none' or not row.get('scenarioId'):
            continue
        if int(row.get('archivePublishedAt') or 0) > ref_time_ms:
            continue
        total += 1
        if row['id'] in read_ids:
            read += 1
            continue
        rc_id = row.get('releaseConditionId', 1)
        if not has_unlock_info or rc_id == 1 or rc_id in unlocked_rc_ids:
            unlocked_unread += 1
        else:
            locked_unread += 1

    unread = unlocked_unread + locked_unread
    return {
        'available': True,
        'jewel': unread * AREA_TALK_JEWEL,
        'total': total,
        'read': read,
        'unread': unread,
        'unlocked_unread': unlocked_unread,
        'locked_unread': locked_unread,
        'has_unlock_info': has_unlock_info,
    }


def _calc_card_episode_mining(
    profile: dict,
    cards: list[dict],
    card_rarities: list[dict] | None,
    levels: list[dict],
) -> dict:
    """按稀有度统计卡牌前篇、后篇可直接读、后篇未满级锁定及解锁所需经验券花费。"""
    cards_by_id = {row['id']: row for row in cards}
    rarity_meta = {row['cardRarityType']: row for row in (card_rarities or [])}
    card_level_exp = {
        int(row['level']): int(row['totalExp'])
        for row in levels
        if row.get('levelType') == 'card'
    }

    fallback_target_lv = {
        'rarity_1': 20,
        'rarity_2': 30,
        'rarity_3': 50,
        'rarity_4': 60,
        'rarity_birthday': 60,
    }

    rows_by_rarity = {
        rar: {
            'rarity': rar,
            'ep1_count': 0,
            'ep1_jewel': 0,
            'ep2_ready_count': 0,
            'ep2_ready_jewel': 0,
            'ep2_locked_count': 0,
            'ep2_locked_jewel': 0,
            'need_train': 0,
            'exp_need': 0,
        }
        for rar in RARITY_ORDER
    }

    for uc in profile.get('userCards') or []:
        card = cards_by_id.get(uc.get('cardId'))
        if not card:
            continue
        rar = card.get('cardRarityType')
        if rar not in rows_by_rarity:
            continue
        bucket = rows_by_rarity[rar]
        episodes = uc.get('episodes') or []

        if len(episodes) >= 1 and episodes[0].get('scenarioStatus') != 'already_read':
            bucket['ep1_count'] += 1
            bucket['ep1_jewel'] += CARD_EP1_JEWEL

        if len(episodes) >= 2:
            st2 = episodes[1].get('scenarioStatus')
            if st2 == 'unreleased':
                bucket['ep2_ready_count'] += 1
                bucket['ep2_ready_jewel'] += CARD_EP2_JEWEL
            elif st2 == 'can_not_read':
                bucket['ep2_locked_count'] += 1
                bucket['ep2_locked_jewel'] += CARD_EP2_JEWEL
                meta = rarity_meta.get(rar, {})
                target_lv = int(meta.get('trainingMaxLevel') or meta.get('maxLevel') or fallback_target_lv[rar])
                req_exp = card_level_exp.get(target_lv, 0)
                cur_exp = int(uc.get('totalExp') if uc.get('totalExp') is not None else card_level_exp.get(int(uc.get('level') or 1), 0))
                bucket['exp_need'] += max(0, req_exp - cur_exp)
                if rar in ('rarity_3', 'rarity_4') and uc.get('specialTrainingStatus') != 'done':
                    bucket['need_train'] += 1

    rows = [rows_by_rarity[rar] for rar in RARITY_ORDER]
    totals = {
        'ep1_count': sum(r['ep1_count'] for r in rows),
        'ep1_jewel': sum(r['ep1_jewel'] for r in rows),
        'ep2_ready_count': sum(r['ep2_ready_count'] for r in rows),
        'ep2_ready_jewel': sum(r['ep2_ready_jewel'] for r in rows),
        'ep2_locked_count': sum(r['ep2_locked_count'] for r in rows),
        'ep2_locked_jewel': sum(r['ep2_locked_jewel'] for r in rows),
        'need_train': sum(r['need_train'] for r in rows),
        'exp_need': sum(r['exp_need'] for r in rows),
    }
    totals['jewel'] = totals['ep1_jewel'] + totals['ep2_ready_jewel'] + totals['ep2_locked_jewel']
    return {'rows': rows, 'totals': totals}


async def _calc_music_mining(ctx: SekaiHandlerContext, profile: dict) -> dict:
    """复用 music.py 歌曲有效性与奖励定义，汇总评级及 6 难度剩余水晶、金币与碎片。"""
    valid_musics = await get_valid_musics(ctx, leak=False)
    valid_mids = [m['id'] for m in valid_musics]
    valid_mid_set = set(valid_mids)

    diff_infos = await asyncio.gather(*[get_music_diff_info(ctx, mid) for mid in valid_mids])
    diff_by_mid = dict(zip(valid_mids, diff_infos))

    achieved: dict[int, set[int]] = defaultdict(set)
    for row in profile.get('userMusicAchievements') or []:
        mid = row.get('musicId')
        if mid in valid_mid_set:
            achieved[mid].add(int(row['musicAchievementId']))

    rank_row = {'key': 'rank', 'label': '评级 C～S', 'jewel': 0, 'coin': 0, 'shard': 0}
    diff_rows = {
        diff: {'key': diff, 'label': DIFF_LABELS[diff], 'jewel': 0, 'coin': 0, 'shard': 0}
        for diff in DIFF_ORDER
    }
    tier_buckets = {'<=28': 0, '29~30': 0, '31~32': 0, '33+': 0}

    for mid in valid_mids:
        got = achieved.get(mid, set())
        for aid, reward in MUSIC_RANK_REWARDS.items():
            if aid not in got:
                rank_row['jewel'] += reward.jewel
                rank_row['coin'] += reward.coin
                rank_row['shard'] += reward.shard

        dinfo = diff_by_mid[mid]
        for diff in DIFF_ORDER:
            if diff not in dinfo.level:
                continue
            lv = int(dinfo.level[diff])
            row_acc = diff_rows[diff]
            for aid, reward in MUSIC_COMBO_REWARDS[diff].items():
                if aid not in got:
                    row_acc['jewel'] += reward.jewel
                    row_acc['coin'] += reward.coin
                    row_acc['shard'] += reward.shard
                    if reward.jewel > 0:
                        if lv <= 28:
                            tier_buckets['<=28'] += reward.jewel
                        elif lv <= 30:
                            tier_buckets['29~30'] += reward.jewel
                        elif lv <= 32:
                            tier_buckets['31~32'] += reward.jewel
                        else:
                            tier_buckets['33+'] += reward.jewel

    rows = [rank_row] + [diff_rows[diff] for diff in DIFF_ORDER]
    totals = {
        'jewel': sum(r['jewel'] for r in rows),
        'coin': sum(r['coin'] for r in rows),
        'shard': sum(r['shard'] for r in rows),
    }
    level_tiers = [
        ('≤28级', tier_buckets['<=28']),
        ('29～30级', tier_buckets['29~30']),
        ('31～32级', tier_buckets['31~32']),
        ('≥33级', tier_buckets['33+']),
    ]
    return {
        'music_count': len(valid_mids),
        'rows': rows,
        'totals': totals,
        'level_tiers': level_tiers,
    }


def _calc_challenge_mining(
    profile: dict,
    rewards_md: list[dict],
    box_index: dict[tuple[str, int], list[dict]],
    cap_override: int | None,
    use_full: bool,
) -> dict:
    """按目标分数分档统计 26 角色剩余挑战分数水晶与心愿碎片。"""
    max_reward_score = max((int(row['highScore']) for row in rewards_md), default=3000000)
    scores_by_cid = {cid: 0 for cid in range(1, 27)}
    for row in profile.get('userChallengeLiveSoloResults') or []:
        cid = int(row.get('characterId') or 0)
        if 1 <= cid <= 26:
            scores_by_cid[cid] = max(scores_by_cid[cid], int(row.get('highScore') or 0))

    if use_full:
        target_cap = max_reward_score
        is_manual = True
    elif cap_override is not None:
        target_cap = min(cap_override, max_reward_score)
        is_manual = True
    else:
        target_cap = resolve_challenge_auto_cap(list(scores_by_cid.values()), max_reward_score)
        is_manual = False

    completed_ids = {
        int(row['challengeLiveHighScoreRewardId'])
        for row in (profile.get('userChallengeLiveSoloHighScoreRewards') or [])
        if row.get('challengeLiveHighScoreStatus') == 'complete'
    }

    per_chara = {
        cid: {'cid': cid, 'high_score': scores_by_cid[cid], 'jewel': 0, 'shard': 0}
        for cid in range(1, 27)
    }
    for row in rewards_md:
        cid = int(row.get('characterId') or 0)
        if cid not in per_chara:
            continue
        if int(row['highScore']) > target_cap:
            continue
        if int(row['id']) in completed_ids:
            continue
        j, _, sh, _ = _sum_box_resources(box_index, 'challenge_live_high_score', row.get('resourceBoxId'))
        per_chara[cid]['jewel'] += j
        per_chara[cid]['shard'] += sh

    items = [per_chara[cid] for cid in range(1, 27)]
    sorted_scores = sorted(scores_by_cid.values())
    median_score = sorted_scores[len(sorted_scores) // 2] if sorted_scores else 0
    return {
        'target_cap': target_cap,
        'max_score': max_reward_score,
        'median_score': median_score,
        'is_manual': is_manual,
        'jewel': sum(x['jewel'] for x in items),
        'shard': sum(x['shard'] for x in items),
        'unreached_count': sum(1 for x in items if x['jewel'] > 0 or x['shard'] > 0),
        'items': items,
    }


def _get_cached_md_index(region: str, kind: str, deps: tuple, builder):
    """按区服与依赖 MasterData 对象标识缓存只读索引，数据热更新替换对象后自动重建。"""
    cache_key = (region, kind)
    sig = tuple(id(dep) for dep in deps)
    hit = MINE_MD_CACHE.get(cache_key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    val = builder()
    MINE_MD_CACHE[cache_key] = (sig, val)
    return val


def _calc_cr_mining(
    profile: dict,
    character_ranks_md: list[dict],
    levels: list[dict],
    box_index: dict[tuple[str, int], list[dict]],
    target_override: int | None,
    *,
    cr_jewel_cache: tuple[dict[tuple[int, int], int], int] | None = None,
) -> dict:
    """按分段自动档或手动档统计角色等级可挖水晶，并列出临近下一水晶奖励的角色。"""
    cr_exp_by_lv = {
        int(row['level']): int(row['totalExp'])
        for row in levels
        if row.get('levelType') == 'character'
    }
    if cr_jewel_cache is not None:
        jewel_by_cid_rk, max_rank = cr_jewel_cache
    else:
        jewel_by_cid_rk = {}
        max_rank = 1
        for row in character_ranks_md:
            cid = int(row['characterId'])
            rk = int(row['characterRank'])
            max_rank = max(max_rank, rk)
            j = 0
            for bid in row.get('rewardResourceBoxIds') or []:
                bj, _, _, _ = _sum_box_resources(box_index, 'character_rank_reward', bid)
                j += bj
            jewel_by_cid_rk[(cid, rk)] = j

    user_chars = {
        int(row['characterId']): row
        for row in (profile.get('userCharacters') or [])
        if 'characterId' in row
    }
    ranks = [int(user_chars.get(cid, {}).get('characterRank') or 1) for cid in range(1, 27)]
    avg_rank = sum(ranks) / 26.0
    if target_override is not None:
        target_rank = min(max_rank, max(1, target_override))
        is_manual = True
    else:
        target_rank = resolve_cr_auto_target(avg_rank, max_rank)
        is_manual = False

    total_jewel = 0
    below_count = 0
    nearest_list = []

    for cid in range(1, 27):
        uc = user_chars.get(cid, {})
        cur_rk = int(uc.get('characterRank') or 1)
        cur_exp = int(uc.get('totalExp') if uc.get('totalExp') is not None else cr_exp_by_lv.get(cur_rk, 0))

        if cur_rk < target_rank:
            below_count += 1
            for rk in range(cur_rk + 1, target_rank + 1):
                total_jewel += jewel_by_cid_rk.get((cid, rk), 0)

        # 查找该角色下一个给水晶的等级，跳过 0 石档位（如尾数 3 和 8）。
        # 进度条以“上一个给石等级 → 下一个给石等级”为满格，跨无石档升级时保持单调递增。
        prev_jewel_total = cr_exp_by_lv.get(1, 0)
        for prev_rk in range(cur_rk, 0, -1):
            if jewel_by_cid_rk.get((cid, prev_rk), 0) > 0 and prev_rk in cr_exp_by_lv:
                prev_jewel_total = cr_exp_by_lv[prev_rk]
                break
        for nxt_rk in range(cur_rk + 1, max_rank + 1):
            rew_j = jewel_by_cid_rk.get((cid, nxt_rk), 0)
            if rew_j > 0 and nxt_rk in cr_exp_by_lv:
                need_exp = max(1, cr_exp_by_lv[nxt_rk] - cur_exp)
                span = max(1, cr_exp_by_lv[nxt_rk] - prev_jewel_total)
                ratio = max(0.0, min(1.0, (cur_exp - prev_jewel_total) / span))
                nearest_list.append({
                    'cid': cid,
                    'cur_rank': cur_rk,
                    'next_rank': nxt_rk,
                    'need_exp': need_exp,
                    'jewel': rew_j,
                    'ratio': ratio,
                })
                break

    nearest_list.sort(key=lambda item: (item['need_exp'], -item['jewel'], item['cid']))
    return {
        'avg_rank': avg_rank,
        'target_rank': target_rank,
        'max_rank': max_rank,
        'is_manual': is_manual,
        'jewel': total_jewel,
        'below_count': below_count,
        'nearest': nearest_list[:6],
    }


def _calc_bonds_mining(
    profile: dict,
    bonds_md: list[dict],
    bonds_rewards_md: list[dict] | None,
    levels: list[dict],
    box_index: dict[tuple[str, int], list[dict]],
    target_override: int | None,
    *,
    bonds_reward_cache: tuple[list[int], dict[int, list[tuple[int, int, int]]]] | None = None,
) -> dict:
    """按全 325 对唯一组合统计目标档位内的羁绊水晶与心愿碎片，并列出最近给石组合。"""
    bond_exp_by_lv = {
        int(row['level']): int(row['totalExp'])
        for row in levels
        if row.get('levelType') == 'bonds'
    }
    max_bond_rank = max(bond_exp_by_lv.keys(), default=75)

    if bonds_reward_cache is not None:
        unique_groups, rewards_by_group = bonds_reward_cache
    else:
        # bonds.json 含正反双向条目，须按 groupId 去重得到 325 对唯一角色组合。
        unique_groups = sorted({int(row['groupId']) for row in bonds_md if 'groupId' in row})
        rewards_by_group = defaultdict(list)
        for row in bonds_rewards_md or []:
            bgid = int(row['bondsGroupId'])
            rk = int(row['rank'])
            j, _, sh, _ = _sum_box_resources(box_index, 'bonds_reward', row.get('resourceBoxId'))
            if j > 0 or sh > 0:
                rewards_by_group[bgid].append((rk, j, sh))
        for bgid in rewards_by_group:
            rewards_by_group[bgid].sort(key=lambda item: item[0])

    if not unique_groups:
        return {
            'available': False,
            'avg_rank': 0.0,
            'target_rank': 5,
            'is_manual': target_override is not None,
            'jewel': 0,
            'shard': 0,
            'eligible_pairs': 0,
            'nearest': [],
        }

    user_cr = {
        int(row['characterId']): int(row.get('characterRank') or 1)
        for row in (profile.get('userCharacters') or [])
        if 'characterId' in row
    }
    user_bonds = {
        int(row['bondsGroupId']): (int(row.get('rank') or 0), int(row.get('exp') or 0))
        for row in (profile.get('userBonds') or [])
        if 'bondsGroupId' in row
    }

    avg_rank = sum(user_bonds.get(bgid, (0, 0))[0] for bgid in unique_groups) / len(unique_groups)
    if target_override is not None:
        target_rank = min(max_bond_rank, max(2, target_override))
        is_manual = True
    else:
        target_rank = resolve_bond_auto_target(avg_rank, max_bond_rank)
        is_manual = False

    total_jewel = 0
    total_shard = 0
    eligible_pairs = 0
    nearest_list = []

    for bgid in unique_groups:
        c1, c2 = bgid // 100 % 100, bgid % 100
        cr_cap = min(user_cr.get(c1, 1), user_cr.get(c2, 1))
        cur_rk, cur_in_lv_exp = user_bonds.get(bgid, (0, 0))
        effective_target = min(target_rank, cr_cap)

        rew_entries = rewards_by_group.get(bgid, [])
        if cur_rk < effective_target:
            pj = sum(j for rk, j, _ in rew_entries if cur_rk < rk <= effective_target)
            ps = sum(sh for rk, _, sh in rew_entries if cur_rk < rk <= effective_target)
            if pj > 0 or ps > 0:
                eligible_pairs += 1
                total_jewel += pj
                total_shard += ps

        # 查找在当前 CR 上限内可到达的下一个给水晶档位，并顺带汇总沿途心愿碎片。
        # 进度条以“上一个给石档位 → 下一个给石档位”为满格，跨无石档升级时不回退归零。
        cur_total_exp = (bond_exp_by_lv.get(cur_rk, 0) + cur_in_lv_exp) if cur_rk >= 1 else 0
        prev_jewel_total = 0
        for prk, pj, _ in rew_entries:
            if prk <= cur_rk and pj > 0 and prk in bond_exp_by_lv:
                prev_jewel_total = bond_exp_by_lv[prk]
        for rk, j, _ in rew_entries:
            if rk > cur_rk and rk <= cr_cap and j > 0 and rk in bond_exp_by_lv:
                need_exp = max(1, bond_exp_by_lv[rk] - cur_total_exp)
                along_shards = sum(sh for r2, _, sh in rew_entries if cur_rk < r2 <= rk)
                span = max(1, bond_exp_by_lv[rk] - prev_jewel_total)
                ratio = max(0.0, min(1.0, (cur_total_exp - prev_jewel_total) / span))
                nearest_list.append({
                    'c1': c1,
                    'c2': c2,
                    'cur_rank': cur_rk,
                    'next_rank': rk,
                    'need_exp': need_exp,
                    'jewel': j,
                    'shard': along_shards,
                    'ratio': ratio,
                })
                break

    nearest_list.sort(key=lambda item: (item['need_exp'], -item['cur_rank'], item['c1'], item['c2']))
    return {
        'available': bool(rewards_by_group),
        'avg_rank': avg_rank,
        'target_rank': target_rank,
        'is_manual': is_manual,
        'jewel': total_jewel,
        'shard': total_shard,
        'eligible_pairs': eligible_pairs,
        'nearest': nearest_list[:6],
    }


def _calc_reserve_summary(
    region: str,
    profile: dict,
    gacha_tickets_md: list[dict] | None,
    gacha_ceil_items_md: list[dict] | None,
    shining_info: dict,
) -> dict:
    """汇总当前抽卡储备（仅在用户显式传入储备参数时调用）。"""
    currency = profile.get('userChargedCurrency') or {}
    has_currency = 'free' in currency and 'paid' in currency
    free_jewel = int(currency.get('free') or 0) if has_currency else None
    paid_jewel = int(currency.get('paid') or 0) if has_currency else None
    total_jewel = (free_jewel + paid_jewel) if has_currency else None

    ticket_md = {row['id']: row for row in (gacha_tickets_md or []) if 'id' in row}
    tickets = []
    for row in profile.get('userGachaTickets') or []:
        qty = int(row.get('quantity') or 0)
        if qty <= 0:
            continue
        tid = int(row['gachaTicketId'])
        meta = ticket_md.get(tid, {})
        name = (meta.get('name') or f'招募券 #{tid}').replace('\n', ' ')
        tickets.append({
            'id': tid,
            'name': name,
            'quantity': qty,
            'assetbundle_name': meta.get('assetbundleName'),
        })
    tickets.sort(key=lambda item: item['id'])

    ceil_md = {row['id']: row for row in (gacha_ceil_items_md or []) if 'id' in row}
    ceil_items = []
    for row in profile.get('userGachaCeilItems') or []:
        qty = int(row.get('quantity') or 0)
        if qty <= 0:
            continue
        cid = int(row['gachaCeilItemId'])
        meta = ceil_md.get(cid, {})
        name = (meta.get('name') or f'招募贴纸 #{cid}').replace('\n', ' ')
        ceil_items.append({
            'id': cid,
            'name': name,
            'quantity': qty,
            'assetbundle_name': meta.get('assetbundleName'),
        })
    ceil_items.sort(key=lambda item: -item['quantity'])

    return {
        'has_currency': has_currency,
        'free_jewel': free_jewel,
        'paid_jewel': paid_jewel,
        'total_jewel': total_jewel,
        'pulls_from_jewel': (total_jewel // 300) if total_jewel is not None else None,
        'tickets': tickets,
        'ceil_items': ceil_items,
        'shining_medal': shining_info.get('medal_qty', 0) if region == 'cn' else 0,
    }


# ================================ 绘图辅助组件 ================================ #

def _draw_mine_progress_bar(value: int, total: int, width: int = MINE_HALF_INNER_WIDTH):
    """按 5 档分段色与刻度样式绘制进度条。"""
    ratio = max(0.0, min(1.0, value / total)) if total > 0 else 0.0
    colors = [(255, 50, 50), (255, 100, 100), (255, 150, 100), (255, 200, 100), (255, 255, 100)]
    color = (100, 255, 100, 255) if ratio >= 1 else (*colors[min(4, max(0, math.ceil(ratio * 5) - 1))], 255)
    with Frame().set_w(width).set_h(18):
        Spacer(w=width, h=14).set_bg(RoundRectBg((100, 100, 100, 255), 7))
        if ratio > 0:
            Spacer(w=max(2, int((width - 4) * ratio)), h=10).set_bg(RoundRectBg(color, 5)).set_offset((2, 2))
        for index in range(1, 5):
            tick_color = (100, 100, 100, 255) if index / 5 < ratio else (150, 150, 150, 255)
            Spacer(w=1, h=10).set_bg(FillBg(tick_color)).set_offset((2 + int((width - 4) * index / 5), 2))


def _render_composition_bar_img(
    segments: list[tuple[str, int, tuple[int, int, int, int]]],
    width: int = MINE_INNER_WIDTH,
    height: int = 14,
) -> Image.Image:
    """绘制 2 倍抗锯齿圆角分段占比条，直观呈现各来源可挖水晶结构。"""
    scale = 2
    w, h = width * scale, height * scale
    bar = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(bar)
    active = [(label, val, col) for label, val, col in segments if val > 0]
    total = sum(val for _, val, _ in active)

    if total <= 0:
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=(130, 145, 165, 95))
        return bar.resize((width, height), Image.Resampling.LANCZOS)

    gap = 4
    avail = max(1, w - gap * (len(active) - 1))
    min_seg = min(16, avail // max(1, len(active)))
    widths = [max(min_seg, round(avail * val / total)) for _, val, _ in active]
    diff = avail - sum(widths)
    if widths:
        max_idx = max(range(len(widths)), key=lambda i: widths[i])
        widths[max_idx] = max(min_seg, widths[max_idx] + diff)

    x = 0
    for (_, _, color), seg_w in zip(active, widths):
        if seg_w > 0:
            draw.rectangle((x, 0, min(w - 1, x + seg_w - 1), h - 1), fill=color)
        x += seg_w + gap

    mask = Image.new('L', (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=255)
    bar.putalpha(ImageChops.darker(bar.getchannel('A'), mask))
    return bar.resize((width, height), Image.Resampling.LANCZOS)


def _optical_text_y_offset(text: str, size: int, bold: bool = False) -> int:
    """按无下伸部基准字符计算垂直补偿，避免逗号或括号拉偏导致数字整体偏上。"""
    if not text:
        return 0
    font = get_font(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size)
    std_h = get_font_std_size(font)[1]
    # 逗号等下伸部会把整串文字的包围盒拉低，改用无下伸部基准字形保持同行基线一致。
    ref = '中汉' if any(ord(ch) > 127 for ch in text) else '0123456789'
    bbox = font.getbbox(ref, anchor='ls')
    if not bbox:
        return 0
    glyph_mid = 2 + std_h + (bbox[1] + bbox[3]) / 2.0
    box_mid = (size + 4) / 2.0
    # 半像素边界向 0 截断，避免数字相对图标向上漂移。
    return int(math.floor(box_mid - glyph_mid + 0.5))


def _draw_optical_text(
    text: str,
    size: int = 16,
    bold: bool = False,
    color=MINE_INK_PRIMARY,
) -> TextBox:
    """绘制与同排图标、圆点或进度条垂直光学居中的单行文本。"""
    return TextBox(text, _mine_style(size, bold, color)).set_text_offset((0, _optical_text_y_offset(text, size, bold)))


def _draw_icon_value(
    icon: Image.Image,
    text: str,
    size: int = 18,
    bold: bool = True,
    color=MINE_INK_PRIMARY,
    icon_size: int = 22,
    sep: int = 6,
):
    """绘制图标与光学居中单行数值的横向组合。"""
    with HSplit().set_sep(sep).set_item_align('c').set_content_align('c'):
        ImageBox(icon, size=(icon_size, icon_size))
        _draw_optical_text(text, size, bold, color)


def _format_score_wan(score: int) -> str:
    """将挑战分数格式化为保留一位小数的万分文本。"""
    if score <= 0:
        return '0分'
    if score % 10000 == 0:
        return f'{score // 10000}万'
    return f'{score / 10000:.1f}万'


def _format_score_wan_int(score: int) -> str:
    """将挑战分数截断格式化为整数万分文本，用于紧凑网格。"""
    if score <= 0:
        return '0分'
    return f'{score // 10000}万'


def _format_challenge_meta(challenge: dict) -> str:
    """统一格式化挑战区副标题，明确区分自动推荐与手动指定目标。"""
    cap = challenge['target_cap']
    cap_text = _format_score_wan(cap)
    reached = 26 - challenge['unreached_count']
    if cap >= challenge['max_score']:
        prefix = f'指定目标 {cap_text}（满档）' if challenge['is_manual'] else f'自动推荐 {cap_text}（满档）'
    elif challenge['is_manual']:
        prefix = f'指定目标 {cap_text}'
    else:
        prefix = f"自动推荐 {cap_text}（中位 {_format_score_wan_int(challenge['median_score'])}）"
    return f'{prefix}　已完成 {reached} / 26 人'


# ================================ 各区块绘制 ================================ #

def _draw_summary_panel(
    totals: dict,
    source_breakdown: list[tuple[str, str, int, tuple[int, int, int, int]]],
    icons: dict,
):
    """三列大图标敞开式总计，下方配 7 来源可挖水晶占比色条与两端分散对齐图例。"""
    metrics = (
        ('水晶', totals['jewel'], icons['jewel']),
        ('金币', totals['coin'], icons['coin']),
        ('心愿碎片', totals['shard'], icons['shard']),
    )
    pulls = totals['jewel'] // 300
    active_sources = sorted(
        [(full_name, short_name, val, color) for full_name, short_name, val, color in source_breakdown if val > 0],
        key=lambda item: -item[2],
    )
    bar_segments = [(full_name, val, color) for full_name, _, val, color in active_sources]

    def measure_legend(use_short: bool) -> list[tuple[str, str, tuple[int, int, int, int], int]]:
        bold_font = get_font(DEFAULT_BOLD_FONT, 15)
        reg_font = get_font(DEFAULT_FONT, 15)
        measured = []
        for full_name, short_name, val, color in active_sources:
            label = short_name if use_short else full_name
            pct = val / totals['jewel'] * 100 if totals['jewel'] > 0 else 0.0
            name_text = f'{label} {val:,}'
            pct_text = f'{pct:.0f}%'
            name_w = int(get_text_size(bold_font, name_text)[0] + 4)
            pct_w = int(get_text_size(reg_font, pct_text)[0] + 4)
            item_w = 10 + 5 + name_w + 5 + pct_w
            measured.append((name_text, pct_text, color, item_w))
        return measured

    def draw_legend_item(name_text: str, pct_text: str, color):
        with HSplit().set_sep(5).set_item_align('c'):
            Spacer(w=10, h=10).set_bg(RoundRectBg(color, 3))
            _draw_optical_text(name_text, 15, True, MINE_INK_BODY)
            _draw_optical_text(pct_text, 15, False, MINE_INK_MUTED)

    with VSplit().set_w(MINE_PANEL_WIDTH).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align('l'):
        with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('l'):
            TextBox('可挖资源总计', _mine_style(22, True, MINE_INK_PRIMARY))
            TextBox(f'水晶约合 {pulls:,} 抽', _mine_style(18, True, MINE_INK_BODY)).set_size((MINE_INNER_WIDTH, 34)).set_content_align('r')

        with HSplit().set_w(MINE_INNER_WIDTH).set_sep(16).set_item_align('c').set_content_align('c'):
            for label, value, icon in metrics:
                with Frame().set_w(376).set_content_align('c'):
                    with HSplit().set_sep(16).set_item_align('c'):
                        ImageBox(icon, size=(60, 60))
                        with VSplit().set_sep(4).set_item_align('l'):
                            TextBox(label, _mine_style(16, True, MINE_INK_PRIMARY))
                            TextBox(f'{value:,}', _mine_style(30, True, MINE_INK_PRIMARY))

        with VSplit().set_w(MINE_INNER_WIDTH).set_sep(10).set_item_align('l'):
            bar_img = _render_composition_bar_img(bar_segments, width=MINE_INNER_WIDTH, height=14)
            ImageBox(bar_img, size=(MINE_INNER_WIDTH, 14))
            if active_sources:
                # 优先完整名称，若单行放不下则切短称；始终在 1160px 内两端均匀摊开。
                legend_rows = measure_legend(use_short=False)
                total_w = sum(item[3] for item in legend_rows)
                min_gap = 12
                if len(legend_rows) > 1 and total_w + min_gap * (len(legend_rows) - 1) > MINE_INNER_WIDTH:
                    legend_rows = measure_legend(use_short=True)
                    total_w = sum(item[3] for item in legend_rows)

                if len(legend_rows) == 1:
                    with Frame().set_w(MINE_INNER_WIDTH).set_content_align('l'):
                        draw_legend_item(*legend_rows[0][:3])
                elif total_w + 6 * (len(legend_rows) - 1) <= MINE_INNER_WIDTH:
                    slack = MINE_INNER_WIDTH - total_w
                    base_gap, rem = divmod(slack, len(legend_rows) - 1)
                    with HSplit().set_w(MINE_INNER_WIDTH).set_sep(0).set_item_align('c'):
                        for idx, (name_text, pct_text, color, _) in enumerate(legend_rows):
                            if idx > 0:
                                Spacer(w=base_gap + (1 if idx - 1 < rem else 0), h=1)
                            draw_legend_item(name_text, pct_text, color)
                else:
                    with Flow().set_w(MINE_INNER_WIDTH).set_sep(14, 6).set_item_align('l').set_content_align('c'):
                        for name_text, pct_text, color, _ in legend_rows:
                            draw_legend_item(name_text, pct_text, color)
            else:
                TextBox('当前统计范围内的可挖水晶已全部获取', _mine_style(15, True, MINE_INK_OK))


def _draw_reserve_panel(reserve: dict, total_mine_jewel: int, reserve_icons: dict):
    """显式传入储备参数时展示当前水晶、折合抽数及带真实图标的招募票券道具。"""
    with VSplit().set_w(MINE_PANEL_WIDTH).set_padding(20).set_sep(16).set_bg(roundrect_bg()).set_item_align('l'):
        with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('l'):
            TextBox('当前抽卡储备', _mine_style(22, True, MINE_INK_PRIMARY))
            if reserve['has_currency']:
                combined_pulls = (reserve['total_jewel'] + total_mine_jewel) // 300
                TextBox(
                    f"现有可抽 {reserve['pulls_from_jewel']:,} 抽　叠加可挖合计约 {combined_pulls:,} 抽",
                    _mine_style(18, True, MINE_INK_BODY),
                ).set_size((MINE_INNER_WIDTH, 34)).set_content_align('r')

        if not reserve['has_currency']:
            TextBox('*未获取到水晶余额字段，无法展示水晶储备', _mine_style(18, color=RED))
        else:
            cols = (
                ('免费水晶', f"{reserve['free_jewel']:,}"),
                ('付费水晶', f"{reserve['paid_jewel']:,}"),
                ('现有合计', f"{reserve['total_jewel']:,}"),
                ('折合抽数', f"{reserve['pulls_from_jewel']:,} 抽"),
            )
            with HSplit().set_w(MINE_INNER_WIDTH).set_sep(12).set_item_align('c').set_content_align('c'):
                for label, val_text in cols:
                    with VSplit().set_w(281).set_padding((12, 10)).set_sep(4).set_content_and_item_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 9)):
                        TextBox(label, _mine_style(15, True, MINE_INK_BODY))
                        TextBox(val_text, _mine_style(22, True, MINE_INK_PRIMARY))

        entries = []
        for item in reserve['tickets'][:6]:
            entries.append((reserve_icons.get(('ticket', item['id']), UNKNOWN_IMG), f"{item['name']} ×{item['quantity']:,}"))
        for item in reserve['ceil_items'][:3]:
            entries.append((reserve_icons.get(('ceil', item['id']), UNKNOWN_IMG), f"{item['name']} ×{item['quantity']:,}"))
        if reserve['shining_medal'] > 0:
            entries.append((reserve_icons.get(('medal', SHINING_MEDAL_MATERIAL_ID), UNKNOWN_IMG), f"闪耀徽章 ×{reserve['shining_medal']:,}"))

        if entries:
            with Flow().set_w(MINE_INNER_WIDTH).set_sep(12, 10).set_item_align('l').set_content_align('l'):
                for icon, label in entries:
                    with HSplit().set_padding((10, 6)).set_sep(8).set_item_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 9)):
                        ImageBox(icon, size=(30, 30), image_size_mode='fit')
                        _draw_optical_text(label, 15, False, MINE_INK_BODY)


def _draw_story_panel(story: dict, icons: dict):
    """左栏（592px）：游戏剧情，采用 2×2 等宽等高毛玻璃子卡。"""
    inner_w = MINE_HALF_INNER_WIDTH
    with VSplit().set_w(MINE_HALF_WIDTH).set_padding(18).set_sep(14).set_item_align('l'):
        with Frame().set_size((inner_w, 34)).set_content_align('l'):
            TextBox('游戏剧情', _mine_style(22, True, MINE_INK_PRIMARY))
            with Frame().set_size((inner_w, 34)).set_content_align('r'):
                _draw_icon_value(icons['jewel'], f"{story['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        if not story['available']:
            TextBox('*未获取到剧情进度数据，已跳过统计', _mine_style(15, color=RED), use_real_line_count=True).set_w(inner_w)
            return

        tiles = (
            ('主线剧情', f"未读 {story['unit_unread_eps']} 话" if story['unit_unread_eps'] else '已全部获取', story['unit_jewel']),
            (
                '当期活动',
                f"未读 {story['current_unread_eps']} 话" if story['current_unread_eps'] else ('已全部获取' if story['current_event_name'] else '无进行中活动'),
                story['current_jewel'],
            ),
            ('往期未读活动', f"整期未读 {story['past_unread_events']} 期" if story['past_unread_events'] else '已全部获取', story['past_jewel']),
            ('有效特别剧情', f"未读 {story['special_unread_eps']} 话" if story['special_unread_eps'] else '已全部获取', story['special_jewel']),
        )
        with VSplit().set_w(inner_w).set_sep(12).set_item_align('l'):
            for start in (0, 2):
                with HSplit().set_w(inner_w).set_sep(12).set_item_align('c'):
                    for label, detail, jewel in tiles[start:start + 2]:
                        with VSplit().set_size((272, 74)).set_padding((14, 10)).set_sep(6).set_item_align('l').set_content_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 9)):
                            TextBox(label, _mine_style(15, True, MINE_INK_BODY))
                            with Frame().set_size((244, 26)).set_content_align('l'):
                                if jewel > 0:
                                    _draw_icon_value(icons['jewel'], f'{jewel:,}', size=18, color=MINE_INK_PRIMARY, icon_size=20, sep=5)
                                    _draw_optical_text(detail, 15, False, MINE_INK_MUTED).set_size((244, 26)).set_content_align('r')
                                else:
                                    color = MINE_INK_OK if detail == '已全部获取' else MINE_INK_MUTED
                                    TextBox(detail, _mine_style(18, True, color))


def _draw_area_talk_panel(talk: dict, icons: dict):
    """右栏（592px）：区域对话进度条配 2 张等宽状态子卡，底边与左栏游戏剧情对齐。"""
    inner_w = MINE_HALF_INNER_WIDTH
    # 左栏游戏剧情内容高 34 + 14 + 74 + 12 + 74 = 208px；右栏以 34 + 16 + 48 + 16 + 94 = 208px 精确齐平。
    with VSplit().set_w(MINE_HALF_WIDTH).set_padding(18).set_sep(16).set_item_align('l'):
        with Frame().set_size((inner_w, 34)).set_content_align('l'):
            TextBox('区域对话', _mine_style(22, True, MINE_INK_PRIMARY))
            with Frame().set_size((inner_w, 34)).set_content_align('r'):
                _draw_icon_value(icons['jewel'], f"{talk['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        if not talk['available']:
            TextBox('*未获取到区域对话数据，已跳过统计', _mine_style(15, color=RED), use_real_line_count=True).set_w(inner_w)
            return

        with VSplit().set_w(inner_w).set_sep(8).set_item_align('l'):
            _draw_mine_progress_bar(talk['read'], talk['total'], width=inner_w)
            ratio_text = f"{talk['read'] / talk['total']:.1%}" if talk['total'] else '0.0%'
            with Frame().set_size((inner_w, 22)).set_content_align('l'):
                TextBox(f"常驻已读 {talk['read']:,} / {talk['total']:,} ({ratio_text})", _mine_style(15, color=MINE_INK_BODY))
                TextBox(f"未读 {talk['unread']:,} 条", _mine_style(15, True, MINE_INK_PRIMARY)).set_size((inner_w, 22)).set_content_align('r')

        if talk['has_unlock_info']:
            cards = (
                ('当前已解锁未读', talk['unlocked_unread'], talk['unlocked_unread'] * AREA_TALK_JEWEL),
                ('待前置解锁', talk['locked_unread'], talk['locked_unread'] * AREA_TALK_JEWEL),
            )
            with HSplit().set_w(inner_w).set_sep(12).set_item_align('c'):
                for label, cnt, jewel in cards:
                    with VSplit().set_size((272, 94)).set_padding((16, 14)).set_sep(10).set_item_align('l').set_content_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 9)):
                        TextBox(label, _mine_style(15, True, MINE_INK_BODY))
                        with Frame().set_size((240, 28)).set_content_align('l'):
                            if jewel > 0:
                                _draw_icon_value(icons['jewel'], f'{jewel:,}', size=18, color=MINE_INK_PRIMARY, icon_size=20, sep=5)
                            else:
                                _draw_optical_text('—', 18, False, MINE_INK_ZERO)
                            _draw_optical_text(f'{cnt:,} 条', 15, False, MINE_INK_MUTED).set_size((240, 28)).set_content_align('r')
        else:
            with VSplit().set_size((inner_w, 94)).set_padding((16, 14)).set_sep(10).set_item_align('l').set_content_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 9)):
                TextBox('常驻未读对话', _mine_style(15, True, MINE_INK_BODY))
                with Frame().set_size((inner_w - 32, 28)).set_content_align('l'):
                    _draw_icon_value(icons['jewel'], f"{talk['jewel']:,}", size=18, color=MINE_INK_PRIMARY, icon_size=20, sep=5)
                    _draw_optical_text(f"{talk['unread']:,} 条", 15, False, MINE_INK_MUTED).set_size((inner_w - 32, 28)).set_content_align('r')


def _draw_music_panel(music_data: dict, icons: dict):
    """打歌奖励：标题栏内置评级胶囊，主体为 6 难度等宽子卡并附 4 张各等级FC奖励分布卡。"""
    totals = music_data['totals']
    row_by_key = {row['key']: row for row in music_data['rows']}
    rank_row = row_by_key.get('rank', {'jewel': 0, 'coin': 0, 'shard': 0})
    level_tiers = music_data.get('level_tiers') or []

    with VSplit().set_w(MINE_PANEL_WIDTH).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align('l'):
        with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('l'):
            with HSplit().set_sep(14).set_item_align('c'):
                TextBox('打歌奖励', _mine_style(22, True, MINE_INK_PRIMARY))
                TextBox(f"有效曲目 {music_data['music_count']} 首", _mine_style(15, color=MINE_INK_BODY))
                with HSplit().set_padding((10, 4)).set_sep(6).set_item_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 8)):
                    _draw_optical_text('评级 C～S', 15, True, MINE_INK_BODY)
                    if rank_row['jewel'] > 0:
                        _draw_icon_value(icons['jewel'], f"{rank_row['jewel']:,}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=4)
                    else:
                        _draw_optical_text('已全部获取', 15, True, MINE_INK_OK)
            with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('r'):
                with HSplit().set_sep(20).set_item_align('c'):
                    _draw_icon_value(icons['jewel'], f"{totals['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)
                    _draw_icon_value(icons['coin'], f"{totals['coin']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)
                    _draw_icon_value(icons['shard'], f"{totals['shard']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        # 6 张 185×114 等宽等高难度卡片（6 * 185 + 5 * 10 = 1160px），首行次行统一字号、字重与墨色。
        with HSplit().set_w(MINE_INNER_WIDTH).set_sep(10).set_item_align('c'):
            for diff in DIFF_ORDER:
                row = row_by_key.get(diff, {'jewel': 0, 'coin': 0, 'shard': 0})
                with VSplit().set_size((185, 114)).set_padding((12, 11)).set_sep(8).set_item_align('l').set_content_align('lt').set_bg(RoundRectBg(MINE_CARD_BG, 10)):
                    TextBox(DIFF_LABELS[diff], _mine_style(15, True, WHITE)).set_size((161, 28)).set_content_align('c').set_bg(RoundRectBg(DIFF_COLORS[diff], 6))
                    if diff in ('easy', 'normal'):
                        if row['coin'] > 0:
                            with Frame().set_size((161, 56)).set_content_align('l'):
                                _draw_icon_value(icons['coin'], f"{row['coin']:,}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=6)
                        else:
                            with Frame().set_size((161, 56)).set_content_align('c'):
                                _draw_optical_text('已全部获取', 16, True, MINE_INK_OK)
                    elif diff == 'append':
                        if row['shard'] == 0 and row['coin'] == 0:
                            with Frame().set_size((161, 56)).set_content_align('c'):
                                _draw_optical_text('已全部获取', 16, True, MINE_INK_OK)
                        else:
                            with Frame().set_size((161, 56)).set_content_align('l'):
                                with VSplit().set_w(161).set_sep(7).set_item_align('l'):
                                    if row['shard'] > 0:
                                        _draw_icon_value(icons['shard'], f"{row['shard']:,}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=6)
                                    else:
                                        _draw_optical_text('碎片已全部获取', 15, True, MINE_INK_OK)
                                    if row['coin'] > 0:
                                        _draw_icon_value(icons['coin'], f"{row['coin']:,}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=6)
                    else:
                        if row['jewel'] == 0 and row['coin'] == 0:
                            with Frame().set_size((161, 56)).set_content_align('c'):
                                _draw_optical_text('已全部获取', 16, True, MINE_INK_OK)
                        else:
                            with Frame().set_size((161, 56)).set_content_align('l'):
                                with VSplit().set_w(161).set_sep(7).set_item_align('l'):
                                    if row['jewel'] > 0:
                                        _draw_icon_value(icons['jewel'], f"{row['jewel']:,}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=6)
                                    else:
                                        _draw_optical_text('水晶已全部获取', 15, True, MINE_INK_OK)
                                    if row['coin'] > 0:
                                        _draw_icon_value(icons['coin'], f"{row['coin']:,}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=6)

        if level_tiers and any(val > 0 for _, val in level_tiers):
            tier_total = sum(val for _, val in level_tiers)
            with Frame().set_size((MINE_INNER_WIDTH, 22)).set_content_align('l'):
                TextBox('各等级FC奖励', _mine_style(15, True, MINE_INK_BODY))
                TextBox('逐级明细见“/打歌奖励”', _mine_style(15, color=MINE_INK_MUTED)).set_size((MINE_INNER_WIDTH, 22)).set_content_align('r')
            # 4 张 281px 等宽可视化等级段子卡（4 * 281 + 3 * 12 = 1160px），配比例进度条。
            with HSplit().set_w(MINE_INNER_WIDTH).set_sep(12).set_item_align('c'):
                for idx, (tier_label, tier_val) in enumerate(level_tiers):
                    accent = MINE_LEVEL_TIER_COLORS[idx % len(MINE_LEVEL_TIER_COLORS)]
                    ratio = tier_val / tier_total if tier_total > 0 else 0.0
                    pct = ratio * 100
                    with VSplit().set_w(281).set_padding((14, 10)).set_sep(8).set_item_align('l').set_bg(RoundRectBg(MINE_CARD_BG, 10)):
                        with Frame().set_size((253, 22)).set_content_align('l'):
                            with HSplit().set_sep(6).set_item_align('c'):
                                Spacer(w=10, h=10).set_bg(RoundRectBg(accent, 3))
                                _draw_optical_text(tier_label, 15, True, MINE_INK_BODY)
                                _draw_optical_text(f'{pct:.0f}%', 14, False, MINE_INK_MUTED)
                            with Frame().set_size((253, 22)).set_content_align('r'):
                                if tier_val > 0:
                                    _draw_icon_value(icons['jewel'], f'{tier_val:,}', size=17, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=4)
                                else:
                                    _draw_optical_text('已全部获取', 15, True, MINE_INK_OK)
                        with Frame().set_size((253, 6)):
                            Spacer(w=253, h=6).set_bg(RoundRectBg((100, 100, 100, 95), 3))
                            if ratio > 0:
                                Spacer(w=max(6, int(253 * ratio)), h=6).set_bg(RoundRectBg(accent, 3))


def _draw_bare_rarity_badge(rarity_key: str, icons: dict, star_size: int = 20):
    """直接在浅底绘制官方星标或生日蝴蝶结图标。"""
    star_counts = {'rarity_1': 1, 'rarity_2': 2, 'rarity_3': 3, 'rarity_4': 4}
    if rarity_key in star_counts:
        with HSplit().set_sep(2).set_item_align('c'):
            for _ in range(star_counts[rarity_key]):
                ImageBox(icons['star'], size=(star_size, star_size))
    else:
        with HSplit().set_sep(5).set_item_align('c'):
            ImageBox(icons['birthday_ribbon'], size=(star_size, star_size))
            _draw_optical_text('生日', 15, True, MINE_INK_BODY)


def _draw_card_episode_panel(card_ep: dict, icons: dict):
    """卡牌剧情：固定 5 行裸星标单行子卡与底栏合计，所有水晶数值均配水晶图标，已清空星级显示 0 与“已全部获取”。"""
    totals = card_ep['totals']
    total_med = math.ceil(totals['exp_need'] / PRACTICE_TICKET_MEDIUM_EXP) if totals['exp_need'] else 0
    total_large = math.ceil(totals['exp_need'] / PRACTICE_TICKET_LARGE_EXP) if totals['exp_need'] else 0

    def draw_stage_cell(width: int, label: str, jewel: int):
        with Frame().set_size((width, 28)).set_content_align('l'):
            with HSplit().set_sep(5).set_item_align('c'):
                _draw_optical_text(label, 15, False, MINE_INK_BODY)
                if jewel > 0:
                    _draw_icon_value(icons['jewel'], f'{jewel:,}', size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=17, sep=3)
                else:
                    _draw_icon_value(icons['jewel'], '0', size=16, bold=False, color=MINE_INK_ZERO, icon_size=17, sep=3)

    with VSplit().set_w(MINE_PANEL_WIDTH).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align('l'):
        with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('l'):
            TextBox('卡牌剧情', _mine_style(22, True, MINE_INK_PRIMARY))
            with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('r'):
                _draw_icon_value(icons['jewel'], f"{totals['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        with VSplit().set_w(MINE_INNER_WIDTH).set_sep(8).set_item_align('l'):
            for row in card_ep['rows']:
                row_jewel = row['ep1_jewel'] + row['ep2_ready_jewel'] + row['ep2_locked_jewel']
                all_done = row_jewel == 0
                with Frame().set_size((MINE_INNER_WIDTH, 48)).set_padding((16, 10)).set_bg(RoundRectBg(MINE_CARD_BG, 10)).set_content_align('l'):
                    with Frame().set_size((MINE_INNER_WIDTH - 32, 28)).set_content_align('l'):
                        with HSplit().set_sep(10).set_item_align('c'):
                            with Frame().set_size((102, 28)).set_content_align('l'):
                                _draw_bare_rarity_badge(row['rarity'], icons, star_size=22)
                            with Frame().set_size((106, 28)).set_content_align('l'):
                                _draw_icon_value(
                                    icons['jewel'],
                                    f'{row_jewel:,}',
                                    size=17,
                                    bold=True,
                                    color=MINE_INK_ZERO if all_done else MINE_INK_PRIMARY,
                                    icon_size=19,
                                    sep=5,
                                )
                            if all_done:
                                _draw_optical_text('已全部获取', 16, True, MINE_INK_OK)
                            else:
                                draw_stage_cell(144, '前篇', row['ep1_jewel'])
                                draw_stage_cell(174, '后篇可读', row['ep2_ready_jewel'])
                                draw_stage_cell(200, '后篇待满级', row['ep2_locked_jewel'])
                        if not all_done and row['exp_need'] > 0:
                            with Frame().set_size((MINE_INNER_WIDTH - 32, 28)).set_content_align('r'):
                                med = math.ceil(row['exp_need'] / PRACTICE_TICKET_MEDIUM_EXP)
                                with HSplit().set_sep(5).set_item_align('c'):
                                    _draw_optical_text('升级需', 14, False, MINE_INK_BODY)
                                    ticket_text = f'{med:,} 中级'
                                    if row['need_train'] > 0:
                                        ticket_text += f"　待特训 {row['need_train']}"
                                    _draw_icon_value(icons['ticket2'], ticket_text, size=14, bold=False, color=MINE_INK_BODY, icon_size=18, sep=4)

        if totals['jewel'] > 0:
            with Frame().set_w(MINE_INNER_WIDTH).set_padding((16, 10)).set_bg(RoundRectBg(MINE_CARD_BG_EMPHASIS, 10)).set_content_align('l'):
                with Frame().set_size((MINE_INNER_WIDTH - 32, 28)).set_content_align('l'):
                    with HSplit().set_sep(10).set_item_align('c'):
                        with Frame().set_size((102, 28)).set_content_align('l'):
                            _draw_optical_text('合计', 16, True, MINE_INK_PRIMARY)
                        with Frame().set_size((106, 28)).set_content_align('l'):
                            _draw_icon_value(icons['jewel'], f"{totals['jewel']:,}", size=17, bold=True, color=MINE_INK_PRIMARY, icon_size=19, sep=5)
                        draw_stage_cell(144, '前篇', totals['ep1_jewel'])
                        draw_stage_cell(174, '后篇可读', totals['ep2_ready_jewel'])
                        draw_stage_cell(200, '后篇待满级', totals['ep2_locked_jewel'])
                    with Frame().set_size((MINE_INNER_WIDTH - 32, 28)).set_content_align('r'):
                        if total_med > 0:
                            with HSplit().set_sep(5).set_item_align('c'):
                                _draw_optical_text('升级需', 14, True, MINE_INK_BODY)
                                exp_summary = f'{total_med:,} 中级（高级 {total_large:,}）'
                                if totals['need_train'] > 0:
                                    exp_summary += f"　待特训 {totals['need_train']}"
                                _draw_icon_value(icons['ticket2'], exp_summary, size=14, bold=True, color=MINE_INK_BODY, icon_size=19, sep=5)
                        else:
                            _draw_optical_text('无需额外投入乐谱', 15, True, MINE_INK_OK)


def _draw_challenge_panel_compact(challenge: dict, icons: dict):
    """挑战分数奖励默认视图：完成进度条配最接近目标分的 6 名角色冲刺卡。"""
    cap = challenge['target_cap']
    reached = 26 - challenge['unreached_count']
    meta_text = _format_challenge_meta(challenge)

    candidates = [item for item in challenge['items'] if item['jewel'] > 0 or item['shard'] > 0]
    candidates.sort(key=lambda item: (-item['high_score'], -(item['jewel'] + item['shard']), item['cid']))
    top_items = candidates[:6]

    with VSplit().set_w(MINE_PANEL_WIDTH).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align('l'):
        with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('l'):
            with HSplit().set_sep(16).set_item_align('b'):
                TextBox('挑战分数奖励', _mine_style(22, True, MINE_INK_PRIMARY))
                TextBox(meta_text, _mine_style(15, color=MINE_INK_BODY))
            with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('r'):
                with HSplit().set_sep(20).set_item_align('c'):
                    _draw_icon_value(icons['jewel'], f"{challenge['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)
                    _draw_icon_value(icons['shard'], f"{challenge['shard']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        _draw_mine_progress_bar(reached, 26, width=MINE_INNER_WIDTH)

        if not top_items:
            TextBox('全部 26 名角色已完成当前目标分', _mine_style(18, True, MINE_INK_OK))
            return

        with Frame().set_size((MINE_INNER_WIDTH, 22)).set_content_align('l'):
            TextBox('最接近当前目标分的角色', _mine_style(15, True, MINE_INK_BODY))
            TextBox('完整 26 人见“/挖矿 详览”或“/挑战信息”', _mine_style(15, color=MINE_INK_MUTED)).set_size((MINE_INNER_WIDTH, 22)).set_content_align('r')
        with VSplit().set_w(MINE_INNER_WIDTH).set_sep(12).set_item_align('l'):
            for start in range(0, len(top_items), 3):
                with HSplit().set_w(MINE_INNER_WIDTH).set_sep(16).set_item_align('c'):
                    for item in top_items[start:start + 3]:
                        ratio = max(0.0, min(1.0, item['high_score'] / cap)) if cap > 0 else 0.0
                        bar_color = get_education_progress_color(ratio)
                        with HSplit().set_size((376, 76)).set_padding((14, 10)).set_sep(12).set_item_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 10)):
                            ImageBox(get_chara_icon_by_chara_id(item['cid']), size=(46, 46))
                            with VSplit().set_w(290).set_sep(7).set_item_align('l'):
                                with Frame().set_size((290, 24)).set_content_align('l'):
                                    _draw_optical_text(_format_score_wan(item['high_score']), 18, True, MINE_INK_PRIMARY)
                                    with Frame().set_size((290, 24)).set_content_align('r'):
                                        with HSplit().set_sep(12).set_item_align('c'):
                                            if item['jewel'] > 0 or item['shard'] == 0:
                                                _draw_icon_value(icons['jewel'], f"{item['jewel']:,}", size=17, bold=True, color=MINE_INK_PRIMARY, icon_size=19, sep=4)
                                            if item['shard'] > 0:
                                                _draw_icon_value(icons['shard'], f"{item['shard']:,}", size=17, bold=True, color=MINE_INK_PRIMARY, icon_size=19, sep=4)
                                with Frame().set_size((290, 10)):
                                    Spacer(w=290, h=10).set_bg(RoundRectBg((100, 100, 100, 145), 5))
                                    if ratio > 0:
                                        Spacer(w=max(4, int(286 * ratio)), h=6).set_bg(RoundRectBg(bar_color, 3)).set_offset((2, 2))


def _draw_challenge_panel_all26_5plus1(challenge: dict, icons: dict):
    """挑战分数奖励详览视图：5 团等高并排配底部虚拟歌手通栏，全员统一两行结构。"""
    cap = challenge['target_cap']
    meta_text = _format_challenge_meta(challenge)
    item_by_cid = {item['cid']: item for item in challenge['items']}

    human_units = (
        ('light_sound', 'L/n', (1, 2, 3, 4)),
        ('idol', 'MMJ', (5, 6, 7, 8)),
        ('street', 'VBS', (9, 10, 11, 12)),
        ('theme_park', 'WxS', (13, 14, 15, 16)),
        ('school_refusal', '25时', (17, 18, 19, 20)),
    )
    vs_cids = (21, 22, 23, 24, 25, 26)

    def draw_chara_cell(cid: int, cell_w: int, avatar_size: int = 38):
        item = item_by_cid[cid]
        done = item['jewel'] == 0 and item['shard'] == 0
        text_w = cell_w - avatar_size - 8
        ratio = 1.0 if done else (max(0.0, min(1.0, item['high_score'] / cap)) if cap > 0 else 0.0)
        bar_color = (70, 195, 95, 255) if done else get_education_progress_color(ratio)
        score_text = _format_score_wan_int(item['high_score'])
        score_w = 44
        bar_w = text_w - score_w - 6
        with HSplit().set_w(cell_w).set_sep(8).set_item_align('c'):
            ImageBox(get_chara_icon_by_chara_id(cid), size=(avatar_size, avatar_size))
            with VSplit().set_w(text_w).set_sep(3).set_item_align('l'):
                with Frame().set_size((text_w, 20)).set_content_align('l'):
                    if done:
                        with HSplit().set_sep(6).set_item_align('c'):
                            _draw_icon_value(icons['jewel'], '0', size=15, bold=True, color=MINE_INK_ZERO, icon_size=16, sep=3)
                            _draw_optical_text('已完成', 14, True, MINE_INK_OK)
                    else:
                        with HSplit().set_sep(8).set_item_align('c'):
                            if item['jewel'] > 0 or item['shard'] == 0:
                                _draw_icon_value(icons['jewel'], str(item['jewel']), size=15, bold=True, color=MINE_INK_PRIMARY, icon_size=16, sep=3)
                            if item['shard'] > 0:
                                _draw_icon_value(icons['shard'], str(item['shard']), size=15, bold=True, color=MINE_INK_PRIMARY, icon_size=16, sep=3)
                with HSplit().set_w(text_w).set_sep(6).set_item_align('c'):
                    with Frame().set_size((bar_w, 6)):
                        Spacer(w=bar_w, h=6).set_bg(RoundRectBg((100, 100, 100, 120), 3))
                        if ratio > 0:
                            Spacer(w=max(4, int((bar_w - 2) * ratio)), h=4).set_bg(RoundRectBg(bar_color, 2)).set_offset((1, 1))
                    _draw_optical_text(score_text, 13, False, MINE_INK_MUTED).set_w(score_w).set_content_align('r')

    with VSplit().set_w(MINE_PANEL_WIDTH).set_padding(20).set_sep(14).set_bg(roundrect_bg()).set_item_align('l'):
        with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('l'):
            with HSplit().set_sep(16).set_item_align('b'):
                TextBox('挑战分数奖励', _mine_style(22, True, MINE_INK_PRIMARY))
                TextBox(meta_text, _mine_style(15, color=MINE_INK_BODY))
            with Frame().set_size((MINE_INNER_WIDTH, 34)).set_content_align('r'):
                with HSplit().set_sep(20).set_item_align('c'):
                    _draw_icon_value(icons['jewel'], f"{challenge['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)
                    _draw_icon_value(icons['shard'], f"{challenge['shard']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        # 上排 5 个人类组合等宽并排（5 * 224 + 4 * 10 = 1160px），栏头只留团名与完成进度。
        with HSplit().set_w(MINE_INNER_WIDTH).set_sep(10).set_item_align('lt').set_item_bg(RoundRectBg(MINE_CARD_BG, 10)):
            for unit, unit_label, cids in human_units:
                unit_done = sum(1 for c in cids if item_by_cid[c]['jewel'] == 0 and item_by_cid[c]['shard'] == 0)
                with VSplit().set_w(224).set_padding((12, 12)).set_sep(10).set_item_align('l'):
                    with Frame().set_size((200, 26)).set_content_align('l'):
                        with HSplit().set_sep(6).set_item_align('c'):
                            ImageBox(get_unit_icon(unit), size=(24, 24))
                            _draw_optical_text(unit_label, 15, True, MINE_INK_BODY)
                        with Frame().set_size((200, 26)).set_content_align('r'):
                            if unit_done == len(cids):
                                _draw_optical_text(f'{unit_done}/{len(cids)}', 15, True, MINE_INK_OK)
                            else:
                                _draw_optical_text(f'{unit_done}/{len(cids)}', 14, False, MINE_INK_MUTED)
                    with VSplit().set_w(200).set_sep(10).set_item_align('l'):
                        for cid in cids:
                            draw_chara_cell(cid, 200)

        # 底部虚拟歌手通栏（6 * 182 + 5 * 8 = 1132px），6 人单行齐平。
        vs_done = sum(1 for c in vs_cids if item_by_cid[c]['jewel'] == 0 and item_by_cid[c]['shard'] == 0)
        vs_j = sum(item_by_cid[c]['jewel'] for c in vs_cids)
        vs_s = sum(item_by_cid[c]['shard'] for c in vs_cids)
        with VSplit().set_w(MINE_INNER_WIDTH).set_padding((14, 12)).set_sep(10).set_bg(RoundRectBg(MINE_CARD_BG, 10)).set_item_align('l'):
            with Frame().set_size((1132, 26)).set_content_align('l'):
                with HSplit().set_sep(8).set_item_align('c'):
                    ImageBox(get_unit_icon('piapro'), size=(24, 24))
                    _draw_optical_text('虚拟歌手', 15, True, MINE_INK_BODY)
                    _draw_optical_text(
                        f'{vs_done}/{len(vs_cids)}',
                        15 if vs_done == len(vs_cids) else 14,
                        vs_done == len(vs_cids),
                        MINE_INK_OK if vs_done == len(vs_cids) else MINE_INK_MUTED,
                    )
                with Frame().set_size((1132, 26)).set_content_align('r'):
                    if vs_j > 0 or vs_s > 0:
                        with HSplit().set_sep(12).set_item_align('c'):
                            if vs_j > 0:
                                _draw_icon_value(icons['jewel'], f'{vs_j:,}', size=15, bold=True, color=MINE_INK_PRIMARY, icon_size=17, sep=4)
                            if vs_s > 0:
                                _draw_icon_value(icons['shard'], f'{vs_s:,}', size=15, bold=True, color=MINE_INK_PRIMARY, icon_size=17, sep=4)
            with HSplit().set_w(1132).set_sep(8).set_item_align('c'):
                for cid in vs_cids:
                    draw_chara_cell(cid, 182, avatar_size=36)


def _draw_cr_panel(
    cr_data: dict,
    icons: dict,
    chara_colors: dict[int, tuple[int, int, int, int]] | None = None,
):
    """左栏（592px）：角色等级目标汇总与临近水晶奖励的 6 张统一子卡。"""
    inner_w = MINE_HALF_INNER_WIDTH
    target_tag = '指定' if cr_data['is_manual'] else '推荐'
    meta_text = f"平均 Lv.{cr_data['avg_rank']:.1f} → {target_tag} Lv.{cr_data['target_rank']}　待补齐 {cr_data['below_count']} 人"
    with VSplit().set_w(MINE_HALF_WIDTH).set_padding(18).set_sep(12).set_item_align('l'):
        with Frame().set_size((inner_w, 34)).set_content_align('l'):
            TextBox('角色等级（CR）', _mine_style(22, True, MINE_INK_PRIMARY))
            with Frame().set_size((inner_w, 34)).set_content_align('r'):
                _draw_icon_value(icons['jewel'], f"{cr_data['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        if not cr_data['nearest']:
            TextBox(meta_text, _mine_style(15, color=MINE_INK_BODY))
            TextBox('全部角色已达到当前最高等级', _mine_style(18, True, MINE_INK_OK))
            return

        with Frame().set_size((inner_w, 22)).set_content_align('l'):
            TextBox(meta_text, _mine_style(15, color=MINE_INK_BODY))
            TextBox('临近水晶奖励', _mine_style(15, True, MINE_INK_BODY)).set_size((inner_w, 22)).set_content_align('r')
        with VSplit().set_w(inner_w).set_sep(8).set_item_align('l'):
            for item in cr_data['nearest']:
                bar_color = (chara_colors or {}).get(item['cid'], (90, 175, 230, 255))
                ratio = float(item.get('ratio', 0.0))
                with HSplit().set_size((inner_w, 64)).set_padding((14, 8)).set_sep(12).set_item_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 9)):
                    ImageBox(get_chara_icon_by_chara_id(item['cid']), size=(42, 42))
                    with VSplit().set_w(368).set_sep(6).set_item_align('l'):
                        with HSplit().set_sep(10).set_item_align('b'):
                            TextBox(f"Lv.{item['cur_rank']} → Lv.{item['next_rank']}", _mine_style(18, True, MINE_INK_PRIMARY))
                            TextBox(f"差 {item['need_exp']:,} 经验", _mine_style(15, color=MINE_INK_MUTED))
                        with Frame().set_size((346, 8)):
                            Spacer(w=346, h=8).set_bg(RoundRectBg((100, 100, 100, 130), 4))
                            if ratio > 0:
                                Spacer(w=max(4, int(342 * ratio)), h=6).set_bg(RoundRectBg(bar_color, 3)).set_offset((2, 1))
                    with Frame().set_w(94).set_content_align('r'):
                        _draw_icon_value(icons['jewel'], f"+{item['jewel']}", size=18, bold=True, color=MINE_INK_PRIMARY, icon_size=20, sep=5)


def _draw_bonds_panel(bonds: dict, icons: dict, chara_colors: dict[int, tuple[int, int, int, int]]):
    """右栏（592px）：羁绊奖励目标汇总与临近水晶奖励的 6 张统一子卡。"""
    inner_w = MINE_HALF_INNER_WIDTH
    target_tag = '指定' if bonds['is_manual'] else '推荐'
    meta_text = f"平均 Lv.{bonds['avg_rank']:.2f} → {target_tag} Lv.{bonds['target_rank']}　涉及 {bonds['eligible_pairs']} 对"
    with VSplit().set_w(MINE_HALF_WIDTH).set_padding(18).set_sep(12).set_item_align('l'):
        with Frame().set_size((inner_w, 34)).set_content_align('l'):
            TextBox('羁绊奖励', _mine_style(22, True, MINE_INK_PRIMARY))
            with Frame().set_size((inner_w, 34)).set_content_align('r'):
                with HSplit().set_sep(16).set_item_align('c'):
                    _draw_icon_value(icons['jewel'], f"{bonds['jewel']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)
                    _draw_icon_value(icons['shard'], f"{bonds['shard']:,}", size=22, color=MINE_INK_PRIMARY, icon_size=24)

        if not bonds['available']:
            TextBox(meta_text, _mine_style(15, color=MINE_INK_BODY))
            TextBox('*当前区服暂无羁绊奖励数据，暂无法计算', _mine_style(15, color=RED))
            return

        if not bonds['nearest']:
            TextBox(meta_text, _mine_style(15, color=MINE_INK_BODY))
            TextBox('当前 CR 上限内暂无待领取水晶的羁绊组合', _mine_style(18, color=MINE_INK_MUTED))
            return

        with Frame().set_size((inner_w, 22)).set_content_align('l'):
            TextBox(meta_text, _mine_style(15, color=MINE_INK_BODY))
            TextBox('临近水晶奖励', _mine_style(15, True, MINE_INK_BODY)).set_size((inner_w, 22)).set_content_align('r')
        with VSplit().set_w(inner_w).set_sep(8).set_item_align('l'):
            for item in bonds['nearest']:
                c1, c2 = item['c1'], item['c2']
                col1 = chara_colors.get(c1, (100, 170, 220, 255))
                col2 = chara_colors.get(c2, (160, 130, 220, 255))
                with HSplit().set_size((inner_w, 64)).set_padding((14, 8)).set_sep(12).set_item_align('c').set_bg(RoundRectBg(MINE_CARD_BG, 9)):
                    with Frame().set_size((66, 42)).set_content_align('c'):
                        ImageBox(get_chara_icon_by_chara_id(c1), size=(38, 38)).set_offset((-12, 0))
                        ImageBox(get_chara_icon_by_chara_id(c2), size=(38, 38)).set_offset((12, 0))
                    with VSplit().set_w(334).set_sep(6).set_item_align('l'):
                        with HSplit().set_sep(10).set_item_align('b'):
                            TextBox(f"Lv.{item['cur_rank']} → Lv.{item['next_rank']}", _mine_style(18, True, MINE_INK_PRIMARY))
                            TextBox(f"差 {item['need_exp']:,} 经验", _mine_style(15, color=MINE_INK_MUTED))
                        with Frame().set_size((316, 8)):
                            Spacer(w=316, h=8).set_bg(RoundRectBg((100, 100, 100, 130), 4))
                            if item['ratio'] > 0:
                                grad = LinearGradient(c1=col1, c2=col2, p1=(0, 0.5), p2=(1, 0.5))
                                Spacer(w=max(4, int(312 * item['ratio'])), h=6).set_bg(RoundRectBg(grad, 3)).set_offset((2, 1))
                    with Frame().set_w(104).set_content_align('r'):
                        if item['shard'] > 0:
                            with VSplit().set_sep(3).set_item_align('r').set_content_align('r'):
                                _draw_icon_value(icons['jewel'], f"+{item['jewel']}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=4)
                                _draw_icon_value(icons['shard'], f"+{item['shard']}", size=16, bold=True, color=MINE_INK_PRIMARY, icon_size=18, sep=4)
                        else:
                            _draw_icon_value(icons['jewel'], f"+{item['jewel']}", size=18, bold=True, color=MINE_INK_PRIMARY, icon_size=20, sep=5)


# ================================ 主渲染流程与指令入口 ================================ #

def _build_mine_suite_filter(show_reserve: bool) -> set[str]:
    """按是否查看储备构造最小必要 Suite 字段集，默认模式不请求个人资产字段。"""
    fields = get_detailed_profile_card_filter(
        'userMusicAchievements',
        'userChallengeLiveSoloResults',
        'userChallengeLiveSoloHighScoreRewards',
        'userCharacters',
        'userBonds',
        'userUnitEpisodeStatuses',
        'userEventEpisodeStatuses',
        'userArchiveEventEpisodeStatuses',
        'userSpecialEpisodeStatuses',
        'userActionSets',
        'userReleaseConditions',
    )
    if show_reserve:
        fields |= {
            'userChargedCurrency',
            'userGachaTickets',
            'userGachaCeilItems',
            'userMaterials',
        }
    return fields


async def _prepare_reserve_icons(ctx: SekaiHandlerContext, reserve: dict) -> dict:
    """仅为储备模式实际展示的票券、贴纸与徽章加载解包图标，缺图回退占位。"""
    async def load_first(paths: tuple[str, ...]):
        for path in paths:
            if not path:
                continue
            try:
                img = await ctx.rip.img(path, use_img_cache=True, allow_error=True, default=None)
                if img is not None:
                    return img
            except Exception:
                continue
        return UNKNOWN_IMG

    requests = {}
    for item in reserve['tickets'][:6]:
        asset = item.get('assetbundle_name')
        candidates = (
            f'thumbnail/gacha_ticket/{asset}.png' if asset else '',
            'thumbnail/gacha_ticket/gacha_ticket.png',
        )
        requests[('ticket', item['id'])] = lambda c=candidates: load_first(c)
    for item in reserve['ceil_items'][:3]:
        asset = item.get('assetbundle_name')
        if asset:
            requests[('ceil', item['id'])] = lambda a=asset: load_first((f'thumbnail/gacha_item/{a}.png',))
    if reserve['shining_medal'] > 0:
        requests[('medal', SHINING_MEDAL_MATERIAL_ID)] = lambda: load_first((f'thumbnail/material_rip/material{SHINING_MEDAL_MATERIAL_ID}.png',))
    return await prepare_assets(requests) if requests else {}


@resource_prepare_scope()
async def compose_mine_overview_image(
    ctx: SekaiHandlerContext,
    qid: int,
    options: MineQueryOptions,
    *,
    profile_override: dict | None = None,
) -> Image.Image:
    """汇总 7 项存量挖矿来源并绘制挖矿总览图，可选附带当前抽卡储备。"""
    required_core = {
        'userGamedata', 'userDecks', 'upload_time', 'userCards',
        'userMusicAchievements', 'userChallengeLiveSoloResults',
        'userChallengeLiveSoloHighScoreRewards', 'userCharacters', 'userBonds',
    }
    table_names = [
        'resourceBoxes', 'cards', 'cardRarities', 'levels', 'events',
        'eventStories', 'unitStories', 'specialStories', 'actionSets',
        'challengeLiveHighScoreRewards', 'characterRanks', 'bonds', 'bondsRewards',
        'gameCharacterUnits', 'musics', 'limitedTimeMusics', 'musicDifficulties',
    ]
    if options.show_reserve:
        table_names.extend(['gachaTickets', 'gachaCeilItems'])
        if ctx.region == 'cn':
            table_names.append('shiningExchanges')

    async def load_icon(path: str, fallback: Image.Image = UNKNOWN_IMG):
        try:
            return await ctx.rip.img(path, use_img_cache=True)
        except Exception as exc:
            logger.warning(f'挖矿总览加载图标失败 {path}: {get_exc_desc(exc)}')
            return fallback

    static_requests = {('md', name): (lambda n=name: _mine_table(ctx, n)) for name in table_names}
    static_requests[('icon', 'coin')] = lambda: get_res_icon(ctx, 'coin')
    static_requests[('icon', 'ticket2')] = lambda: load_icon('thumbnail/practice_ticket_rip/ticket2.png')

    if profile_override is not None:
        profile, pmsg = profile_override, ''
        prepared = await prepare_assets(static_requests)
    else:
        # 静态 MasterData 与图标不依赖用户 Suite，与网络拉取并发执行以掩盖冷启动读盘耗时。
        profile_task = asyncio.create_task(
            get_detailed_profile(
                ctx,
                qid,
                filter=_build_mine_suite_filter(options.show_reserve),
                raise_exc=True,
                strict=False,
                require_verified_public=True,
            )
        )
        assets_task = asyncio.create_task(prepare_assets(static_requests))
        try:
            profile, pmsg = await profile_task
        except Exception:
            assets_task.cancel()
            await asyncio.gather(assets_task, return_exceptions=True)
            raise
        prepared = await assets_task

    missing = sorted(key for key in required_core if key not in profile)
    if missing:
        from .profile import format_suite_missing_fields_error
        raise ReplyException(format_suite_missing_fields_error(ctx, profile, missing))

    ref_time_ms = to_unix_millis(profile.get('upload_time')) or int(datetime.now().timestamp() * 1000)

    raw_boxes = prepared['md', 'resourceBoxes']
    box_index = _get_cached_md_index(
        ctx.region,
        'box_index',
        (raw_boxes,),
        lambda: _build_resource_box_index(raw_boxes),
    )
    cards_md = prepared['md', 'cards'] or []
    card_rarities_md = prepared['md', 'cardRarities'] or []
    levels_md = prepared['md', 'levels'] or []
    events_md = prepared['md', 'events'] or []
    cr_md = prepared['md', 'characterRanks'] or []
    bonds_md = prepared['md', 'bonds'] or []
    bonds_rewards_md = prepared['md', 'bondsRewards']

    def build_cr_jewel_cache():
        jewel_map: dict[tuple[int, int], int] = {}
        max_rk = 1
        for row in cr_md:
            cid = int(row['characterId'])
            rk = int(row['characterRank'])
            max_rk = max(max_rk, rk)
            j = 0
            for bid in row.get('rewardResourceBoxIds') or []:
                bj, _, _, _ = _sum_box_resources(box_index, 'character_rank_reward', bid)
                j += bj
            jewel_map[(cid, rk)] = j
        return jewel_map, max_rk

    def build_bonds_reward_cache():
        groups = sorted({int(row['groupId']) for row in bonds_md if 'groupId' in row})
        rew_map: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
        for row in bonds_rewards_md or []:
            bgid = int(row['bondsGroupId'])
            rk = int(row['rank'])
            j, _, sh, _ = _sum_box_resources(box_index, 'bonds_reward', row.get('resourceBoxId'))
            if j > 0 or sh > 0:
                rew_map[bgid].append((rk, j, sh))
        for bgid in rew_map:
            rew_map[bgid].sort(key=lambda item: item[0])
        return groups, rew_map

    cr_jewel_cache = _get_cached_md_index(ctx.region, 'cr_jewels', (cr_md, box_index), build_cr_jewel_cache)
    bonds_reward_cache = _get_cached_md_index(ctx.region, 'bonds_rewards', (bonds_md, bonds_rewards_md, box_index), build_bonds_reward_cache)

    music_data = await _calc_music_mining(ctx, profile)
    story_data = _calc_story_mining(
        profile,
        prepared['md', 'unitStories'],
        prepared['md', 'eventStories'],
        prepared['md', 'specialStories'],
        events_md,
        box_index,
        ref_time_ms,
    )
    talk_data = _calc_area_talk_mining(profile, prepared['md', 'actionSets'], ref_time_ms)
    card_ep_data = _calc_card_episode_mining(profile, cards_md, card_rarities_md, levels_md)
    challenge_data = _calc_challenge_mining(
        profile,
        prepared['md', 'challengeLiveHighScoreRewards'] or [],
        box_index,
        options.challenge_cap,
        options.challenge_full,
    )
    cr_data = _calc_cr_mining(
        profile,
        cr_md,
        levels_md,
        box_index,
        options.cr_target,
        cr_jewel_cache=cr_jewel_cache,
    )
    bonds_data = _calc_bonds_mining(
        profile,
        bonds_md,
        bonds_rewards_md,
        levels_md,
        box_index,
        options.bond_target,
        bonds_reward_cache=bonds_reward_cache,
    )

    reserve_data = None
    reserve_icons = {}
    if options.show_reserve:
        shining_info = _calc_shining_exchange_placeholder(
            ctx.region,
            profile,
            prepared.get(('md', 'shiningExchanges')),
            box_index,
        )
        reserve_data = _calc_reserve_summary(
            ctx.region,
            profile,
            prepared.get(('md', 'gachaTickets')),
            prepared.get(('md', 'gachaCeilItems')),
            shining_info,
        )
        reserve_icons = await _prepare_reserve_icons(ctx, reserve_data)

    grand_totals = {
        'jewel': (
            story_data['jewel']
            + talk_data['jewel']
            + card_ep_data['totals']['jewel']
            + music_data['totals']['jewel']
            + challenge_data['jewel']
            + cr_data['jewel']
            + bonds_data['jewel']
        ),
        'coin': music_data['totals']['coin'],
        'shard': (
            music_data['totals']['shard']
            + challenge_data['shard']
            + bonds_data['shard']
        ),
    }

    source_breakdown = [
        ('打歌奖励', '打歌', music_data['totals']['jewel'], MINE_SOURCE_COLORS['music']),
        ('角色等级', 'CR', cr_data['jewel'], MINE_SOURCE_COLORS['cr']),
        ('羁绊奖励', '羁绊', bonds_data['jewel'], MINE_SOURCE_COLORS['bonds']),
        ('卡牌剧情', '卡剧', card_ep_data['totals']['jewel'], MINE_SOURCE_COLORS['card_ep']),
        ('区域对话', '对话', talk_data['jewel'], MINE_SOURCE_COLORS['talk']),
        ('挑战分数', '挑战', challenge_data['jewel'], MINE_SOURCE_COLORS['challenge']),
        ('游戏剧情', '剧情', story_data['jewel'], MINE_SOURCE_COLORS['story']),
    ]

    chara_colors: dict[int, tuple[int, int, int, int]] = {}
    for row in prepared['md', 'gameCharacterUnits'] or []:
        cid = int(row.get('gameCharacterId') or 0)
        if cid and cid not in chara_colors and row.get('colorCode'):
            chara_colors[cid] = color_code_to_rgb(row['colorCode'])

    icons = {
        'jewel': ctx.static_imgs.get('jewel.png'),
        'shard': ctx.static_imgs.get('shard.png'),
        'star': ctx.static_imgs.get('card/rare_star_normal.png'),
        'birthday_ribbon': ctx.static_imgs.get('card/rare_birthday.png'),
        'coin': prepared['icon', 'coin'],
        'ticket2': prepared['icon', 'ticket2'],
    }

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(16).set_content_align('lt').set_item_align('lt'):
            await get_detailed_profile_card(ctx, profile, pmsg)
            with VSplit().set_w(MINE_OUTER_WIDTH).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_item_align('l'):
                _draw_summary_panel(grand_totals, source_breakdown, icons)

                if reserve_data is not None:
                    _draw_reserve_panel(reserve_data, grand_totals['jewel'], reserve_icons)

                with HSplit().set_w(MINE_PANEL_WIDTH).set_sep(MINE_HALF_SEP).set_item_align('lt').set_item_bg(roundrect_bg()):
                    _draw_story_panel(story_data, icons)
                    _draw_area_talk_panel(talk_data, icons)

                _draw_music_panel(music_data, icons)
                _draw_card_episode_panel(card_ep_data, icons)

                if options.show_detail:
                    _draw_challenge_panel_all26_5plus1(challenge_data, icons)
                else:
                    _draw_challenge_panel_compact(challenge_data, icons)

                with HSplit().set_w(MINE_PANEL_WIDTH).set_sep(MINE_HALF_SEP).set_item_align('lt').set_item_bg(roundrect_bg()):
                    _draw_cr_panel(cr_data, icons, chara_colors=chara_colors)
                    _draw_bonds_panel(bonds_data, icons, chara_colors)

                has_custom_args = (
                    options.show_reserve
                    or options.show_detail
                    or options.cr_target is not None
                    or options.bond_target is not None
                    or options.challenge_cap is not None
                    or options.challenge_full
                )
                if not has_custom_args:
                    footer_text = '发送“/挖矿 储备”查看抽卡储备，“/挖矿 详览”查看 26 人挑战，支持 cr60、羁绊12、挑战200w 自定义目标'
                    with HSplit().set_w(MINE_PANEL_WIDTH).set_padding((20, 14)).set_item_align('c').set_content_align('l').set_bg(roundrect_bg()):
                        TextBox(footer_text, _mine_style(18, color=MINE_INK_BODY))

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


pjsk_mine = SekaiCmdHandler([
    '/pjsk mine', '/挖矿', '/挖矿总览', '/余矿',
])
pjsk_mine.check_cdrate(cd).check_wblist(gbl)
@pjsk_mine.handle()
async def _(ctx: SekaiHandlerContext):
    # 与背包查询一致，强制仅限本人绑定账号自查，u2 等序号用于切换自身其他账号。
    assert_self_bound_account_only(ctx)
    options = _parse_mine_args(ctx.get_args())
    image = await compose_mine_overview_image(ctx, ctx.user_id, options)
    return await ctx.asend_reply_msg(await get_image_cq(image, low_quality=True, quality=85, subsampling=2))
