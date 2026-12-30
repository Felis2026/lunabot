from copy import deepcopy
from decimal import Decimal

from ...utils import *
from ..common import *
from ..handler import *
from ..asset import *
from ..draw import *
from .event import (
    BanEventQueryNoResult,
    get_event_banner_img,
    get_current_event,
    get_event_by_ban_name,
    parse_ban_event_query,
)
from .sk import get_wl_events
from .profile import (
    format_suite_missing_fields_error,
    get_player_bind_id,
    get_basic_profile,
    get_detailed_profile, 
    get_detailed_profile_card, 
    get_detailed_profile_card_filter,
    get_player_avatar_info_by_detailed_profile,
    get_card_full_thumbnail,
)
from .card import get_character_sd_image, get_unit_by_card_id, has_after_training
from .music import (
    search_music,
    MusicSearchOptions, 
    extract_diff, 
    is_valid_music, 
    get_music_cover_thumb,
    get_valid_musics,
    get_music_diff_info,
    musicmetas_json,
    LEADERBOARD_LIVETYPE_PLAY_INTERVAL,
)
from .mysekai import MYSEKAI_REGIONS
from src.services.deck_recommender.masterdata_spec import (
    get_deck_masterdata_specs,
    get_native_package_build_id,
    get_optional_deck_masterdata_specs,
    get_preview_expected_filenames,
    validate_resolved_paths,
)
from .deck_preview.assumed_cards import (
    AssumedCardsContext,
    PreviewCardError,
    get_event_bonus_card_ids,
    inject_explicit_assumed_cards,
    select_result_card_masterdata,
    validate_preview_result_cards,
)
from .deck_preview.ruleset import (
    EPISODE_OPTIONAL_CARD_SUPPLY_TYPES,
    validate_event_card_closure,
    validate_world_bloom_support_tables,
)
from .deck_preview.protocol import PreviewEventResolution, PreviewStatus
from .deck_preview.router import (
    build_preview_guide,
    choose_world_bloom_chapter,
    extract_explicit_event_id,
    extract_preview_keyword,
    format_preview_result_title,
)
from .deck_preview.scheduler import preview_manager
from .wl_args import (
    extract_wl_chapter_selector,
    extract_wl_role_selector,
    extract_wl_turn_selector,
    get_wl_simulation_max_turn,
    MAX_SUPPORTED_FINALE_TURN,
    get_world_bloom_finale_turn,
    is_world_bloom_finale,
    normalize_wl_args,
    remove_matched_text,
    select_world_bloom_turn,
    select_world_bloom_finale,
)
from sekai_deck_recommend_cpp import (
    DeckRecommendOptions, 
    DeckRecommendCardConfig, 
    DeckRecommendSingleCardConfig,
    DeckRecommendResult,
    DeckRecommendSaOptions,
    RecommendDeck,
)
from hashlib import md5
import json
import time


PREVIEW_CUTOVER_RETRY_SECONDS = 300


BOOST_BONUS_DICT: Dict[int, int] = {
    0: 1,
    1: 5,
    2: 10,
    3: 15,
    4: 20,
    5: 25,
    6: 27,
    7: 29,
    8: 31,
    9: 33,
    10: 35,
}

RECOMMEND_TIMEOUT_CFG = config.item('deck.timeout.default')
NO_EVENT_RECOMMEND_TIMEOUT_CFG = config.item('deck.timeout.no_event')
SINGLE_ALG_RECOMMEND_TIMEOUT_CFG = config.item('deck.timeout.single_alg')
BONUS_RECOMMEND_TIMEOUT_CFG = config.item('deck.timeout.bonus_target')
RECOMMEND_ALGS_CFG = config.item('deck.default_algs')
RECOMMEND_ALG_NAMES = {
    'xbb': '精确搜索',
    'dfs': '暴力搜索',
    'sa': '模拟退火',
    'ga': '遗传算法',
}


OMAKASE_MUSIC_ID = 10000
OMAKASE_MUSIC_DIFFS = ["master", "expert", "hard"]


# ======================= 默认配置 ======================= #

POWER_TARGET_KEYWORDS = ('综合力', '综合', '总合力', '总和', 'power')
SKILL_TARGET_KEYWORDS = ('倍率', '实效', 'skill', '时效')

SKILL_MAX_KEYWORDS = ("满技能", "满技", "skillmax", "技能满级", "slv4")
MASTER_MAX_KEYWORDS = ("满突破", "满破", "rankmax", "mastermax", "5破", "五破")
EPISODE_READ_KEYWORDS = ("剧情已读", "满剧情", "前后篇已读", "前后篇", "已读")
CANVAS_KEYWORDS = ("满画布", "全画布", "画布", "满画板", "全画板", "画板")
DISABLE_KEYWORDS = ("禁用", "disable")
TEAMMATE_POWER_KEYWORDS = ("队友综合力", "队友总合力", "队友综合", "队友总和")
TEAMMATE_SCOREUP_KEYWORDS = ("队友实效", "队友技能", "队友时效")
KEEP_AFTERTRAINING_STATE_KEYWORDS = ("bfes不变", "bf不变")

UNIT_FILTER_KEYWORDS = {
    "light_sound": ["纯ln", "仅ln"],
    "idol": ["纯mmj", "仅mmj"],
    "street": ["纯vbs", "仅vbs"],
    "theme_park": ["纯ws", "仅ws"],
    "school_refusal": ["纯25h", "纯25时", "纯25", "仅25h", "仅25时", "仅25"],
    "piapro": ["纯vs", "纯v", "仅vs", "仅v"],
}
MAX_PROFILE_KEYWORDS = ('顶配', '满配',)
SUB_MAX_PROFILE_KEYWORDS = ('次顶配', '次满配', '中配',)
CURRENT_DECK_KEYWORDS = ('当前', '目前')

MUSIC_COMPARE_KEYWORDS = ('歌曲比较', '歌曲排行', '歌曲排名', '歌曲推荐',)
WAR_PREPARE_KEYWORDS = ('战备', '备战')

# ================================ 活动组卡快捷别名 ================================ #
# 快捷别名只提供默认模式，后续参数仍统一交给活动组卡解析器处理，
# 因此可以继续组合活动 ID、歌曲、火耗、目标 PT 和预览等参数。
EVENT_DECK_ALIAS_MODES = {
    '/备战组卡': '备战',
    '/活动备战': '备战',
    '/活动规划': '备战',
    '/预览组卡': '预览',
    '/活动预览': '预览',
}

MUSIC_COMPARE_DEFAULT_MUSIC_NUM = 8
MUSIC_COMPARE_CANDIDATE_MUSIC_NUM = 40
MUSCI_COMPARE_MAX_MUSIC_NUM = 5

MAX_KEYWORDS = ('最高', '最大', '最优', '最强', '最佳')
MIN_KEYWORDS = ('最低', '最小', '最差', '最弱', '最烂')
AVG_KEYWORDS = ('平均', '均值', '期望')

SKILL_ORDER_KEYWORDS = ('技能顺序', '技能排列')
SKILL_REF_KEYWORDS = ('技能抽取', '技能吸取')

BOOST_KEYWORDS = ('boost', '火', '体力', '体',)
AREA_ITEM_KEYWORDS = ('区域道具', '道具', 'areaitem', )
FINAL_CHAPTER_BADGE_KEYWORDS = ('tk牌', '终章牌', '带牌')

DEFAULT_CARD_CONFIG_12 = DeckRecommendCardConfig()
DEFAULT_CARD_CONFIG_12.disable = False
DEFAULT_CARD_CONFIG_12.level_max = True
DEFAULT_CARD_CONFIG_12.episode_read = True
DEFAULT_CARD_CONFIG_12.master_max = True
DEFAULT_CARD_CONFIG_12.skill_max = True
DEFAULT_CARD_CONFIG_12.canvas = False

DEFAULT_CARD_CONFIG_34bd = DeckRecommendCardConfig()
DEFAULT_CARD_CONFIG_34bd.disable = False
DEFAULT_CARD_CONFIG_34bd.level_max = True
DEFAULT_CARD_CONFIG_34bd.episode_read = False
DEFAULT_CARD_CONFIG_34bd.master_max = False
DEFAULT_CARD_CONFIG_34bd.skill_max = False
DEFAULT_CARD_CONFIG_34bd.canvas = False

NOCHANGE_CARD_CONFIG = DeckRecommendCardConfig()
NOCHANGE_CARD_CONFIG.disable = False
NOCHANGE_CARD_CONFIG.level_max = False
NOCHANGE_CARD_CONFIG.episode_read = False
NOCHANGE_CARD_CONFIG.master_max = False
NOCHANGE_CARD_CONFIG.skill_max = False
NOCHANGE_CARD_CONFIG.canvas = False

DEFAULT_TEAMMATE_POWER = 250000
DEFAULT_TEAMMATE_SCOREUP = 200


# ================================ 备战参数与格式化 ================================ #
# 这一块直接吸收 moe 的备战功能思路，但只保留当前仓库里实际存在的参数范围：
# - 备战 / 战备
# - 目标PT / 当前PT
# - 周回数
# 不额外扩展新的独立模式。
def parse_war_prepare_number(s: str) -> int:
    """解析备战 PT 数值，e/E 与亿均表示一亿，允许小数和数字分隔符。"""
    s = s.strip().lower().replace(',', '').replace('_', '')
    # 十进制换算保持整数 PT，避免 0.29 亿被二进制浮点截断为 28,999,999。
    # 长单位先匹配，百万同时以万结尾，必须在万之前处理。
    if s.endswith('百万'):
        return int(Decimal(s[:-2]) * 1000000)
    if s.endswith('k'):
        return int(Decimal(s[:-1]) * 1000)
    if s.endswith('w'):
        return int(Decimal(s[:-1]) * 10000)
    if s.endswith('e'):
        return int(Decimal(s[:-1]) * 100000000)
    if s.endswith('万'):
        return int(Decimal(s[:-1]) * 10000)
    if s.endswith('亿'):
        return int(Decimal(s[:-1]) * 100000000)
    return int(Decimal(s))


def extract_war_prepare_options(args: str) -> tuple[dict, str]:
    """提取备战、周回与当前/目标 PT，返回 (参数字典, 剩余文本)。"""
    ret = {}

    for keyword in WAR_PREPARE_KEYWORDS:
        if keyword in args:
            ret['war_prepare'] = True
            args = args.replace(keyword, "", 1).strip()
            break

    round_match = re.search(r'(\d+(?:\.\d+)?)周回', args)
    if round_match:
        ret['rounds_per_hour'] = float(round_match.group(1))
        if ret['rounds_per_hour'] <= 0:
            raise ReplyException("周回数必须大于0")
        args = args.replace(round_match.group(0), "", 1).strip()

    # 当前与目标 PT 共用单位规则，字母单位在提取层统一忽略大小写。
    number_pattern = r'[0-9][0-9,._]*(?:\.\d+)?(?:百万|亿|万|k|w|e)?'
    pt_patterns = (
        ('current_pt', rf'(?:现在|今|现)\s*({number_pattern})'),
        ('target_pt', rf'目标\s*({number_pattern})'),
    )
    for key, pattern in pt_patterns:
        match = re.search(pattern, args, flags=re.IGNORECASE)
        if not match:
            continue
        try:
            ret[key] = parse_war_prepare_number(match.group(1))
        except Exception:
            raise ReplyException(f"解析{'当前PT' if key == 'current_pt' else '目标PT'}失败: {match.group(0)}")
        args = args.replace(match.group(0), "", 1).strip()

    return ret, args.strip()


def format_large_number_by_4(num: int | float) -> str:
    s = str(int(num))
    parts = []
    while len(s) > 4:
        parts.append(s[-4:])
        s = s[:-4]
    parts.append(s)
    return ','.join(reversed(parts))


def format_hours_minutes(total_hours: float) -> str:
    total_minutes = max(0, math.ceil(total_hours * 60))
    hours = total_minutes // 60
    minutes = total_minutes % 60
    return f"{hours}小时{minutes}分钟"


def format_wan_number(num: int | float, digits: int = 4) -> str:
    value = float(num) / 10000.0
    text = f"{value:.{digits}f}".rstrip('0').rstrip('.')
    return f"{text}万"


def format_hhmm_short(total_hours: float) -> str:
    total_minutes = max(0, math.ceil(total_hours * 60))
    hours = total_minutes // 60
    minutes = total_minutes % 60
    return f"{hours}h{minutes:02d}min"


# ================================ 终章目标角色与牌子模拟 ================================ #

async def normalize_final_chapter_max_profile_honors(
    ctx: SekaiHandlerContext,
    profile: dict,
    event_id: int = 180,
) -> None:
    """将顶配档案中互斥的终章排名称号收敛为每个角色一枚。"""

    bonus_rows = await ctx.md.event_honor_bonuses.find_by(
        "eventId",
        event_id,
        mode="all",
    )
    if not bonus_rows:
        return

    # 同一角色的 TOP100～TOP1000 来自同一章节排名，玩家实际只能获得其中一枚。
    # 顶配档案仍保留其他可累积称号，只对这组互斥的终章加成称号去重。
    eligible_honor_ids: set[int] = set()
    selected_by_character: dict[int, tuple[float, int]] = {}
    for row in bonus_rows:
        character_id = row.get("leaderGameCharacterId")
        honor_id = row.get("honorId")
        bonus_rate = row.get("bonusRate")
        if (
            not isinstance(character_id, int)
            or not isinstance(honor_id, int)
            or not isinstance(bonus_rate, (int, float))
        ):
            continue
        eligible_honor_ids.add(honor_id)
        candidate = (float(bonus_rate), -honor_id)
        if candidate > selected_by_character.get(character_id, (-1.0, 0)):
            selected_by_character[character_id] = candidate

    selected_honor_ids = {
        -candidate[1]
        for candidate in selected_by_character.values()
    }
    profile["userHonors"] = [
        user_honor
        for user_honor in profile.get("userHonors", [])
        if user_honor.get("honorId") not in eligible_honor_ids
        or user_honor.get("honorId") in selected_honor_ids
    ]


async def get_final_chapter_target_cid(
    ctx: SekaiHandlerContext,
    options: DeckRecommendOptions,
    use_current_deck: bool,
) -> Optional[int]:
    """
    获取终章当前上下文下的目标角色。

    终章的特殊加成和支援队在 cpp 里都与“队长角色”绑定，
    因此 Python 侧需要尽量把用户的“想冲某个角色”转换成确定目标。
    """
    if not await is_final_chapter_event(ctx, options.event_id):
        return None

    if options.world_bloom_character_id:
        return options.world_bloom_character_id

    if options.fixed_characters:
        return options.fixed_characters[0]

    if options.fixed_cards:
        first_fixed_card = await ctx.md.cards.find_by_id(options.fixed_cards[0])
        if first_fixed_card:
            return first_fixed_card['characterId']

    if use_current_deck:
        return None

    return None


async def apply_final_chapter_target_character(
    ctx: SekaiHandlerContext,
    options: DeckRecommendOptions,
    use_current_deck: bool,
) -> Optional[int]:
    """
    把终章目标角色固化为固定队长角色，以贴合 cpp 的终章规则。
    """
    target_cid = await get_final_chapter_target_cid(ctx, options, use_current_deck)
    if not await is_final_chapter_event(ctx, options.event_id) or target_cid is None:
        return target_cid

    if options.fixed_characters:
        assert_and_reply(
            options.fixed_characters[0] == target_cid,
            "终章指定角色与固定队长角色冲突，请保持一致",
        )
        return target_cid

    if options.fixed_cards:
        leader_card = await ctx.md.cards.find_by_id(options.fixed_cards[0])
        assert_and_reply(leader_card, f"找不到固定卡牌 {options.fixed_cards[0]}")
        assert_and_reply(
            leader_card['characterId'] == target_cid,
            "终章指定角色与固定卡牌队长不一致，请把目标角色的卡放在固定卡牌列表第一位",
        )
        options.best_skill_as_leader = False
        return target_cid

    if use_current_deck:
        assert_and_reply(
            False,
            "终章指定角色时暂不支持同时使用“当前”，请改为固定卡牌并把目标角色卡放在第一位",
        )

    options.fixed_characters = [target_cid]
    options.best_skill_as_leader = False
    return target_cid


async def is_final_chapter_event(ctx: SekaiHandlerContext, event_id: Optional[int]) -> bool:
    """共用真实终章识别；180 保留原有缺活动数据时的兼容入口。"""

    if event_id is None:
        return False
    return event_id == 180 or is_world_bloom_finale(event_id, await ctx.md.world_blooms.get())


async def apply_final_chapter_badge_simulation(
    ctx: SekaiHandlerContext,
    profile: dict,
    target_cid: Optional[int],
    enabled: bool,
    event_id: int = 180,
) -> None:
    """
    按目标终章的称号映射临时补入一枚 TOP1000，不跨 WL 轮次套牌。
    """
    if not enabled or target_cid is None:
        return

    # 玩家已持有该角色任意一枚有效终章称号时，不能再注入另一档互斥排名称号。
    user_honor_ids = {
        item.get("honorId")
        for item in profile.get("userHonors", [])
    }
    final_chapter_honor_rows = await ctx.md.event_honor_bonuses.find_by(
        "eventId",
        event_id,
        mode="all",
    )
    if any(
        row.get("leaderGameCharacterId") == target_cid
        and row.get("honorId") in user_honor_ids
        for row in final_chapter_honor_rows
    ):
        return

    eligible_ids = {
        row.get("honorId") for row in final_chapter_honor_rows
        if row.get("leaderGameCharacterId") == target_cid
    }
    # WL3 使用 part 分组，不再按所属团拼资产名；以后轮次也只认该活动的映射。
    honor = next((
        item for item in await ctx.md.honors.get()
        if item.get("id") in eligible_ids
        and str(item.get("assetbundleName", "")).startswith("honor_top_001000_")
    ), None)
    assert_and_reply(honor is not None, "找不到该终章目标角色对应的 TOP1000 牌子，无法模拟")

    user_honors = profile.setdefault('userHonors', [])
    if find_by(user_honors, 'honorId', honor['id']):
        return

    user_honors.append({
        "honorId": honor['id'],
        "level": 1,
    })


def add_payload_segment(payloads: list[bytes], data: bytes):
    payloads.append(len(data).to_bytes(4, 'big'))
    payloads.append(data)

def build_multiparts_payload(payloads: list[bytes]) -> bytes:
    payload = b''.join(payloads)
    return compress_zstd(payload)


# ======================= 参数获取 ======================= #

# 从args中提取live类型 直接修改options 返回剩余参数
def extract_live_type(args: str, options: DeckRecommendOptions) -> str:
    if "多人" in args or '协力' in args: 
        options.live_type = "multi"
        args = args.replace("多人", "").replace("协力", "").strip()
    elif "单人" in args: 
        options.live_type = "solo"
        args = args.replace("单人", "").strip()
    elif "自动" in args or "auto" in args: 
        options.live_type = "auto"
        args = args.replace("自动", "").replace("auto", "").strip()
    else:
        options.live_type = "multi"
    return args.strip()

# ================================ 活动组卡首参数箱活简称 ================================ #

def get_leading_ban_event_token(args: str) -> Optional[str]:
    """
    获取位于剩余参数首位的箱活简称。

    只允许首参数充当活动，避免连续歌曲简称的后者误认为第二个活动；
    """
    normalized_args = normalize_wl_args(args)
    if not normalized_args:
        return None
    first_token = normalized_args.split(maxsplit=1)[0]
    return first_token if parse_ban_event_query(first_token) is not None else None


# 从args获取组卡目标活动（如果是wl则会同时返回cid）返回 (活动, cid, 剩余参数)
async def extract_target_event(
    ctx: SekaiHandlerContext, 
    args: str,
    match_type: str,
    default_return_current: bool,
    raise_if_not_found: bool,
) -> Tuple[Optional[dict], Optional[int], str]:
    args = normalize_wl_args(args)

    def assert_and_reply_or_return(condition: bool, msg: str):
        if raise_if_not_found:
            assert_and_reply(condition, msg)
        else:
            if not condition:
                return (None, None, args)

    # match_type为 simple/full/all 分别对应匹配 123/event123或者活动123/两者皆可
    match_simple = match_type in ('simple', 'all')
    match_full = match_type in ('full', 'all')
    
    forced_event_id = None

    # 指定轮次时按真实数据定位；单独“终章”取当前查询区服最新的终章。
    if "终章" in args:
        explicit_id, _ = extract_explicit_event_id(args, match_type=match_type, leading_simple_only=True)
        if selector := extract_wl_turn_selector(args):
            assert_and_reply(not selector.force_simulated, "终章只支持已发布的真实活动规则，不能使用“模拟WL”")
            assert_and_reply(explicit_id is None, "不能同时指定活动ID和终章轮次")
            try:
                finale = select_world_bloom_finale(
                    await ctx.md.events.get(), await ctx.md.world_blooms.get(), turn=selector.turn,
                )
            except ValueError as exc:
                raise ReplyException(str(exc)) from exc
            forced_event_id = finale["id"]
            args = remove_matched_text(args, selector.matched_text)
        else:
            if explicit_id is not None:
                forced_event_id = explicit_id
            else:
                try:
                    finale = select_world_bloom_finale(
                        await ctx.md.events.get(), await ctx.md.world_blooms.get(),
                    )
                except ValueError as exc:
                    raise ReplyException(str(exc)) from exc
                forced_event_id = finale["id"]
        args = remove_matched_text(args, "终章")
        if explicit_id is None:
            args = normalize_wl_args(f"{'event' if match_full else ''}{forced_event_id} {args}")

    # 解析成功后需要移除的文本
    event_matched_texts: list[str] = []
    wl_matched_texts: list[str] = []

    # ================================ WL章节选择 ================================ #
    # wl1/wl2 已统一为“第几次WL活动”；角色章节仍必须兼容原生的裸昵称语法
    if turn_selector := extract_wl_turn_selector(args):
        raise ReplyException(
            f"`{turn_selector.matched_text}` 表示第{turn_selector.turn}次WL活动，"
            "不能和具体活动ID一起当作章节使用；请改用“章节N”或“角色昵称”"
        )

    nickname_pairs = list(get_character_nickname_data().nickname_ids)
    chapter_id, chapter_arg = extract_wl_chapter_selector(args)
    chapter_nickname, role_arg = extract_wl_role_selector(
        args,
        [nickname for nickname, _ in nickname_pairs],
        allow_bare=True,
    )
    assert_and_reply_or_return(
        not (chapter_id and chapter_nickname),
        "不能同时指定章节号和角色章节",
    )
    if chapter_arg:
        wl_matched_texts.append(chapter_arg)
    if role_arg:
        wl_matched_texts.append(role_arg)
    
    # 解析活动id
    event_id = None
    if match_simple:
        simple_match = re.search(r"\b(\d{1,3})\b", args)
        if simple_match:
            event_id = int(simple_match.group(1))
            event_matched_texts.append(simple_match.group(0))
    if match_full:
        full_match = re.search(r"活动(\d+)|event(\d+)", args)
        if full_match:
            event_id = int(full_match.group(1) or full_match.group(2))
            event_matched_texts.append(full_match.group(0))
    if event_id is None and forced_event_id is not None:
        event_id = forced_event_id

    # 没有明确活动 ID 时，才允许首参数箱活简称成为活动目标；后续同类文本
    # 会保留给歌曲解析，例如“mnr5 mnr4”表示第五箱使用歌曲 mnr4。
    if event_id is None:
        if ban_event_token := get_leading_ban_event_token(args):
            ban_event = await get_event_by_ban_name(ctx, ban_event_token)
            event_id = ban_event["id"]
            event_matched_texts.append(ban_event_token)

    if event_id == 0:
        event_id = None
        event_matched_texts = []

    # 获取活动
    if event_id is None:
        # 没有指定活动的情况：寻找当前活动，如果没有就下一个活动
        if not default_return_current:
            assert_and_reply_or_return(False, "请指定一个要查询的活动，例如\"event140\"或\"活动140\"")

        event = await get_current_event(ctx, "next")
        assert_and_reply_or_return(event, """
找不到正在进行或即将开始的活动，指定团队+颜色进行模拟活动组卡，或使用\"/组卡help\"查看如何组往期活动
""".strip())
    else:
        event = await ctx.md.events.find_by_id(event_id)

        # 填充模拟终章
        if event_id == 180 and not event:
            event = { 'id': 180 }
        else:
            assert_and_reply_or_return(event, f"""
    活动{ctx.region}-{event_id}不存在，可以指定团队+颜色进行模拟活动组卡
    """.strip())

    # 获取WL章节
    wl_cid = None
    final_chapter = await is_final_chapter_event(ctx, event['id'])
    wl_events = await get_wl_events(ctx, event['id']) if not final_chapter else []
    if wl_events:
        if not chapter_id and not chapter_nickname:
            # 获取默认章节
            if len(wl_events) == 1:
                # 只有一个章节就直接用
                chapter = wl_events[0]
            elif datetime.now() > datetime.fromtimestamp(event['aggregateAt'] / 1000):
                # 活动已经结束，默认使用最后一个章节
                wl_events.sort(key=lambda x: x['startAt'], reverse=True)
                chapter = wl_events[0]
            elif datetime.now() < datetime.fromtimestamp(event['startAt'] / 1000):
                # 活动还没开始，默认使用第一个章节
                wl_events.sort(key=lambda x: x['startAt'])
                chapter = wl_events[0]
            else:
                # 否则寻找 开始时间 <= 当前 <= 结束时间 的最晚的章节
                ok_chapters = []
                for chapter in wl_events:
                    start_time = datetime.fromtimestamp(chapter['startAt'] / 1000)
                    end_time = datetime.fromtimestamp(chapter['aggregateAt'] / 1000 + 1)
                    if start_time <= datetime.now() <= end_time:
                        ok_chapters.append(chapter)
                assert_and_reply_or_return(
                    ok_chapters,
                    "请指定一个要查询的WL章节，例如“event140 章节1”或“event140 角色miku”",
                )
                ok_chapters.sort(key=lambda x: x['startAt'], reverse=True)
                chapter = ok_chapters[0]
        elif chapter_id:
            chapter = find_by(wl_events, "id", 1000 * chapter_id + event['id'])
            assert_and_reply_or_return(chapter, f"活动 {ctx.region}-{event['id']} 没有章节 {chapter_id}")
        else: 
            cid = get_cid_by_nickname(chapter_nickname)
            chapter = find_by(wl_events, "wl_cid", cid)
            assert_and_reply_or_return(
                chapter,
                f"活动 {ctx.region}-{event['id']} 没有角色{chapter_nickname}的章节",
            )

        wl_cid = chapter['wl_cid']

    else:
        if final_chapter and chapter_nickname:
            # 终章不把昵称解释成“WL章节”，而是作为想冲的目标角色继续向下传递。
            wl_cid = get_cid_by_nickname(chapter_nickname)
            assert_and_reply_or_return(wl_cid, f"无法识别终章目标角色 {chapter_nickname}")
        elif chapter_id:
            assert_and_reply_or_return(
                False,
                f"活动 {ctx.region}-{event['id']} 不是WL活动，无法指定章节",
            )
        elif chapter_nickname and re.match(
            r"(?i)^(?:角色|role)",
            role_arg or "",
        ):
            # 显式“角色xx”是章节选择器；用于非 WL 活动时应给出明确错误。
            assert_and_reply_or_return(
                False,
                f"活动 {ctx.region}-{event['id']} 不是WL活动，无法指定章节",
            )
        else:
            # 原版会把普通活动中的裸角色昵称留给后续参数解析，不能提前吃掉。
            wl_matched_texts = []

    # 确认匹配到活动
    for text in event_matched_texts:
        args = remove_matched_text(args, text)
    for text in wl_matched_texts:
        args = remove_matched_text(args, text)
    
    return event, wl_cid, args


# ================================ CN未来活动Preview解析 ================================ #

async def extract_preview_target_event(
    ctx: SekaiHandlerContext,
    args: str,
    options: DeckRecommendOptions,
    *,
    preview_requested: bool,
    match_type: str,
    command_kind: str,
) -> tuple[str, Optional[PreviewEventResolution], bool]:
    """
    在原生活动解析前处理 CN clean miss。

    返回 `(剩余参数, resolution, 是否已设置活动)`；玩家 Context 始终保持 CN，
    只有规则活动、绘图素材来源和后端池通过 resolution 单独传递。
    """

    if ctx.region != "cn":
        return args, None, False

    args = normalize_wl_args(args)
    event_id, event_matched_text = extract_explicit_event_id(
        args,
        match_type=match_type,
        leading_simple_only="终章" in args,
    )
    turn_selector = extract_wl_turn_selector(args)
    jp_ctx = SekaiHandlerContext.from_region("jp")
    if "终章" in args:
        if turn_selector:
            assert_and_reply(not turn_selector.force_simulated, "终章只支持已发布的真实活动规则，不能使用“模拟WL”")
            assert_and_reply(event_id is None, "不能同时指定活动ID和终章轮次")
            # CN 优先，未来轮次才由 JP 定位，后续仍执行原有正式切回检查。
            try:
                finale = select_world_bloom_finale(
                    await ctx.md.events.get(), await ctx.md.world_blooms.get(), turn=turn_selector.turn,
                )
            except ValueError:
                try:
                    finale = select_world_bloom_finale(
                        await jp_ctx.md.events.get(), await jp_ctx.md.world_blooms.get(), turn=turn_selector.turn,
                    )
                except ValueError as exc:
                    raise ReplyException(str(exc)) from exc
            event_id = finale["id"]
            args = remove_matched_text(args, turn_selector.matched_text)
            turn_selector = None
        else:
            if event_id is None:
                # 未指定轮次时仍以 CN 最新终章为目标，预览参数不能偷偷切成 JP 最新。
                try:
                    finale = select_world_bloom_finale(
                        await ctx.md.events.get(), await ctx.md.world_blooms.get(),
                    )
                except ValueError as exc:
                    raise ReplyException(str(exc)) from exc
                event_id = finale["id"]
        args = remove_matched_text(args, "终章")
        if event_matched_text is None:
            event_matched_text = f"event{event_id}"
            args = normalize_wl_args(f"{event_matched_text} {args}")
    selected_role_nickname: str | None = None
    selected_role_cid: int | None = None
    rule_event: dict | None = None
    resolved_cn_event: dict | None = None
    leading_ban_event_token: str | None = None

    # ================================ 首参数箱活简称定位 ================================ #
    # CN 有对应箱活时仍走原生组卡规则；仅 CN 缺失且 JP 存在时，才把解析出的
    # JP 活动 ID 交给既有预览引导/预览路由。
    if event_id is None:
        leading_ban_event_token = get_leading_ban_event_token(args)
        if leading_ban_event_token:
            try:
                resolved_cn_event = await get_event_by_ban_name(
                    ctx,
                    leading_ban_event_token,
                )
                event_id = resolved_cn_event["id"]
            except BanEventQueryNoResult:
                rule_event = await get_event_by_ban_name(
                    jp_ctx,
                    leading_ban_event_token,
                )
                event_id = rule_event["id"]
            event_matched_text = leading_ban_event_token

    # ================================ 第N次WL动态定位 ================================ #
    if turn_selector and preview_requested:
        assert_and_reply(
            not turn_selector.force_simulated,
            "“预览”和“模拟WL”不能同时使用；预览只读取 JP 已存在的真实活动规则",
        )
        assert_and_reply(
            event_id is None,
            "不能同时指定活动ID和第几次WL；具体活动请改用“章节N”或“角色昵称”",
        )
        nickname_pairs = list(get_character_nickname_data().nickname_ids)
        selected_role_nickname, role_arg = extract_wl_role_selector(
            args,
            [nickname for nickname, _ in nickname_pairs],
            allow_bare=True,
        )
        assert_and_reply(
            selected_role_nickname,
            f"第{turn_selector.turn}次WL预览还需要指定目标角色",
        )
        selected_role_cid = get_cid_by_nickname(selected_role_nickname)
        assert_and_reply(
            selected_role_cid is not None,
            f"无法识别WL目标角色 {selected_role_nickname}",
        )
        try:
            rule_event = select_world_bloom_turn(
                await jp_ctx.md.events.get(),
                await jp_ctx.md.world_blooms.get(),
                character_id=selected_role_cid,
                turn=turn_selector.turn,
            )
        except ValueError as exc:
            raise ReplyException(str(exc)) from exc
        event_id = rule_event["id"]
        args = remove_matched_text(args, turn_selector.matched_text)
        args = remove_matched_text(args, role_arg)
        event_matched_text = None
    elif preview_requested and event_id is None:
        raise ReplyException(
            "未来活动预览必须指定明确活动ID，或使用“第N次WL 角色名 预览”"
        )
    elif event_id is None:
        return args, None, False

    assert event_id is not None
    cn_event = resolved_cn_event or await ctx.md.events.find_by_id(event_id)
    native_args = args
    if cn_event and leading_ban_event_token:
        native_args = normalize_wl_args(
            f"event{event_id} "
            f"{remove_matched_text(args, leading_ban_event_token)}"
        )
    if not preview_manager.enabled():
        # 关闭开关必须完整恢复原生组卡路径；粘性检测记录保留在磁盘，重新
        # 启用后继续生效，但不能在关闭期间改变命令行为。
        if preview_requested:
            raise ReplyException("国服未来活动预览功能未启用")
        return native_args, None, False

    state = preview_manager.get_state()
    known_preview_event = (
        event_id in await preview_manager.tracked_event_ids()
    )

    # ================================ CN正式数据优先 ================================ #
    if cn_event:
        if known_preview_event and not await preview_manager.is_official_active(event_id):
            await preview_manager.mark_cn_detected(
                event_id,
                str(cn_event.get("eventType", "")),
            )
            raise ReplyException("国服活动数据正在同步，请稍后再试")
        if selected_role_nickname:
            # 第N次WL已经唯一定位到真实活动；改写成明确活动+角色后交回原生解析。
            args = normalize_wl_args(
                f"event{event_id} 角色{selected_role_nickname} {args}"
            )
        elif leading_ban_event_token:
            args = native_args
        return args, None, False
    if await preview_manager.blocks_preview(event_id):
        # CN_DETECTED/OFFICIAL_ACTIVE 后即使 CN 缓存短暂回退，也绝不重新使用 JP 规则。
        raise ReplyException("国服活动数据正在同步，请稍后再试")

    rule_event = rule_event or await jp_ctx.md.events.find_by_id(event_id)
    if not rule_event:
        if preview_requested:
            raise ReplyException(f"日服也不存在活动 #{event_id}，无法预览")
        return args, None, False

    event_type = rule_event.get("eventType")
    if event_type not in {"marathon", "world_bloom"}:
        if preview_requested:
            raise ReplyException(
                f"活动 #{event_id} 暂不支持预览；"
                "目前仅支持普通活动和 World Link 活动"
            )
        return args, None, False
    if not preview_manager.event_allowed_by_config(event_id, event_type):
        if preview_requested:
            raise ReplyException(f"活动 #{event_id} 暂未开放预览")
        return args, None, False

    if not preview_requested:
        explicit_cn = str(ctx.original_trigger_cmd).lower().startswith("/cn")
        raise ReplyException(build_preview_guide(
            event_id,
            explicit_cn=explicit_cn,
            command_kind=command_kind,
        ))

    if state.status != PreviewStatus.READY:
        preview_manager.wake()
        if state.status == PreviewStatus.ERROR:
            raise ReplyException("预览组卡暂时不可用，请稍后再试")
        raise ReplyException("预览数据正在准备，请稍后再试")
    if event_id not in set(state.manifest.get("event_ids", [])):
        raise ReplyException(f"活动 #{event_id} 暂时无法预览，请稍后再试")

    # ================================ Preview WL章节选择 ================================ #
    wl_cid = None
    chapter_arg = None
    role_arg = None
    finale = False
    finale_turn = None
    if event_type == "world_bloom":
        chapters = [
            chapter
            for chapter in await jp_ctx.md.world_blooms.get()
            if chapter.get("eventId") == event_id
        ]
        chapter_no, chapter_arg = extract_wl_chapter_selector(args)
        if selected_role_cid is None:
            nickname_pairs = list(get_character_nickname_data().nickname_ids)
            role_nickname, role_arg = extract_wl_role_selector(
                args,
                [nickname for nickname, _ in nickname_pairs],
                # Preview 只替换活动规则来源，命令语法必须与原生 WL 组卡一致。
                allow_bare=True,
            )
            selected_role_cid = (
                get_cid_by_nickname(role_nickname)
                if role_nickname
                else None
            )
        assert_and_reply(
            not (chapter_no and selected_role_cid),
            "不能同时指定 WL 章节号和角色章节",
        )
        finale = is_world_bloom_finale(event_id, chapters)
        if finale:
            assert_and_reply(chapter_no is None, "终章不区分角色章节，请直接指定目标角色")
            try:
                finale_turn = get_world_bloom_finale_turn(
                    await jp_ctx.md.events.get(), await jp_ctx.md.world_blooms.get(), event_id,
                )
            except ValueError as exc:
                raise ReplyException(str(exc)) from exc
            wl_cid = selected_role_cid
        else:
            try:
                chapter = choose_world_bloom_chapter(
                    chapters,
                    chapter_no=chapter_no,
                    character_id=selected_role_cid,
                )
            except ValueError as exc:
                raise ReplyException(str(exc)) from exc
            wl_cid = chapter["gameCharacterId"]
    else:
        chapter_no, chapter_arg = extract_wl_chapter_selector(args)
        role_nickname, role_arg = extract_wl_role_selector(
            args,
            [nickname for nickname, _ in get_character_nickname_data().nickname_ids],
            allow_bare=False,
        )
        assert_and_reply(
            chapter_no is None and role_nickname is None,
            f"活动 #{event_id} 不是 WL，不能指定章节",
        )

    for matched_text in (event_matched_text, chapter_arg, role_arg):
        if matched_text:
            args = remove_matched_text(args, matched_text)

    options.event_id = event_id
    options.world_bloom_character_id = wl_cid
    resolution = PreviewEventResolution(
        event_id=event_id,
        event_type=event_type,
        rule_event=rule_event,
        world_bloom_character_id=wl_cid,
        scope_fingerprint=state.scope_fingerprint,
        future_card_ids=frozenset(preview_manager.future_card_ids()),
        episode_optional_future_card_ids=frozenset(
            preview_manager.episode_optional_future_card_ids()
        ),
        is_finale=finale,
        world_bloom_turn=finale_turn,
    )
    return args, resolution, True


# 从args同时获取组卡目标活动或者指定属性&团模拟活动 直接修改options 返回剩余参数
async def extract_target_event_or_simulate_event(
    ctx: SekaiHandlerContext, 
    args: str,
    options: DeckRecommendOptions,
) -> str:
    args = normalize_wl_args(args)

    # ================================ 终章目标角色直通 ================================ #
    # 终章和普通 WL 不同，角色名表示“想冲的目标角色”，不是章节昵称。
    # 这里直接在上层消化掉这层语义，避免落到普通 WL 章节解析里。
    if "终章" in args:
        event, cid, args = await extract_target_event(ctx, args, "all", True, True)
        options.event_id = event["id"]
        options.world_bloom_character_id = cid
        return args

    # ================================ WL活动轮次 ================================ #
    # 真实轮次完全按 worldBlooms 中是否包含目标角色动态定位，VS 也不再依赖
    # [140, 179] 这类会随第三轮实装失效的固定活动 ID。
    if turn_selector := extract_wl_turn_selector(args):
        args_without_turn = remove_matched_text(args, turn_selector.matched_text)
        explicit_event_match = (
            re.search(r"(?:活动|event)\s*(\d+)", args_without_turn, re.IGNORECASE)
            or re.search(r"(?:^|\s)(\d{1,3})(?=$|\s)", args_without_turn)
        )
        assert_and_reply(
            not explicit_event_match,
            "不能同时指定活动ID和第几次WL；具体活动的章节请使用“章节N”或“角色昵称”",
        )

        nickname_pairs = list(get_character_nickname_data().nickname_ids)
        wl_nickname, nickname_arg = extract_wl_role_selector(
            args_without_turn,
            [nickname for nickname, _ in nickname_pairs],
            allow_bare=True,
        )
        assert_and_reply(
            wl_nickname,
            f"第{turn_selector.turn}次WL还需要指定目标角色，例如“第{turn_selector.turn}次WL ena”",
        )
        cid = get_cid_by_nickname(wl_nickname)
        assert_and_reply(cid, f"无法识别WL目标角色 {wl_nickname}")
        remaining_args = remove_matched_text(args_without_turn, nickname_arg)
        unit = get_unit_by_chara_id(cid)

        if not turn_selector.force_simulated:
            try:
                target_event = select_world_bloom_turn(
                    await ctx.md.events.get(),
                    await ctx.md.world_blooms.get(),
                    character_id=cid,
                    turn=turn_selector.turn,
                )
                options.event_id = target_event["id"]
                options.world_bloom_character_id = cid
                return remaining_args
            except ValueError:
                raise ReplyException(
                    f"找不到{get_region_name(ctx.region)}已实装的第"
                    f"{turn_selector.turn}次WL（角色{wl_nickname}）；"
                    f"如需强制模拟请使用“模拟WL{turn_selector.turn} {wl_nickname}”"
                )

        # 只有“模拟WLN”显式语法才允许进入没有真实活动规则的模拟分支；
        # 最大轮次由 start.sh 完成原生能力验证后注入，不只凭用户参数放行。
        simulation_max_turn = get_wl_simulation_max_turn()
        assert_and_reply(
            1 <= turn_selector.turn <= simulation_max_turn,
            f"当前原生组卡库仅支持模拟 WL1～WL{simulation_max_turn}；"
            f"第{turn_selector.turn}次 WL 如已实装，请使用"
            "“第N次WL 角色名”动态定位",
        )
        options.event_unit = unit
        options.world_bloom_event_turn = turn_selector.turn
        options.world_bloom_character_id = cid
        return remaining_args

    # 25需要优先匹配团队，对于活动id内包含25的情况，必须让团队的25两边不能有数字或者"event"、"活动"
    # 这样只有想以单独数字25指定25期活动时可能产生歧义，为该情况额外添加用户提示
    # 匹配团名和属性名，并检查25的情况
    attr, args = extract_card_attr(args, default=None)
    unit, new_args = extract_unit(args, default=None)
    index_25 = args.find('25')
    if unit == "piapro" and 'vs' not in args:
        # vs加成活动只能匹配vs，避免v的误匹配
        unit = None
    elif unit == "school_refusal" and index_25 != -1:
        left = args[index_25 - 1] if index_25 - 1 >= 0 else ' '
        right = args[index_25 + 2] if index_25 + 2 < len(args) else ' '
        if left.isdigit() or right.isdigit() or left in ('t', '活'):
            # 取消匹配，把参数让给活动匹配
            unit = None
        else:
            args = new_args
    else:
        args = new_args

    if unit and attr:
        options.event_unit = unit
        options.event_attr = attr
        return args
    if unit or attr:
        hint = f"你在参数中指定了{'团名' if unit else '颜色'}，"
        hint += f"这意味着你需要加成是指定团+颜色的模拟活动组卡，"
        hint += f"请再指定{'颜色' if unit else '团名'}\n"
        hint += f"如果想限制仅某团/某颜色卡牌上场，请使用"
        if unit: hint += f" \"仅{UNIT_ABBRS[unit]}\""
        if attr: hint += f" \"仅{CARD_ATTR_ABBR[attr]}\""
        hint += "\n"
        if index_25 != -1:
            hint += "如果你想指定是25期活动而不是25时，请使用 \"event25\""
        raise ReplyException(hint.strip())

    # 匹配活动
    event, wl_cid, args = await extract_target_event(
        ctx, 
        args, 
        match_type="all", 
        default_return_current=True, 
        raise_if_not_found=True,
    )
    options.event_id = event['id']
    options.world_bloom_character_id = wl_cid
    return args

# 从args中提取组卡目标
def extract_target(args: str, options: DeckRecommendOptions) -> str:
    options.target = "score"

    for keyword in POWER_TARGET_KEYWORDS:
        if keyword in args:
            args = args.replace(keyword, "").strip()
            options.target = "power"
            break

    for keyword in SKILL_TARGET_KEYWORDS:
        if keyword in args:
            args = args.replace(keyword, "").strip()
            options.target = "skill"
            break
    
    return args.strip()

# 从args中提取随机因素选择策略
def extract_random_strategy(
    args: str, 
    options: DeckRecommendOptions,
    default_skill_order_strategy: str,
    default_skill_reference_strategy: str,
) -> str:
    for seg in args.split():
        # 技能顺序选择
        for keyword in SKILL_ORDER_KEYWORDS:
            if keyword in seg:
                if any(kw in seg for kw in MAX_KEYWORDS):
                    options.skill_order_choose_strategy = "max"
                elif any(kw in seg for kw in MIN_KEYWORDS):
                    options.skill_order_choose_strategy = "min"
                elif any(kw in seg for kw in AVG_KEYWORDS):
                    options.skill_order_choose_strategy = "average"
                else:
                    # 指定顺序
                    options.skill_order_choose_strategy = "specific"
                    try:
                        order = seg.replace(keyword, "").strip()
                        order = [int(c) - 1 for c in order]
                        assert set(order) == set(range(5))
                        options.specific_skill_order = order
                    except:
                        raise ReplyException("""
指定技能顺序方式:
最优顺序: /指令 ... 技能顺序最优
最差顺序: /指令 ... 技能顺序最差
平均顺序: /指令 ... 技能顺序平均
特定顺序: /指令 ... 技能顺序12345
""".strip())
                args = args.replace(seg, "", 1).strip()
        # 技能吸取选择
        for keyword in SKILL_REF_KEYWORDS:
            if keyword in seg:
                if any(kw in seg for kw in MAX_KEYWORDS):
                    options.skill_reference_choose_strategy = "max"
                elif any(kw in seg for kw in MIN_KEYWORDS):
                    options.skill_reference_choose_strategy = "min"
                elif any(kw in seg for kw in AVG_KEYWORDS):
                    options.skill_reference_choose_strategy = "average"
                args = args.replace(seg, "", 1).strip()
    
    if options.skill_order_choose_strategy is None:
        options.skill_order_choose_strategy = default_skill_order_strategy
    if options.skill_reference_choose_strategy is None:
        options.skill_reference_choose_strategy = default_skill_reference_strategy

    return args.strip()
                
# 从args中提取固定卡牌
def extract_fixed_cards_and_characters(args: str, options: DeckRecommendOptions) -> str:
    args = args.replace('＃', '#')
    if '#' in args:
        args, fixed_args = args.split('#', 1)
        fixed_cards, fixed_characters = [], []
        try:
            # 固定卡牌
            fixed_cards = list(map(int, fixed_args.strip().split()))
        except:
            try:
                # 固定角色
                for seg in fixed_args.strip().split():
                    nickname, _ = extract_nickname_from_args(seg)
                    assert nickname
                    fixed_characters.append(get_cid_by_nickname(nickname))
                assert fixed_characters
            except:
                raise ReplyException("""
格式错误，#固定卡牌 或 #固定角色 必须放在最后，示例:
/组卡指令 其他参数 #123 456 789...
/组卡指令 其他参数 #miku rin...
如果你想在固定卡牌时同时指定该卡牌的状态，示例:
/组卡指令 123满技能满破 #123
""".strip())

        if fixed_cards:
            assert_and_reply(len(fixed_cards) <= 5, f"固定卡牌数量不能超过5张")
            assert_and_reply(len(set(fixed_cards)) == len(fixed_cards), "固定卡牌不能重复")
            options.fixed_cards = fixed_cards

        elif fixed_characters:
            assert_and_reply(len(fixed_characters) <= 5, f"固定角色数量不能超过5个")
            assert_and_reply(len(set(fixed_characters)) == len(fixed_characters), "固定角色不能重复")
            options.fixed_characters = fixed_characters

    return args.strip()

# 从args中提取卡牌设置
def extract_card_config(args: str, options: DeckRecommendOptions, default_nochange=False) -> str:
    def get_prefix_digit(s: str) -> Optional[int]:
        d = ""
        for c in s:
            if c.isdigit():
                d += c
            else:
                break
        return int(d) if d else None

    def has_config_keyword(s: str):
        return any(
            keyword in s for keyword 
            in DISABLE_KEYWORDS + SKILL_MAX_KEYWORDS + MASTER_MAX_KEYWORDS + EPISODE_READ_KEYWORDS + CANVAS_KEYWORDS
        )

    def apply_card_config(args: str, cfgs: List[DeckRecommendCardConfig]) -> str:
        for keyword in DISABLE_KEYWORDS:
            if keyword in args:
                for cfg in cfgs:
                    cfg.disable = True
                args = args.replace(keyword, "").strip()
                break
        for keyword in SKILL_MAX_KEYWORDS:
            if keyword in args:
                for cfg in cfgs:
                    cfg.skill_max = True
                args = args.replace(keyword, "").strip()
                break
        for keyword in MASTER_MAX_KEYWORDS:
            if keyword in args:
                for cfg in cfgs:
                    cfg.master_max = True
                args = args.replace(keyword, "").strip()
                break
        for keyword in EPISODE_READ_KEYWORDS:
            if keyword in args:
                for cfg in cfgs:
                    cfg.episode_read = True
                args = args.replace(keyword, "").strip()
                break
        for keyword in CANVAS_KEYWORDS:
            if keyword in args:
                for cfg in cfgs:
                    cfg.canvas = True
                args = args.replace(keyword, "").strip()
                break
        return args.strip()

    if default_nochange:
        options.rarity_1_config = NOCHANGE_CARD_CONFIG
        options.rarity_2_config = NOCHANGE_CARD_CONFIG
        options.rarity_3_config = NOCHANGE_CARD_CONFIG
        options.rarity_4_config = NOCHANGE_CARD_CONFIG
        options.rarity_birthday_config = NOCHANGE_CARD_CONFIG
    else:
        options.rarity_1_config = DEFAULT_CARD_CONFIG_12
        options.rarity_2_config = DEFAULT_CARD_CONFIG_12
        options.rarity_3_config = DEFAULT_CARD_CONFIG_34bd
        options.rarity_4_config = DEFAULT_CARD_CONFIG_34bd
        options.rarity_birthday_config = DEFAULT_CARD_CONFIG_34bd

    segs = args.split()

    # 稀有度单独设置
    for rarity, cfg in [
        ('一星', options.rarity_1_config),
        ('二星', options.rarity_2_config),
        ('三星', options.rarity_3_config),
        ('四星', options.rarity_4_config),
        ('生日', options.rarity_birthday_config),
    ]:
        for seg in segs:
            if seg.startswith(rarity) and has_config_keyword(seg):
                apply_card_config(seg, [cfg])
                args = args.replace(seg, "").strip()
    
    # 卡牌单独设置
    single_card_configs = []
    for seg in segs:
        card_id = get_prefix_digit(seg)
        if card_id is not None and has_config_keyword(seg):
            cfg = DeckRecommendSingleCardConfig()
            cfg.card_id = card_id
            cfg.level_max = True
            apply_card_config(seg, [cfg])
            single_card_configs.append(cfg)
            args = args.replace(seg, "").strip()
    options.single_card_configs = single_card_configs

    # 全体设置
    args = apply_card_config(args, [
        options.rarity_1_config,
        options.rarity_2_config,
        options.rarity_3_config,
        options.rarity_4_config,
        options.rarity_birthday_config,
    ])

    # bfes不变设置
    options.keep_after_training_state = False
    for keyword in KEEP_AFTERTRAINING_STATE_KEYWORDS:
        if keyword in args:
            options.keep_after_training_state = True
            args = args.replace(keyword, "").strip()
            break

    return args

# 从args中提取多人live相关设置
def extract_multilive_options(args: str, options: DeckRecommendOptions) -> str:
    if options.live_type != "multi":
        return args.strip()

    options.multi_live_teammate_power = DEFAULT_TEAMMATE_POWER
    options.multi_live_teammate_score_up = DEFAULT_TEAMMATE_SCOREUP

    segs = args.split()
    for seg in segs:
        for keyword in TEAMMATE_POWER_KEYWORDS:
            if keyword in seg:
                value = seg.replace(keyword, "").strip()
                try:
                    options.multi_live_teammate_power = parse_large_number(value)
                    args = args.replace(seg, "", 1).strip()
                    break
                except:
                    raise ReplyException(f"无法解析指定的队友综合力\"{value}\"")
        for keyword in TEAMMATE_SCOREUP_KEYWORDS:
            if keyword in seg:
                value = seg.replace(keyword, "").strip()
                try:
                    options.multi_live_teammate_score_up = int(value)
                    args = args.replace(seg, "", 1).strip()
                    break
                except:
                    raise ReplyException(f"无法解析指定的队友实效\"{value}\"")
        for keyword in SKILL_TARGET_KEYWORDS:
            if keyword in seg:
                value = seg.replace(keyword, "").strip()
                if value.isdigit():
                    options.multi_live_score_up_lower_bound = int(value)
                    options.multi_live_teammate_score_up = int(value)
                    args = args.replace(seg, "", 1).strip()
                    break

    return args.strip()

# 从args中提取歌曲和难度，返回用于匹配歌曲的参数
async def extract_music_and_diff(
    ctx: SekaiHandlerContext, 
    args: str, 
    options: DeckRecommendOptions, 
    rec_type: str, 
    live_type: str, 
    additional_args: dict,
) -> str:
    jp_ctx = SekaiHandlerContext.from_region('jp')
    search_options = MusicSearchOptions(
        use_emb=False,
        use_id=True,
        use_nidx=True,
        raise_when_err=False,
    )

    # 歌曲比较模式匹配（多首歌曲）
    if additional_args.get('music_compare'):
        segs = args.split()
        assert_and_reply(len(segs) <= MUSCI_COMPARE_MAX_MUSIC_NUM, f"最多只能指定 {MUSCI_COMPARE_MAX_MUSIC_NUM} 首歌曲进行比较")
        additional_args['music_diffs_to_compare'] = []
        for seg in segs:
            music_diff, seg = extract_diff(seg, default='master')
            search_options.diff = music_diff
            music = (await search_music(jp_ctx, seg, search_options)).music
            assert_and_reply(music, f"在组卡支持的所有歌曲中找不到\"{seg}\"")
            additional_args['music_diffs_to_compare'].append((music['id'], music_diff, seg))
        return ""

    # 一般歌曲匹配（单首歌曲&默认判断）
    options.music_diff, args = extract_diff(args, default=None)
    args = args.strip()
    if args:
        search_options.diff = options.music_diff
        music = (await search_music(jp_ctx, args, search_options)).music
        err_msg = f"在组卡支持的所有歌曲中找不到\"{args}\""
        if len(args.split()) > 1:
            err_msg += "，如果你要对多首歌曲进行比较，请加上\"歌曲比较\""
        err_msg += f"，发送\"{ctx.trigger_cmd}help\"查看帮助"
        assert_and_reply(music, err_msg)
        options.music_id = music['id']

    # 已指定歌曲和难度
    if options.music_id is not None and options.music_diff is not None:
        return args

    # 只指定歌曲未指定难度：默认使用master
    if options.music_id is not None and options.music_diff is None:
        options.music_diff = 'master'
        return args
    
    # 未指定歌曲：查找默认歌曲
    default_musicdiffs = config.get('deck.default_musicdiffs')[rec_type]
    if isinstance(default_musicdiffs, dict):
        default_musicdiffs = default_musicdiffs[live_type]
    for mid, diff in default_musicdiffs:
        if mid == 'omakase': mid = OMAKASE_MUSIC_ID
        if mid == OMAKASE_MUSIC_ID or await is_valid_music(ctx, mid, leak=False, diff=diff):
            options.music_id = mid
            options.music_diff = diff
            additional_args['use_default_music'] = True
            return args
        
    raise Exception("组卡未正确配置默认歌曲")

# 从args中提取不在options中的参数
def extract_addtional_options(args: str) -> Tuple[dict, str]:
    ret = {}

    war_prepare, args = extract_war_prepare_options(args)
    ret.update(war_prepare)

    if "全当期" in args:
        ret['all_event_cards'] = True
        args = args.replace("全当期", "", 1).strip()

    for keyword in FINAL_CHAPTER_BADGE_KEYWORDS:
        if keyword in args:
            ret['final_chapter_badge_sim'] = True
            args = args.replace(keyword, "", 1).strip()
            break

    for boost in reversed(BOOST_BONUS_DICT.keys()):
        for keyword in BOOST_KEYWORDS:
            kw = f"{boost}{keyword}"
            if kw in args:
                ret['boost'] = boost
                args = args.replace(kw, "", 1).strip()
                break

    for level in reversed(range(1, 21)):
        for keyword in AREA_ITEM_KEYWORDS:
            if keyword not in args:
                continue
            for kw in (
                f"{keyword}{level}级",
                f"{level}级{keyword}",
                f"{keyword}{level}",
                f"{level}{keyword}",
            ):
                if kw in args:
                    ret['area_item_level'] = level
                    args = args.replace(kw, "", 1).strip()
                    break

    for unit, keywords in UNIT_FILTER_KEYWORDS.items():
        for keyword in keywords:
            if keyword in args:
                ret['unit_filter'] = unit
                args = args.replace(keyword, "", 1).strip()
                break

    for names in CARD_ATTR_NAMES:
        for name in names:
            keyword = '纯' + name
            if keyword in args:
                ret['attr_filter'] = names[0]
                args = args.replace(keyword, "", 1).strip()
                break
            keyword = '仅' + name
            if keyword in args:
                ret['attr_filter'] = names[0]
                args = args.replace(keyword, "", 1).strip()
                break

    for keyword in SUB_MAX_PROFILE_KEYWORDS:
        if keyword in args:
            ret['sub_max_profile'] = True
            args = args.replace(keyword, "", 1).strip()
            break
    
    for keyword in MAX_PROFILE_KEYWORDS:
        if keyword in args:
            ret['max_profile'] = True
            args = args.replace(keyword, "", 1).strip()
            break

    for keyword in CURRENT_DECK_KEYWORDS:
        if keyword in args:
            ret['use_current_deck'] = True
            args = args.replace(keyword, "", 1).strip()
            break

    for keyword in MUSIC_COMPARE_KEYWORDS:
        if keyword in args:
            ret['music_compare'] = True
            args = args.replace(keyword, "", 1).strip()

    ret['excluded_cards'] = []
    segs = args.split()
    for seg in segs:
        if seg[0] == '-' and seg[1:].isdigit():
            try:
                x = int(seg[1:])
                if 0 < x < 5000:
                    ret['excluded_cards'].append(x)
                    args = args.replace(seg, "", 1).strip()
            except ValueError:
                pass

    return ret, args.strip()


# 从args中提取活动组卡参数
async def extract_event_options(ctx: SekaiHandlerContext, args: str) -> Dict:
    args = ctx.get_args().strip().lower()

    alias_mode = EVENT_DECK_ALIAS_MODES.get(
        str(ctx.trigger_cmd or '').strip().lower()
    )
    if alias_mode == '预览':
        has_preview_keyword = re.search(r'(?i)(?:预览|预演|preview)', args)
        if not has_preview_keyword:
            args = f'预览 {args}'.strip()
    elif alias_mode == '备战':
        if not any(keyword in args for keyword in WAR_PREPARE_KEYWORDS):
            args = f'备战 {args}'.strip()

    options = DeckRecommendOptions()

    preview_requested, args = extract_preview_keyword(args)
    additional, args = extract_addtional_options(args)

    args = extract_live_type(args, options)
    args = extract_random_strategy(args, options, "average", "average")
    args = extract_multilive_options(args, options)
    args = extract_fixed_cards_and_characters(args, options)
    args = extract_card_config(args, options)
    args = extract_target(args, options)

    # 算法
    options.algorithm = "all"
    options.timeout_ms = int(RECOMMEND_TIMEOUT_CFG.get() * 1000)
    if "dfs" in args:
        options.algorithm = "dfs"
        args = args.replace("dfs", "").strip()
        options.timeout_ms = int(SINGLE_ALG_RECOMMEND_TIMEOUT_CFG.get() * 1000)

    # 活动id
    args, preview_resolution, preview_handled = await extract_preview_target_event(
        ctx,
        args,
        options,
        preview_requested=preview_requested,
        match_type="all",
        command_kind="event",
    )
    if not preview_handled:
        args = await extract_target_event_or_simulate_event(ctx, args, options)
        
    # 歌曲id和难度
    args = await extract_music_and_diff(ctx, args, options, "event", options.live_type, additional)

    # 组卡限制
    options.limit = config.get('deck.return_deck_num.multi')

    # 模拟退火设置
    options.sa_options = DeckRecommendSaOptions()
    options.sa_options.max_no_improve_iter = 10000

    return {
        'options': options,
        'last_args': args.strip(),
        'additional': additional,
        'preview_resolution': preview_resolution,
    }

# 从args中提取挑战组卡参数
async def extract_challenge_options(ctx: SekaiHandlerContext, args: str) -> Dict:
    args = ctx.get_args().strip().lower()
    options = DeckRecommendOptions()

    preview_requested, args = extract_preview_keyword(args)
    assert_and_reply(
        not preview_requested,
        "预览仅支持活动组卡和加成组卡",
    )
    additional, args = extract_addtional_options(args)

    args = extract_live_type(args, options)
    options.live_type = 'challenge_auto' if options.live_type == 'auto' else 'challenge'
    random_strategy = 'average' if 'auto' in options.live_type else 'max'
    args = extract_random_strategy(args, options, random_strategy, random_strategy)
    args = extract_fixed_cards_and_characters(args, options)
    args = extract_card_config(args, options)
    args = extract_target(args, options)

    # 算法
    options.algorithm = "all"
    options.timeout_ms = int(RECOMMEND_TIMEOUT_CFG.get() * 1000)
    if "dfs" in args:
        options.algorithm = "dfs"
        args = args.replace("dfs", "").strip()
        options.timeout_ms = int(SINGLE_ALG_RECOMMEND_TIMEOUT_CFG.get() * 1000)
    
    # 指定角色
    options.challenge_live_character_id = None
    segs = args.split()
    full_nickname, part_nickname = None, None
    for seg in segs:
        nickname, rest = extract_nickname_from_args(seg)
        if rest.isdigit():  # 不匹配角色名+数字
            continue
        if not full_nickname and nickname and not rest:
            full_nickname = nickname
        if not part_nickname and nickname:
            part_nickname = nickname 
    # 优先使用完全匹配的昵称
    if full_nickname:
        options.challenge_live_character_id = get_cid_by_nickname(full_nickname)
        args = args.replace(full_nickname, "", 1).strip()
    elif part_nickname:
        options.challenge_live_character_id = get_cid_by_nickname(part_nickname)
        args = args.replace(part_nickname, "", 1).strip()
    ## 不指定角色情况下每个角色都组1个最强卡

    # 歌曲id和难度
    args = await extract_music_and_diff(ctx, args, options, "challenge", options.live_type, additional)

    # 组卡限制
    options.limit = config.get('deck.return_deck_num.challenge')

    # 模拟退火设置
    options.sa_options = DeckRecommendSaOptions()
    if options.challenge_live_character_id is None:
        options.sa_options.run_num = 5  # 不指定角色情况下适当减少模拟退火次数

    return {
        'options': options,
        'last_args': args.strip(),
        'additional': additional,
    }

# 从args中提取长草组卡参数
async def extract_no_event_options(ctx: SekaiHandlerContext, args: str) -> Dict:
    args = ctx.get_args().strip().lower()
    options = DeckRecommendOptions()

    preview_requested, args = extract_preview_keyword(args)
    assert_and_reply(
        not preview_requested,
        "预览仅支持活动组卡和加成组卡",
    )
    additional, args = extract_addtional_options(args)

    args = extract_live_type(args, options)
    args = extract_random_strategy(args, options, "average", "average")
    args = extract_multilive_options(args, options)
    args = extract_fixed_cards_and_characters(args, options)
    args = extract_card_config(args, options)
    args = extract_target(args, options)

    # 算法
    options.algorithm = "all"
    options.timeout_ms = int(NO_EVENT_RECOMMEND_TIMEOUT_CFG.get() * 1000)
    if "dfs" in args:
        options.algorithm = "dfs"
        args = args.replace("dfs", "").strip()
        options.timeout_ms = int(SINGLE_ALG_RECOMMEND_TIMEOUT_CFG.get() * 1000)

    # 活动id
    options.event_id = None
        
    # 歌曲id和难度
    args = await extract_music_and_diff(ctx, args, options, "event", options.live_type, additional)

    # 组卡限制
    options.limit = config.get('deck.return_deck_num.multi')

    # 模拟退火设置
    options.sa_options = DeckRecommendSaOptions()
    options.sa_options.max_no_improve_iter = 50000

    return {
        'options': options,
        'last_args': args.strip(),
        'additional': additional,
    }

# 从args中提取加成组卡参数
async def extract_bonus_options(ctx: SekaiHandlerContext, args: str) -> Dict:
    args = ctx.get_args().strip().lower()
    options = DeckRecommendOptions()

    preview_requested, args = extract_preview_keyword(args)
    additional, args = extract_addtional_options(args)

    options.algorithm = "dfs"
    options.timeout_ms = int(BONUS_RECOMMEND_TIMEOUT_CFG.get() * 1000)
    options.target = "bonus"
    options.live_type = "solo"

    # 卡牌设置
    options.rarity_1_config = NOCHANGE_CARD_CONFIG
    options.rarity_2_config = NOCHANGE_CARD_CONFIG
    options.rarity_3_config = NOCHANGE_CARD_CONFIG
    options.rarity_4_config = NOCHANGE_CARD_CONFIG
    options.rarity_birthday_config = NOCHANGE_CARD_CONFIG

    # 活动id
    args, preview_resolution, preview_handled = await extract_preview_target_event(
        ctx,
        args,
        options,
        preview_requested=preview_requested,
        match_type="full",
        command_kind="bonus",
    )
    if not preview_handled:
        event, wl_cid, args = await extract_target_event(
            ctx, args,
            match_type="full",
            default_return_current=True,
            raise_if_not_found=True,
        )
        options.event_id = event['id']
        options.world_bloom_character_id = wl_cid
        
    # 歌曲id和难度
    await extract_music_and_diff(ctx, "", options, "event", options.live_type, additional)

    # 组卡限制
    options.limit = config.get('deck.return_deck_num.bonus')

    # 目标加成
    try:
        options.target_bonus_list = list(map(int, args.split()))
        assert options.target_bonus_list
    except:
        raise ReplyException("""
使用方式: /加成组卡 加成 其他参数...
例如: /加成组卡 120
""".strip())

    return {
        'options': options,
        'last_args': '',
        'additional': additional,
        'preview_resolution': preview_resolution,
    }

# 从args中提取烤森组卡参数
async def extract_mysekai_options(ctx: SekaiHandlerContext, args: str) -> Dict:
    args = ctx.get_args().strip().lower()
    options = DeckRecommendOptions()

    preview_requested, args = extract_preview_keyword(args)
    assert_and_reply(
        not preview_requested,
        "烤森组卡暂不支持预览",
    )
    additional, args = extract_addtional_options(args)

    options.algorithm = "xbb"
    options.timeout_ms = int(RECOMMEND_TIMEOUT_CFG.get() * 1000)
    if "dfs" in args:
        options.algorithm = "dfs"
        args = args.replace("dfs", "").strip()
        options.timeout_ms = int(SINGLE_ALG_RECOMMEND_TIMEOUT_CFG.get() * 1000)
    options.live_type = "mysekai"

    args = extract_fixed_cards_and_characters(args, options)
    args = extract_card_config(args, options, default_nochange=True)

    args = await extract_target_event_or_simulate_event(ctx, args, options)

    # 组卡限制
    options.limit = config.get('deck.return_deck_num.mysekai')

    # 歌曲id和难度
    await extract_music_and_diff(ctx, "", options, "event", "multi", additional)

    return {
        'options': options,
        'last_args': '',
        'additional': additional,
    }


# ======================= 处理逻辑 ======================= #

RECOMMEND_SERVERS_CFG = config.item("deck.servers")
_deckrec_request_id = 0


_OMAKASE_REQUIRED_KEYS = (
    'music_time',
    'event_rate',
    'base_score',
    'base_score_auto',
    'skill_score_solo',
    'skill_score_auto',
    'skill_score_multi',
    'fever_score',
    'fever_end_time',
    'tap_count',
)


def _is_valid_omakase_meta(item: dict) -> bool:
    """检查单条 MusicMeta 是否具备生成随机曲平均值所需的完整字段。"""
    if any(item.get(key) is None for key in _OMAKASE_REQUIRED_KEYS):
        return False
    for key in ('skill_score_solo', 'skill_score_auto', 'skill_score_multi'):
        scores = item[key]
        if not isinstance(scores, list) or len(scores) < 6:
            return False
    return True


# 添加OMAKASE音乐
def add_omakase_music(music_metas: list[dict]) -> list[dict]:
    """从真实谱面重算一首六难度虚拟曲，返回新列表，不污染共享 MusicMeta。"""
    # 排除旧虚拟曲，避免重复追加及把历史平均值再次计入平均。
    music_metas = [item for item in music_metas if item.get('music_id') != OMAKASE_MUSIC_ID]
    candidates = [
        item
        for item in music_metas
        if item.get('difficulty') in OMAKASE_MUSIC_DIFFS and _is_valid_omakase_meta(item)
    ]
    if candidates:
        omakase = {
            "music_id": OMAKASE_MUSIC_ID,
            "difficulty": None,
            "music_time": 0.0,
            "event_rate": 0.0,
            "base_score": 0.0,
            "base_score_auto": 0.0,
            "skill_score_solo": [0.0 for _ in range(6)],
            "skill_score_auto": [0.0 for _ in range(6)],
            "skill_score_multi": [0.0 for _ in range(6)],
            "fever_score": 0,
            "fever_end_time": 0,
            "tap_count": 0,
        }

        music_count = len(candidates)
        for item in candidates:
            omakase['music_time'] += item['music_time']
            omakase['event_rate'] += item['event_rate']
            omakase['base_score'] += item['base_score']
            omakase['base_score_auto'] += item['base_score_auto']
            for i in range(6):
                omakase['skill_score_solo'][i] += item['skill_score_solo'][i]
                omakase['skill_score_auto'][i] += item['skill_score_auto'][i]
                omakase['skill_score_multi'][i] += item['skill_score_multi'][i]
            omakase['fever_score'] += item['fever_score']
            omakase['fever_end_time'] += item['fever_end_time']
            omakase['tap_count'] += item['tap_count']

        omakase['music_time'] /= music_count
        omakase['event_rate'] = int(omakase['event_rate'] / music_count)
        omakase['base_score'] /= music_count
        omakase['base_score_auto'] /= music_count
        for i in range(6):
            omakase['skill_score_solo'][i] /= music_count
            omakase['skill_score_auto'][i] /= music_count
            omakase['skill_score_multi'][i] /= music_count
        omakase['fever_score'] /= music_count
        omakase['fever_end_time'] /= music_count
        omakase['tap_count'] = int(omakase['tap_count'] / music_count)

        for difficulty in ('easy', 'normal', 'hard', 'expert', 'master', 'append'):
            new_omakase = omakase.copy()
            new_omakase['difficulty'] = difficulty
            music_metas.append(new_omakase)
    return music_metas

# 获取deck的hash
def get_deck_hash(deck: RecommendDeck, preserve_order: bool = False) -> tuple:
    """按实际卡组识别候选；指定技能顺序时保留所有卡位。"""
    card_ids = tuple(card.card_id for card in deck.cards)
    if preserve_order:
        return card_ids
    # 同分同综合力不代表同一队；平均等模式仅合并队长相同的等价排列。
    return (card_ids[0], tuple(sorted(card_ids[1:])))

# 打印组卡配置
def log_options(ctx: SekaiHandlerContext, user_id: int, options: DeckRecommendOptions):
    def cardconfig2str(cfg: DeckRecommendCardConfig):
        return f"{(int)(cfg.disable)}{(int)(cfg.level_max)}{(int)(cfg.episode_read)}{(int)(cfg.master_max)}{(int)(cfg.skill_max)}"
    log = "组卡配置: "
    log += f"region={ctx.region}, "
    log += f"uid={user_id}, "
    log += f"type={options.live_type}, "
    log += f"mid={options.music_id}, "
    log += f"mdiff={options.music_diff}, "
    log += f"eid={options.event_id}, "
    log += f"wl_cid={options.world_bloom_character_id}, "
    log += f"challenge_cid={options.challenge_live_character_id}, "
    log += f"limit={options.limit}, "
    log += f"member={options.member}, "
    log += f"rarity1={cardconfig2str(options.rarity_1_config)}, "
    log += f"rarity2={cardconfig2str(options.rarity_2_config)}, "
    log += f"rarity3={cardconfig2str(options.rarity_3_config)}, "
    log += f"rarity4={cardconfig2str(options.rarity_4_config)}, "
    log += f"rarity_bd={cardconfig2str(options.rarity_birthday_config)}, "
    log += f"fixed_cards={options.fixed_cards}"
    logger.info(log)

# ================================ 组卡结果排序与后端调用 ================================ #
def get_deck_target_key(deck: RecommendDeck, options: DeckRecommendOptions):
    """按组卡目标生成队伍排序键。"""
    if options.live_type == "mysekai":
        return (deck.mysekai_event_point, deck.total_power)
    if options.target == "score":
        return (deck.score, deck.multi_live_score_up)
    if options.target == "power":
        return deck.total_power
    if options.target == "skill":
        return deck.multi_live_score_up
    if options.target == "bonus":
        return (-deck.event_bonus_rate, deck.score)


async def do_deck_recommend_batch(
    ctx: SekaiHandlerContext, 
    options_list: list[DeckRecommendOptions],
    user_data: bytes,
    servers_override: Optional[list[dict]] = None,
    support_limits: Optional[dict] = None,
) -> list[Tuple[DeckRecommendResult, List[str], Dict[str, Tuple[timedelta, timedelta]]]]:
    """批量请求同一后端，返回各组队伍、算法来源和计算及等待耗时。

    support_limits 用于接收后端附带的 WL 后排上限，旧后端缺少此字段时保持空字典。
    """
    # 获取组卡后端相关信息
    servers = (
        servers_override
        if servers_override is not None
        else RECOMMEND_SERVERS_CFG.get()
    )
    if not servers:
        raise ReplyException("未配置可用的组卡服务")
    server_urls = [s['url'] for s in servers]
    server_weights = [s['weight'] for s in servers]
    server_url_indices = list(range(len(server_urls)))
    server_min_weight = min([w for w in server_weights if w > 0], default=0)
    if server_min_weight <= 0:
        raise ReplyException("未配置可用的组卡服务")
    
    # 负载均衡决定请求后端优先级
    global _deckrec_request_id
    _deckrec_request_id += 1
    server_order = [[] for _ in range(server_min_weight)]
    for i, w in enumerate(server_weights):
        for j in range(w):
            server_order[j % len(server_order)].append(i)
    server_order = [idx for sublist in server_order for idx in sublist]
    select_idx = server_order[_deckrec_request_id % len(server_order)]
    urls = server_urls[select_idx:] + server_urls[:select_idx]
    url_indices = server_url_indices[select_idx:] + server_url_indices[:select_idx]

    # 通用请求函数
    async def req(payload: bytes, url: str) -> dict:
        async with get_client_session().post(url, data=payload) as resp:
            if resp.status != 200:
                msg = f"{resp.status}: "
                raw_detail = ""
                body_text = ""
                try:
                    body_text = await resp.text()
                    # 组卡服务有时会被 WAF / 反代拦截并返回整页 HTML。
                    # 这里不能把原文直接拼进 ReplyException，否则：
                    # 1. 用户会看到整页垃圾 HTML；
                    # 2. 外层 logger.warning(get_exc_desc(e)) 会把日志直接打爆。
                    err_data = loads_json(body_text)
                    if isinstance(err_data, dict) and 'detail' in err_data:
                        raw_detail = err_data['detail']
                    else:
                        raw_detail = err_data
                except Exception:
                    raw_detail = body_text
                msg += summarize_http_error_detail(raw_detail, resp.content_type)
                raise ReplyException(msg)
            return await resp.json()

    # 用户数据负载
    userdata_payload = []
    add_payload_segment(userdata_payload, user_data)
    userdata_payload = build_multiparts_payload(userdata_payload)

    # 组卡请求数据，以及原始options_list的索引映射（用于结果归类）
    recommend_data = { 'region': ctx.region, 'batch_options': [] }
    original_indices = []
    for i, options in enumerate(options_list):
        if options.algorithm == "all": 
            algs = RECOMMEND_ALGS_CFG.get()
        else:
            algs = [options.algorithm]
        for alg in algs:
            opt = options.to_dict()
            opt['algorithm'] = alg
            recommend_data['batch_options'].append(opt)
            original_indices.append(i)
    
    # 按后端优先级进行组卡请求
    errors = {}
    result_list = None
    for url, url_index in zip(urls, url_indices):
        # 向该后端缓存用户数据段
        try:
            res = await req(userdata_payload, url + "/cache_userdata")
            recommend_data['userdata_hash'] = res.get('userdata_hash')
            payload = []
            add_payload_segment(payload, dumps_json(recommend_data, indent=False).encode('utf-8'))
            with ProfileTimer("deckrec.request"):
                result_list = await req(build_multiparts_payload(payload), url + "/recommend")
            break
        except Exception as e:
            logger.warning(f"组卡请求 {url} 失败: {get_exc_desc(e)}")
            errors.setdefault(get_exc_desc(e), []).append(url_index+1)
    
    # 所有后端请求均失败
    if result_list is None:
        error_text = ""
        for err_msg, url_idxs in errors.items():
            error_text += "".join([f"[{url_index}]" for url_index in url_idxs]) + f" {err_msg}\n"
        raise ReplyException(f"请求所有可用的组卡服务失败:\n" + error_text.strip())

    # 结果归类整理
    if support_limits is not None:
        for response in result_list:
            support_limits.update(response.get('support_limits', {}))
    result_dict = {}
    for original_index, result in zip(original_indices, result_list):
        result_dict.setdefault(original_index, []).append(result)
    
    ret = []
    for index in range(len(options_list)):
        options = options_list[index]
        preserve_order = options.skill_order_choose_strategy == "specific"
        results = result_dict[index]
        # 结果排序去重
        decks: List[RecommendDeck] = []
        cost_and_wait_times = {}
        deck_src_alg = {}
        for resp in results:
            alg = resp['alg']
            cost_time = resp['cost_time']
            wait_time = resp['wait_time']
            result = DeckRecommendResult.from_dict(resp['result'])
            cost_and_wait_times[alg] = (cost_time, wait_time)
            for deck in result.decks:
                deck_hash = get_deck_hash(deck, preserve_order)
                if deck_hash not in deck_src_alg:
                    deck_src_alg[deck_hash] = [alg]
                    decks.append(deck)
                elif alg not in deck_src_alg[deck_hash]:
                    deck_src_alg[deck_hash].append(alg)
        limit = options.limit if options.target != "bonus" else options.limit * len(options.target_bonus_list)
        decks = sorted(decks, key=lambda deck: get_deck_target_key(deck, options), reverse=True)[:limit]
        src_algs = ["+".join(deck_src_alg[get_deck_hash(deck, preserve_order)]) for deck in decks]
        res = DeckRecommendResult()
        # 加成组卡的队伍按照加成排序
        if options.target == "bonus":
            for deck in decks:
                deck.cards = sorted(deck.cards, key=lambda x: x.event_bonus_rate, reverse=True)
        res.decks = decks
        ret.append((res, src_algs, cost_and_wait_times))
    return ret

# 构造顶配profile
async def construct_max_profile(ctx: SekaiHandlerContext, max_area_item_level: int | None = None) -> dict:
    gate_specs = {}
    try: 
        gate_specs = build_mysekai_gate_specs(
            await ctx.md.mysekai_gates.get(), await ctx.md.mysekai_gate_levels.get(),
        )
        has_mysekai = True
    except:
        has_mysekai = False

    p = {
        'userGamedata': {},
        'userDecks': [],
        'userCards': [],
        'userHonors': [],
        "userMysekaiCanvases": [],
        "userCharacters": [],
        "userMysekaiGates": [],
        "userMysekaiFixtureGameCharacterPerformanceBonuses": [],
        "userAreas": [],
    }

    for card in await ctx.md.cards.get():
        release_time = datetime.fromtimestamp(card['releaseAt'] / 1000)
        if release_time > datetime.now():
            continue
        episodes = await ctx.md.card_episodes.find_by("cardId", card['id'], mode='all')
        
        match card['cardRarityType']:
            case "rarity_1": level = 20
            case "rarity_2": level = 30
            case "rarity_3": level = 50
            case "rarity_4": level = 60
            case "rarity_birthday": level = 60

        p["userCards"].append({
            "cardId": card['id'],
            "level": level,
            "skillLevel": 4,
            "masterRank": 5,
            "specialTrainingStatus": "done" if has_after_training(card) else "none",
            "defaultImage": "special_training" if has_after_training(card) else "original",
            "episodes": [
                {
                    "cardEpisodeId": ep['id'],
                    "scenarioStatus": "already_read",
                } for ep in episodes
            ]
        })
        if has_mysekai:
            p['userMysekaiCanvases'].append({
                'cardId': card['id'],
                "quantity": 1,
            })

    for honor in await ctx.md.honors.get():
        if honor.get('levels'):
            p['userHonors'].append({
                "honorId": honor['id'],
                "level": honor['levels'][-1]['level'],
            })

    for cid in range(1, 27):
        p['userCharacters'].append({
            "characterId": cid,
            "characterRank": 120,
        })

    if has_mysekai:
        # 顶配只加入本区服可升级的门；shuffle 门没有等级表，不应伪造满级。
        for gid, gate in gate_specs.items():
            if not gate['max_level']:
                continue
            p['userMysekaiGates'].append({
                "mysekaiGateId": gid,
                "mysekaiGateLevel": gate['max_level'],
            })
        
        fixture_chara_bonus = { cid: 0 for cid in range(1, 27) }
        for fixture in await ctx.md.mysekai_fixtures.get():
            bid = fixture.get('mysekaiFixtureGameCharacterGroupPerformanceBonusId')
            if bid:
                cid = (bid - 1) // 3 + 1
                t = (bid - 1) % 3
                if t == 0: fixture_chara_bonus[cid] += 1
                elif t == 1: fixture_chara_bonus[cid] += 3
                else: fixture_chara_bonus[cid] += 6
        for cid in range(1, 27):
            p['userMysekaiFixtureGameCharacterPerformanceBonuses'].append({
                "gameCharacterId": cid,
                "totalBonusRate": min(fixture_chara_bonus[cid], 100)
            })
    
    levels = {}
    for item in await ctx.md.area_item_levels.get():
        item_id = item['areaItemId']
        lv = item['level']
        if max_area_item_level is not None and lv > max_area_item_level:
            continue
        levels[item_id] = max(levels.get(item_id, 0), lv)
    p['userAreas'].append({
        "userAreaStatus": {},
        "areaItems": [
            {
                "areaItemId": item_id,
                "level": lv,
            } for item_id, lv in levels.items()
        ]
    })

    return p

# ================================ 挑战组卡自动选曲 ================================ #
async def recommend_challenge_musics(
    ctx: SekaiHandlerContext,
    profile: dict | None,
) -> list[tuple[int, str]]:
    """按FC记录筛选已开放谱面，并按配置排除被高档候选替代的歌曲。

    目标谱面已有FC或AP时直接准入；excluded_by 使用全部达标候选判断替代关系。
    """
    if not config.get('deck.challenge_music_auto_recommend.enabled'):
        return []
    if not profile or not profile.get('userMusicResults'):
        return []

    # 同一谱面的不同游玩模式只计一次，AP记录也计入FC。
    cleared_charts = set()
    for result in profile['userMusicResults']:
        if result.get('fullComboFlg') or result.get('fullPerfectFlg'):
            for field in ('musicDifficultyType', 'musicDifficulty'):
                if diff := result.get(field):
                    cleared_charts.add((result['musicId'], diff))
    fc_count: dict[str, dict[int, int]] = {}
    for music in await get_valid_musics(ctx, leak=False):
        mid = music['id']
        levels = (await get_music_diff_info(ctx, mid)).level
        for diff in DIFF_COLORS:
            if (level := levels.get(diff)) and (mid, diff) in cleared_charts:
                count = fc_count.setdefault(diff, {})
                count[level] = count.get(level, 0) + 1

    candidates = []
    candidate_rules = []
    for rule in config.get('deck.challenge_music_auto_recommend.rules'):
        mid, diff = rule['music']
        if not await is_valid_music(ctx, mid, leak=False, diff=diff):
            continue
        requirement_options = rule.get('fc_requires_any', [rule.get('fc_requires', {})])
        eligible = (mid, diff) in cleared_charts
        for requirements in requirement_options:
            if eligible:
                break
            for req_key, req_count in requirements.items():
                req_diff, req_level = req_key.split('_')
                count = sum(value for level, value in fc_count.get(req_diff, {}).items() if level >= int(req_level))
                if count < req_count:
                    break
            else:
                eligible = True
        if eligible:
            candidate_rules.append(rule)
    eligible_charts = {tuple(rule['music']) for rule in candidate_rules}
    for rule in candidate_rules:
        if any(tuple(chart) in eligible_charts for chart in rule.get('excluded_by', [])):
            continue
        chart = tuple(rule['music'])
        if chart not in candidates:
            candidates.append(chart)
    return candidates


async def recommend_challenge_music(
    ctx: SekaiHandlerContext,
    profile: dict | None,
) -> tuple[int, str] | None:
    """返回首选挑战歌曲，供只接受单曲的调用方使用。"""
    candidates = await recommend_challenge_musics(ctx, profile)
    return candidates[0] if candidates else None


def select_challenge_music_results(options_list, batch_results) -> list[int]:
    """每个角色选择最优歌曲对应的整组结果，目标值相同按候选顺序取首项。"""
    selected = {}
    for index, (options, batch) in enumerate(zip(options_list, batch_results)):
        cid = options.challenge_live_character_id
        if cid not in selected:
            selected[cid] = index
            continue
        previous = selected[cid]
        decks, old_decks = batch[0].decks, batch_results[previous][0].decks
        if not decks:
            continue
        if not old_decks:
            selected[cid] = index
            continue
        candidate_key = get_deck_target_key(decks[0], options)
        previous_key = get_deck_target_key(old_decks[0], options)
        # 分数相同时保持默认选曲顺序，实效仅用于同一首歌内部的卡组排序。
        if options.target == 'score':
            candidate_key, previous_key = candidate_key[0], previous_key[0]
        if candidate_key > previous_key:
            selected[cid] = index
    return list(selected.values())


async def get_challenge_character_head(cid: int) -> Image.Image:
    """按共同面部参考点缩放官方Q版头，返回独立的64像素透明图。"""
    image = await get_character_sd_image(cid)
    # 官方250×200素材的面部参考点为(120,117)，下方补透明空间形成共同方框。
    # 按共同框缩放可保留头发轮廓，避免各角色的发型改变头像大小和对齐位置。
    return image.crop((3, 0, 237, 234)).resize((64, 64), Image.Resampling.LANCZOS)


def _clone_deck_profile(
    profile: dict,
    *,
    copy_cards: bool = False,
    copy_honors: bool = False,
    copy_areas: bool = False,
) -> dict:
    """按需定向复制组卡流程会修改的 Suite 字段，避免对只读大字段做整份深拷贝。"""
    cloned = dict(profile)
    if copy_cards and isinstance(profile.get('userCards'), list):
        cloned['userCards'] = [
            dict(card) if isinstance(card, dict) else card
            for card in profile['userCards']
        ]
    if copy_honors and isinstance(profile.get('userHonors'), list):
        cloned['userHonors'] = list(profile['userHonors'])
    if copy_areas and isinstance(profile.get('userAreas'), list):
        cloned['userAreas'] = [
            {
                **area,
                'areaItems': [
                    dict(item) if isinstance(item, dict) else item
                    for item in area.get('areaItems', [])
                ],
            }
            if isinstance(area, dict) and isinstance(area.get('areaItems'), list)
            else (dict(area) if isinstance(area, dict) else area)
            for area in profile['userAreas']
        ]
    return cloned


# ================================ 烤森当前队伍计算 ================================ #
async def get_current_mysekai_deck(
    ctx: SekaiHandlerContext,
    uid: int,
    profile: dict,
    options: DeckRecommendOptions,
) -> RecommendDeck:
    """读取指定账号当前主队，按本次活动条件计算PT，并保留游戏内卡位顺序。"""
    basic_profile = await get_basic_profile(
        ctx, uid, use_cache=False, use_remote_cache=False,
    )
    members = basic_profile.get('userDeck') or {}
    card_ids = [members.get(f'member{index}') for index in range(1, 6)]
    assert_and_reply(
        all(card_ids) and len(set(card_ids)) == 5,
        "当前主队不足5张卡牌，请先在游戏内设置队伍",
    )

    # 主队养成使用刚取得的个人信息；完整卡库和区域加成仍取本次Suite快照。
    current_profile = _clone_deck_profile(profile, copy_cards=True)
    owned_cards = {card['cardId']: card for card in current_profile['userCards']}
    basic_cards = {card['cardId']: card for card in basic_profile.get('userCards', [])}
    for card_id in card_ids:
        assert_and_reply(
            card_id in owned_cards,
            f"当前卡组中的卡牌 {card_id} 不在Suite数据中，请更新抓包数据",
        )
        if card_id in basic_cards:
            owned_cards[card_id].update(basic_cards[card_id])

    current_options = DeckRecommendOptions(options)
    current_options.fixed_cards = card_ids
    current_options.fixed_characters = None
    current_options.best_skill_as_leader = False
    current_options.limit = 1
    response = await do_deck_recommend_batch(
        ctx, [current_options], dump_bytes_json(current_profile),
    )
    assert_and_reply(response and response[0][0].decks, "当前队伍暂时无法计算")
    deck = response[0][0].decks[0]
    cards = {card.card_id: card for card in deck.cards}
    assert_and_reply(set(cards) == set(card_ids), "当前队伍计算结果与主队不一致")
    deck.cards = [cards[card_id] for card_id in card_ids]
    return deck


# ================================ 组卡结果绘制 ================================ #
# ================================ 组卡标签与WL后排 ================================ #

def make_deck_info_label(text: str, color=(50, 50, 50), size: int = 12) -> TextBox:
    """按字形高度居中组卡小标签，保持标签底板与行高。"""
    label = TextBox(text, TextStyle(font=DEFAULT_FONT, size=size, color=color))
    font = get_font(DEFAULT_FONT, size)
    _, top, _, bottom = font.getbbox(label.text, anchor='ls')
    # TextBox 的基线按中文字高定位，拉丁字形需要单独对齐到字号行框。
    target_top = (label.style.size - (bottom - top) + 1) // 2
    return label.set_text_offset((0, target_top - get_font_std_size(font)[1] - top))


def make_deck_skill_label(level: int, color=(50, 50, 50)) -> TextBox:
    return make_deck_info_label(f"SLv.{level}", color)


def align_deck_result_columns(tables, minimum_widths=None):
    """按全部结果统一列宽，清除受影响的布局缓存并返回各列宽度。"""
    table_columns = [
        next(child for child in table.items if isinstance(child, HSplit)).items
        for table in tables
    ]
    column_widths = []
    for index, columns in enumerate(zip(*table_columns)):
        minimum_width = minimum_widths[index] if minimum_widths else 0
        width = max(minimum_width, *(
            column._get_content_size()[0] + column.hpadding * 2 for column in columns
        ))
        column_widths.append(width)
        for column in columns:
            column.set_w(width)
            # 测量子项会缓存尺寸；列宽变化后，所在表和外层画布需要重新计算。
            widget = column
            while widget is not None:
                widget._calc_w = widget._calc_h = None
                widget = widget.parent
    return column_widths


def deck_completed_color(current: float, maximum: Optional[float], normal=(70, 70, 70)):
    """已达到有效正数上限的数值使用完成色。"""
    return (50, 150, 50) if maximum is not None and maximum > 0 and current >= maximum - 0.0001 else normal


def get_deck_card_display_key(card) -> tuple:
    """区分同卡在不同技能、专精和活动加成状态下的显示上限。"""
    return (card.card_id, card.default_image, card.skill_level, card.master_rank, card.event_bonus_rate)


def is_deck_simulated_event(options) -> bool:
    """识别缺少真实活动ID的团属性或WL模拟组卡。"""
    return not options.event_id and any(getattr(options, name, None) for name in (
        'event_unit', 'event_attr', 'world_bloom_event_turn', 'world_bloom_finale_turn',
    ))


def get_deck_skill_score_up_maximum(skill: Optional[dict], max_skill_level: int, score_up_limit: Optional[float] = None) -> Optional[float]:
    """读取选定技能的满级效果上限；缺少档位或出现未知效果时返回 None。"""
    if not skill or not max_skill_level or not skill.get('skillEffects'):
        return None
    base, rank_bonus, enhance_bonus, reference_bonus, unit_bonus = 0.0, 0.0, 0.0, 0.0, 0.0
    for effect in skill['skillEffects']:
        kind = effect.get('skillEffectType')
        if kind in ('life_recovery', 'judgment_up'):
            continue
        if kind not in ('score_up', 'score_up_condition_life', 'score_up_keep',
                        'score_up_character_rank', 'other_member_score_up_reference_rate', 'score_up_unit_count'):
            return None
        detail = next((row for row in effect.get('skillEffectDetails', []) if row.get('level') == max_skill_level), None)
        if detail is None:
            return None
        value = float(detail['activateEffectValue'])
        if not math.isfinite(value) or value < 0:
            return None
        if kind in ('score_up', 'score_up_condition_life', 'score_up_keep'):
            base = max(base, value)
            if enhance := effect.get('skillEnhance'):
                if enhance.get('skillEnhanceType') != 'sub_unit_score_up':
                    return None
                # 原生库的同团五人奖励为五份额外加成，四人时为三份。
                enhance_bonus = max(enhance_bonus, 5 * float(enhance['activateEffectValue']))
        elif kind == 'score_up_character_rank':
            rank_bonus = max(rank_bonus, value)
        elif kind == 'other_member_score_up_reference_rate':
            if 'activateEffectValue2' not in detail:
                return None
            reference_bonus = max(reference_bonus, float(detail['activateEffectValue2']))
        elif kind == 'score_up_unit_count':
            unit_bonus = max(unit_bonus, value)
    # 条件技能分别取其理论最强档；实际队伍是否满足条件由内核返回的当前值体现。
    maximum = base + rank_bonus + max(enhance_bonus, reference_bonus, unit_bonus)
    if score_up_limit is not None:
        maximum = min(maximum, score_up_limit)
    return maximum if math.isfinite(maximum) and maximum > 0 else None


# ================================ 前排活动加成上限 ================================ #

async def get_deck_event_bonus_limits(ctx, options, is_finale: bool, assumed_card_ids=()) -> dict:
    """按已开放卡池求活动前排加成上限，终章分别返回队长与队员的最高值。"""
    if not options.event_id:
        return {}
    bonus_rows, event_cards, rank_rows, units, cards = await asyncio.gather(
        ctx.md.event_deck_bonuses.find_by('eventId', options.event_id, mode='all'),
        ctx.md.event_cards.find_by('eventId', options.event_id, mode='all'),
        ctx.md.event_rarity_bonus_rates.get(),
        ctx.md.game_character_units.get(),
        ctx.md.cards.get(),
    )
    if not bonus_rows:
        return {}

    # 加成条件先按角色归组；属性与 V 家支援团仍须逐卡匹配，不能直接相加各表最大值。
    unit_map = {row['id']: row for row in units}
    character_bonuses = {}
    for row in bonus_rows:
        unit = unit_map[row['gameCharacterUnitId']] if row.get('gameCharacterUnitId') else None
        character_id = unit['gameCharacterId'] if unit else 0
        character_bonuses.setdefault(character_id, []).append((unit, row))
    rank_maxima = {}
    for row in rank_rows:
        rarity = row['cardRarityType']
        rank_maxima[rarity] = max(rank_maxima.get(rarity, 0), row['bonusRate'])
    event_card_map = {row['cardId']: row for row in event_cards}

    honor_maxima, limited_bonus_enabled = {}, True
    if is_finale:
        honor_rows, count_limits = await asyncio.gather(
            ctx.md.event_honor_bonuses.find_by('eventId', options.event_id, mode='all'),
            ctx.md.event_card_bonus_limits.find_by('eventId', options.event_id, mode='all'),
        )
        if not honor_rows:
            return {}
        # 同角色的终章排名称号互斥，与顶配档案的称号收敛规则一致，最高档只取一枚。
        for row in honor_rows:
            character_id = row['leaderGameCharacterId']
            honor_maxima[character_id] = max(honor_maxima.get(character_id, 0), row['bonusRate'])
        if count_limits:
            limited_bonus_enabled = count_limits[0]['memberCountLimit'] > 0

    maxima, now = {'leader': 0.0, 'member': 0.0}, datetime.now().timestamp() * 1000
    for card in cards:
        if card.get('releaseAt', 0) > now and card['id'] not in assumed_card_ids:
            continue
        rarity = card['cardRarityType']
        if rarity not in rank_maxima:
            return {}
        character_id = card['characterId']
        base = 0.0
        for unit, row in character_bonuses.get(0, []) + character_bonuses.get(character_id, []):
            if row.get('cardAttr') and row['cardAttr'] != card['attr']:
                continue
            if unit and character_id >= 21 and card['supportUnit'] not in ('none', unit['unit']):
                continue
            base = max(base, row['bonusRate'])
        event_card = event_card_map.get(card['id'], {})
        bonus = base + rank_maxima[rarity]
        if limited_bonus_enabled:
            bonus += event_card.get('bonusRate', 0)
        maxima['member'] = max(maxima['member'], bonus)
        if is_finale:
            # 牌子和队长奖励只计入队长上限；两档都要求完整奖励，不随玩家缺卡或名额耗尽下调。
            bonus += honor_maxima.get(character_id, 0) + event_card.get('leaderBonusRate', 0)
        maxima['leader'] = max(maxima['leader'], bonus)
    return {role: value for role, value in maxima.items() if value > 0 and math.isfinite(value)}


async def get_deck_card_display_limits(ctx, rule_ctx, decks, options, is_finale, resolve_card, assumed_card_ids=()) -> dict:
    """为结果前排准备满技能、技能效果和活动单卡上限，仅读取 MasterData。"""
    rarity_specs, skill_maxima, result = {}, {}, {}
    jp_ctx = SekaiHandlerContext.from_region('jp')
    simulated_event = is_deck_simulated_event(options)
    score_up_limit, skill_rules_known = None, not simulated_event
    if is_finale and not simulated_event:
        if options.event_id == 180 or getattr(options, 'world_bloom_finale_turn', None):
            # 与原生库的旧终章及模拟终章回退一致，140 是额外加分值。
            score_up_limit = 140.0
        else:
            limits = await rule_ctx.md.event_skill_score_up_limits.find_by('eventId', options.event_id, mode='all')
            skill_rules_known = len(limits) == 1
            if skill_rules_known:
                # 当前原生库将 scoreUpRateLimit 直接作为额外加分上限。
                score_up_limit = max(0.0, float(limits[0]['scoreUpRateLimit']))

    event_bonus_limits = {}
    if not simulated_event and any(card.event_bonus_rate > 0 for deck in decks for card in deck.cards):
        try:
            event_bonus_limits = await get_deck_event_bonus_limits(rule_ctx, options, is_finale, assumed_card_ids)
        except Exception as exc:
            logger.warning(f"前排活动加成上限暂不可用: {get_exc_desc(exc)}")

    for deck in decks:
        for card in deck.cards:
            key = get_deck_card_display_key(card)
            if key in result:
                continue
            card_ctx = jp_ctx if card.card_id in assumed_card_ids else ctx
            master_card = await resolve_card(card.card_id)
            if card_ctx.region not in rarity_specs:
                rarity_specs[card_ctx.region] = {
                    row['cardRarityType']: row for row in await card_ctx.md.card_rarities.get()
                }
            rarity = master_card['cardRarityType']
            max_level = rarity_specs[card_ctx.region].get(rarity, {}).get('maxSkillLevel')
            values = {'skill_level': max_level}
            if max_level and skill_rules_known:
                # after_training 表示已解锁觉醒；双技能实际采用花前或花后以结果卡面为准。
                skill_id = master_card.get('specialTrainingSkillId') if card.default_image == 'special_training' else None
                skill_id = skill_id or master_card.get('skillId')
                skill_key = (card_ctx.region, skill_id, max_level, score_up_limit)
                if skill_key not in skill_maxima:
                    skill = await card_ctx.md.skills.find_by_id(skill_id) if skill_id else None
                    skill_maxima[skill_key] = get_deck_skill_score_up_maximum(skill, max_level, score_up_limit)
                values['skill_score_up'] = skill_maxima[skill_key]
            if card.event_bonus_rate > 0 and not simulated_event:
                values['event_bonus_rate'] = event_bonus_limits.get('member')
                values['leader_event_bonus_rate'] = event_bonus_limits.get('leader')
            result[key] = values
    return result


def get_support_card_image_key(card) -> tuple:
    """以图片中的养成状态区分后排缩略图。"""
    return (card.card_id, card.default_image, card.level, card.master_rank, card.after_training)


def draw_wl_support_deck(
    deck,
    thumbnails: dict,
    limits: dict,
    front_start: int,
    colorize_bonus: bool = True,
    table_width: Optional[int] = None,
    wide: Optional[bool] = None,
):
    """绘制当前结果的后排。

    25 张及以下保持既有左缩进与右侧汇总布局；超过 25 张（如 30 格）改为通栏
    2×15（5+5+5 分段）与顶部通栏进度条，避免撑宽画布或挤压字号。
    """
    cards = list(getattr(deck, 'support_deck_cards', []))
    if not cards:
        return

    def draw_card_cell(card, width: int):
        """绘制单张后排缩略图、技能等级与加成百分比。"""
        with VSplit().set_content_align('c').set_item_align('c').set_sep(1).set_w(width):
            ImageBox(thumbnails[get_support_card_image_key(card)], size=(52, 52))
            make_deck_skill_label(card.skill_level, deck_completed_color(
                card.skill_level, limits.get('max_skills', {}).get(str(card.card_id)))) \
                .set_bg(RoundRectBg((255, 255, 255, 150), 2))
            TextBox(f"{card.bonus:g}%", TextStyle(font=DEFAULT_BOLD_FONT, size=13, color=deck_completed_color(
                card.bonus, limits.get('card_maxima', {}).get(str(card.card_id)) if colorize_bonus else None)))

    use_wide = len(cards) > 25 if wide is None else wide
    if use_wide:
        # 常规 5 列表宽约 940px；多曲对比 6 列表宽超过 1030px 时同步放宽单格与分段间距。
        if table_width is not None and table_width >= 1030:
            cell_width, cell_gap, chunk_gap = 60, 6, 22
        else:
            cell_width, cell_gap, chunk_gap = 56, 4, 16
        columns, chunk_size = 15, 5
        grid_width = 3 * (chunk_size * cell_width + (chunk_size - 1) * cell_gap) + 2 * chunk_gap

        current = deck.support_deck_bonus_rate
        upper = limits.get('upper')
        bonus_color = deck_completed_color(current, upper if colorize_bonus else None, normal=(50, 50, 50))

        def make_bar_text(text: str, font, size: int, color, w: Optional[int] = None, align: str = 'l'):
            tb = TextBox(text, TextStyle(font=font, size=size, color=color), optical_center=True) \
                .set_h(20).set_padding(0).set_content_align(align)
            if w is not None:
                tb.set_w(w)
            return tb

        with VSplit().set_w(grid_width).set_content_align('lt').set_item_align('lt').set_sep(6).set_padding(0):
            with HSplit().set_w(grid_width).set_content_align('l').set_item_align('c').set_sep(10).set_padding(0):
                label_width = 220
                with HSplit().set_w(label_width).set_content_align('l').set_item_align('c').set_sep(6).set_padding(0):
                    make_bar_text('支援加成', DEFAULT_BOLD_FONT, 12, (55, 55, 55))
                    make_bar_text(f'{current:g}%', DEFAULT_BOLD_FONT, 17, bonus_color)
                    if upper is not None:
                        make_bar_text(f'/ {upper:g}%', DEFAULT_FONT, 12, (75, 75, 75))
                if upper is not None and upper > 0:
                    pct_width = 46
                    bar_width = grid_width - label_width - pct_width - 20
                    ratio = min(1.0, max(0.0, current / upper))
                    fill_width = max(2, round(bar_width * ratio)) if ratio else 0
                    fill = (50, 150, 50, 220) if colorize_bonus and current >= upper - 0.0001 else (80, 120, 165, 210)
                    with Frame().set_size((bar_width, 4)).set_padding(0).set_content_align('l'):
                        Spacer(w=bar_width, h=4).set_bg(RoundRectBg((255, 255, 255, 130), 2))
                        if fill_width:
                            Spacer(w=fill_width, h=4).set_bg(RoundRectBg(fill, 2))
                    make_bar_text(f'{round(ratio * 100)}%', DEFAULT_BOLD_FONT, 12, (75, 75, 75), w=pct_width, align='r')

            with VSplit().set_content_align('lt').set_item_align('lt').set_sep(5).set_padding(0):
                for row_start in range(0, len(cards), columns):
                    row_cards = cards[row_start:row_start + columns]
                    with HSplit().set_content_align('l').set_item_align('t').set_sep(chunk_gap).set_padding(0):
                        for chunk_start in range(0, len(row_cards), chunk_size):
                            chunk = row_cards[chunk_start:chunk_start + chunk_size]
                            with HSplit().set_content_align('l').set_item_align('t').set_sep(cell_gap).set_padding(0):
                                for card in chunk:
                                    draw_card_cell(card, cell_width)
        return

    columns = (len(cards) + 1) // 2 if len(cards) > 12 else len(cards)
    compact = len(cards) > 20
    cell_width, cell_gap = (56, 4) if compact else (60, 6)
    offset = max(0, front_start - 6 - (cell_width - 52) // 2)

    def draw_summary():
        """在右侧空位显示支援加成、活动理论上限和进度条。"""
        current = deck.support_deck_bonus_rate
        upper = limits.get('upper')
        width = 48 if compact else 112
        bar_width = 44 if compact else 108
        color = deck_completed_color(current, upper if colorize_bonus else None, normal=(50, 50, 50))

        def draw_current():
            return TextBox(f'{current:g}%', TextStyle(
                font=DEFAULT_BOLD_FONT, size=11 if compact else 17, color=color)).set_padding(0)

        def draw_maximum():
            return TextBox(f'/ {upper:g}%', TextStyle(
                font=DEFAULT_FONT, size=11, color=(75, 75, 75))).set_padding(0)

        def draw_bar():
            """按当前值与活动理论上限绘制进度，满值使用完成色。"""
            if upper is None or upper <= 0:
                return
            ratio = min(1, max(0, current / upper))
            fill_width = max(1, round(bar_width * ratio)) if ratio else 0
            fill = (50, 150, 50, 220) if colorize_bonus and current >= upper - 0.0001 else (80, 120, 165, 210)
            with Frame().set_size((bar_width, 3)).set_padding(0).set_content_align('l'):
                Spacer(w=bar_width, h=3).set_bg(RoundRectBg((255, 255, 255, 110), 1))
                if fill_width:
                    Spacer(w=fill_width, h=3).set_bg(RoundRectBg(fill, 1))

        # WL3 继续占一格，52px 框与上排卡图共用左右边缘。
        with Frame().set_size((56 if compact else 124, 80)).set_content_align('c'):
            with VSplit().set_w(52 if compact else 124).set_h(80).set_content_align('c').set_item_align('c').set_sep(4).set_padding((2, 6) if compact else 6).set_bg(
                RoundRectBg((255, 255, 255, 24), 6, stroke=(255, 255, 255, 56), stroke_width=1)):
                title = TextBox('支援加成', TextStyle(
                    font=DEFAULT_BOLD_FONT, size=11 if compact else 12, color=(55, 55, 55))) \
                    .set_w(width).set_padding((0, 1)).set_content_align('c')
                font = title._get_pil_font()
                _, top, _, bottom = font.getbbox(title.text, anchor='ls')
                target_top = (title.style.size - (bottom - top) + 1) // 2
                title.set_text_offset((0, target_top - get_font_std_size(font)[1] - top))
                if compact:
                    draw_current()
                    draw_bar()
                    if upper is not None:
                        draw_maximum()
                else:
                    with HSplit().set_content_align('rb').set_item_align('b').set_sep(3).set_padding(0):
                        draw_current()
                        if upper is not None:
                            draw_maximum()
                    draw_bar()

    with HSplit().set_content_align('l').set_item_align('c').set_sep(0).set_padding(0):
        if offset:
            Spacer(w=offset, h=1)
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(4).set_padding((6, 5)):
            for start in range(0, len(cards), columns):
                with HSplit().set_content_align('l').set_item_align('t').set_sep(cell_gap).set_padding(0):
                    for card in cards[start:start + columns]:
                        draw_card_cell(card, cell_width)
                    if compact and start > 0:
                        draw_summary()
        if not compact:
            Spacer(w=16, h=1)
            draw_summary()


# ================================ 组卡页面 ================================ #

def _get_challenge_high_scores(profile: dict) -> Dict[int, Optional[int]] | None:
    """读取各角色历史挑战分，重复记录使用首条匹配。

    字段缺失或内容不是字典列表时返回 None，列表中没有该角色时按零分处理。
    单个角色的得分无效时以 None 标记，绘图时隐藏其分差。
    """
    results = profile.get('userChallengeLiveSoloResults')
    if not isinstance(results, list) or any(not isinstance(item, dict) for item in results):
        return None
    scores = {}
    for character_id in range(1, 27):
        result = find_by(results, 'characterId', character_id)
        if result is None:
            scores[character_id] = 0
        else:
            score = result.get('highScore')
            scores[character_id] = score if type(score) is int and score >= 0 else None
    return scores


async def compose_deck_recommend_image(
    ctx: SekaiHandlerContext, 
    qid: int,
    options: DeckRecommendOptions,
    last_args: str,
    additional: dict,
    preview_resolution: Optional[PreviewEventResolution] = None,
) -> Image.Image:
    """获取玩家数据并执行组卡，计算备战信息后绘制推荐结果。

    preview_resolution 指定预览活动及规则来源，省略时使用当前区服正式规则。
    """
    # 判断组卡类型。

    NO_MUSIC_TYPES = ["bonus", "wl_bonus", "mysekai"]

    is_preview = preview_resolution is not None
    jp_ctx = SekaiHandlerContext.from_region('jp')
    rule_ctx = jp_ctx if is_preview else ctx
    is_finale = preview_resolution.is_finale if is_preview else await is_final_chapter_event(rule_ctx, options.event_id)
    is_wl = bool(options.world_bloom_character_id or is_finale)
    simulated_event = is_deck_simulated_event(options)
    if is_finale and options.event_id != 180:
        try:
            finale_turn = (preview_resolution.world_bloom_turn if is_preview else None) or get_world_bloom_finale_turn(
                await rule_ctx.md.events.get(), await rule_ctx.md.world_blooms.get(), options.event_id,
            )
        except ValueError as exc:
            raise ReplyException(str(exc)) from exc
        assert_and_reply(
            finale_turn <= MAX_SUPPORTED_FINALE_TURN,
            f"当前原生组卡库尚不支持 WL{finale_turn} 终章",
        )

    if options.live_type == "mysekai":
        recommend_type = "mysekai"
    elif options.target == "bonus":
        if is_wl:
            recommend_type = "wl_bonus"
        else:
            recommend_type = "bonus"
    elif options.live_type in ["challenge", "challenge_auto"]:
        if options.challenge_live_character_id:
            recommend_type = "challenge"
        else:
            recommend_type = "challenge_all"
    elif options.world_bloom_event_turn:
        recommend_type = "wl_fake"
    elif options.event_id:
        if is_wl:
            recommend_type = "wl"
        else:
            recommend_type = "event"
    else:
        if options.event_unit:
            recommend_type = "unit_attr"
        else:
            recommend_type = "no_event"

    war_prepare = additional.get('war_prepare', False)
    # Preview 后端返回的活动 PT 与原生组卡结果同构，备战只依赖该 PT、
    # 火耗和周回参数，因此可以复用同一套估算。
    if war_prepare:
        assert_and_reply(
            recommend_type not in ("challenge", "challenge_all", "no_event", "bonus", "wl_bonus", "mysekai"),
            "备战模式仅支持有活动PT结果的组卡",
        )
        assert_and_reply(additional.get('boost') is not None, "备战模式必须指定火耗参数，例如\"5火\"")
        assert_and_reply(
            additional.get('target_pt') is not None,
            "你还没有输入目标PT！例如：目标300万、目标300w、目标1e、目标1E、目标1亿",
        )
        assert_and_reply(not additional.get('music_compare', False), "备战模式暂不支持和歌曲比较同时使用")

    # 处理额外参数。
            
    # 是否是顶配租卡
    use_max_profile = additional.get('max_profile', False)
    use_sub_max_profile = additional.get('sub_max_profile', False)
    if use_max_profile:
        profile = await construct_max_profile(ctx)
        uid = None
    elif use_sub_max_profile:
        profile = await construct_max_profile(ctx, max_area_item_level=15)
        uid = None
    else:
        # 用户信息
        with ProfileTimer("deckrec.get_detailed_profile"):
            suite_filter_fields = [
                'userGamedata',
                'userDecks',
                'userCards',
                'userHonors',
                'userMysekaiCanvases',
                'userCharacters',
                'userMysekaiGates',
                'userMysekaiFixtureGameCharacterPerformanceBonuses',
                'userAreas',
            ]
            # 仅挑战组卡依赖挑战队伍、最高分与打歌成绩，普通活动组卡跳过占比最大的 userMusicResults。
            if recommend_type in ('challenge', 'challenge_all'):
                suite_filter_fields.extend([
                    'userChallengeLiveSoloDecks',
                    'userChallengeLiveSoloResults',
                    'userMusicResults',
                ])
            profile, pmsg = await get_detailed_profile(
                ctx, 
                qid, 
                filter=get_detailed_profile_card_filter(*suite_filter_fields),
                strict=False,
                raise_exc=True, ignore_hide=True)

            # 补全组卡所需的 Suite 核心字段。
            # 组卡后续会大量依赖 `userGamedata.userId`、`userCards`、`userDecks` 等核心字段。
            # 即使上游 OAuth / Public-API 某次结构波动，至少也要在这里抛出可读错误，
            # 不能直接落成 KeyError 让用户完全看不懂发生了什么。
            assert_and_reply(
                isinstance(profile.get('userGamedata'), dict) and profile['userGamedata'].get('userId'),
                format_suite_missing_fields_error(ctx, profile, ['userGamedata']),
            )
            uid = profile['userGamedata']['userId']

    # 定向拷贝本次请求会修改的字段，避免污染抓包缓存或其他并发组卡请求。
    use_current_deck = additional.get('use_current_deck', False)
    area_item_level = additional.get('area_item_level', None)
    need_copy_cards = bool(is_preview or additional.get('all_event_cards') or use_current_deck)
    need_copy_honors = bool(is_finale)
    need_copy_areas = area_item_level is not None
    profile = _clone_deck_profile(
        profile,
        copy_cards=need_copy_cards,
        copy_honors=need_copy_honors,
        copy_areas=need_copy_areas,
    )
    original_usercards = profile['userCards']
    assumed_cards_context: AssumedCardsContext | None = None
    assumed_usercards_by_id: dict[int, dict] = {}
    jp_cards_by_id: dict[int, dict] = {}
    # 组合卡牌过滤
    unit_filter = additional.get('unit_filter', None)
    if unit_filter:
        profile['userCards'] = [
            uc for uc in profile['userCards']
            if await get_unit_by_card_id(ctx, uc['cardId'], return_support=(unit_filter != 'piapro')) == unit_filter
        ]
    # 属性卡牌过滤
    attr_filter = additional.get('attr_filter', None)
    if attr_filter:
        profile['userCards'] = [
            uc for uc in profile['userCards']
            if (await ctx.md.cards.find_by_id(uc['cardId']))['attr'] == attr_filter
        ]
    # 排除卡牌
    excluded_cards = additional.get('excluded_cards', [])
    if excluded_cards:
        profile['userCards'] = [
            uc for uc in profile['userCards']
            if uc['cardId'] not in excluded_cards
        ]

    # 使用当前队伍
    use_current_deck = additional.get('use_current_deck', False)
    if use_current_deck:
        assert_and_reply(recommend_type != 'challenge_all', "需要指定挑战组卡角色才能使用\"当前\"参数")
        if recommend_type == 'challenge':
            deck = find_by(profile.get('userChallengeLiveSoloDecks', []), "characterId", options.challenge_live_character_id)
            assert_and_reply(deck, "找不到你的该角色的当前挑战卡组（更新当前挑战卡组需要抓包）")
            cards = []
            if deck.get('leader'): cards.append(deck['leader'])
            if deck.get('support1'): cards.append(deck['support1'])
            if deck.get('support2'): cards.append(deck['support2'])
            if deck.get('support3'): cards.append(deck['support3'])
            if deck.get('support4'): cards.append(deck['support4'])
            if len(cards)!= 5:
                raise ReplyException("你的该角色的当前挑战卡组不足5张，无法使用\"当前\"参数（更新当前挑战卡组需要抓包）")
            options.fixed_cards = cards
            options.fixed_characters = None
            options.best_skill_as_leader = False
        else:
            basic_profile = await get_basic_profile(
                ctx, await get_player_bind_id(ctx),
                use_cache=False, use_remote_cache=False,
            )
            options.fixed_cards = [basic_profile['userDeck'][f'member{i}'] for i in range(1, 6)]
            options.fixed_characters = None
            options.best_skill_as_leader = False
            # 转移basic_profile中的卡到profile中
            for bp_card in basic_profile['userCards']:
                if p_card := find_by(profile['userCards'], 'cardId', bp_card['cardId']):
                    p_card.update(bp_card)
                else:
                    # suite中没有该卡，提示需要抓包更新
                    raise ReplyException(f"当前卡组中的卡牌 {bp_card['cardId']} 不在Suite数据中，请更新抓包数据")

    # 准备固定未来卡与全当期候选。
    # 必须在 CN 过滤/当前队伍处理完成后注入，而且先复制列表，避免临时卡污染
    # 用于头像和玩家信息绘制的原始 Suite 对象。
    if preview_resolution is not None or additional.get('all_event_cards'):
        assert_and_reply(
            not additional.get('all_event_cards') or (
                options.event_id and recommend_type in ('event', 'wl', 'bonus', 'wl_bonus')
            ),
            "“全当期”需要指定真实活动，只支持活动组卡和加成组卡",
        )
        profile['userCards'] = list(profile['userCards'])
        catalog_cards_by_id = {
            card["id"]: card for card in await ctx.md.cards.get()
            if isinstance(card.get("id"), int)
        }
        future_card_ids = set(preview_resolution.future_card_ids) if preview_resolution else set()
        candidate_ids: set[int] = set()
        if additional.get('all_event_cards'):
            try:
                candidate_ids = get_event_bonus_card_ids(
                    await rule_ctx.md.event_cards.find_by('eventId', options.event_id, mode='all'),
                    options.event_id,
                )
            except PreviewCardError as exc:
                raise ReplyException(str(exc)) from exc
            assert_and_reply(candidate_ids, "该活动没有可补入的额外加成卡")
            filtered_candidates: set[int] = set()
            for card_id in sorted(candidate_ids):
                card = catalog_cards_by_id.get(card_id)
                if card is None and card_id in future_card_ids:
                    card = await jp_ctx.md.cards.find_by_id(card_id)
                    if card:
                        jp_cards_by_id[card_id] = card
                assert_and_reply(card, f"找不到当期加成卡 {card_id} 的资料")
                card_unit = get_unit_by_chara_id(card['characterId'])
                if unit_filter and unit_filter != 'piapro' and card_unit == 'piapro':
                    card_unit = card.get('supportUnit', 'none')
                if (card_id in excluded_cards
                    or (unit_filter and card_unit != unit_filter)
                    or (attr_filter and card['attr'] != attr_filter)):
                    continue
                filtered_candidates.add(card_id)
            candidate_ids = filtered_candidates
        future_fixed_ids = [
            card_id
            for card_id in (options.fixed_cards or [])
            if card_id in future_card_ids
        ]
        jp_episodes_by_card_id: dict[int, list[dict]] = {}
        for card_id in sorted(set(future_fixed_ids) | (candidate_ids & future_card_ids)):
            card = await jp_ctx.md.cards.find_by_id(card_id)
            if card:
                jp_cards_by_id[card_id] = card
            jp_episodes_by_card_id[card_id] = await jp_ctx.md.card_episodes.find_by(
                "cardId",
                card_id,
                mode="all",
            )
        catalog_episodes_by_card_id = {
            card_id: await ctx.md.card_episodes.find_by('cardId', card_id, mode='all')
            for card_id in candidate_ids & catalog_cards_by_id.keys()
        }
        # 单卡设置优先叠加在对应稀有度设置上，保证临时 Suite 与实际下发给
        # 原生库的满技、满破和剧情状态一致。
        rarity_configs = {
            "rarity_1": options.rarity_1_config,
            "rarity_2": options.rarity_2_config,
            "rarity_3": options.rarity_3_config,
            "rarity_4": options.rarity_4_config,
            "rarity_birthday": options.rarity_birthday_config,
        }
        single_configs = {
            int(single.card_id): single
            for single in (options.single_card_configs or [])
        }
        assumed_config_overrides: dict[int, dict[str, bool]] = {}
        configured_cards = dict(jp_cards_by_id)
        configured_cards.update({
            card_id: catalog_cards_by_id[card_id]
            for card_id in candidate_ids & catalog_cards_by_id.keys()
        })
        for card_id, card in configured_cards.items():
            rarity_config = rarity_configs.get(card.get("cardRarityType"))
            single_config = single_configs.get(card_id)
            assumed_config_overrides[card_id] = {
                key: bool(
                    getattr(rarity_config, key, False)
                    or getattr(single_config, key, False)
                )
                for key in ("episode_read", "master_max", "skill_max")
            }
        try:
            max_assumed_cards = int(config.get(
                "deck.cn_jp_preview.max_assumed_cards"
            ))
        except Exception:
            max_assumed_cards = 5
        try:
            assumed_cards_context = inject_explicit_assumed_cards(
                profile,
                fixed_card_ids=options.fixed_cards or [],
                cn_catalog_card_ids=set(catalog_cards_by_id),
                future_card_ids=future_card_ids,
                episode_optional_future_card_ids=set(
                    preview_resolution.episode_optional_future_card_ids
                ) if preview_resolution else set(),
                jp_cards_by_id=jp_cards_by_id,
                jp_episodes_by_card_id=jp_episodes_by_card_id,
                max_assumed_cards=max_assumed_cards,
                card_config_overrides=assumed_config_overrides,
                candidate_card_ids=candidate_ids,
                cn_cards_by_id=catalog_cards_by_id,
                cn_episodes_by_card_id=catalog_episodes_by_card_id,
            )
        except PreviewCardError as exc:
            raise ReplyException(str(exc)) from exc
        assumed_usercards_by_id = {
            user_card["cardId"]: user_card
            for user_card in profile["userCards"]
            if user_card.get("cardId") in (
                assumed_cards_context.assumed_card_ids | assumed_cards_context.candidate_card_ids
            )
        }

    # 设置终章目标与牌子模拟参数。
    # 终章的支援和额外加成都跟队长角色绑定，因此要先把目标角色固化，再决定后续裁卡池策略。
    final_chapter_target_cid = await apply_final_chapter_target_character(rule_ctx, options, use_current_deck)

    if is_finale and (use_max_profile or use_sub_max_profile):
        await normalize_final_chapter_max_profile_honors(rule_ctx, profile, options.event_id)

    assert_and_reply(
        not additional.get('final_chapter_badge_sim', False) or is_finale,
        "“tk牌”仅支持终章活动组卡使用",
    )
    assert_and_reply(
        not additional.get('final_chapter_badge_sim', False) or final_chapter_target_cid is not None,
        "使用“tk牌”时需要先指定终章目标角色，例如“终章 miku tk牌”",
    )

    await apply_final_chapter_badge_simulation(
        rule_ctx,
        profile,
        final_chapter_target_cid,
        bool(additional.get('final_chapter_badge_sim', False)),
        options.event_id,
    )

    finale_honor_rows = await rule_ctx.md.event_honor_bonuses.find_by('eventId', options.event_id, mode='all') if is_finale else []
    owned_honor_ids = {row['honorId'] for row in profile.get('userHonors', [])} if is_finale else set()

    # 按终章规则修正下发参数。
    # 终章在 MasterData 里只有 finale 章节，没有“按角色拆开的 worldBloom chapter”。
    # 因此这里不能再把目标角色继续塞进 world_bloom_character_id 下发给后端，
    # 否则服务端会误走“按章节找角色”的分支并直接报 chapter not found。
    #
    # 终章真正的冲榜目标应由队长角色决定：
    # 1. 固定卡牌时，第一张固定卡就是队长；
    # 2. 只指定角色时，前面已经转成 fixed_characters 约束；
    # 3. tk牌则通过临时注入 honor 来模拟，不需要额外 chapter 参数。
    if is_finale:
        options.world_bloom_character_id = None

    # 终章指定固定卡牌时，需要保证“第一张固定卡就是队长角色”，因此直接走 DFS。
    if is_finale and options.fixed_cards:
        options.algorithm = "dfs"

    # 如果卡组完全固定则只需要跑一种算法；但 WL / 终章仍然需要整份卡池来计算支援加成，
    # 否则固定 5 张前排后，支援候选只剩前排本身，去重后会直接变成 0。
    is_deck_fixed = options.fixed_cards and len(options.fixed_cards) == 5 or use_current_deck
    if is_deck_fixed:
        options.algorithm = "dfs"
        if not is_wl:
            profile['userCards'] = [
                uc for uc in profile['userCards']
                if uc['cardId'] in options.fixed_cards
            ]

    # 检查是否在未使用固定队伍情况下指定技能顺序
    if not is_deck_fixed:
        assert_and_reply(options.skill_order_choose_strategy != "specific", 
                         "仅在使用固定队伍（例如添加\"当前\"参数）时可指定特定技能顺序")

    # 歌曲比较相关
    music_compare = False
    if additional.get('music_compare'):
        options.best_skill_as_leader = False    # 固定位置
        music_compare = True
        music_diffs_to_compare: list[tuple[int, str, str]] = additional.get('music_diffs_to_compare', [])
        music_compare_show_num = len(music_diffs_to_compare) if music_diffs_to_compare else MUSIC_COMPARE_DEFAULT_MUSIC_NUM

        if not music_diffs_to_compare:
            # 必须至少固定歌曲或固定卡组，（非固定卡组的情况每首都组一遍开销太大）
            assert_and_reply(is_deck_fixed, f"""
如果不限定要比较的歌曲，则必须固定一个卡组！
1. 固定5个卡牌ID:
/指令 ... 歌曲比较 #1 2 3 4 5
2. 固定为你的主队配置(实时更新):
/指令 ... 歌曲比较 当前
3. 限定比较的歌曲（难度默认ma）:
/指令 ... 歌曲比较 龙 虾ex 群青apd
4. 限定比较的歌曲并固定卡组:
/指令 ... 歌曲比较 龙 虾ex #1 2 3 4 5
""".strip())
            # 没有指定比较的歌曲，则通过musicmeta计算出5张卡技能加分全100%的情况的前排候选歌曲，
            musicmetas = await musicmetas_json.get()
            music_values = []
            is_multi = options.live_type in ['multi', 'cheerful']
            is_auto = options.live_type in ['auto', 'challenge_auto']
            for item in musicmetas:
                music_id = item['music_id']
                diff = item['difficulty']
                if not await is_valid_music(ctx, music_id, False, diff):
                    continue
                value = item['base_score'] if not is_auto else item['base_score_auto']
                for i in range(6):
                    key = 'skill_score_solo'
                    if is_multi: key = 'skill_score_multi'
                    if is_auto: key = 'skill_score_auto'
                    value += item[key][i] * (1.8 if is_multi else 1.0)
                if is_multi:
                    value += item['fever_score'] * 0.5
                if recommend_type in ['event', 'wl', 'wl_fake', 'unit_attr'] and options.target == 'score':
                    value *= item['event_rate'] / 100.0
                music_values.append((value, music_id, diff))
            music_values = sorted(music_values, key=lambda x: x[0], reverse=True)[:MUSIC_COMPARE_CANDIDATE_MUSIC_NUM]
            for _, mid, diff in music_values:
                music_diffs_to_compare.append((mid, diff, ""))

    # 挑战组卡自动推荐歌曲
    use_recommended_challenge_music = False
    challenge_music_candidates = []
    if options.live_type == "challenge" and additional.get('use_default_music') and not music_compare:
        challenge_music_candidates = await recommend_challenge_musics(ctx, profile)
        if challenge_music_candidates:
            options.music_id, options.music_diff = challenge_music_candidates[0]
            use_recommended_challenge_music = True
    compare_challenge_musics = len(challenge_music_candidates) > 1

    # 体力加成
    boost = additional.get('boost', None)
    if options.live_type not in ('multi', 'auto', 'solo') or options.target != 'score':
        boost = None
    if boost is not None:
        boost_bonus = BOOST_BONUS_DICT.get(boost, 1)

    # 区域道具等级
    area_item_level = additional.get('area_item_level', None)
    if area_item_level is not None:
        levels = {}
        for item in await ctx.md.area_item_levels.get():
            item_id = item['areaItemId']
            lv = item['level']
            if lv > area_item_level:
                continue
            levels[item_id] = max(levels.get(item_id, 0), lv)
        # 检查区服还没有开放等级上限
        for item_id, lv in levels.items():
            if lv < area_item_level:
                raise ReplyException(f"{get_region_name(ctx.region)}区域道具等级最多为{lv}")
        # 已存在的区域道具等级覆盖
        for area in profile['userAreas']:
            for area_item in area['areaItems']:
                item_id = area_item['areaItemId']
                if item_id in levels:
                    area_item['level'] = max(area_item['level'], levels[item_id])
                    del levels[item_id]
        # 不存在的添加
        profile['userAreas'].append({
            "userAreaStatus": {},
            "areaItems": [
                {
                    "areaItemId": item_id,
                    "level": lv,
                } for item_id, lv in levels.items()
            ]
        })
        

    # 调用组卡服务。

    options.region = ctx.region
    log_options(ctx, uid, options)

    # 准备用户数据
    user_data = dump_bytes_json(profile)  
    # 还原profile避免画头像问题
    profile['userCards'] = original_usercards

    # 准备批次组卡参数
    all_options = []
    if recommend_type == "challenge_all":
        # 挑战组卡没有指定角色情况下，每角色组1个最强
        assert_and_reply(not music_compare, f"挑战组卡必须指定一个角色才能进行歌曲比较")
        for cid in range(1, 26 + 1):
            for mid, diff in challenge_music_candidates or [(options.music_id, options.music_diff)]:
                candidate_options = DeckRecommendOptions(options)
                candidate_options.challenge_live_character_id = cid
                candidate_options.limit = 1
                candidate_options.music_id, candidate_options.music_diff = mid, diff
                all_options.append(candidate_options)
        options.challenge_live_character_id = None
        options.limit = 1
    elif music_compare:
        # 歌曲比较
        options.limit = 1
        for mid, diff, _ in music_diffs_to_compare:
            options.music_id = mid
            options.music_diff = diff
            all_options.append(DeckRecommendOptions(options))
    elif compare_challenge_musics:
        for mid, diff in challenge_music_candidates:
            candidate_options = DeckRecommendOptions(options)
            candidate_options.music_id, candidate_options.music_diff = mid, diff
            all_options.append(candidate_options)
    else:
        # 正常组卡
        all_options = [options]

    # 选择组卡后端。
    servers_override = None
    if preview_resolution is not None:
        preview_state = preview_manager.get_state()
        assert_and_reply(
            preview_state.status == PreviewStatus.READY
            and preview_state.scope_fingerprint == preview_resolution.scope_fingerprint,
            "预览数据刚刚更新，请重新发送指令",
        )
        servers_override = [
            {
                "url": server["url"],
                "weight": server["weight"],
            }
            for server in preview_manager.ready_servers()
        ]
        assert_and_reply(
            servers_override,
            "预览组卡暂时不可用，请稍后再试",
        )
    elif preview_manager.enabled() and options.event_id and (
        official_entry := await preview_manager.official_entry(options.event_id)
    ):
        # 已由 preview 粘性切回的活动，只允许路由到确认加载正式 CN 指纹的节点。
        acked_urls = {
            str(url).rstrip("/")
            for url in official_entry.get("acked_servers", [])
        }
        servers_override = [
            server
            for server in RECOMMEND_SERVERS_CFG.get()
            if str(server.get("url", "")).rstrip("/") in acked_urls
        ]
        assert_and_reply(
            servers_override,
            "国服活动数据正在同步，请稍后再试",
        )

    # 调用组卡并合并批次结果
    cost_times, wait_times = {}, {}
    result_decks = []
    result_algs = []
    support_limits = {}
    batch_results = await do_deck_recommend_batch(
        ctx,
        all_options,
        user_data,
        servers_override=servers_override,
        support_limits=support_limits,
    )
    # 每个角色整组取优，保留获选歌曲的队伍、算法来源和分数对应关系。
    selected_indices = (
        select_challenge_music_results(all_options, batch_results)
        if compare_challenge_musics else range(len(batch_results))
    )
    result_challenge_musics = []
    for index in selected_indices:
        res, algs, _ = batch_results[index]
        result_decks.extend(res.decks)
        result_algs.extend(algs)
        selected_options = all_options[index]
        result_challenge_musics.extend([(selected_options.music_id, selected_options.music_diff)] * len(res.decks))
    if compare_challenge_musics and recommend_type == 'challenge':
        selected_options = all_options[selected_indices[0]]
        options.music_id, options.music_diff = selected_options.music_id, selected_options.music_diff
    # 所有候选歌曲均有计算开销，页脚统计应包含未获选的批次。
    for _, _, cost_and_wait_times in batch_results:
        for alg, (cost, wait) in cost_and_wait_times.items():
            cost_times.setdefault(alg, []).append(cost)
            wait_times.setdefault(alg, []).append(wait)
    for alg in cost_times:
        cost_times[alg] = sum(cost_times[alg]) / len(cost_times[alg])
        wait_times[alg] = sum(wait_times[alg]) / len(wait_times[alg])

    # 歌曲比较模式还要额外进行排序
    if music_compare:
        result_music_decks = list(zip(music_diffs_to_compare, result_decks))
        result_music_decks.sort(key=lambda x: x[1].score, reverse=True)
        result_music_decks = result_music_decks[:music_compare_show_num]
        result_decks = [d for _, d in result_music_decks]
        music_diffs_to_compare = [md for md, _ in result_music_decks]

    if war_prepare:
        result_decks = result_decks[:1]
        result_algs = result_algs[:1]

    if assumed_cards_context is not None:
        try:
            validate_preview_result_cards(
                result_decks,
                assumed_cards_context,
                fixed_card_ids=options.fixed_cards or [],
            )
        except PreviewCardError as exc:
            logger.error(
                "预演组卡结果集合越界: "
                f"event={options.event_id} "
                f"error={get_exc_desc(exc)}"
            )
            raise ReplyException("预演结果安全校验失败，本次结果已作废") from exc

    # 普通烤森查询附带当前主队；顶配和显式“当前”模式分别沿用各自的结果展示。
    current_mysekai_deck = None
    current_mysekai_color = (70, 70, 70)
    if recommend_type == 'mysekai' and uid is not None and not use_current_deck and result_decks:
        try:
            current_mysekai_deck = await get_current_mysekai_deck(ctx, uid, profile, options)
            best_pt = max(deck.mysekai_event_point for deck in result_decks)
            current_mysekai_color = (
                (50, 150, 50) if current_mysekai_deck.mysekai_event_point >= best_pt else (150, 50, 50)
            )
        except Exception as exc:
            # 个人信息或额外计算失败时，推荐结果仍可展示，日志保留缺失原因。
            logger.warning(f"烤森当前队伍计算失败: {get_exc_desc(exc)}")

    # 准备绘图数据。

    challenge_music_info = {}
    challenge_music_row_covers = {}
    if compare_challenge_musics and recommend_type == 'challenge_all':
        unique_challenge_mids = list(dict.fromkeys(mid for mid, _ in challenge_music_candidates))
        cover_requests = {
            ('jp', mid): (lambda m=mid: get_music_cover_thumb(jp_ctx, m))
            for mid in unique_challenge_mids
        }
        if ctx.region != 'jp':
            for mid in unique_challenge_mids:
                cover_requests[(ctx.region, mid)] = (lambda m=mid: get_music_cover_thumb(ctx, m))
        prepared_challenge_covers = await prepare_assets(cover_requests)
        for mid, diff in challenge_music_candidates:
            music = await jp_ctx.md.musics.find_by_id(mid)
            challenge_music_info[(mid, diff)] = (
                truncate(music['title'], 20),
                prepared_challenge_covers[('jp', mid)],
                {540: '虚无', 104: '10th'}.get(mid, truncate(music['title'], 6)),
            )
            # 表格封面使用查询区服素材，顶部歌曲标题和封面沿用日服资源。
            challenge_music_row_covers[(mid, diff)] = prepared_challenge_covers[(ctx.region, mid)]

    compare_music_covers = {}
    if music_compare:
        unique_compare_mids = list(dict.fromkeys(mid for mid, _, _ in music_diffs_to_compare))
        compare_music_covers = await prepare_assets({
            mid: (lambda m=mid: get_music_cover_thumb(jp_ctx, m))
            for mid in unique_compare_mids
        })
    else:
        # 获取一般情况音乐标题和封面
        if options.music_id == OMAKASE_MUSIC_ID:
            music_title = "おまかせ（所有歌曲平均）"
            music_cover = ctx.static_imgs.get('omakase.png')
        else:
            music = await jp_ctx.md.musics.find_by_id(options.music_id)
            music_title = truncate(music['title'], 20)
            music_title += f" ({options.music_diff.upper()})"
            music_cover = await get_music_cover_thumb(jp_ctx, options.music_id)

    # 计算备战结果。
    # 这一块直接复用公式：基于当前最优活动PT结果，继续估算
    # 单局PT、时速、局数、预计时间和火耗。
    war_prepare_info = None
    if war_prepare and result_decks:
        deck = result_decks[0]
        boost = additional['boost']
        boost_bonus = BOOST_BONUS_DICT[boost]
        single_play_pt = int(deck.score * boost_bonus)

        manual_rounds_per_hour = additional.get('rounds_per_hour')
        if manual_rounds_per_hour is not None:
            rounds_per_hour = manual_rounds_per_hour
            rounds_source = "玩家设置"
        else:
            musicmetas = add_omakase_music(await musicmetas_json.get())
            meta = find_by_predicate(
                musicmetas,
                lambda x: x['music_id'] == options.music_id and x['difficulty'] == options.music_diff,
            )
            assert_and_reply(meta is not None, "找不到当前歌曲的周回数据，无法计算备战信息")
            live_type_to_leaderboard = {
                'solo': 'solo',
                'multi': 'multi',
                'auto': 'auto',
                'cheerful': 'multi',
            }
            leaderboard_live_type = live_type_to_leaderboard.get(options.live_type)
            assert_and_reply(leaderboard_live_type is not None, "当前LIVE类型暂不支持备战模式")
            play_interval = LEADERBOARD_LIVETYPE_PLAY_INTERVAL[leaderboard_live_type]
            rounds_per_hour = 3600 / (meta['music_time'] + play_interval)
            rounds_source = "系统默认"

        current_pt = additional.get('current_pt', 0)
        target_pt = additional['target_pt']
        remain_pt = max(0, target_pt - current_pt)
        required_games = math.ceil(remain_pt / single_play_pt) if remain_pt > 0 else 0
        estimated_hours = required_games / rounds_per_hour if rounds_per_hour > 0 else 0
        hourly_pt = int(single_play_pt * rounds_per_hour)
        total_boost_cost = required_games * boost

        war_prepare_info = {
            'current_pt': current_pt,
            'target_pt': target_pt,
            'remain_pt': remain_pt,
            'single_play_pt': single_play_pt,
            'rounds_per_hour': rounds_per_hour,
            'rounds_source': rounds_source,
            'manual_rounds_per_hour': manual_rounds_per_hour,
            'hourly_pt': hourly_pt,
            'required_games': required_games,
            'estimated_hours': estimated_hours,
            'total_boost_cost': total_boost_cost,
            'boost': boost,
        }

    # 获取活动banner和标题
    live_name = "协力"
    event_id = options.event_id
    if recommend_type in ["event", "wl", "bonus", "wl_bonus", "mysekai"] and event_id:
        event_asset_ctx = jp_ctx if is_preview else ctx
        event = (
            preview_resolution.rule_event
            if preview_resolution is not None
            else await ctx.md.events.find_by_id(event_id)
        )
        if event:
            event_banner = await get_event_banner_img(event_asset_ctx, event)
            event_title = event['name']
            if event['eventType'] == 'cheerful_carnival':
                live_name = "5v5" 
        else:
            # 预填充终章的情况
            event_banner, event_title = None, ""

    # 团队属性组卡指定5v5
    if recommend_type == "unit_attr" and options.event_type == "cheerful_carnival":
        live_name = "5v5"
        
    # 获取挑战角色名字和头像
    chara_name = None
    if recommend_type == "challenge":
        chara = await ctx.md.game_characters.find_by_id(options.challenge_live_character_id)
        chara_name = chara.get('firstName', '') + chara.get('givenName', '')
        chara_icon = get_chara_icon_by_chara_id(chara['id'])

    # 获取WL角色名字和头像
    wl_chara_name = None
    wl_display_cid = final_chapter_target_cid if is_finale else options.world_bloom_character_id
    if wl_display_cid:
        wl_chara = await ctx.md.game_characters.find_by_id(wl_display_cid)
        if wl_chara:
            wl_chara_name = wl_chara.get('firstName', '') + wl_chara.get('givenName', '')
            wl_chara_icon = get_chara_icon_by_chara_id(wl_chara['id'])
        else:
            wl_chara_name = ""
            wl_chara_icon = None

    # 获取指定团名和属性的icon和logo
    unit_logo, attr_icon = None, None
    if options.event_unit and options.event_attr:
        unit_logo = get_unit_logo(options.event_unit)
        attr_icon = get_attr_icon(options.event_attr)

    # 获取卡组卡牌缩略图
    draw_eventbonus = recommend_type in ["bonus", "wl_bonus"]

    # 准备结果卡牌的元数据。
    # Preview 后端能返回显式固定的 JP 未实装卡。后续缩略图和角色判断必须复用
    # JP 元数据，不能重新去 CN cards 表查询并把合法的 None 当成字典使用。
    result_card_masterdata_cache: dict[int, dict] = {}

    async def _get_result_card_masterdata(card_id: int) -> dict:
        if cached := result_card_masterdata_cache.get(card_id):
            return cached

        assumed = bool(
            assumed_cards_context
            and card_id in assumed_cards_context.assumed_card_ids
        )
        if assumed:
            cn_card = None
            jp_card = (
                jp_cards_by_id.get(card_id)
                or await jp_ctx.md.cards.find_by_id(card_id)
            )
        else:
            cn_card = await ctx.md.cards.find_by_id(card_id)
            jp_card = None

        try:
            selected = select_result_card_masterdata(
                card_id,
                assumed_cards_context,
                cn_card=cn_card,
                jp_card=jp_card,
            )
        except PreviewCardError as exc:
            raise ReplyException(str(exc)) from exc

        result = dict(selected)
        result_card_masterdata_cache[card_id] = result
        return result

    async def _get_thumb(draw_ctx, card, pcard):
        try: 
            custom_text = None
            if draw_eventbonus:
                bonus = pcard.get('eventBonus', 0)
                if abs(bonus - int(bonus)) < 0.01:
                    bonus = int(bonus)
                custom_text = f"+{bonus}%"
            return await get_card_full_thumbnail(
                draw_ctx,
                card,
                pcard=pcard,
                custom_text=custom_text,
            )
        except: 
            return UNKNOWN_IMG
    # 合并准备前排卡面、WL 支援后排与顶部玩家头像，统一走受控线程池解码避免阻塞事件循环。
    asset_requests = {}
    front_card_keys = set()
    thumbnail_decks = ([current_mysekai_deck] if current_mysekai_deck is not None else []) + result_decks
    for deck in thumbnail_decks:
        for deckcard in deck.cards:
            assumed = bool(
                assumed_cards_context
                and deckcard.card_id in assumed_cards_context.assumed_card_ids
            )
            card_ctx = jp_ctx if assumed else ctx
            card = await _get_result_card_masterdata(deckcard.card_id)
            usercard = (
                assumed_usercards_by_id.get(deckcard.card_id)
                or find_by(profile['userCards'], 'cardId', deckcard.card_id)
            )
            pcard = {
                'cardId': deckcard.card_id,
                'defaultImage': deckcard.default_image,                                 # 默认图片跟随组卡结果
                'specialTrainingStatus': usercard.get('specialTrainingStatus', 'none') if usercard else 'none', # 稀有度图标绘制跟随原本卡组
                'level': deckcard.level,
                'masterRank': deckcard.master_rank,
                'eventBonus': deckcard.event_bonus_rate,
            }
            card_key = f"{deckcard.card_id}_{deckcard.default_image}"
            if card_key not in front_card_keys:
                front_card_keys.add(card_key)
                asset_requests[('front', card_key)] = lambda card_ctx=card_ctx, card=card, pcard=pcard: _get_thumb(card_ctx, card, pcard)

    # ================================ WL后排图片与满值标记 ================================ #

    support_card_ids = {}
    for deck in result_decks:
        for card in getattr(deck, 'support_deck_cards', []):
            support_card_ids.setdefault(get_support_card_image_key(card), card)

    async def get_support_thumbnail(card):
        """按后排实际养成状态读取缩略图，缺图时使用通用占位图。"""
        assumed = bool(assumed_cards_context and card.card_id in assumed_cards_context.assumed_card_ids)
        card_ctx = jp_ctx if assumed else ctx
        master_card = await _get_result_card_masterdata(card.card_id)
        try:
            return await get_card_full_thumbnail(card_ctx, master_card, pcard={
                'cardId': card.card_id, 'level': card.level, 'masterRank': card.master_rank,
                'defaultImage': card.default_image,
                'specialTrainingStatus': 'done' if card.after_training else 'none',
            })
        except Exception:
            return UNKNOWN_IMG

    for support_key, card in support_card_ids.items():
        asset_requests[('support', support_key)] = lambda card=card: get_support_thumbnail(card)

    if uid is not None:
        asset_requests[('avatar',)] = lambda: get_player_avatar_info_by_detailed_profile(ctx, profile)

    prepared_assets = await prepare_assets(asset_requests)
    card_imgs = {key: prepared_assets[('front', key)] for key in front_card_keys}
    support_thumbnails = {key: prepared_assets[('support', key)] for key in support_card_ids}
    profile_avatar_info = prepared_assets.get(('avatar',))

    # ================================ 前排满值标记 ================================ #

    front_card_limits = {}
    try:
        front_card_limits = await get_deck_card_display_limits(
            ctx, rule_ctx, thumbnail_decks, options, is_finale, _get_result_card_masterdata,
            assumed_cards_context.assumed_card_ids if assumed_cards_context else (),
        )
    except Exception as exc:
        # 满值资料缺失时使用普通字色，已算出的队伍仍可继续绘制。
        logger.warning(f"组卡满值标记资料暂不可用: {get_exc_desc(exc)}")

    async def get_result_support_limits(deck):
        """普通章节按章节角色取上限，终章按当前结果队长角色取上限。"""
        character_id = options.world_bloom_character_id
        if not character_id and deck.cards:
            character_id = (await _get_result_card_masterdata(deck.cards[0].card_id))['characterId']
        return support_limits.get(str(character_id), {})

    # 获取挑战live额外分数信息
    challenge_score_dlt = []
    if recommend_type in ["challenge", "challenge_all"]:
        challenge_high_scores = _get_challenge_high_scores(profile)
        for deck in result_decks:
            card_id = deck.cards[0].card_id
            chara_id = (await _get_result_card_masterdata(card_id))['characterId']
            high_score = challenge_high_scores.get(chara_id) if challenge_high_scores is not None else None
            challenge_score_dlt.append(deck.score - high_score if high_score is not None else None)

    # 绘制结果。
        
    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16).set_padding(16):
            if uid is not None:
                await get_detailed_profile_card(ctx, profile, pmsg, avatar_info=profile_avatar_info)

            with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16).set_padding(16).set_bg(roundrect_bg()):
                # 标题
                with VSplit().set_content_align('lb').set_item_align('lb').set_sep(16).set_padding(16).set_bg(roundrect_bg()):
                    title = ""

                    if recommend_type == "mysekai":
                        if event_id:
                            title += f"烤森活动#{event_id}组卡"
                        else:
                            title += f"烤森模拟活动组卡"
                    elif recommend_type in ['challenge', 'challenge_all']: 
                        title += "每日挑战组卡"
                        if options.live_type == "challenge_auto":
                            title += "(AUTO)"
                    elif recommend_type in ['bonus', 'wl_bonus']:
                        if recommend_type == "bonus":
                            title += f"活动#{event_id}加成组卡"
                        elif recommend_type == "wl_bonus":
                            title += f"WL活动#{event_id}加成组卡"
                    else:
                        if recommend_type == "event":
                            title += f"活动#{event_id}组卡"
                        elif recommend_type == "wl":
                            if wl_chara_name:
                                title += f"WL活动#{event_id}组卡"
                            else:
                                title += f"WL终章活动组卡"
                        elif recommend_type == "wl_fake":
                            title += f"第{options.world_bloom_event_turn}轮WL模拟组卡"
                        elif recommend_type == "unit_attr":
                            title += f"团队+颜色模拟活动组卡"
                        elif recommend_type == "no_event":
                            title += f"无活动组卡"
                    
                        if options.live_type == "multi":
                            title += f"({live_name})"
                        elif options.live_type == "solo":
                            title += "(单人)"
                        elif options.live_type == "auto":
                            title += "(AUTO)"

                    if preview_resolution is not None:
                        # Preview 只追加模式标记，活动类型、编号和 Live 描述继续
                        # 完全复用原组卡标题，避免产生另一套视觉命名规则。
                        title = format_preview_result_title(title)
                    
                    score_name = "PT"
                    if recommend_type in ["challenge", "challenge_all", "no_event"]:
                        score_name = "分数"  

                    with HSplit().set_content_align('l').set_item_align('l').set_sep(16):
                        if recommend_type in ["event", "wl", "bonus", "wl_bonus", "mysekai"] and options.event_id:
                            if event_banner:
                                ImageBox(event_banner, size=(None, 50))
                            else:
                                title = event_title + " " + title

                        TextBox(title, TextStyle(font=DEFAULT_BOLD_FONT, size=30, color=(50, 50, 50)), use_real_line_count=True)

                        if recommend_type == "challenge":
                            ImageBox(chara_icon, size=(None, 50))
                            TextBox(f"{chara_name}", TextStyle(font=DEFAULT_BOLD_FONT, size=30, color=(70, 70, 70)))
                        if wl_chara_name:
                            wl_desc = "目标" if is_finale else "章节"
                            ImageBox(wl_chara_icon, size=(None, 50))
                            TextBox(f"{wl_chara_name} {wl_desc}", TextStyle(font=DEFAULT_BOLD_FONT, size=30, color=(70, 70, 70)))
                        if unit_logo and attr_icon:
                            ImageBox(unit_logo, size=(None, 60))
                            ImageBox(attr_icon, size=(None, 50))
                        
                        if use_max_profile:
                            TextBox(f"({get_region_name(ctx.region)}顶配)", TextStyle(font=DEFAULT_BOLD_FONT, size=30, color=(50, 50, 50)))
                        if use_sub_max_profile:
                            TextBox(f"({get_region_name(ctx.region)}次顶配)", TextStyle(font=DEFAULT_BOLD_FONT, size=30, color=(50, 50, 50)))

                    if any([
                        unit_filter, attr_filter, 
                        excluded_cards, 
                        options.multi_live_score_up_lower_bound, 
                        options.keep_after_training_state,
                    ]):
                        with HSplit().set_content_align('l').set_item_align('l').set_sep(16):
                            setting_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(50, 50, 50))
                            TextBox("卡组设置:", setting_style)
                            if unit_filter or attr_filter:
                                TextBox(f"仅", setting_style)
                                if unit_filter: ImageBox(get_unit_logo(unit_filter), size=(None, 40))
                                if attr_filter: ImageBox(get_attr_icon(attr_filter), size=(None, 35))
                                TextBox(f"上场", setting_style)
                            if excluded_cards:
                                TextBox(f"排除 {','.join(map(str, excluded_cards))}", setting_style)
                            if options.multi_live_score_up_lower_bound:
                                TextBox(f"实效≥{int(options.multi_live_score_up_lower_bound)}%", setting_style)
                            if options.keep_after_training_state:
                                TextBox(f"禁用双技能自动切换", setting_style)
                            
                    if recommend_type in ["bonus", "wl_bonus"]:
                        TextBox(f"该功能需要输入活动加成而不是要控的PT", TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(255, 50, 50)))
                        TextBox(f"友情提醒：控分前请核对加成和体力设置", TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(255, 50, 50)))
                        if recommend_type == "wl_bonus":
                            TextBox(f"WL仅支持自动组主队，支援队请自行配置", TextStyle(font=DEFAULT_FONT, size=24, color=(50, 50, 50)))
                    
                    if recommend_type not in NO_MUSIC_TYPES and not music_compare:
                        if challenge_music_info:
                            with HSplit().set_content_align('l').set_item_align('c').set_sep(24):
                                for (mid, diff), (title, cover, _) in challenge_music_info.items():
                                    with HSplit().set_content_align('l').set_item_align('c').set_sep(12):
                                        with Frame().set_size((50, 50)):
                                            Spacer(w=50, h=50).set_bg(FillBg(fill=DIFF_COLORS[diff])).set_offset((6, 6))
                                            ImageBox(cover, size=(50, 50))
                                        with VSplit().set_content_align('l').set_item_align('l').set_sep(2):
                                            TextBox(title, TextStyle(font=DEFAULT_BOLD_FONT, size=26, color=(70, 70, 70)))
                                            TextBox(diff.upper(), TextStyle(font=DEFAULT_FONT, size=20, color=(70, 70, 70)))
                        else:
                            with HSplit().set_content_align('l').set_item_align('l').set_sep(16):
                                if last_args:
                                    TextBox(f"{last_args} → ", TextStyle(font=DEFAULT_BOLD_FONT, size=26, color=(70, 70, 70)))
                                with Frame().set_size((50, 50)):
                                    if options.music_id != OMAKASE_MUSIC_ID:
                                        Spacer(w=50, h=50).set_bg(FillBg(fill=DIFF_COLORS[options.music_diff])).set_offset((6, 6))
                                        ImageBox(music_cover, size=(50, 50))
                                    else:
                                        ImageBox(music_cover, size=(50, 50), shadow=True)
                                TextBox(music_title, TextStyle(font=DEFAULT_BOLD_FONT, size=26, color=(70, 70, 70)))
                                if use_recommended_challenge_music:
                                    TextBox(f"*根据游玩记录自动推荐", TextStyle(font=DEFAULT_FONT, size=20, color=(70, 70, 70)))

                    if recommend_type not in ["bonus", "wl_bonus", "mysekai"]:
                        skill_text_style = TextStyle(font=DEFAULT_BOLD_FONT, size=20, color=(70, 70, 70))
                        with HSplit().set_content_align('l').set_item_align('c').set_sep(16):
                            with HSplit().set_content_align('l').set_item_align('c').set_sep(2):
                                TextBox("技能顺序:", skill_text_style)
                                if options.skill_order_choose_strategy == 'average':
                                    TextBox("⚖️平均情况", skill_text_style)
                                elif options.skill_order_choose_strategy == 'max':
                                    TextBox("🌟最优顺序", skill_text_style)
                                elif options.skill_order_choose_strategy == 'min':
                                    TextBox("🥀最差顺序", skill_text_style)
                                elif options.skill_order_choose_strategy == 'specific':
                                    skill_order = options.specific_skill_order
                                    TextBox(f"{''.join([str(s + 1) for s in skill_order])}", skill_text_style)

                            with HSplit().set_content_align('l').set_item_align('c').set_sep(2):
                                TextBox("BloomFes花前技能吸取:", skill_text_style)
                                if options.skill_reference_choose_strategy == 'average':
                                    TextBox("⚖️平均值", skill_text_style)
                                elif options.skill_reference_choose_strategy == 'max':
                                    TextBox("🌟最大值", skill_text_style)
                                elif options.skill_reference_choose_strategy == 'min':
                                    TextBox("🥀最小值", skill_text_style)
                    
                    info_text = ""

                    if preview_resolution is not None:
                        info_text += (
                            f"活动规则：JP-{preview_resolution.event_id}"
                            "｜玩家数据：CN Suite\n"
                        )
                        info_text += (
                            "按日服活动规则与当前国服账号数据预演，"
                            "请以国服上线后的实际规则为准。\n"
                        )

                    if last_args:
                        arg_unit, args = extract_unit(last_args)
                        arg_attr, args = extract_card_attr(last_args)
                        arg_nickname, args = extract_nickname_from_args(last_args)
                        if arg_unit or arg_attr:
                            info_text += "检测到你的歌曲查询中包含团名或颜色，可能是参数格式不正确\n"
                            info_text += "如果你想指定仅包含某个团名或颜色的卡牌请用: 纯mmj 纯绿\n"
                            info_text += "如果你想组某个团名颜色加成的模拟活动请使用“/组卡”\n"
                        if arg_nickname and not args.strip().isdigit():
                            info_text += "检测到你的歌曲查询中包含角色昵称，可能是参数格式不正确\n"
                            info_text += "如果你想指定固定角色请用: #角色1 角色2...\n"

                    if use_max_profile:
                        info_text += "\"顶配\"为该服截止当前的全卡满养成配置(并非基于你的卡组计算)\n"
                    if use_sub_max_profile:
                        info_text += "\"次顶配\"为该服截止当前的全卡满养成道具15级配置(并非基于你的卡组计算)\n"
                    if use_current_deck:
                        info_text += "活动组卡的“当前”队伍无需抓包更新，挑战组卡则需要抓包更新\n"
                    if area_item_level:
                        info_text += f"所有区域道具等级已提升为至少{area_item_level}级\n"

                    if info_text:  
                        TextBox(info_text.strip(), TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(200, 75, 75)), use_real_line_count=True)

                # 表格
                gh, vsp, voffset = 120, 12, 18

                # 展示备战信息。
                # 作为组卡结果前的附加信息块展示，不改动原有组卡表格结构。
                if war_prepare_info is not None:
                    rounds_text = (
                        f"{war_prepare_info['rounds_per_hour']:.0f}"
                        if abs(war_prepare_info['rounds_per_hour'] - round(war_prepare_info['rounds_per_hour'])) < 0.05
                        else f"{war_prepare_info['rounds_per_hour']:.1f}".rstrip('0').rstrip('.')
                    )
                    prep_key_style = TextStyle(font=DEFAULT_BOLD_FONT, size=30, color=(88, 92, 118))
                    prep_value_style = TextStyle(font=DEFAULT_BOLD_FONT, size=30, color=(40, 40, 40))
                    prep_note_style = TextStyle(font=DEFAULT_BOLD_FONT, size=26, color=(88, 92, 118))

                    def prep_pair(icon: str, label: str, value: str):
                        with HSplit().set_content_align('l').set_item_align('c').set_sep(0):
                            TextBox(f"{icon} {label}", prep_key_style)
                            TextBox(value, prep_value_style)

                    with VSplit().set_content_align('lt').set_item_align('lt').set_sep(10).set_padding(16).set_bg(roundrect_bg()):
                        if war_prepare_info['current_pt'] > 0:
                            with HSplit().set_content_align('l').set_item_align('lt').set_sep(28):
                                with VSplit().set_content_align('lt').set_item_align('lt').set_sep(10):
                                    prep_pair("🙌", "当前PT:", format_wan_number(war_prepare_info['current_pt']))
                                    prep_pair("📉", "差值:", format_wan_number(war_prepare_info['remain_pt']))
                                    prep_pair("🎮", "预计局数:", str(war_prepare_info['required_games']))
                                with VSplit().set_content_align('lt').set_item_align('lt').set_sep(10):
                                    prep_pair("🎯", "目标PT:", format_wan_number(war_prepare_info['target_pt']))
                                    prep_pair("♻️", "周回数:", f"{war_prepare_info['rounds_source']}({rounds_text})")
                                    prep_pair("⏰", "预计时间:", format_hhmm_short(war_prepare_info['estimated_hours']))
                                with VSplit().set_content_align('lt').set_item_align('lt').set_sep(10):
                                    Spacer(h=34)
                                    prep_pair("🚀", "时速:", format_wan_number(war_prepare_info['hourly_pt']))
                                    prep_pair("🔋", "预计火耗:", str(war_prepare_info['total_boost_cost']))
                            with HSplit().set_content_align('l').set_item_align('c').set_sep(0):
                                TextBox("🔥 按", prep_note_style)
                                TextBox(str(war_prepare_info['boost']), prep_value_style)
                                TextBox("火计算单局PT", prep_note_style)
                        else:
                            with HSplit().set_content_align('l').set_item_align('lt').set_sep(28):
                                with VSplit().set_content_align('lt').set_item_align('lt').set_sep(10):
                                    prep_pair("🎯", "目标PT:", format_wan_number(war_prepare_info['target_pt']))
                                    prep_pair("🎮", "预计局数:", str(war_prepare_info['required_games']))
                                    with HSplit().set_content_align('l').set_item_align('c').set_sep(0):
                                        TextBox("🔥 按", prep_note_style)
                                        TextBox(str(war_prepare_info['boost']), prep_value_style)
                                        TextBox("火计算单局PT", prep_note_style)
                                with VSplit().set_content_align('lt').set_item_align('lt').set_sep(10):
                                    prep_pair("♻️", "周回数:", f"{war_prepare_info['rounds_source']}({rounds_text})")
                                    prep_pair("⏰", "预计时间:", format_hhmm_short(war_prepare_info['estimated_hours']))
                                with VSplit().set_content_align('lt').set_item_align('lt').set_sep(10):
                                    prep_pair("🚀", "时速:", format_wan_number(war_prepare_info['hourly_pt']))
                                    prep_pair("🔋", "预计火耗:", str(war_prepare_info['total_boost_cost']))

                async def draw_result_table(result_decks, result_algs, table_title=None, is_current_table=False, show_header=True, bare=False, row_music_diffs=None):
                    """共用卡组各列的绘制过程，烤森双表使用一致的列宽。"""
                    with VSplit().set_content_align('l' if table_title else 'c').set_item_align('l' if table_title else 'c').set_sep(6 if table_title else 16).set_padding(0 if bare else 16).set_bg(None if bare else roundrect_bg()) as result_table:
                        if table_title:
                            TextBox(table_title, TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(50, 50, 50)))
                        if len(result_decks) > 0:
                            with HSplit().set_content_align('c').set_item_align('c').set_sep(16).set_padding(0):
                                th_style1 = TextStyle(font=DEFAULT_BOLD_FONT, size=28, color=(0, 0, 0))
                                th_style2 = TextStyle(font=DEFAULT_BOLD_FONT, size=28, color=(75, 75, 75))
                                th_main_sign = '∇'
                                tb_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(70, 70, 70))

                                if recommend_type == 'challenge_all':
                                    with VSplit().set_w(80).set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                        TextBox('角色', th_style2).set_h(gh // 2).set_content_align('c')
                                        Spacer(h=6)
                                        for deck in result_decks:
                                            card = await _get_result_card_masterdata(deck.cards[0].card_id)
                                            head = await get_challenge_character_head(card['characterId'])
                                            with Frame().set_w(64).set_h(gh).set_content_align('c'):
                                                ImageBox(head, size=(64, 64), image_size_mode='fit').set_offset((0, -voffset))
                                    if challenge_music_info:
                                        with VSplit().set_w(80).set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                            TextBox('歌曲', th_style2).set_h(gh // 2).set_content_align('c')
                                            Spacer(h=6)
                                            for mid, diff in result_challenge_musics:
                                                _, _, label = challenge_music_info[(mid, diff)]
                                                cover = challenge_music_row_covers[(mid, diff)]
                                                with Frame().set_w(64).set_h(gh).set_content_align('c'):
                                                    with VSplit().set_content_align('c').set_item_align('c').set_sep(6).set_offset((0, -6)):
                                                        with Frame().set_size((48, 48)):
                                                            Spacer(w=48, h=48).set_bg(FillBg(fill=DIFF_COLORS[diff])).set_offset((3, 3))
                                                            ImageBox(cover, size=(48, 48))
                                                        TextBox(label, TextStyle(font=DEFAULT_FONT, size=15, color=(75, 75, 75)))

                                # 歌曲比较添加额外歌曲列
                                if music_compare:
                                    with VSplit().set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                        if not is_current_table and show_header:
                                            TextBox("歌曲", th_style2).set_h(36 if table_title else gh // 2).set_content_align('c')
                                            Spacer(h=6)
                                        for (mid, diff, marg), deck in zip(row_music_diffs if row_music_diffs is not None else music_diffs_to_compare, result_decks):
                                            music = await jp_ctx.md.musics.find_by_id(mid)
                                            music_title = music['title'] + f" ({diff.upper()})"
                                            with VSplit().set_content_align('c').set_item_align('c').set_sep(8).set_padding(0).set_h(gh):
                                                cover_img = compare_music_covers.get(mid)
                                                if cover_img is None:
                                                    cover_img = await get_music_cover_thumb(jp_ctx, mid)
                                                with Frame().set_content_align('c'):
                                                    Spacer(w=64, h=64).set_bg(FillBg(fill=DIFF_COLORS[diff])).set_offset((3, 3))
                                                    ImageBox(cover_img, size=(64, 64)).set_offset((-3, -3))
                                                text = f"{mid}"
                                                if marg: text = f"{truncate(marg, 8)} → " + text
                                                TextBox(text, TextStyle(font=DEFAULT_FONT, size=15, color=(75, 75, 75)))

                                # 分数
                                if recommend_type not in ["bonus", "wl_bonus"]:
                                    with VSplit().set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                        if not is_current_table and show_header:
                                            target_score = options.target == "score"
                                            text = score_name + th_main_sign if target_score else score_name
                                            style = th_style1 if target_score else th_style2
                                            with Frame().set_h(36 if table_title else gh // 2).set_content_align('c'):
                                                TextBox(text, style)
                                                if boost is not None:
                                                    TextBox(f"{boost}🔥(x{boost_bonus})", TextStyle(font=DEFAULT_FONT, size=18, color=(75, 75, 75))) \
                                                        .set_content_align('c').set_offset((0, 28))
                                            Spacer(h=6)
                                        for i, (deck, alg) in enumerate(zip(result_decks, result_algs)):
                                            with Frame().set_content_align('rb'):
                                                alg_offset = 0
                                                # 挑战分数差距
                                                if (
                                                    recommend_type in ['challenge', 'challenge_all']
                                                    and challenge_score_dlt[i] is not None
                                                ):
                                                    alg_offset = 20
                                                    dlt = challenge_score_dlt[i]
                                                    color = (50, 150, 50) if dlt > 0 else (150, 50, 50)
                                                    TextBox(f"{dlt:+d}", TextStyle(font=DEFAULT_FONT, size=15, color=color)).set_offset((0, -8-voffset*2))
                                                # 算法
                                                if not is_current_table:
                                                    TextBox(alg.upper(), TextStyle(font=DEFAULT_FONT, size=12, color=(125, 125, 125))).set_offset((0, -8-voffset*2+alg_offset))
                                                # 分数
                                                score = deck.score
                                                if recommend_type == "no_event":
                                                    score = deck.live_score
                                                elif recommend_type == "mysekai":
                                                    score = deck.mysekai_event_point
                                                if boost is not None:
                                                    score = int(score * boost_bonus)
                                                with Frame().set_content_align('c'):
                                                    TextBox(str(score), tb_style.replace(color=current_mysekai_color) if is_current_table else tb_style).set_h(gh).set_content_align('c').set_offset((0, -voffset))

                                # 卡片
                                with VSplit().set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                    if not is_current_table and show_header:
                                        TextBox("卡组", th_style2).set_h(36 if table_title else gh // 2).set_content_align('c')
                                        Spacer(h=6)
                                    for deck in result_decks:
                                        with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_padding(0):
                                            for card_index, card in enumerate(deck.cards):
                                                card_id = card.card_id
                                                character_id = (
                                                    await _get_result_card_masterdata(card_id)
                                                )['characterId']
                                                event_bonus = card.event_bonus_rate
                                                ep1_read, ep2_read = card.episode1_read, card.episode2_read
                                                slv, sup = card.skill_level, int(card.skill_score_up)

                                                with VSplit().set_content_align('c').set_item_align('c').set_sep(4).set_padding(0).set_h(gh):
                                                    with Frame().set_content_align('rt'):
                                                        card_key = f"{card_id}_{card.default_image}"
                                                        ImageBox(card_imgs[card_key], size=(None, 80))
                                                        if options.fixed_cards and card_id in options.fixed_cards \
                                                        or options.fixed_characters and character_id in options.fixed_characters:
                                                            TextBox(str(card_id), TextStyle(font=DEFAULT_FONT, size=10, color=WHITE)) \
                                                                .set_bg(RoundRectBg((200, 50, 50, 200), 2)).set_offset((-2, 0)).set_text_offset((0, -2))
                                                        else:
                                                            TextBox(str(card_id), TextStyle(font=DEFAULT_FONT, size=10, color=(75, 75, 75))) \
                                                                .set_bg(RoundRectBg((255, 255, 255, 200), 2)).set_offset((-2, 0)).set_text_offset((0, -2))
                                                        if card.has_canvas_bonus:
                                                            ImageBox(ctx.static_imgs.get(f"mysekai/icon_canvas.png"), size=(11, 11)) \
                                                                    .set_offset((-32, 65))

                                                    info_bg = RoundRectBg((255, 255, 255, 150), 2)
                                                    display_limits = front_card_limits.get(get_deck_card_display_key(card), {})
                                                    with HSplit().set_content_align('c').set_item_align('c').set_sep(3).set_padding(0):
                                                        make_deck_skill_label(slv, deck_completed_color(
                                                            slv, display_limits.get('skill_level'), normal=(50, 50, 50))).set_bg(info_bg)
                                                        make_deck_info_label(f"↑{sup}%", deck_completed_color(
                                                            card.skill_score_up, display_limits.get('skill_score_up'), normal=(50, 50, 50))).set_bg(info_bg)

                                                    with HSplit().set_content_align('c').set_item_align('c').set_sep(3).set_padding(0):
                                                        show_event_bonus = event_bonus > 0
                                                        if show_event_bonus:
                                                            event_bonus_str = f"+{event_bonus:.1f}%" if int(event_bonus) != event_bonus else f"+{int(event_bonus)}%"
                                                            bonus_limit = display_limits.get('leader_event_bonus_rate' if is_finale and card_index == 0 else 'event_bonus_rate')
                                                            bonus_color = deck_completed_color(event_bonus, bonus_limit, normal=(50, 50, 50))
                                                            TextBox(event_bonus_str, TextStyle(font=DEFAULT_FONT, size=12, color=bonus_color)).set_bg(info_bg)
                                                        read_fg, read_bg = (50, 150, 50, 255), (255, 255, 255, 255)
                                                        noread_fg, noread_bg = (150, 50, 50, 255), (255, 255, 255, 255)
                                                        if simulated_event:
                                                            read_fg = noread_fg = (50, 50, 50, 255)
                                                        none_fg, none_bg = (255, 255, 255, 255), (255, 255, 255, 255)
                                                        ep1_fg = none_fg if ep1_read is None else (read_fg if ep1_read else noread_fg)
                                                        ep1_bg = none_bg if ep1_read is None else (read_bg if ep1_read else noread_bg)
                                                        ep2_fg = none_fg if ep2_read is None else (read_fg if ep2_read else noread_fg)
                                                        ep2_bg = none_bg if ep2_read is None else (read_bg if ep2_read else noread_bg)
                                                        TextBox("前" if show_event_bonus else "前篇", TextStyle(font=DEFAULT_FONT, size=12, color=ep1_fg)).set_bg(info_bg)
                                                        TextBox("后" if show_event_bonus else "后篇", TextStyle(font=DEFAULT_FONT, size=12, color=ep2_fg)).set_bg(info_bg)

                                # 加成
                                if recommend_type not in ["challenge", "challenge_all", "no_event"]:
                                    with VSplit().set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                        if not is_current_table and show_header:
                                            TextBox("加成", th_style2).set_h(36 if table_title else gh // 2).set_content_align('c')
                                            Spacer(h=6)
                                        for deck in result_decks:
                                            if is_wl:
                                                bonus = f"{deck.event_bonus_rate:.1f}+{deck.support_deck_bonus_rate:.1f}%"
                                                total = f"{deck.event_bonus_rate+deck.support_deck_bonus_rate:.1f}%"
                                            else:
                                                bonus = None
                                                total = f"{deck.event_bonus_rate:.1f}%"
                                            if is_finale:
                                                with VSplit().set_h(gh).set_padding(0).set_sep(3).set_content_align('c').set_item_align('c'):
                                                    TextBox(total, tb_style)
                                                    detail_style = TextStyle(font=DEFAULT_FONT, size=14, color=(100, 100, 100))
                                                    if bonus is not None:
                                                        TextBox(bonus, detail_style)
                                                    # 称号数值已计入队长加成，此处按对应活动映射补充说明。
                                                    leader_character_id = (await _get_result_card_masterdata(deck.cards[0].card_id))['characterId']
                                                    matched_honors = [row for row in finale_honor_rows if row['leaderGameCharacterId'] == leader_character_id and row['honorId'] in owned_honor_ids]
                                                    honor_bonus = sum(row['bonusRate'] for row in matched_honors)
                                                    if honor_bonus:
                                                        TextBox(f'（含称号加成{honor_bonus:g}%）', detail_style)
                                            else:
                                                with Frame().set_content_align('rb'):
                                                    if bonus is not None:
                                                        TextBox(bonus, TextStyle(font=DEFAULT_FONT, size=14, color=(150, 150, 150))).set_offset((0, -6-voffset*2))
                                                    with Frame().set_content_align('c'):
                                                        TextBox(total, tb_style).set_h(gh).set_content_align('c').set_offset((0, -voffset))

                                # 实效
                                if options.live_type in ['multi', 'cheerful']:
                                    with VSplit().set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                        if not is_current_table and show_header:
                                            target_skill = options.target == "skill"
                                            text = "实效" + th_main_sign if target_skill else "实效"
                                            style = th_style1 if target_skill else th_style2
                                            TextBox(text, style).set_h(36 if table_title else gh // 2).set_content_align('c')
                                            Spacer(h=6)
                                        for deck in result_decks:
                                            with Frame().set_content_align('rb'):
                                                if options.multi_live_teammate_score_up is not None:
                                                    teammate_text = f"队友 {int(options.multi_live_teammate_score_up)}"
                                                    TextBox(teammate_text, TextStyle(font=DEFAULT_FONT, size=14, color=(125, 125, 125))).set_offset((0, -8-voffset*2))
                                                with Frame().set_content_align('c'):
                                                    TextBox(f"{deck.multi_live_score_up:.1f}%", tb_style).set_h(gh).set_content_align('c').set_offset((0, -voffset))

                                # 综合力和算法
                                if recommend_type not in ["bonus", "wl_bonus"]:
                                    with VSplit().set_content_align('c').set_item_align('c').set_sep(vsp).set_padding(8):
                                        if not is_current_table and show_header:
                                            target_power = options.target == "power"
                                            text = "综合力" + th_main_sign if target_power else "综合力"
                                            style = th_style1 if target_power else th_style2
                                            TextBox(text, style).set_h(36 if table_title else gh // 2).set_content_align('c')
                                            Spacer(h=6)
                                        for deck in result_decks:
                                            with Frame().set_content_align('rb'):
                                                if options.multi_live_teammate_power is not None:
                                                    teammate_text = f"队友 {int(options.multi_live_teammate_power)}"
                                                    TextBox(teammate_text, TextStyle(font=DEFAULT_FONT, size=14, color=(125, 125, 125))).set_offset((0, -8-voffset*2))
                                                with Frame().set_content_align('c'):
                                                    TextBox(str(deck.total_power), tb_style).set_h(gh).set_content_align('c').set_offset((0, -voffset))
                        # 找不到结果
                        else:
                            TextBox("未找到符合条件的卡组", TextStyle(font=DEFAULT_BOLD_FONT, size=26, color=(255, 50, 50)))

                    return result_table

                if current_mysekai_deck is not None:
                    current_table = await draw_result_table([current_mysekai_deck], [''], '当前队伍', True)
                    recommended_table = await draw_result_table(result_decks, result_algs, '推荐卡组')
                    align_deck_result_columns((current_table, recommended_table), (112, 456, 112, 128))
                elif is_wl and any(getattr(deck, 'support_deck_cards', []) for deck in result_decks):
                    # ================================ WL前后排结果 ================================ #
                    # 25 张及以下保持既有左缩进紧凑排布；超过 25 张采用通栏后排，靠套内收紧与套间留白区分各队。
                    use_wide_support = any(
                        len(getattr(deck, 'support_deck_cards', [])) > 25
                        for deck in result_decks
                    )
                    outer_align = 'c' if use_wide_support else 'lt'
                    outer_sep = 34 if use_wide_support else 8
                    row_sep = 2 if use_wide_support else 6
                    with VSplit().set_content_align(outer_align).set_item_align(outer_align).set_sep(outer_sep).set_padding(16).set_bg(roundrect_bg()):
                        tables, result_rows = [], []
                        for index, (deck, algorithm) in enumerate(zip(result_decks, result_algs)):
                            with VSplit().set_content_align(outer_align).set_item_align(outer_align).set_sep(row_sep).set_padding(0) as result_row:
                                table = await draw_result_table(
                                    [deck], [algorithm], show_header=index == 0, bare=True,
                                    row_music_diffs=[music_diffs_to_compare[index]] if music_compare else None,
                                )
                            tables.append(table)
                            result_rows.append(result_row)
                        column_widths = align_deck_result_columns(tables)
                        columns = next(child for child in tables[0].items if isinstance(child, HSplit)).items
                        card_column = int(music_compare) + int(recommend_type != 'wl_bonus')
                        front_start = sum(column_widths[:card_column]) + 16 * card_column + columns[card_column].hpadding
                        table_width = sum(column_widths) + 16 * max(0, len(column_widths) - 1)
                        for deck, result_row in zip(result_decks, result_rows):
                            with result_row:
                                draw_wl_support_deck(
                                    deck, support_thumbnails, await get_result_support_limits(deck), front_start,
                                    colorize_bonus=not simulated_event,
                                    table_width=table_width,
                                    wide=use_wide_support,
                                )
                else:
                    await draw_result_table(result_decks, result_algs)

                # 说明
                with VSplit().set_content_align('lt').set_item_align('lt').set_sep(4):
                    tip_style = TextStyle(font=DEFAULT_FONT, size=16, color=(20, 20, 20))
                    TextBox("功能移植并修改自 33Kit (https://3-3.dev/sekai/deck-recommend)", tip_style)
                    TextBox("组卡引擎采用 Team-Haruki/sekai-deck-recommend-cpp", tip_style)
                    def tt(t: float) -> str:
                        return f"{t*1000:.0f}ms" if t < 1 else f"{t:.2f}s"
                    alg_and_cost_text = "本次组卡使用算法："
                    for alg in cost_times:
                        alg_and_cost_text += f"{alg.upper()}-{RECOMMEND_ALG_NAMES.get(alg, alg)} (等待{tt(wait_times[alg])}/耗时{tt(cost_times[alg])}) + "
                    alg_and_cost_text = alg_and_cost_text[:-3]
                    TextBox(alg_and_cost_text, tip_style)
                    TextBox(f"发送“{ctx.original_trigger_cmd}help”获取详细帮助，计算结果仅供参考", tip_style)

    add_watermark(canvas)

    with ProfileTimer("deckrec.draw"):
        img = await canvas.get_img()

    return img


# ======================= 指令处理 ======================= #

# 活动组卡
pjsk_event_deck = SekaiCmdHandler([
    "/pjsk event card", "/pjsk event deck", "/pjsk deck", 
    "/活动组卡", "/活动组队", "/活动卡组", "/活动配队",
    "/组卡", "/组队", "/配队", 
    "/指定属性组卡", "/指定属性组队", "/指定属性卡组", "/指定属性配队",
    "/模拟组卡", "/模拟配队", "/模拟组队", "/模拟卡组",
    "/备战组卡", "/活动备战", "/活动规划",
    "/预览组卡", "/活动预览",
])
pjsk_event_deck.check_cdrate(cd).check_wblist(gbl)
@pjsk_event_deck.handle()
async def _(ctx: SekaiHandlerContext):
    with ProfileTimer("deckrec.total"):
        await ctx.asend_reply_msg(await get_image_cq(
            await compose_deck_recommend_image(
                ctx, ctx.user_id, 
                **(await extract_event_options(ctx, ctx.get_args()))
            ),
            low_quality=True, quality=85, subsampling=2,
        ))


# 挑战组卡
pjsk_challenge_deck = SekaiCmdHandler([
    "/pjsk challenge card", "/pjsk challenge deck",
    "/挑战组卡", "/挑战组队", "/挑战卡组", "/挑战配队",
])
pjsk_challenge_deck.check_cdrate(cd).check_wblist(gbl)
@pjsk_challenge_deck.handle()
async def _(ctx: SekaiHandlerContext):
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_deck_recommend_image(
            ctx, ctx.user_id,
            **(await extract_challenge_options(ctx, ctx.get_args()))
        ),
        low_quality=True, quality=85, subsampling=2,
    ))


# 长草组卡
pjsk_no_event_deck = SekaiCmdHandler([
    "/pjsk no event deck", "/pjsk best deck",
    "/长草组卡", "/长草组队", "/长草卡组", "/长草配队", 
    "/最强卡组", "/最强组卡", "/最强组队", "/最强配队",
])
pjsk_no_event_deck.check_cdrate(cd).check_wblist(gbl)
@pjsk_no_event_deck.handle()
async def _(ctx: SekaiHandlerContext):
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_deck_recommend_image(
            ctx, ctx.user_id,
            **(await extract_no_event_options(ctx, ctx.get_args()))
        ),
        low_quality=True, quality=85, subsampling=2,
    ))


# 加成组卡
pjsk_bonus_deck = SekaiCmdHandler([
    "/pjsk bonus deck", "/pjsk bonus card",
    "/加成组卡", "/加成组队", "/加成卡组", "/加成配队",
    "/控分组卡", "/控分组队", "/控分卡组", "/控分配队",
])
pjsk_bonus_deck.check_cdrate(cd).check_wblist(gbl)
@pjsk_bonus_deck.handle()
async def _(ctx: SekaiHandlerContext):
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_deck_recommend_image(
            ctx, ctx.user_id,
            **(await extract_bonus_options(ctx, ctx.get_args()))
        ),
        low_quality=True, quality=85, subsampling=2,
    ))


# 烤森组卡
mysekai_deck = SekaiCmdHandler([
    "/mysekai deck", "/pjsk mysekai deck",
    "/烤森组卡", "/烤森组队", "/烤森卡组", "/烤森配队",
    "/ms组卡", "/ms组队", "/ms卡组", "/ms配队",
])
mysekai_deck.check_cdrate(cd).check_wblist(gbl)
@mysekai_deck.handle()
async def _(ctx: SekaiHandlerContext):
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_deck_recommend_image(
            ctx, ctx.user_id,
            **(await extract_mysekai_options(ctx, ctx.get_args()))
        ),
        low_quality=True, quality=85, subsampling=2,
    ))


# 实效计算
pjsk_score_up = CmdHandler([
    "/实效", "/倍率", "/时效", "/pjsk score up",
], logger)
pjsk_score_up.check_cdrate(cd).check_wblist(gbl)
@pjsk_score_up.handle()
async def _(ctx: SekaiHandlerContext):
    try:
        args = ctx.get_args().strip().split()
        values = list(map(float, args))
        assert len(values) == 5
    except:
        raise ReplyException(f"使用方式: {ctx.trigger_cmd} 100 100 100 100 100") 
    res = values[0] + (values[1] + values[2] + values[3] + values[4]) / 5.
    return await ctx.asend_reply_msg(f"实效: {res:.1f}%")



# ======================= 定时任务 ======================= #

DECKREC_DATA_UPDATE_INTERVAL_CFG = config.item('deck.data_update_interval_seconds')


# ================================ 组卡服务MasterData同步 ================================ #

# 记录当前 MasterData 版本下已确认上游未提供的可选表，避免每 30 秒同步循环重复 404 和刷屏告警。
_OPTIONAL_MASTERDATA_ABSENT_VERSIONS: dict[tuple[str, str], str] = {}


async def _get_optional_masterdata_source_version(region: str) -> str | None:
    """读取区服当前 MasterData 来源版本号，供可选表按版本跳过已知缺失。"""
    try:
        return str((await RegionMasterDbManager.get(region).get_latest_source()).version)
    except Exception:
        return None


async def get_optional_deckrec_masterdata_path_map(
    ctx: SekaiHandlerContext,
) -> dict[str, str]:
    """主动更新 JP/CN 终章表及上游提供的 configs 表，缺失则留空，其余可选表按已有缓存同步。"""

    path_map: dict[str, str] = {}
    source_version: str | None = None
    source_version_checked = False
    for spec in get_optional_deck_masterdata_specs():
        wrapper = getattr(ctx.md, spec.attribute)
        cache_path = wrapper.mgr.get_cache_path(ctx.region)
        has_cache = os.path.isfile(cache_path)
        is_configs = spec.capability == "configs"
        proactive = is_configs or (spec.capability == "finale" and ctx.region in {"jp", "cn"})
        if not proactive and not has_cache:
            continue
        absent_key = (ctx.region, spec.filename)
        if is_configs and not has_cache:
            if not source_version_checked:
                source_version = await _get_optional_masterdata_source_version(ctx.region)
                source_version_checked = True
            if source_version and _OPTIONAL_MASTERDATA_ABSENT_VERSIONS.get(absent_key) == source_version:
                continue
        try:
            path_map[spec.filename] = await wrapper.get_path()
            _OPTIONAL_MASTERDATA_ABSENT_VERSIONS.pop(absent_key, None)
        except Exception as exc:
            # ================================ 可选表缓存回退 ================================ #
            # 刚补齐的缓存可能尚无版本登记；远端失败时仍可提供合法的同区原始表。
            # 空数组是上游有效内容，不能用真假值判断是否可以使用。
            if proactive and has_cache:
                try:
                    cached = await aload_json(cache_path)
                    if isinstance(cached, list):
                        path_map[spec.filename] = cache_path
                        logger.warning(
                            f"{ctx.region} 可选组卡数据 {spec.filename} 更新失败，使用本地缓存: "
                            f"{get_exc_desc(exc)}"
                        )
                        continue
                except Exception:
                    pass
            if is_configs:
                if not source_version_checked:
                    source_version = await _get_optional_masterdata_source_version(ctx.region)
                    source_version_checked = True
                if source_version:
                    _OPTIONAL_MASTERDATA_ABSENT_VERSIONS[absent_key] = source_version
                    logger.info(
                        f"跳过 {ctx.region} 可选组卡数据 {spec.filename}（当前版本 {source_version} 未提供）"
                    )
                    continue
            # 可选数据失败不能拖垮其他组卡功能。
            logger.warning(
                f"跳过 {ctx.region} 可选组卡数据 {spec.filename}: "
                f"{get_exc_desc(exc)}"
            )
    return path_map

async def get_deckrec_masterdata_paths(ctx: SekaiHandlerContext) -> List[str]:
    """
    获取组卡服务依赖的 MasterData 文件路径。
    这里必须和 deck_recommender 服务端实际消费的文件集合保持一致，
    否则单个文件热更新时会出现版本号一致但内容不一致的情况。
    """
    specs = get_deck_masterdata_specs(
        include_mysekai=ctx.region in MYSEKAI_REGIONS,
        include_wl_limited_bonus=bool(await ctx.md.events.find_by_id(180)),
    )
    masterdata_tasks = [
        getattr(ctx.md, spec.attribute).get_path()
        for spec in specs
    ]
    paths = await asyncio.gather(*masterdata_tasks)
    validate_resolved_paths(specs, paths)
    optional_paths = await get_optional_deckrec_masterdata_path_map(ctx)
    return paths + list(optional_paths.values())


async def get_deckrec_masterdata_path_map(
    ctx: SekaiHandlerContext,
    *,
    include_mysekai: bool,
    include_wl_limited_bonus: bool,
    include_optional: bool = False,
) -> dict[str, str]:
    """按共享规格返回文件名到来源路径的映射，供 preview builder 冻结快照。"""

    specs = get_deck_masterdata_specs(
        include_mysekai=include_mysekai,
        include_wl_limited_bonus=include_wl_limited_bonus,
    )
    paths = await asyncio.gather(*[
        getattr(ctx.md, spec.attribute).get_path()
        for spec in specs
    ])
    validate_resolved_paths(specs, paths)
    path_map = {
        spec.filename: path
        for spec, path in zip(specs, paths)
    }
    if include_optional:
        path_map.update(await get_optional_deckrec_masterdata_path_map(ctx))
    assert set(get_preview_expected_filenames()) <= set(path_map)
    return path_map


def calc_deckrec_masterdata_fingerprint(masterdata_paths: List[str]) -> str:
    """
    基于文件名、大小和修改时间生成同步指纹。
    MasterData 可能在版本号不变的情况下做单文件热修，因此不能只依赖版本号。
    """
    digest = md5()
    for path in masterdata_paths:
        stat = os.stat(path)
        digest.update(f"{os.path.basename(path)}:{stat.st_size}:{stat.st_mtime_ns}\n".encode('utf-8'))
    return digest.hexdigest()


def get_deckrec_masterdata_file_version(
    region: str,
    paths: List[str],
    fingerprint: str,
) -> str:
    """根据已就绪文件返回组卡版本标签。

    文件版本统一且已确认时返回该版本，否则返回 cache:<fingerprint>。
    调用方须先准备 paths，并传入这些文件对应的 fingerprint。
    """
    versions = {
        MasterDataManager.get(os.path.splitext(os.path.basename(path))[0]).file_version.get(region, DEFAULT_VERSION)
        for path in paths
    }
    if len(versions) == 1 and DEFAULT_VERSION not in versions:
        return versions.pop()
    return f"cache:{fingerprint}"


# ================================ Preview来源与正式切回核验 ================================ #

async def _validate_cn_event_rules_for_cutover(
    ctx: SekaiHandlerContext,
    event: dict,
) -> bool:
    """检查 CN 已出现的活动是否具备正式组卡所需的类型化闭包。"""

    event_id = event["id"]
    if event.get("eventType") not in {"marathon", "world_bloom"}:
        return False
    bonuses = await ctx.md.event_deck_bonuses.find_by(
        "eventId",
        event_id,
        mode="all",
    )
    if not bonuses:
        return False
    cards = await ctx.md.cards.get()
    card_ids = {
        card["id"]
        for card in cards
        if isinstance(card.get("id"), int)
    }
    unit_ids = {
        item["id"]
        for item in await ctx.md.game_character_units.get()
    }
    valid_attrs = {
        item["attr"]
        for item in cards
    }
    for bonus in bonuses:
        unit_id = bonus.get("gameCharacterUnitId")
        attr = bonus.get("cardAttr")
        rate = bonus.get("bonusRate")
        if unit_id is not None and unit_id not in unit_ids:
            return False
        if attr is not None and attr not in valid_attrs:
            return False
        if not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate < 0:
            return False

    # ================================ 活动卡闭包 ================================ #
    # 活动行和加成行可能先于卡牌/剧情分批落地；eventCards 为空不能被当成
    # “无需校验”，否则会在 CN 卡池尚未完整时永久切回正式服务。
    event_cards = await ctx.md.event_cards.find_by(
        "eventId",
        event_id,
        mode="all",
    ) or []
    if not event_cards:
        return False

    event_card_ids = [event_card.get("cardId") for event_card in event_cards]
    if any(not isinstance(card_id, int) for card_id in event_card_ids):
        return False

    episode_groups = await asyncio.gather(*[
        ctx.md.card_episodes.find_by("cardId", card_id, mode="all")
        for card_id in event_card_ids
    ])
    episode_card_ids = {
        card_id
        for card_id, episodes in zip(event_card_ids, episode_groups)
        if episodes
    }
    if not validate_event_card_closure(
        event_cards,
        cards,
        await ctx.md.skills.get(),
        episode_card_ids,
    ):
        return False

    if event["eventType"] == "world_bloom":
        chapters = [
            chapter
            for chapter in await ctx.md.world_blooms.get()
            if chapter.get("eventId") == event_id
        ]
        if not chapters:
            return False
        finale = is_world_bloom_finale(event_id, chapters)
        if finale:
            if len(chapters) != 1 or chapters[0].get('worldBloomChapterType') != 'finale':
                return False
            try:
                turn = get_world_bloom_finale_turn(
                    await ctx.md.events.get(), await ctx.md.world_blooms.get(), event_id,
                )
            except ValueError:
                return False
            if turn > MAX_SUPPORTED_FINALE_TURN:
                return False
            # 新终章不能只凭活动行切回，技能上限与对应轮次的牌子必须同时落地。
            honor_rows = await ctx.md.event_honor_bonuses.find_by('eventId', event_id, mode='all')
            skill_limits = await ctx.md.event_skill_score_up_limits.find_by('eventId', event_id, mode='all')
            fixture_limits = await ctx.md.event_mysekai_fixture_game_character_performance_bonus_limits.find_by(
                'eventId', event_id, mode='all',
            )
            # WL2 的旧终章没有技能上限行，继续保留内核已有的旧规则回退。
            valid_skill_limits = len(skill_limits) == 1 or (event_id == 180 and not skill_limits)
            if not honor_rows or not valid_skill_limits or len(fixture_limits) != 1:
                return False
            honor_ids = {honor['id'] for honor in await ctx.md.honors.get()}
            if any(row.get('honorId') not in honor_ids for row in honor_rows):
                return False
        character_ids = {
            character["id"]
            for character in await ctx.md.game_characters.get()
        }
        chapter_keys: set[tuple[int, int | None]] = set()
        for chapter in chapters:
            chapter_no = chapter.get("chapterNo")
            character_id = chapter.get("gameCharacterId")
            chapter_key = (chapter_no, character_id)
            if (
                not isinstance(chapter_no, int)
                or chapter_no <= 0
                or (not finale and character_id not in character_ids)
                or chapter_key in chapter_keys
            ):
                return False
            chapter_keys.add(chapter_key)

        # ================================ WL支援规则闭包 ================================ #
        # 原生探针只能证明“算得出来”；这里还要确认 WL3 使用的全局倍率表
        # 结构完整且每个嵌套倍率有效，避免旧表返回一个看似正常的有限数。
        support_bonus_rows, different_attr_rows = await asyncio.gather(
            ctx.md.world_bloom_support_deck_bonuses.get(),
            ctx.md.world_bloom_different_attribute_bonuses.get(),
        )
        if not validate_world_bloom_support_tables(
            support_bonus_rows,
            different_attr_rows,
        ):
            return False

        limited = [
            item
            for item in await (
                ctx.md.world_bloom_support_deck_unit_event_limited_bonuses.get()
            )
            if item.get("eventId") == event_id
        ]
        for item in limited:
            rate = item.get("bonusRate")
            if (
                item.get("cardId") not in card_ids
                or item.get("gameCharacterId") not in character_ids
                or not isinstance(rate, (int, float))
                or not math.isfinite(rate)
                or rate < 0
            ):
                return False
        exchange_summaries, event_items = await asyncio.gather(
            ctx.md.event_exchange_summaries.find_by(
                "eventId",
                event_id,
                mode="all",
            ),
            ctx.md.event_items.find_by(
                "eventId",
                event_id,
                mode="all",
            ),
        )
        if not exchange_summaries or not event_items:
            return False
    return True


async def _get_official_loaded_servers(
    expected_fingerprint: str,
) -> list[str]:
    """只返回 DB 与全部 worker 都确认当前 CN 指纹的正式节点。"""

    async def check(server: dict) -> Optional[str]:
        url = str(server["url"]).rstrip("/")
        try:
            async with get_client_session().get(
                url + "/data_status",
                params={"region": "cn"},
            ) as response:
                if response.status != 200:
                    return None
                status = await response.json()
            loaded = status.get("loaded_fingerprints")
            if (
                status.get("instance_role") != "official"
                or status.get("maintenance")
                or status.get("data_healthy") is not True
                or status.get("stored_fingerprint") != expected_fingerprint
                or not isinstance(loaded, dict)
                or not loaded
                or set(loaded.values()) != {expected_fingerprint}
            ):
                return None
            return url
        except Exception:
            return None

    unique_servers = {
        str(server["url"]).rstrip("/"): server
        for server in RECOMMEND_SERVERS_CFG.get()
        if int(server.get("weight", 0)) > 0
    }
    results = await asyncio.gather(*[
        check(server)
        for server in unique_servers.values()
    ])
    return sorted({url for url in results if url})


async def provide_preview_builder_source() -> dict:
    """准备 CN/JP 数据文件并返回 Builder 请求与正式切回候选。

    资源管理器负责下载、加载和转换 MasterData，相关文件处理在线程池执行。
    Builder 子进程负责冻结来源快照、内容哈希、规则合并、原生校验和打包。
    """

    cn_ctx = SekaiHandlerContext.from_region("cn")
    jp_ctx = SekaiHandlerContext.from_region("jp")
    cn_paths, jp_paths = await asyncio.gather(
        get_deckrec_masterdata_path_map(
            cn_ctx,
            include_mysekai=True,
            include_wl_limited_bonus=True,
            include_optional=True,
        ),
        get_deckrec_masterdata_path_map(
            jp_ctx,
            include_mysekai=True,
            include_wl_limited_bonus=True,
            include_optional=True,
        ),
    )
    # Preview 必须让 CN/JP 使用同一文件集合；单边缺失的可选文件直接忽略。
    shared_filenames = set(cn_paths) & set(jp_paths)
    cn_paths = {
        name: path for name, path in cn_paths.items()
        if name in shared_filenames
    }
    jp_paths = {
        name: path for name, path in jp_paths.items()
        if name in shared_filenames
    }
    current_cn_fingerprint = calc_deckrec_masterdata_fingerprint(
        list(cn_paths.values())
    )
    current_jp_fingerprint = calc_deckrec_masterdata_fingerprint(
        list(jp_paths.values())
    )
    # 正式组卡与预览共用文件版本规则，来源最新版本不能代替实际就绪内容。
    cn_version_text = get_deckrec_masterdata_file_version(
        "cn", list(cn_paths.values()), current_cn_fingerprint,
    )
    jp_version_text = get_deckrec_masterdata_file_version(
        "jp", list(jp_paths.values()), current_jp_fingerprint,
    )

    # 触发 WebJson 的同步刷新/磁盘缓存检查，确保 builder 拿到与时间戳一致的落盘文件。
    _, musicmetas_update_time, _ = await musicmetas_json.get_snapshot(wait_refresh=True)
    musicmetas_path = musicmetas_json.file_cache_path
    assert musicmetas_path and os.path.isfile(musicmetas_path)

    try:
        allowed_event_types = config.get(
            "deck.cn_jp_preview.allowed_event_types"
        )
    except Exception:
        allowed_event_types = ["marathon", "world_bloom"]
    try:
        event_allowlist = config.get("deck.cn_jp_preview.event_allowlist")
    except Exception:
        event_allowlist = []
    try:
        builder_owner = bool(config.get("deck.cn_jp_preview.builder_owner"))
    except Exception:
        builder_owner = True

    # cardSupplies 是预览校验策略输入，不加入原生组卡的 31 份同步文件。
    # 使用官方供给类型而不是写死 supply ID，避免不同版本的编号变化。
    jp_card_supplies = await jp_ctx.md.card_supplies.get()
    episode_optional_card_supply_ids = sorted({
        int(item["id"])
        for item in jp_card_supplies
        if isinstance(item.get("id"), int)
        and item.get("cardSupplyType") in EPISODE_OPTIONAL_CARD_SUPPLY_TYPES
    })

    output_root = "data/sekai/deckrec/rulesets/cn_jp_preview_v1"
    builder_request = {
        "cn_paths": cn_paths,
        "jp_paths": jp_paths,
        "output_root": output_root,
        "cn_masterdata_version": cn_version_text,
        "jp_masterdata_version": jp_version_text,
        "include_mysekai": True,
        "include_wl_limited_bonus": True,
        "musicmetas_path": musicmetas_path,
        "musicmetas_update_ts": int(musicmetas_update_time.timestamp()),
        "native_package_build_id": get_native_package_build_id(),
        "allowed_event_types": allowed_event_types,
        # 原生索引对未来活动表存在未公开的跨活动闭包约束。路由白名单只限制
        # 玩家入口，不能用来裁剪底层 MasterData；否则两场活动的稀疏规则集会冷加载失败。
        "event_allowlist": [],
        "route_event_allowlist": event_allowlist,
        "episode_optional_card_supply_ids": (
            episode_optional_card_supply_ids
        ),
        "run_canaries": True,
    }

    # 为满足正式规则的活动准备切回候选。
    builder_request["cn_source_fingerprint"] = current_cn_fingerprint
    builder_request["jp_source_fingerprint"] = current_jp_fingerprint
    acked_servers: list[str] | None = None
    activation_candidates: list[dict] = []
    for event_id in await preview_manager.tracked_event_ids():
        if await preview_manager.is_official_active(event_id):
            continue
        event = await cn_ctx.md.events.find_by_id(event_id)
        if not event:
            continue
        await preview_manager.mark_cn_detected(
            event_id,
            str(event.get("eventType", "")),
        )
        if not await _validate_cn_event_rules_for_cutover(
            cn_ctx,
            event,
        ):
            continue
        if acked_servers is None:
            acked_servers = await _get_official_loaded_servers(
                current_cn_fingerprint
            )
        if acked_servers:
            activation_candidates.append({
                "event_id": event_id,
                "event_type": event["eventType"],
                "cn_masterdata_version": cn_version_text,
                "cn_fingerprint": current_cn_fingerprint,
                "acked_servers": acked_servers,
            })

    # 原生探针在低优先级 builder 子进程中运行，玩家命令和主事件循环不加载 CN 大文件。
    builder_request["official_canary_candidates"] = activation_candidates
    builder_request["official_canary_fingerprint"] = current_cn_fingerprint
    refresh_fingerprint = md5(
        json.dumps(
            {
                "cn_source_fingerprint": current_cn_fingerprint,
                "jp_source_fingerprint": current_jp_fingerprint,
                "cn_masterdata_version": cn_version_text,
                "jp_masterdata_version": jp_version_text,
                "musicmetas_update_ts": builder_request[
                    "musicmetas_update_ts"
                ],
                "native_package_build_id": builder_request[
                    "native_package_build_id"
                ],
                "allowed_event_types": sorted(
                    str(value)
                    for value in allowed_event_types
                ),
                "route_event_allowlist": sorted(
                    int(value)
                    for value in event_allowlist
                ),
                "episode_optional_card_supply_ids": (
                    episode_optional_card_supply_ids
                ),
                "official_activation_candidates": activation_candidates,
                # 正式节点与 CN 数据都就绪后，原生 canary 若遇到瞬时失败，
                # 必须定期重试；同时用五分钟时间桶避免恢复成每 30 秒重建。
                "official_canary_retry_bucket": (
                    int(time.time() // PREVIEW_CUTOVER_RETRY_SECONDS)
                    if activation_candidates
                    else None
                ),
                "builder_owner": builder_owner,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "builder_request": builder_request,
        "official_activation_candidates": activation_candidates,
        "refresh_fingerprint": refresh_fingerprint,
    }


preview_manager.configure(provide_preview_builder_source)


@repeat_with_interval(DECKREC_DATA_UPDATE_INTERVAL_CFG, "组卡数据更新", logger)
async def deckrec_update_data():
    """按区服检查组卡节点数据，按需同步已就绪的 MasterData 和 MusicMeta。"""
    for region in ALL_SERVER_REGIONS:
        try:
            ctx = SekaiHandlerContext.from_region(region)

            masterdata_paths = await get_deckrec_masterdata_paths(ctx)
            masterdata_fingerprint = calc_deckrec_masterdata_fingerprint(masterdata_paths)
            current_masterdata_version = get_deckrec_masterdata_file_version(
                ctx.region, masterdata_paths, masterdata_fingerprint,
            )
            current_musicmetas, current_musicmetas_update_ts, _ = await musicmetas_json.get_snapshot(wait_refresh=True)
            logger.debug(
                f"组卡 {region} 当前 masterdata 版本: {current_masterdata_version} "
                f"指纹: {masterdata_fingerprint[:8]} "
                f"musicmetas 更新时间: {current_musicmetas_update_ts}"
            )

            async def construct_payload(with_masterdata: bool, with_musicmetas: bool) -> bytes:
                """构造携带文件版本和指纹的同步包，按参数附加数据文件。

                MasterData 文件在打包前后发生变化时抛出 RuntimeError，交由下轮重试。
                """
                payloads = []

                data = { 
                    'region': ctx.region,
                    'masterdata_version': str(current_masterdata_version),
                    'masterdata_fingerprint': masterdata_fingerprint,
                    'musicmetas_update_ts': int(current_musicmetas_update_ts.timestamp()),
                }
                add_payload_segment(payloads, dumps_json(data, indent=False).encode('utf-8'))

                if with_masterdata:
                    logger.info(f"为自动组卡加载 {ctx.region} masterdata")
                    if calc_deckrec_masterdata_fingerprint(masterdata_paths) != masterdata_fingerprint:
                        raise RuntimeError("MasterData 文件已更新，等待下一轮重新同步")
                    for path in masterdata_paths:
                        with open(path, 'rb') as f:
                            add_payload_segment(payloads, os.path.basename(path).encode('utf-8'))
                            add_payload_segment(payloads, f.read())
                    # 文件路径会被原子替换；打包期间发生更新时不能给混合内容贴旧指纹。
                    if calc_deckrec_masterdata_fingerprint(masterdata_paths) != masterdata_fingerprint:
                        raise RuntimeError("MasterData 文件在打包期间更新，等待下一轮重新同步")

                if with_musicmetas:
                    logger.info(f"为自动组卡加载 {ctx.region} musicmetas")
                    musicmetas = add_omakase_music(current_musicmetas)
                    add_payload_segment(payloads, b'musicmetas')
                    add_payload_segment(payloads, dumps_json(musicmetas, indent=False).encode('utf-8'))
                
                return build_multiparts_payload(payloads)

            async def req(url :str, with_masterdata: bool, with_musicmetas: bool):
                async with get_client_session().post(url + "/update_data", data=await construct_payload(with_masterdata, with_musicmetas)) as resp:
                    if not (with_masterdata or with_musicmetas) and resp.status == 426:
                        data = await resp.json()
                        missing_data = data.get('detail', {}).get('missing_data', [])
                        if not missing_data:
                            logger.warning(f"{region} 组卡数据需要更新但未指明具体内容")
                            return
                        logger.info(f"{region} 组卡数据需要更新: {missing_data}")
                        await req(
                            url,
                            with_masterdata = 'masterdata' in missing_data,
                            with_musicmetas = 'musicmetas' in missing_data,
                        )
                        logger.info(f"{region} 组卡数据更新完成")
                        return
                    elif resp.status != 200:
                        msg = f"更新 {url} 组卡数据失败 ({resp.status}): "
                        try:
                            err_data = await resp.json()
                            msg += err_data.get('detail', '')
                        except:
                            try:
                                msg += await resp.text()
                            except:
                                pass
                        raise Exception(msg)

            for server in RECOMMEND_SERVERS_CFG.get():
                await req(server['url'], False, False)

        except Exception as e:
            logger.warning(f"更新组卡数据失败 ({region}): {get_exc_desc(e)}")

    # Preview 初始化是去重后台任务，不等待 builder 或旁路节点，不阻塞正式同步周期。
    preview_manager.wake()
