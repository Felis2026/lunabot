from ...utils import *
from ..common import *
from ..handler import *
from ..asset import *
from ..draw import *
from ..gameapi import get_gameapi_config, request_gameapi
from .. import account_api as cloud_account_api
from ..oauth import (
    _default_suite_source_policy,
    _normalize_suite_source_mode,
    build_authorize_url,
    clear_oauth_runtime_cache,
    get_oauth_game_data,
)
from .avatar_frames import (
    CustomAvatarFrame, load_custom_avatar_catalog, resolve_custom_avatar_frame,
    split_custom_avatar_args, custom_avatar_selection_key, render_custom_avatar, render_custom_avatar_border,
)
from .honor import compose_full_honor_image
from .resbox import get_res_box_info, get_res_icon
from ...utils.safety import *
from ...imgtool import shrink_image
from PIL import ImageFilter, ImageOps
import tempfile


SEKAI_PROFILE_DIR = f"{SEKAI_DATA_DIR}/profile"
profile_db = get_file_db(f"{SEKAI_PROFILE_DIR}/db.json", logger)
bind_history_db = get_file_db(f"{SEKAI_PROFILE_DIR}/bind_history.json", logger)
player_frame_db = get_file_db(f"{SEKAI_PROFILE_DIR}/player_frame.json", logger)
custom_avatar_frame_db = get_file_db(f"{SEKAI_PROFILE_DIR}/custom_avatar_frames.json", logger)
CUSTOM_AVATAR_FRAME_DIR = f"{SEKAI_ASSET_DIR}/static_images/custom_player_frames"

DAILY_BIND_LIMITS = config.item('bind.daily_limits')
TOTAL_BIND_LIMITS = config.item('bind.total_limits')


@dataclass
class PlayerAvatarInfo:
    card_id: int
    cid: int
    unit: str
    img: Image.Image

DEFAULT_DATA_MODE = 'latest'
VALID_DATA_MODES = ['latest', 'default', 'local', 'haruki']
VALID_SUITE_SOURCE_MODES = ['default', 'oauth', 'public']


# ================================ 账号访问提示 ================================ #
SEKAI_QQ_UNAVAILABLE = '暂不为当前 QQ 账号提供 Sekai 服务。'
SEKAI_GAME_ACCOUNT_UNAVAILABLE = '暂不为当前游戏账号提供查询服务。'
SEKAI_UNSUPPORTED_AT_UID = '不支持直接通过@QQ指定查询对象'
SEKAI_UNSUPPORTED_RAW_UID = '不支持直接指定游戏ID查询，请先绑定后再使用'


def assert_self_bound_account_only(ctx: SekaiHandlerContext):
    """限制指令仅查询本人绑定账号，允许 u2 等序号切换自身多号。"""
    uid_arg = (ctx.uid_arg or '').strip()
    if not uid_arg or uid_arg.startswith('u'):
        return
    if uid_arg.startswith('@'):
        raise ReplyException(SEKAI_UNSUPPORTED_AT_UID)
    raise ReplyException(SEKAI_UNSUPPORTED_RAW_UID)


# ================================ Suite 来源策略 ================================ #
# Suite 来源模式分为三种：
# - default：自己查自己时先走 OAuth，失败再回退 Public-API
# - oauth：自己查自己时只走 OAuth
# - public：统一只走 Public-API
#
# 本地或 Cloud 的旧值可能仍为 latest/local/haruki，读取时统一归一化。
def get_user_suite_source_mode(ctx: SekaiHandlerContext, qid: int) -> str:
    """读取用户的 Suite 来源模式，并兼容旧 data_mode 值。

    启用 Cloud 时须先通过异步入口准备本次命令的账号状态，
    状态缺失或读取失败时抛出 ReplyException。
    """
    if state := _get_prepared_cloud_state(ctx, qid):
        pref = state.get("preferences", {})
        if isinstance(pref, dict):
            if pref.get("suite_source_mode") is not None:
                return _normalize_suite_source_mode(pref.get("suite_source_mode"))
            if pref.get("data_mode") is not None:
                return _normalize_suite_source_mode(pref.get("data_mode"))

    suite_source_modes = profile_db.get("suite_source_modes", {})
    raw_mode = suite_source_modes.get(ctx.region, {}).get(str(qid))
    if raw_mode is not None:
        return _normalize_suite_source_mode(raw_mode)

    legacy_data_modes = profile_db.get("data_modes", {})
    raw_mode = legacy_data_modes.get(ctx.region, {}).get(str(qid))
    if raw_mode is not None:
        return _normalize_suite_source_mode(raw_mode)

    return _default_suite_source_policy()


def can_use_oauth_suite(ctx: SekaiHandlerContext, qid: int, uid: str, suite_mode: str | None = None) -> bool:
    """
    只有“当前发起者查自己的 suite 远端数据”才允许先走 OAuth。

    关键约束：
    - `public` 模式下直接关闭 OAuth
    - `u2 / u3` 这类“查自己其他绑定”允许走 OAuth
    - `@别人`、直接输入游戏 UID、管理员代查都不允许走 OAuth
    """
    if (suite_mode or get_user_suite_source_mode(ctx, qid)) == 'public':
        return False

    requester_qid = str(ctx.user_id)
    if str(qid) != requester_qid:
        return False

    uid_arg = (ctx.uid_arg or '').strip()
    if uid_arg.startswith('@'):
        return False
    if uid_arg.isdigit():
        return False

    # 查询入口已完成绑定和黑名单检查，绘图提示只读取同一份账号快照。
    own_uids = set(_get_prepared_bindings(ctx, qid))
    return str(uid) in own_uids


def get_suite_source_display_name(source: str | None) -> str:
    """将 suite 的机器来源值映射成面向用户的展示名称。"""
    normalized = str(source or '').strip().lower()
    if normalized in {'haruki_oauth'}:
        return 'Haruki工具箱'
    if normalized in {'haruki_public', 'haruki', 'public', 'remote'}:
        return 'Haruki Public-API'
    return source or '?'


def normalize_suite_source_value(source: str | None, fallback: str) -> str:
    """统一 suite 的来源机器值，避免旧字段混进展示层。"""
    normalized = str(source or '').strip().lower()
    if normalized in {'haruki_oauth', 'oauth'}:
        return 'haruki_oauth'
    if normalized in {'haruki_public', 'haruki', 'public', 'remote'}:
        return 'haruki_public'
    return fallback


def get_suite_public_warning_text(ctx: SekaiHandlerContext, profile: dict | None) -> str:
    """只在 self-query 且最终落到 Public-API 时给出额外提醒。"""
    if not isinstance(profile, dict):
        return ""

    source = normalize_suite_source_value(profile.get('source'), 'haruki_public')
    if source != 'haruki_public':
        return ""

    requested_qid = str(profile.get('_requested_qid') or ctx.user_id)

    # Public-API / OAuth 兼容层有时只返回裁剪后的字段，`userGamedata.userId`
    # 可能并不稳定存在；但“是否属于自己查询”不能因此误判丢掉红字提醒。
    uid = (
        _get_nested_uid_from_suite_profile(profile)
        or str(profile.get('_requested_uid') or '').strip()
        or _get_requested_suite_uid_for_warning(ctx, requested_qid)
    )
    if uid and can_use_oauth_suite(ctx, requested_qid, str(uid)):
        return '推荐使用 OAuth 获取数据，请私聊 Bot 发送 /授权'
    return ""


def get_suite_expected_source_name(ctx: SekaiHandlerContext, qid: int, uid: str, suite_mode: str) -> str:
    """在请求失败时，根据当前策略推断状态页应展示的数据源名称。"""
    # `default` 模式下自己查自己时，本质上仍是“优先走 OAuth”。
    # 因此错误态不能再一刀切显示 Public-API，否则会出现：
    # - 实际已授权
    # - 但状态页标题还写着 Haruki Public-API
    # 这种明显互相打架的展示。
    if suite_mode != 'public' and can_use_oauth_suite(ctx, qid, uid):
        return 'Haruki工具箱'
    return 'Haruki Public-API'


# ================================ Suite 状态页授权摘要 ================================ #
def get_suite_oauth_status_text(
    ctx: SekaiHandlerContext,
    qid: int,
    uid: str,
    suite_mode: str,
    profile: dict | None,
    fetch_error: str = "",
) -> str:
    """根据账号授权状态和本次来源生成授权摘要，不适用当前查询时返回空字符串。

    启用 Cloud 时要求已准备本次账号状态，状态缺失或读取失败时抛出 ReplyException。
    """
    if not can_use_oauth_suite(ctx, qid, uid):
        return ""

    state = _get_prepared_cloud_state(ctx, qid)
    if not isinstance(state, dict):
        return ""

    if not bool(state.get("oauth_authorized", False)):
        return "授权状态: 未授权"

    # 单次取数失败不表示授权失效，续期能力以账号状态为准。
    if fetch_error and suite_mode != 'public':
        if not bool(state.get("oauth_has_refresh_token", False)):
            return "授权状态: 已授权（需重新授权）"
        return "授权状态: 已授权"

    source = normalize_suite_source_value(
        profile.get("source") if isinstance(profile, dict) else None,
        "",
    )
    if source == "haruki_public" and suite_mode != "public":
        return "授权状态: 已授权（暂时异常，当前使用公开接口）"

    if not bool(state.get("oauth_has_refresh_token", False)):
        return "授权状态: 已授权（需重新授权）"

    return "授权状态: 已授权（自动续期正常）"


def format_suite_missing_fields_error(
    ctx: SekaiHandlerContext,
    profile: dict | None,
    missing_keys: list[str] | set[str] | tuple[str, ...],
) -> str:
    """统一格式化 suite 缺字段错误，避免各模块各写一份。"""
    source = get_suite_source_display_name(profile.get('source', '?') if isinstance(profile, dict) else '?')
    upload_time_ms = to_unix_millis(profile.get('upload_time') if isinstance(profile, dict) else None)
    update_time = datetime.fromtimestamp(upload_time_ms / 1000).strftime('%m-%d %H:%M:%S') if upload_time_ms else "?"
    missing_text = ', '.join(missing_keys)
    return (f"你的{get_region_name(ctx.region)}Suite抓包数据中缺少必要的字段: {missing_text}"
            f" (数据来源: {source} 更新时间: {update_time})")


def _get_nested_uid_from_suite_profile(profile: dict | None) -> str | None:
    """从 suite 数据里尽量提取 userId，用于 self-query 判断。"""
    if not isinstance(profile, dict):
        return None

    for path in (
        ('userGamedata', 'userId'),
        ('user', 'userId'),
        ('userGamedata', 'id'),
    ):
        cur = profile
        for key in path:
            if not isinstance(cur, dict):
                cur = None
                break
            cur = cur.get(key)
        if cur is not None:
            return str(cur)
    return None


def _get_requested_suite_uid_for_warning(ctx: SekaiHandlerContext, qid: int | str | None = None) -> str | None:
    """
    在 payload 缺少 userId 时，回退到“这次查询实际指向的 UID”。

    这样即使 Public-API 只返回了极少数字段，self-query 的隐私提醒也不会静默消失。
    """
    try:
        requested_qid = qid if qid is not None else ctx.user_id
        bindings = _get_prepared_bindings(ctx, requested_qid)
        uid_arg = (ctx.uid_arg or '').strip()
        if qid is None and uid_arg.startswith('u'):
            uid = bindings[int(uid_arg[1:]) - 1]
        else:
            state = _get_prepared_cloud_state(ctx, requested_qid)
            if state is not None:
                uid = state.get('main_uid') or next(iter(bindings), None)
            else:
                local_main = profile_db.get('main_bind_list', {}).get(ctx.region, {})
                uid = local_main.get(str(requested_qid)) or next(iter(bindings), None)
    except Exception:
        return None
    return str(uid) if uid else None


def _get_suite_display_name_for_card(ctx: SekaiHandlerContext, detail_profile: dict) -> str:
    """
    获取 suite 简卡使用的昵称展示文本。

    OAuth suite 当前实测不一定返回 `userGamedata.name`，因此这里必须做本地兜底，
    否则头像卡片会因为单个展示字段缺失而整张图失败。
    """
    game_data = detail_profile.get('userGamedata', {})
    if isinstance(game_data, dict):
        name = str(game_data.get('name') or '').strip()
        if name:
            return name

        uid = game_data.get('userId')
        if uid:
            return f"玩家 {process_hide_uid(ctx, uid, keep=6)}"
    return "未获取到昵称"


def _get_avatar_deck_from_detailed_profile(
    ctx: SekaiHandlerContext,
    detail_profile: dict,
) -> tuple[int | str, dict]:
    """
    从详细 profile 里解析头像卡片应使用的 deck。

    兼容约束：
    - 旧公开接口：优先读取 `userGamedata.deck`
    - 当前 OAuth suite：可能没有该字段，只能退化为首个可用 deck
    """
    user_gamedata = detail_profile.get('userGamedata')
    user_decks = detail_profile.get('userDecks')
    if not isinstance(user_gamedata, dict) or not isinstance(user_decks, list):
        raise ReplyException(format_suite_missing_fields_error(ctx, detail_profile, ['userGamedata', 'userDecks']))

    deck_id = user_gamedata.get('deck')
    if deck_id not in (None, ''):
        deck = find_by(user_decks, 'deckId', deck_id)
        if isinstance(deck, dict):
            return deck_id, deck

    # OAuth suite 当前没有稳定返回“当前选中卡组”字段时，退化到首个可用 deck，
    # 至少保证头像、头衔等前置信息能画出来，而不是整条命令直接 KeyError。
    for deck in user_decks:
        if isinstance(deck, dict) and deck.get('deckId') not in (None, ''):
            return deck['deckId'], deck

    raise ReplyException(format_suite_missing_fields_error(ctx, detail_profile, ['userDecks']))


def _get_legacy_suite_request_mode(suite_mode: str) -> str:
    """
    兼容仍在使用旧双源后端的部署。

    旧后端并不认识 `oauth / public`，只能退化成：
    - default -> default
    - oauth/public -> haruki
    """
    if suite_mode == 'default':
        return 'default'
    return 'haruki'


# ================================ 云端账号同步 ================================ #
# 云端账号服务是可选增强能力。
# 未配置时使用本地账号；启用后的账号权限以 Cloud 成功响应或有效缓存为准。
ACCOUNT_PERMISSION_UNAVAILABLE = '暂时无法确认账号访问权限，请稍后再试。'


def is_cloud_account_enabled() -> bool:
    return cloud_account_api.is_account_cloud_enabled()


# ================================ 命令账号快照 ================================ #
# 网络读取在异步入口完成；绘图辅助只读本次结果，避免绘图中缓存过期再次请求 Cloud。
def _get_prepared_cloud_state(ctx: SekaiHandlerContext, qid: int | str) -> dict | None:
    """读取当前命令已准备的 Cloud 账号状态。

    Cloud 未启用或 qid 为 None 时返回 None，供调用方使用本地模式。
    启用 Cloud 后，状态缺失或读取失败时抛出 ReplyException。
    """
    if not is_cloud_account_enabled() or qid is None:
        return None
    key = (ctx.region, str(qid))
    if key not in ctx.account_states:
        raise ReplyException(ACCOUNT_PERMISSION_UNAVAILABLE)
    state = ctx.account_states[key][1]
    if not isinstance(state, dict):
        raise ReplyException(ACCOUNT_PERMISSION_UNAVAILABLE)
    return state


def _get_prepared_bindings(ctx: SekaiHandlerContext, qid: int | str) -> list[str]:
    """从已准备的账号状态读取绑定列表，Cloud 未启用时读取本地绑定。

    访问资格由异步查询入口检查，Cloud 状态缺失或读取失败时抛出 ReplyException。
    """
    state = _get_prepared_cloud_state(ctx, qid)
    if state is not None:
        return [str(uid) for uid in state.get('bindings', [])]
    bindings = profile_db.get('bind_list', {}).get(ctx.region, {}).get(str(qid), [])
    return [str(uid) for uid in to_list(bindings)]


async def get_user_suite_source_mode_async(ctx: SekaiHandlerContext, qid: int) -> str:
    """准备账号状态后读取来源模式，供命令入口使用。"""
    await _get_cloud_state(ctx, qid)
    return get_user_suite_source_mode(ctx, qid)


async def _get_cloud_state(ctx: SekaiHandlerContext, qid: int | str) -> dict | None:
    """读取账号状态并登记到本次命令，复用同一缓存失效代次的结果。

    Cloud 未启用或 qid 为 None 时返回 None。
    请求失败时保存失败标记并抛出 ReplyException，同代次的后续读取复用该失败。
    """
    if not is_cloud_account_enabled():
        return None
    if qid is None:
        return None
    key = (ctx.region, str(qid))
    generation = cloud_account_api._get_cache_generation()
    prepared = ctx.account_states.get(key)
    if prepared is not None and prepared[0] == generation:
        return _get_prepared_cloud_state(ctx, qid)
    try:
        state = await cloud_account_api.call_async(cloud_account_api.get_state, ctx.region, qid)
    except Exception as e:
        logger.warning(f"[sekai] failed to load cloud account state region={ctx.region} qid={qid}: {e}")
        # 本地旧数据未必包含云端隐藏设置，失败标记仅供本次命令复用，不能当作允许。
        ctx.account_states[key] = (generation, None)
        raise ReplyException(ACCOUNT_PERMISSION_UNAVAILABLE) from e
    ctx.account_states[key] = (generation, state)
    return state


async def _get_cloud_snapshot(region: str | None = None) -> dict | None:
    """读取管理快照，Cloud 未启用或读取失败时返回 None 供展示层回退。"""
    if not is_cloud_account_enabled():
        return None
    try:
        return await cloud_account_api.call_async(cloud_account_api.get_snapshot, region)
    except Exception as e:
        logger.warning(f"[sekai] failed to load cloud account snapshot region={region or '*'}: {e}")
        return None


# ================================ 快照兼容回退 ================================ #
# 优先读取云端快照，但也要兼容单实例部署下沿用的本地旧结构。
def _get_local_qid_blacklist() -> list[str]:
    return [str(qid) for qid in profile_db.get("qid_blacklist", [])]


async def _get_uid_blacklist_snapshot() -> dict[str, list[str]]:
    """按区服整理游戏 UID 黑名单，Cloud 快照不可用时返回 legacy 本地列表。"""
    if snapshot := await _get_cloud_snapshot():
        data = snapshot.get("uid_blacklist", {})
        result: dict[str, list[str]] = {}
        if isinstance(data, dict):
            for region, uids in data.items():
                if isinstance(uids, list):
                    normalized = sorted({str(uid) for uid in uids if str(uid).strip()})
                    if normalized:
                        result[str(region)] = normalized
        return result
    legacy = sorted({str(item) for item in profile_db.get("blacklist", []) if str(item).strip()})
    return {"legacy": legacy} if legacy else {}


async def _get_qid_blacklist_snapshot() -> list[str]:
    """返回去重排序的 QQ 黑名单，Cloud 快照不可用时读取本地列表。"""
    if snapshot := await _get_cloud_snapshot():
        data = snapshot.get("qid_blacklist", [])
        if isinstance(data, list):
            return sorted({str(qid) for qid in data if str(qid).strip()}, key=lambda x: int(x))
    return sorted({str(qid) for qid in _get_local_qid_blacklist() if str(qid).strip()}, key=lambda x: int(x))


async def get_uid_blacklist_snapshot() -> dict[str, list[str]]:
    return await _get_uid_blacklist_snapshot()


async def get_qid_blacklist_snapshot() -> list[str]:
    return await _get_qid_blacklist_snapshot()


def _format_blacklist_entry_meta(entry: dict | None) -> str:
    if not isinstance(entry, dict):
        return "原因: 无"
    reason = (entry.get("reason") or "").strip() or "无"
    operator = (entry.get("operator") or "").strip()
    created_at = (entry.get("created_at") or "").strip()
    parts = [f"原因: {reason}"]
    if operator:
        parts.append(f"操作者: {operator}")
    if created_at:
        try:
            created_at = datetime.fromisoformat(created_at).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass
        parts.append(f"时间: {created_at}")
    return " | ".join(parts)


async def _format_uid_blacklist_list_text() -> str:
    """生成管理员查看的游戏 UID 黑名单文本，包含可获取的原因和操作信息。"""
    uid_blacklist = await _get_uid_blacklist_snapshot()
    if not uid_blacklist:
        return "当前没有游戏ID黑名单"

    lines = ["当前游戏ID黑名单:"]
    for region in sorted(uid_blacklist.keys()):
        uids = uid_blacklist.get(region, [])
        if not uids:
            continue
        region_name = "未分区(本地兼容)" if region == "legacy" else get_region_name(region)
        lines.append(f"【{region_name}】{len(uids)} 个")
        for uid in uids:
            meta = "原因: 无"
            if region != "legacy" and is_cloud_account_enabled():
                try:
                    status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, "uid", uid, region=region)
                    meta = _format_blacklist_entry_meta(status.get("entry"))
                except Exception as e:
                    logger.warning(f"[sekai] failed to format cloud uid blacklist meta region={region} uid={uid}: {e}")
            lines.append(f"{uid} | {meta}")
    return "\n".join(lines)


async def _format_qid_blacklist_list_text() -> str:
    """生成管理员查看的 QQ 黑名单文本，包含可获取的原因和操作信息。"""
    qids = await _get_qid_blacklist_snapshot()
    if not qids:
        return "当前没有QQ黑名单"
    lines = [f"当前QQ黑名单: {len(qids)} 个"]
    for qid in qids:
        meta = "原因: 无"
        if is_cloud_account_enabled():
            try:
                status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, "qid", qid)
                meta = _format_blacklist_entry_meta(status.get("entry"))
            except Exception as e:
                logger.warning(f"[sekai] failed to format cloud qid blacklist meta qid={qid}: {e}")
        lines.append(f"{qid} | {meta}")
    return "\n".join(lines)


def _resolve_uid_blacklist_region(uid: str, region: str | None = None) -> str | None:
    if region:
        return region
    hit_regions = []
    for r in ALL_SERVER_REGIONS:
        try:
            if validate_uid(SekaiHandlerContext.from_region(r), uid):
                hit_regions.append(r)
        except Exception:
            continue
    if len(hit_regions) == 1:
        return hit_regions[0]
    return None


async def _get_bind_list_snapshot(region: str | None = None) -> dict:
    """返回按区服组织的绑定快照，Cloud 快照不可用时读取本地绑定。"""
    if snapshot := await _get_cloud_snapshot(region):
        return snapshot.get("bind_list", {})
    bind_list = profile_db.get("bind_list", {})
    if region:
        return {region: bind_list.get(region, {})}
    return bind_list


async def get_bind_list_snapshot(region: str | None = None) -> dict:
    return await _get_bind_list_snapshot(region)


@cloud_account_api.serialize_writes
async def add_uid_blacklist_entry(region: str, uid: str, reason: str = '', operator: str | None = None) -> bool:
    """校验区服和 UID 后加入黑名单，已存在时返回 False，写入失败时抛出异常。"""
    region = str(region).lower().strip()
    uid = str(uid).strip()
    assert region in ALL_SERVER_REGIONS, f'未知区服: {region}'
    assert validate_uid(SekaiHandlerContext.from_region(region), uid), f'无效的{region.upper()}游戏ID: {uid}'
    if is_cloud_account_enabled():
        status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, 'uid', uid, region=region)
        if status.get('active'):
            return False
        await cloud_account_api.call_async(cloud_account_api.add_blacklist, 'uid', uid, region=region, reason=reason or None, operator=operator)
        return True
    blacklist = [str(item) for item in profile_db.get('blacklist', [])]
    if uid in blacklist:
        return False
    blacklist.append(uid)
    profile_db.set('blacklist', blacklist)
    return True


@cloud_account_api.serialize_writes
async def remove_uid_blacklist_entry(region: str, uid: str, operator: str | None = None) -> bool:
    """移除指定区服的游戏 UID 黑名单，返回是否移除，Cloud 请求失败时抛出异常。"""
    region = str(region).lower().strip()
    uid = str(uid).strip()
    assert region in ALL_SERVER_REGIONS, f'未知区服: {region}'
    if is_cloud_account_enabled():
        status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, 'uid', uid, region=region)
        if not status.get('active'):
            return False
        removed = await cloud_account_api.call_async(cloud_account_api.remove_blacklist, 'uid', uid, region=region, operator=operator)
        return removed is not None
    blacklist = [str(item) for item in profile_db.get('blacklist', [])]
    if uid not in blacklist:
        return False
    blacklist.remove(uid)
    profile_db.set('blacklist', blacklist)
    return True


@cloud_account_api.serialize_writes
async def add_qid_blacklist_entry(qid: str | int, reason: str = '', operator: str | None = None) -> bool:
    """校验 QQ 后加入黑名单，已存在时返回 False，写入失败时抛出异常。"""
    qid = str(qid).strip()
    assert qid.isdigit(), f'无效的QQ号: {qid}'
    if is_cloud_account_enabled():
        status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, 'qid', qid)
        if status.get('active'):
            return False
        await cloud_account_api.call_async(cloud_account_api.add_blacklist, 'qid', qid, reason=reason or None, operator=operator)
        return True
    blacklist = _get_local_qid_blacklist()
    if qid in blacklist:
        return False
    blacklist.append(qid)
    profile_db.set('qid_blacklist', blacklist)
    return True


@cloud_account_api.serialize_writes
async def remove_qid_blacklist_entry(qid: str | int, operator: str | None = None) -> bool:
    """移除 QQ 黑名单，返回是否移除，Cloud 请求失败时抛出异常。"""
    qid = str(qid).strip()
    assert qid.isdigit(), f'无效的QQ号: {qid}'
    if is_cloud_account_enabled():
        status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, 'qid', qid)
        if not status.get('active'):
            return False
        removed = await cloud_account_api.call_async(cloud_account_api.remove_blacklist, 'qid', qid, operator=operator)
        return removed is not None
    blacklist = _get_local_qid_blacklist()
    if qid not in blacklist:
        return False
    blacklist.remove(qid)
    profile_db.set('qid_blacklist', blacklist)
    return True


def _parse_uid_blacklist_args(args: str) -> tuple[str, str, str]:
    parts = args.strip().split(maxsplit=2)
    assert_and_reply(parts, "请提供要操作的游戏ID")

    explicit_region = None
    uid = ""
    reason = ""

    if parts[0].lower() in ALL_SERVER_REGIONS:
        explicit_region = parts[0].lower()
        assert_and_reply(len(parts) >= 2, "请在区服后提供游戏ID")
        uid = parts[1].strip()
        reason = parts[2].strip() if len(parts) >= 3 else ""
    else:
        uid = parts[0].strip()
        reason = parts[1].strip() if len(parts) >= 2 else ""

    target_region = _resolve_uid_blacklist_region(uid, explicit_region)
    assert_and_reply(
        target_region is not None,
        f"无法自动判断游戏ID {uid} 的区服，请使用“/pjsk blacklist add cn {uid} 原因”或“/pjsk blacklist add jp {uid} 原因”",
    )
    assert_and_reply(
        validate_uid(SekaiHandlerContext.from_region(target_region), uid),
        f"无效的{target_region.upper()}游戏ID: {uid}",
    )
    return target_region, uid, reason


def _parse_qid_blacklist_args(args: str) -> tuple[str, str]:
    parts = args.strip().split(maxsplit=1)
    assert_and_reply(parts, "请提供要操作的QQ号")
    qid = parts[0].strip()
    assert_and_reply(qid.isdigit(), f"无效的QQ号: {qid}")
    reason = parts[1].strip() if len(parts) >= 2 else ""
    return qid, reason


@dataclass
class VerifyCode:
    region: str
    qid: int
    uid: int
    expire_time: datetime
    verify_code: str

VERIFY_CODE_EXPIRE_TIME = timedelta(minutes=30)
_region_qid_verify_codes: Dict[str, Dict[str, VerifyCode]] = {}
verify_rate_limit = RateLimit(file_db, logger, 10, 'd', rate_limit_name='pjsk验证')


@dataclass
class ProfileBgSettings:
    image: Image.Image
    blur: int = None
    alpha: int = None
    vertical: bool = False
    legacy: bool = False

PROFILE_BG_IMAGE_PATH = f"{SEKAI_PROFILE_DIR}/profile_bg/" + "{region}/{uid}.jpg"
profile_bg_settings_db = get_file_db(f"{SEKAI_PROFILE_DIR}/profile_bg_settings.json", logger)
profile_bg_upload_rate_limit = RateLimit(file_db, logger, 10, 'd', rate_limit_name='个人信息背景上传')

PROFILE_LEGACY_KEYWORDS = ('legacy', '旧版', '旧横屏',)
PROFILE_HORIZONTAL_KEYWORDS = ('新版', '横屏', '横向', '横版',)
PROFILE_VERTICAL_KEYWORDS = ('竖屏', '竖向', '竖版', '纵向',)


def _parse_profile_layout_args(args: str) -> tuple[Optional[bool], Optional[bool], str]:
    """解析个人信息版式关键词，返回 (vertical, legacy, 剩余参数)。

    先匹配旧版关键词，避免「旧横屏」「旧横版」被横屏关键词提前截走。
    """
    vertical: Optional[bool] = None
    legacy: Optional[bool] = None
    lower = args.lower()

    for keyword in PROFILE_LEGACY_KEYWORDS:
        idx = lower.find(keyword)
        if idx != -1:
            vertical = False
            legacy = True
            args = (args[:idx] + args[idx + len(keyword):]).strip()
            return vertical, legacy, args

    for keyword in PROFILE_VERTICAL_KEYWORDS:
        idx = lower.find(keyword)
        if idx != -1:
            vertical = True
            legacy = False
            args = (args[:idx] + args[idx + len(keyword):]).strip()
            return vertical, legacy, args

    for keyword in PROFILE_HORIZONTAL_KEYWORDS:
        idx = lower.find(keyword)
        if idx != -1:
            vertical = False
            legacy = False
            args = (args[:idx] + args[idx + len(keyword):]).strip()
            return vertical, legacy, args

    return vertical, legacy, args


def _format_profile_layout_name(vertical: bool, legacy: bool) -> str:
    """将版式标记转为可读中文名称。"""
    if vertical:
        return '竖屏'
    if legacy:
        return '旧版横屏'
    return '新版横屏'


# ======================= 卡牌逻辑（防止循环依赖） ======================= #

CARD_ICON_CACHE_RES = 128 * 128

# 判断卡牌是否有after_training模式
def has_after_training(card):
    return card['cardRarityType'] in ["rarity_3", "rarity_4"]

# 判断卡牌是否只有after_training模式
def only_has_after_training(card):
    return card.get('initialSpecialTrainingStatus') == 'done'

# 获取角色卡牌缩略图
async def get_card_thumbnail(ctx: SekaiHandlerContext, cid: int, after_training: bool, high_res: bool=False):
    image_type = "after_training" if after_training else "normal"
    card = await ctx.md.cards.find_by_id(cid)
    assert_and_reply(card, f"找不到ID为{cid}的卡牌")
    img_cache_kwargs = {}
    if not high_res:
        img_cache_kwargs = {'use_img_cache': True, 'img_cache_max_res': CARD_ICON_CACHE_RES }
    return await ctx.rip.img(f"thumbnail/chara_rip/{card['assetbundleName']}_{image_type}.png", **img_cache_kwargs)

_card_thumbnail_tasks = {}
_card_thumbnail_limit = asyncio.Semaphore(4)


async def get_card_full_thumbnail(
    ctx: SekaiHandlerContext, card_or_card_id: Dict, after_training: bool = None,
    pcard: Dict = None, custom_text: str = None, high_res: bool = False,
):
    """返回独立的卡牌缩略图；公共图共享准备，玩家状态图独立合成。"""
    async def build():
        async with resource_prepare_scope():
            return await _build_card_full_thumbnail(ctx, card_or_card_id, after_training,
                                                    pcard, custom_text, high_res)

    if pcard:
        return await build()
    if isinstance(card_or_card_id, int):
        identifier = card_or_card_id
        card_or_card_id = await ctx.md.cards.find_by_id(identifier)
        assert_and_reply(card_or_card_id, f'找不到ID为{identifier}的卡牌')
    card_id = card_or_card_id['id']
    trained = only_has_after_training(card_or_card_id) or bool(after_training and has_after_training(card_or_card_id))
    key = (ctx.region, card_id, trained, high_res)
    task = _card_thumbnail_tasks.get(key)
    if task is None:
        task = asyncio.create_task(build())
        _card_thumbnail_tasks[key] = task

        def finish(completed):
            if _card_thumbnail_tasks.get(key) is completed:
                _card_thumbnail_tasks.pop(key, None)
            if not completed.cancelled():
                completed.exception()

        task.add_done_callback(finish)
    return (await asyncio.shield(task)).copy()


async def _build_card_full_thumbnail(
    ctx: SekaiHandlerContext, 
    card_or_card_id: Dict, 
    after_training: bool=None, 
    pcard: Dict=None, 
    custom_text: str=None,
    high_res: bool=False,
):
    """按卡框和星级规则合成缩略图，成功的公共图片原子保存。"""
    if isinstance(card_or_card_id, int):
        card = await ctx.md.cards.find_by_id(card_or_card_id)
        assert_and_reply(card, f"找不到ID为{card_or_card_id}的卡牌")
    else:
        card = card_or_card_id
    cid = card['id']

    if not pcard:
        # 初始即完成特训的卡牌没有 normal 素材，所有公共卡面统一使用特训图。
        if only_has_after_training(card):
            after_training = True
        else:
            after_training = after_training and has_after_training(card)
        rare_image_type = "after_training" if after_training else "normal"
    else:
        after_training = pcard['defaultImage'] == "special_training"
        rare_image_type = "after_training" if pcard['specialTrainingStatus'] == "done" else "normal"

    # 如果没有指定pcard则尝试使用缓存
    if not pcard:
        image_type = "after_training" if after_training else "normal"
        cache_path = f"{SEKAI_ASSET_DIR}/card_full_thumbnail/{ctx.region}/{cid}_{image_type}.png"
        try: return await run_in_pool_until_complete(open_image, cache_path)
        except Exception: pass

    img = await get_card_thumbnail(ctx, cid, after_training, high_res=high_res)
    ok_to_cache = (img != UNKNOWN_IMG)
    def draw(img: Image.Image, card):
        img = img.resize((128, 128), Image.BICUBIC)
        attr = card['attr']
        rare = card['cardRarityType']
        frame_img = ctx.static_imgs.get(f"card/frame_{rare}.png")
        attr_img = ctx.static_imgs.get(f"card/attr_{attr}.png")
        if rare == "rarity_birthday":
            rare_img = ctx.static_imgs.get(f"card/rare_birthday.png")
            rare_num = 1
        else:
            rare_img = ctx.static_imgs.get(f"card/rare_star_{rare_image_type}.png") 
            rare_num = int(rare.split("_")[1])

        img_w, img_h = img.size

        # 如果是profile卡片则绘制等级/加成
        if pcard:
            if custom_text is not None:
                draw = ImageDraw.Draw(img)
                draw.rectangle((0, img_h - 24, img_w, img_h), fill=(70, 70, 100, 255))
                draw.text((6, img_h - 31), custom_text, font=get_font(DEFAULT_BOLD_FONT, 20), fill=WHITE)
            else:
                level = pcard['level']
                draw = ImageDraw.Draw(img)
                draw.rectangle((0, img_h - 24, img_w, img_h), fill=(70, 70, 100, 255))
                draw.text((6, img_h - 31), f"Lv.{level}", font=get_font(DEFAULT_BOLD_FONT, 20), fill=WHITE)
            
        # 绘制边框
        frame_img = frame_img.resize((img_w, img_h))
        img.paste(frame_img, (0, 0), frame_img)
        # 绘制特训等级
        if pcard:
            rank = pcard['masterRank']
            if rank:
                rank_img = ctx.static_imgs.get(f"card/train_rank_{rank}.png")
                rank_img = rank_img.resize((int(img_w * 0.35), int(img_h * 0.35)))
                rank_img_w, rank_img_h = rank_img.size
                img.paste(rank_img, (img_w - rank_img_w, img_h - rank_img_h), rank_img)
        # 左上角绘制属性
        attr_img = attr_img.resize((int(img_w * 0.22), int(img_h * 0.25)))
        img.paste(attr_img, (1, 0), attr_img)
        # 左下角绘制稀有度
        hoffset, voffset = 6, 6 if not pcard else 24
        scale = 0.17 if not pcard else 0.15
        rare_img = rare_img.resize((int(img_w * scale), int(img_h * scale)))
        rare_w, rare_h = rare_img.size
        for i in range(rare_num):
            img.paste(rare_img, (hoffset + rare_w * i, img_h - rare_h - voffset), rare_img)
        mask = Image.new('L', (img_w, img_h), 0)
        draw = ImageDraw.Draw(mask)
        draw.rounded_rectangle((0, 0, img_w, img_h), radius=10, fill=255)
        img.putalpha(mask)
        return img
    
    # 下载期间释放合成额度，缺图请求不会阻塞其他卡牌的本地缓存读取。
    async with _card_thumbnail_limit:
        img = await run_in_pool_until_complete(draw, img, card)

    if not pcard and ok_to_cache:
        def save():
            create_parent_folder(cache_path)
            descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(cache_path), suffix='.tmp')
            os.close(descriptor)
            try:
                img.save(temporary, format='PNG')
                os.replace(temporary, cache_path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        await run_in_pool_until_complete(save)

    return img

# 获取卡牌所属团名（return_support控制VS是否返回对应的所属团）
async def get_unit_by_card_id(ctx: SekaiHandlerContext, card_id: int, return_support: bool = True) -> str:
    card = await ctx.md.cards.find_by_id(card_id)
    if not card: raise Exception(f"卡牌ID={card_id}不存在")
    chara_unit = get_unit_by_chara_id(card['characterId'])
    if not return_support or chara_unit != 'piapro':
        return chara_unit
    return card['supportUnit'] if card['supportUnit'] != "none" else "piapro"


# ======================= 帐号相关 ======================= #

# 为兼容原本数据格式，用户绑定数据可能是字符串或字符串列表
def to_list(s: list | Any) -> list:
    if isinstance(s, list):
        return s
    return [s]

# 验证uid
def validate_uid(ctx: SekaiHandlerContext, uid: str) -> bool:
    uid = str(uid)
    if not (13 <= len(uid) <= 20) or not uid.isdigit():
        return False
    reg_time = get_register_time(ctx.region, uid)
    if not reg_time or not (datetime.strptime("2020-09-01", "%Y-%m-%d") <= reg_time <= datetime.now()):
        return False
    return True

async def get_player_bind_count(ctx: SekaiHandlerContext, qid: int) -> int:
    """返回指定 QQ 在当前区服绑定的账号数量。"""
    state = await _get_cloud_state(ctx, qid)
    if state is not None:
        return len(state.get("bindings", []))
    bind_list: Dict[str, str | list[str]] = profile_db.get("bind_list", {}).get(ctx.region, {})
    uids = to_list(bind_list.get(str(qid), []))
    return len(uids)

async def get_player_bind_id(
    ctx: SekaiHandlerContext,
    qid: int = None,
    check_bind=True,
    index: int | None=None,
    check_blacklist: bool = True,
) -> str:
    """选择游戏账号并检查访问资格，权限无法确认时抛出 ReplyException。

    指定 qid 时读取该 QQ 的绑定，index 从零开始，省略时选择主账号。
    qid 省略时解析 ctx.uid_arg，支持 uN，以及仅供 SUPERUSER 使用的 @QQ 和直接 UID。
    无账号参数时读取发起者绑定，仍可通过 index 选择。

    check_bind=False 允许未绑定时返回 None。check_blacklist=False 仅跳过游戏 UID
    黑名单检查，QQ 检查仍然执行。SUPERUSER 豁免两类黑名单检查。
    """
    is_super = check_superuser(ctx.event) if ctx.event else False

    # 默认和序号查询共用 QQ 检查入口，指定 qid 时同时检查发起者和目标。
    if not is_super:
        checked_qids = set()
        for account_qid in (ctx.user_id, qid):
            if account_qid is None:
                continue
            normalized_qid = str(account_qid)
            if normalized_qid in checked_qids:
                continue
            checked_qids.add(normalized_qid)
            assert_and_reply(not await check_qid_in_blacklist(normalized_qid), SEKAI_QQ_UNAVAILABLE)

    await _get_cloud_state(ctx, ctx.user_id)
    region_name = get_region_name(ctx.region)
    
    bind_list: Dict[str, str | list[str]] = profile_db.get("bind_list", {}).get(ctx.region, {})
    main_bind_list: Dict[str, str] = profile_db.get("main_bind_list", {}).get(ctx.region, {})
    state_qid = str(qid) if qid is not None else str(ctx.user_id)
    uid_arg = (ctx.uid_arg or "").strip()
    # 默认和 uN 查询使用对应 QQ 的 Cloud 绑定，@代查由递归调用读取目标状态。
    # 直接指定 UID 交给后续分支校验，避免将代查目标当作发起者绑定。
    should_load_cloud_state = qid is not None or not uid_arg or uid_arg.startswith("u")
    cloud_state = await _get_cloud_state(ctx, state_qid) if should_load_cloud_state else None

    def get_uid_by_index(qid: str, index: int) -> str | None:
        """按零起始序号读取绑定，空列表返回 None，序号越界时抛出 ReplyException。"""
        if cloud_state is not None and qid == state_qid:
            uids = [str(item) for item in cloud_state.get("bindings", [])]
        else:
            uids = bind_list.get(qid, [])
        if not uids:
            return None
        uids = to_list(uids)
        assert_and_reply(0 <= index < len(uids), f"指定的账号序号大于已绑定的{region_name}账号数量({len(uids)})")
        return uids[index]

    # 指定qid/没有ctx.uid_arg的情况则直接获取qid绑定的账号
    if qid is not None or not uid_arg:
        qid = str(qid) if qid is not None else str(ctx.user_id)
        if index is None:
            # Cloud 成功返回的空绑定同样有效；旧本地主账号只供未启用 Cloud 的部署使用。
            if cloud_state is not None:
                uid = cloud_state.get("main_uid") or get_uid_by_index(qid, 0)
            else:
                uid = main_bind_list.get(qid, None) or get_uid_by_index(qid, 0)
        else:
            uid = get_uid_by_index(qid, index)
    # 从ctx.uid_arg中获取
    else:
        if uid_arg.startswith('u'):
            index = int(uid_arg[1:]) - 1
            uid = get_uid_by_index(str(ctx.user_id), index)
        elif uid_arg.startswith('@'):
            assert_and_reply(is_super, SEKAI_UNSUPPORTED_AT_UID)
            at_qid = int(uid_arg[1:])
            uid = await get_player_bind_id(ctx, at_qid, check_bind)
        else:
            assert_and_reply(is_super, SEKAI_UNSUPPORTED_RAW_UID)
            uid = uid_arg
            if not validate_uid(ctx, uid):
                raise ReplyException(f"指定的游戏ID {uid} 不是有效的{region_name}游戏ID")

    if check_bind and uid is None:
        region = "" if ctx.region == "jp" else ctx.region
        raise ReplyException(f"请使用\"/{region}绑定 你的游戏ID\"绑定账号")
    # 仅对已选出的 UID 查询游戏黑名单，允许未绑定时直接返回 None。
    if check_blacklist and not is_super and uid is not None:
        assert_and_reply(not await check_uid_in_blacklist(uid, ctx.region), SEKAI_GAME_ACCOUNT_UNAVAILABLE)
    return uid

async def get_player_bind_id_index(ctx: SekaiHandlerContext, qid: str, uid: str) -> int | None:
    """返回游戏 UID 在用户绑定列表中的零起始索引，未找到时返回 None。"""
    state = await _get_cloud_state(ctx, qid)
    if state is not None:
        try:
            return [str(item) for item in state.get("bindings", [])].index(str(uid))
        except ValueError:
            return None
    bind_list: Dict[str, str | list[str]] = profile_db.get("bind_list", {}).get(ctx.region, {})
    uids = to_list(bind_list.get(str(qid), []))
    try:
        return uids.index(str(uid))
    except ValueError:
        return None

@cloud_account_api.serialize_writes
async def add_player_bind_id(ctx: SekaiHandlerContext, qid: str, uid: str, set_main: bool) -> str:
    """绑定已校验合法的游戏 UID，并返回主账号设置等附加提示。

    达到绑定数量上限时先解除最早绑定的账号，set_main 控制是否同时设为主账号。
    Cloud 多步写入失败时抛出 ReplyException，之前已完成的请求保持生效。
    """
    all_bind_list: Dict[str, str | list[str]] = profile_db.get("bind_list", {})
    all_main_bind_list: Dict[str, str] = profile_db.get("main_bind_list", {})
    qid = str(qid)
    region = ctx.region
    region_name = get_region_name(region)
    additional_info = ""

    if is_cloud_account_enabled():
        state = await _get_cloud_state(ctx, qid) or {
            "bindings": [],
            "main_uid": None,
        }
        uids = [str(item) for item in state.get("bindings", [])]
        if uid not in uids:
            total_bind_limit = TOTAL_BIND_LIMITS.get().get(ctx.region, 1e9)
            while len(uids) >= total_bind_limit:
                removed_uid = uids.pop(0)
                try:
                    await cloud_account_api.call_async(cloud_account_api.remove_binding, region, qid, removed_uid, operator=str(ctx.user_id))
                except Exception as e:
                    raise ReplyException(f"云端解绑旧账号失败: {e}")
                additional_info += f"你绑定的{region_name}账号数量已达上限({total_bind_limit})，已自动解绑最早绑定的账号\n"
            try:
                state = await cloud_account_api.call_async(cloud_account_api.add_binding, region, qid, uid, set_main=set_main, operator=str(ctx.user_id))
            except Exception as e:
                raise ReplyException(f"云端绑定失败: {e}")
            uids = [str(item) for item in state.get("bindings", [])]
        elif set_main:
            try:
                state = await cloud_account_api.call_async(cloud_account_api.set_main_binding, region, qid, uid, operator=str(ctx.user_id))
            except Exception as e:
                raise ReplyException(f"云端设置主绑定失败: {e}")
            uids = [str(item) for item in state.get("bindings", [])]
        if set_main and uid in uids:
            uid_index = uids.index(uid) + 1
            additional_info += f"已将该账号u{uid_index}设为你的{region_name}主账号\n"
        return additional_info.strip()

    if region not in all_bind_list:
        all_bind_list[region] = {}
    if region not in all_main_bind_list:
        all_main_bind_list[region] = {}

    uids = to_list(all_bind_list[region].get(qid, []))
    if uid not in uids:
        total_bind_limit = TOTAL_BIND_LIMITS.get().get(ctx.region, 1e9)
        if len(uids) >= total_bind_limit:
            while len(uids) >= total_bind_limit:
                uids.pop(0)
            additional_info += f"你绑定的{region_name}账号数量已达上限({total_bind_limit})，已自动解绑最早绑定的账号\n"
        uids.append(uid)
        
        all_bind_list[region][qid] = uids
        profile_db.set("bind_list", all_bind_list)
        logger.info(f"为 {qid} 绑定 {region_name}账号: {uid}")
    else:
        logger.info(f"为 {qid} 绑定 {region_name}账号: {uid} 已存在，跳过绑定")

    if set_main:
        all_main_bind_list[region][qid] = uid
        profile_db.set("main_bind_list", all_main_bind_list)
        uid_index = uids.index(uid) + 1
        additional_info += f"已将该账号u{uid_index}设为你的{region_name}主账号\n"
        logger.info(f"为 {qid} 设定 {region_name}主账号: {uid}")

    return additional_info.strip()

@cloud_account_api.serialize_writes
async def remove_player_bind_id(ctx: SekaiHandlerContext, qid: str, index: int | None) -> str:
    """按零起始索引解除绑定并返回提示，index 为 None 时解除主账号。"""
    await _get_cloud_state(ctx, ctx.user_id)
    all_bind_list: Dict[str, str | list[str]] = profile_db.get("bind_list", {})
    all_main_bind_list: Dict[str, str] = profile_db.get("main_bind_list", {})
    qid = str(qid)
    region = ctx.region
    region_name = get_region_name(region)
    ret_info = ""

    if is_cloud_account_enabled():
        state = await _get_cloud_state(ctx, qid) or {
            "bindings": [],
            "main_uid": None,
        }
        uids = [str(item) for item in state.get("bindings", [])]
        assert_and_reply(uids, f"你还没有绑定任何{region_name}账号")
        assert_and_reply(index is None or index < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")
        if index is not None:
            assert_and_reply(0 <= index < len(uids), f"指定的账号序号大于已绑定的{region_name}账号数量({len(uids)})")
            removed_uid = uids[index]
        else:
            removed_uid = state.get("main_uid") or uids[0]
        try:
            next_state = await cloud_account_api.call_async(cloud_account_api.remove_binding, region, qid, removed_uid, operator=str(ctx.user_id))
        except Exception as e:
            raise ReplyException(f"云端解绑失败: {e}")
        next_uids = [str(item) for item in next_state.get("bindings", [])]
        ret_info += f"已解除绑定你的{region_name}账号{process_hide_uid(ctx, removed_uid, keep=6)}\n"
        if next_uids and next_state.get("main_uid") and next_state.get("main_uid") != removed_uid:
            ret_info += f"已将你的{region_name}主账号切换为当前第一个账号({process_hide_uid(ctx, next_state.get("main_uid"), keep=6)})\n"
        elif not next_uids:
            ret_info += f"你目前没有绑定任何{region_name}账号，主账号已清除\n"
        return ret_info.strip()


    if region not in all_bind_list:
        all_bind_list[region] = {}
    if region not in all_main_bind_list:
        all_main_bind_list[region] = {}

    uids = to_list(all_bind_list[region].get(qid, []))
    assert_and_reply(uids, f"你还没有绑定任何{region_name}账号")
    assert_and_reply(index < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")

    if index is not None:
        assert_and_reply(0 <= index < len(uids), f"指定的账号序号大于已绑定的{region_name}账号数量({len(uids)})")
        removed_uid = uids.pop(index)
    else:
        main_bind_uid = await get_player_bind_id(ctx, qid)
        uids.remove(main_bind_uid)
        removed_uid = main_bind_uid

    all_bind_list[region][qid] = uids
    profile_db.set("bind_list", all_bind_list)
    logger.info(f"为 {qid} 解除绑定 {region_name}账号: {removed_uid}")

    ret_info += f"已解除绑定你的{region_name}账号{process_hide_uid(ctx, removed_uid, keep=6)}\n"

    if all_main_bind_list[region].get(qid, None) == removed_uid:
        if uids:
            all_main_bind_list[region][qid] = uids[0]
            ret_info += f"已将你的{region_name}主账号切换为当前第一个账号({process_hide_uid(ctx, uids[0], keep=6)})\n"
            logger.info(f"为 {qid} 切换 {region_name}主账号: {uids[0]}")
        else:
            all_main_bind_list[region].pop(qid, None)
            ret_info += f"你目前没有绑定任何{region_name}账号，主账号已清除\n"
            logger.info(f"为 {qid} 清除 {region_name}主账号")
        profile_db.set("main_bind_list", all_main_bind_list)

    return ret_info.strip()

@cloud_account_api.serialize_writes
async def set_player_main_bind_id(ctx: SekaiHandlerContext, qid: str, index: int) -> str:
    """将零起始索引对应的绑定设为主账号，返回设置结果提示。"""
    await _get_cloud_state(ctx, ctx.user_id)
    all_bind_list: Dict[str, str | list[str]] = profile_db.get("bind_list", {})
    all_main_bind_list: Dict[str, str] = profile_db.get("main_bind_list", {})
    qid = str(qid)
    region = ctx.region
    region_name = get_region_name(region)
    if is_cloud_account_enabled():
        state = await _get_cloud_state(ctx, qid) or {"bindings": []}
        uids = [str(item) for item in state.get("bindings", [])]
        assert_and_reply(uids, f"你还没有绑定任何{region_name}账号")
        assert_and_reply(index < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")
        assert_and_reply(0 <= index < len(uids), f"指定的账号序号大于已绑定的{region_name}账号数量({len(uids)})")
        new_main_uid = uids[index]
        try:
            await cloud_account_api.call_async(cloud_account_api.set_main_binding, region, qid, new_main_uid, operator=str(ctx.user_id))
        except Exception as e:
            raise ReplyException(f"云端设置主绑定失败: {e}")
        return f"已将你的{region_name}主账号修改为{process_hide_uid(ctx, new_main_uid, keep=6)}"

    if region not in all_bind_list:
        all_bind_list[region] = {}
    if region not in all_main_bind_list:
        all_main_bind_list[region] = {}

    uids = to_list(all_bind_list[region].get(qid, []))
    assert_and_reply(uids, f"你还没有绑定任何{region_name}账号")
    assert_and_reply(index < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")
    assert_and_reply(0 <= index < len(uids), f"指定的账号序号大于已绑定的{region_name}账号数量({len(uids)})")

    new_main_uid = uids[index]
    all_main_bind_list[region][qid] = new_main_uid
    profile_db.set("main_bind_list", all_main_bind_list)

    return f"已将你的{region_name}主账号修改为{process_hide_uid(ctx, new_main_uid, keep=6)}"

@cloud_account_api.serialize_writes
async def swap_player_bind_id(ctx: SekaiHandlerContext, qid: str, index1: int, index2: int) -> str:
    """交换两个零起始索引对应的绑定顺序，主账号设置保持原值。"""
    all_bind_list: Dict[str, str | list[str]] = profile_db.get("bind_list", {})
    qid = str(qid)
    region = ctx.region
    region_name = get_region_name(region)

    if is_cloud_account_enabled():
        state = await _get_cloud_state(ctx, qid) or {"bindings": []}
        uids = [str(item) for item in state.get("bindings", [])]
        assert_and_reply(uids, f"你还没有绑定任何{region_name}账号")
        assert_and_reply(index1 < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")
        assert_and_reply(index2 < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")
        assert_and_reply(0 <= index1 < len(uids), f"指定的账号序号1大于已绑定的{region_name}账号数量({len(uids)})")
        assert_and_reply(0 <= index2 < len(uids), f"指定的账号序号2大于已绑定的{region_name}账号数量({len(uids)})")
        try:
            await cloud_account_api.call_async(cloud_account_api.swap_bindings, region, qid, uids[index1], uids[index2], operator=str(ctx.user_id))
        except Exception as e:
            raise ReplyException(f"云端交换绑定顺序失败: {e}")
        return f"已交换你的{region_name}第{index1 + 1}个账号和第{index2 + 1}个账号的顺序"

    if region not in all_bind_list:
        all_bind_list[region] = {}

    uids = to_list(all_bind_list[region].get(qid, []))
    assert_and_reply(uids, f"你还没有绑定任何{region_name}账号")
    assert_and_reply(index1 < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")
    assert_and_reply(index2 < 1e9, f"需要指定账号序号（按绑定时间顺序）而不是账号ID")
    assert_and_reply(0 <= index1 < len(uids), f"指定的账号序号1大于已绑定的{region_name}账号数量({len(uids)})")
    assert_and_reply(0 <= index2 < len(uids), f"指定的账号序号2大于已绑定的{region_name}账号数量({len(uids)})")

    uids[index1], uids[index2] = uids[index2], uids[index1]
    all_bind_list[region][qid] = uids
    profile_db.set("bind_list", all_bind_list)

    return f"""
已将你绑定的{region_name}第{index1 + 1}个账号序号和第{index2 + 1}个账号交换顺序
该指令仅影响索引查询(u{index1 + 1}、u{index2 + 1})，修改默认查询账号请使用"/主账号"
""".strip()


def get_account_access_guide(ctx: SekaiHandlerContext) -> str:
    """返回当前区服的账号验证与授权引导。"""
    return (
        '该功能需要验证游戏账号或完成授权\n'
        f'发送 /{ctx.region}pjsk验证，或私聊发送 /授权'
    )


async def verify_user_game_account(ctx: SekaiHandlerContext):
    """通过名片验证码验证当前游戏账号，使用 ReplyException 返回验证引导或结果。"""
    verified_uids = await get_user_verified_uids(ctx)
    uid = await get_player_bind_id(ctx)
    assert_and_reply(uid not in verified_uids, f"你当前绑定的{get_region_name(ctx.region)}帐号已经验证过")

    def generate_verify_code() -> str:
        while True:
            code = str(random.randint(1000, 9999))
            code = '/'.join(code)
            hit = False
            for codes in _region_qid_verify_codes.values():
                if any(info.verify_code == code for info in codes.values()):
                    hit = True
                    break
            if hit:
                continue
            return code
    
    qid = ctx.user_id
    if ctx.region not in _region_qid_verify_codes:
        _region_qid_verify_codes[ctx.region] = {}

    info = None
    err_msg = ""
    if qid in _region_qid_verify_codes[ctx.region]:
        info = _region_qid_verify_codes[ctx.region][qid]
        if info.expire_time < datetime.now():
            err_msg = f"你的上次验证已过期\n"
        if info.uid != uid:
            err_msg = f"开始验证时绑定的帐号与当前绑定帐号不一致\n"

    if err_msg:
        _region_qid_verify_codes[ctx.region].pop(qid, None)
        info = None
    
    # 首次验证
    if not info:
        info = VerifyCode(
            region=ctx.region,
            qid=qid,
            uid=uid,
            verify_code=generate_verify_code(),
            expire_time=datetime.now() + VERIFY_CODE_EXPIRE_TIME,
        )
        _region_qid_verify_codes[ctx.region][qid] = info
        raise ReplyException(f"""
{err_msg}请在你当前绑定的{get_region_name(ctx.region)}帐号的名片简介末尾输入验证码(不要去掉斜杠):
{info.verify_code}
编辑后退出名片界面保存，然后在{get_readable_timedelta(VERIFY_CODE_EXPIRE_TIME)}内发送\"/{ctx.region}pjsk验证\"完成验证
""".strip())
    
    profile = await get_basic_profile(ctx, info.uid, use_cache=False, use_remote_cache=False)
    word: str = profile['userProfile'].get('word', '').strip()

    assert_and_reply(word.endswith(info.verify_code), f"""
验证失败，从你绑定的{get_region_name(ctx.region)}帐号留言末尾没有获取到验证码\"{info.verify_code}\"，请重试（验证码未改变）
""".strip())

    try:
        # 验证成功
        if is_cloud_account_enabled():
            try:
                await cloud_account_api.call_async(cloud_account_api.add_verified_account, ctx.region, qid, info.uid, operator=str(ctx.user_id))
            except Exception as e:
                raise ReplyException(f"云端写入验证状态失败: {e}")
        else:
            verify_accounts = profile_db.get(f"verify_accounts_{ctx.region}", {})
            verify_accounts.setdefault(str(qid), []).append(info.uid)
            profile_db.set(f"verify_accounts_{ctx.region}", verify_accounts)
        raise ReplyException(f"验证成功！使用\"/{ctx.region}pjsk验证列表\"可以查看你验证过的游戏ID")
    finally:
        _region_qid_verify_codes[ctx.region].pop(qid, None)

async def get_user_verified_uids(ctx: SekaiHandlerContext) -> List[str]:
    """返回当前 QQ 在当前区服验证过的游戏 UID 列表。"""
    if state := await _get_cloud_state(ctx, ctx.user_id):
        return [str(uid) for uid in state.get("verified_uids", [])]
    return profile_db.get_copy(f"verify_accounts_{ctx.region}", {}).get(str(ctx.user_id), [])

async def get_uid_and_check_verified(ctx: SekaiHandlerContext, force: bool = False) -> str:
    """选择游戏 UID，允许已验证或 OAuth 可访问的账号，force=True 时跳过检查。

    OAuth 按当前 QQ、区服及 UID 判断，仅在本次指令内复用成功结果。
    两种方式均未通过时抛出 ReplyException，提示用户选择验证或授权。
    """
    uid = await get_player_bind_id(ctx)
    if force:
        return uid
    if str(uid) in {str(item) for item in await get_user_verified_uids(ctx)}:
        return uid

    state = await _get_cloud_state(ctx, ctx.user_id)
    account = (ctx.region, str(ctx.user_id), str(uid))
    if state and state.get('oauth_authorized') and str(uid) in {str(item) for item in state.get('bindings', [])}:
        if account in ctx.customization_oauth_accounts:
            return uid
        # QQ 的授权标记不能证明任意绑定 UID 的归属，由 OAuth 接口确认当前账号的访问权限。
        profile = await get_oauth_game_data(str(ctx.user_id), ctx.region, 'suite', str(uid), filter=['userGamedata'])
        if _get_nested_uid_from_suite_profile(profile) == str(uid):
            ctx.customization_oauth_accounts.add(account)
            return uid

    raise ReplyException(get_account_access_guide(ctx))


async def check_uid_in_blacklist(uid: str, region: str | None = None) -> bool:
    """检查游戏 UID 的云端和本地黑名单，Cloud 权限请求失败时抛出 ReplyException。

    region 省略时尝试从 UID 推断唯一所属区服，无法确定时仅检查本地列表。
    """
    if is_cloud_account_enabled():
        target_region = _resolve_uid_blacklist_region(str(uid), region)
        if target_region:
            try:
                status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, "uid", str(uid), region=target_region)
                if status.get("active"):
                    return True
            except Exception as e:
                logger.warning(f"[sekai] failed to check cloud uid blacklist region={target_region} uid={uid}: {e}")
                raise ReplyException(ACCOUNT_PERMISSION_UNAVAILABLE) from e
    blacklist = profile_db.get("blacklist", [])
    return str(uid) in [str(item) for item in blacklist]


async def check_qid_in_blacklist(qid: int | str) -> bool:
    """检查 QQ 的云端和本地黑名单，Cloud 权限请求失败时抛出 ReplyException。"""
    if is_cloud_account_enabled():
        try:
            status = await cloud_account_api.call_async(cloud_account_api.get_blacklist_status, "qid", str(qid))
            if status.get("active"):
                return True
        except Exception as e:
            logger.warning(f"[sekai] failed to check cloud qid blacklist qid={qid}: {e}")
            raise ReplyException(ACCOUNT_PERMISSION_UNAVAILABLE) from e
    return str(qid) in _get_local_qid_blacklist()


# ======================= 处理逻辑 ======================= #

# 处理敏感指令抓包数据来源
def process_sensitive_cmd_source(data):
    if data.get('source') == 'haruki':
        data['source'] = 'remote'
    if data.get('local_source') == 'haruki':
        data['local_source'] = 'sync'

# 根据游戏id获取玩家基本信息
async def get_basic_profile(ctx: SekaiHandlerContext, uid: int, use_cache=True, use_remote_cache=True, raise_when_no_found=True) -> dict:
    cache_path = f"{SEKAI_PROFILE_DIR}/profile_cache/{ctx.region}/{uid}.json"
    try:
        region_name = get_region_name(ctx.region)
        url = get_gameapi_config(ctx).profile_api_url
        assert_and_reply(url, f"暂不支持查询{region_name}的玩家信息")
        profile = await request_gameapi(url.format(uid=uid) + f"?use_cache={use_remote_cache}")
        if raise_when_no_found:
            assert_and_reply(profile, f"找不到ID为 {uid} 的{region_name}玩家")
        elif not profile:
            return {}
        dump_json(profile, cache_path)
        return profile
    except Exception as e:
        if use_cache and os.path.exists(cache_path):
            logger.print_exc(f"获取 {ctx.region} {uid} 基本信息失败，使用缓存数据")
            profile = load_json(cache_path)
            return profile
        if reply_msg := get_temporary_gameapi_reply("玩家信息服务", e):
            raise ReplyException(reply_msg)
        raise e

async def get_basic_profile_card(ctx: SekaiHandlerContext, profile: dict) -> Frame:
    """准备账号状态并生成玩家基本信息 Frame。"""
    await _get_cloud_state(ctx, ctx.user_id)
    with Frame().set_bg(roundrect_bg()).set_padding(16) as f:
        with HSplit().set_content_align('c').set_item_align('c').set_sep(14):
            avatar_info = await get_player_avatar_info_by_basic_profile(ctx, profile)

            frames = get_player_frames(ctx, profile['user']['userId'], None)
            await get_avatar_widget_with_frame(ctx, avatar_info.img, 80, frames, uid=profile['user']['userId'])

            with VSplit().set_content_align('c').set_item_align('l').set_sep(5):
                game_data = profile['user']
                user_id = process_hide_uid(ctx, game_data['userId'], keep=6)
                colored_text_box(
                    truncate(game_data['name'], 64),
                    TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=BLACK, use_shadow=True, shadow_offset=2, shadow_color=ADAPTIVE_SHADOW),
                )
                TextBox(f"{ctx.region.upper()}: {user_id}", TextStyle(font=DEFAULT_FONT, size=16, color=BLACK))
                if 'update_time' in profile:
                    update_time = datetime.fromtimestamp(profile['update_time'] / 1000)
                    update_time_text = update_time.strftime('%m-%d %H:%M:%S') + f" ({get_readable_datetime(update_time, show_original_time=False)})"
                else:
                    update_time_text = "?"
                TextBox(f"更新时间: {update_time_text}", TextStyle(font=DEFAULT_FONT, size=16, color=BLACK))
    return f

# 从玩家基本信息获取该玩家头像PlayerAvatarInfo
async def get_player_avatar_info_by_basic_profile(ctx: SekaiHandlerContext, basic_profile: dict) -> PlayerAvatarInfo:
    decks = basic_profile['userDeck']
    pcards = [find_by(basic_profile['userCards'], 'cardId', decks[f'member{i}']) for i in range(1, 6)]
    leader_pcard = pcards[0]
    card_id = leader_pcard['cardId']
    leader_after = (
        leader_pcard['defaultImage'] == "special_training"
        and leader_pcard['specialTrainingStatus'] == "done"
    )
    avatar_img = await get_card_thumbnail(ctx, card_id, leader_after, high_res=True)
    cid = (await ctx.md.cards.find_by_id(card_id))['characterId']
    unit = await get_unit_by_card_id(ctx, card_id)
    return PlayerAvatarInfo(card_id, cid, unit, avatar_img)

async def get_user_data_mode(ctx: SekaiHandlerContext, qid: int) -> str:
    """读取旧抓包来源模式，显式命令参数优先于账号设置。"""
    if ctx.data_mode_arg:
        assert_and_reply(ctx.data_mode_arg in VALID_DATA_MODES, f"错误的抓包数据获取模式: {ctx.data_mode_arg}")
        return ctx.data_mode_arg
    if state := await _get_cloud_state(ctx, qid):
        return state.get("preferences", {}).get("data_mode", DEFAULT_DATA_MODE)
    data_modes = profile_db.get("data_modes", {})
    return data_modes.get(ctx.region, {}).get(str(qid), DEFAULT_DATA_MODE)

async def is_user_hide_suite(ctx: SekaiHandlerContext, qid: int) -> bool:
    """读取账号的抓包隐藏设置，Cloud 未启用时使用本地值。"""
    if state := await _get_cloud_state(ctx, qid):
        return bool(state.get("preferences", {}).get("hide_suite", False))
    hide_list = profile_db.get("hide_suite_list", {}).get(ctx.region, [])
    return qid in hide_list

def is_user_hide_id(ctx: SekaiHandlerContext, qid: int) -> bool:
    """读取游戏 ID 隐藏设置，启用 Cloud 时要求已准备本次账号状态。"""
    if state := _get_prepared_cloud_state(ctx, qid):
        return bool(state.get("preferences", {}).get("hide_id", False))
    hide_list = profile_db.get("hide_id_list", {}).get(ctx.region, [])
    return qid in hide_list


def is_user_hide_deck_name(ctx: SekaiHandlerContext, qid: Optional[int]) -> bool:
    """读取是否隐藏个人信息卡片中的自定义队伍名称。"""
    if qid is None:
        return False
    hide_list = profile_db.get("hide_deck_name_list", {}).get(ctx.region, [])
    return qid in hide_list


def get_user_power_display_mode(ctx: SekaiHandlerContext, qid: Optional[int]) -> str:
    """读取个人信息卡片中综合力区域的展示状态。

    Returns:
        "show" 表示已开启显示，"hidden" 表示主动隐藏，"default_hidden" 表示未设置时的默认隐藏。
    """
    if qid is None:
        return "default_hidden"
    show_list = profile_db.get("show_power_list", {}).get(ctx.region, [])
    if qid in show_list:
        return "show"
    hide_list = profile_db.get("hide_power_list", {}).get(ctx.region, [])
    if qid in hide_list:
        return "hidden"
    return "default_hidden"


def is_user_hide_power(ctx: SekaiHandlerContext, qid: Optional[int]) -> bool:
    """判断个人信息卡片中的总综合力与综合力构成是否隐藏。"""
    return get_user_power_display_mode(ctx, qid) != "show"


def _resolve_profile_target_qid(ctx: SekaiHandlerContext) -> Optional[int]:
    """解析本次名片查询对应的目标 QQ 号；直接指定原始 UID 时返回 None。"""
    uid_arg = (ctx.uid_arg or "").strip()
    if not uid_arg or uid_arg.startswith("u"):
        return ctx.user_id
    if uid_arg.startswith("@") and uid_arg[1:].isdigit():
        return int(uid_arg[1:])
    return None

def process_hide_uid(ctx: SekaiHandlerContext, uid: int, keep: int=0) -> str:
    """按发起者设置遮蔽 UID，keep 指定保留尾数，未隐藏时返回原值。

    启用 Cloud 时要求已准备发起者的账号状态。
    """
    if is_user_hide_id(ctx, ctx.user_id):
        if keep:
            return "*" * (16 - keep) + str(uid)[-keep:]
        return "*" * 16
    return uid

# 统一Unix时间戳到毫秒，兼容10位秒级与13位毫秒级
def to_unix_millis(ts: int | float | str | None) -> int | None:
    if ts is None or isinstance(ts, bool):
        return None
    if isinstance(ts, str):
        if not ts.isdigit():
            return None
        ts = int(ts)
    if isinstance(ts, (int, float)):
        ts = int(ts)
        if ts < 1_000_000_000_000:
            ts *= 1000
        return ts
    return None

def normalize_upload_time_inplace(data: dict, key: str='upload_time') -> dict:
    if not isinstance(data, dict):
        return data
    ts_ms = to_unix_millis(data.get(key))
    if ts_ms is not None:
        data[key] = ts_ms
    return data

def is_aux_user_data_file(file_path: str) -> bool:
    # 扫描 user_data 时忽略类似 "<uid>.from_suite_api.*.json" 的辅助文件。
    return ".from_suite_api." in os.path.basename(file_path).lower()

def get_uid_from_user_data_file(file_path: str) -> str:
    file_name = os.path.basename(file_path)
    if ".from_suite_api." in file_name:
        return file_name.split(".from_suite_api.", 1)[0]
    return os.path.splitext(file_name)[0]

def load_user_data_json_auto(file_path: str) -> dict:
    with open(file_path, 'rb') as file:
        raw = file.read()
    # zstd 帧头魔数: 28 B5 2F FD
    if len(raw) >= 4 and raw[:4] == b'\x28\xb5\x2f\xfd':
        return load_json_zstd(file_path)
    # 普通 json（兼容带或不带 UTF-8 BOM 的情况）
    try:
        return loads_json(raw)
    except Exception:
        return loads_json(raw.decode('utf-8-sig'))

def get_user_data_local_source(file_path: str) -> str:
    try:
        data = load_user_data_json_auto(file_path)
    except Exception as e:
        logger.warning(f"读取用户抓包文件失败，已跳过: {file_path} ({get_exc_desc(e)})")
        return "读取失败"
    if not isinstance(data, dict):
        logger.warning(f"用户抓包文件不是对象结构，已跳过: {file_path}")
        return "未知"
    return data.get('local_source', '未知')

# 根据获取玩家详细信息，返回(profile, err_msg)
# ================================ Suite 数据获取兼容层 ================================ #
# 这里只按 URL 形态判断接口契约，避免把任何第三方服务域名硬编码进仓库。
def use_suite_public_contract(url: str) -> bool:
    normalized = (url or "").lower()
    return "/public/" in normalized and "{uid}" in normalized


# ================================ 上游临时异常收口 ================================ #
# Public / Profile 旧链路在 5xx 或 HTML/WAF 错误页时，过去会把 HttpError 原样抛到指令层，
# 最终在群里表现成“指令处理失败: HttpError: 502...”。这里集中做一次识别，
# 只收口“明显是上游临时故障”的情况，保留 403/404 等已有业务语义分支。
TEMPORARY_GAMEAPI_STATUS_CODES = {500, 502, 503, 504}


def is_temporary_gameapi_http_error(exc: HttpError) -> bool:
    if exc.status_code in TEMPORARY_GAMEAPI_STATUS_CODES:
        return True
    detail_summary = summarize_http_error_detail(exc.message)
    return "[suspected_html_block_page]" in detail_summary


def is_suspected_html_gameapi_exception(exc: Exception) -> bool:
    exc_text = get_exc_desc(exc).lower()
    return (
        ("unexpected mimetype" in exc_text and "text/html" in exc_text)
        or "<!doctype html" in exc_text
        or "<html" in exc_text
        or "safeline" in exc_text
    )


def get_temporary_gameapi_reply(service_name: str, exc: Exception) -> str | None:
    if isinstance(exc, HttpError):
        if not is_temporary_gameapi_http_error(exc):
            return None
    elif not is_suspected_html_gameapi_exception(exc):
        return None
    return f"{service_name}暂时不可用，请稍后再试"


async def get_detailed_profile(
    ctx: SekaiHandlerContext, 
    qid: int, 
    raise_exc=False, 
    mode=None, 
    ignore_hide=False, 
    filter: list[str] | set[str] | None=None,
    strict: bool=True,
    require_verified_public: bool=False,
) -> Tuple[dict, str]:
    """读取 Suite 数据，返回 (数据, 错误提示)。

    require_verified_public=True 时，公开接口仅用于当前 QQ 已验证的账号。
    获取失败时通常返回空数据和提示，raise_exc=True 时向调用方传播异常。
    strict=True 且缺少 filter 指定的必要字段时抛出 ReplyException。
    userPlayerFrames 仅用于头像框展示，缺失时继续使用缓存。
    """
    cache_path = None
    uid = None
    use_suite_api_public = False
    try:
        # 获取绑定的游戏 id
        try:
            uid = await get_player_bind_id(ctx)
        except Exception as e:
            logger.info(f"获取 {qid} {ctx.region}抓包数据失败: 未绑定游戏账号")
            raise e
        
        # 检测是否隐藏抓包信息
        if not ignore_hide and await is_user_hide_suite(ctx, qid):
            logger.info(f"获取 {qid} {ctx.region} {uid} 抓包数据失败: 用户已隐藏抓包信息")
            raise ReplyException(f"你已隐藏抓包信息，发送\"/{ctx.region}展示抓包\"可重新展示")
        
        # 服务器不支持
        url = get_gameapi_config(ctx).suite_api_url
        if not url:
            raise ReplyException(f"暂不支持查询{get_region_name(ctx.region)}的抓包数据")
        use_suite_api_public = use_suite_public_contract(url)

        # 数据获取模式
        await _get_cloud_state(ctx, qid)
        suite_mode = _normalize_suite_source_mode(mode or await get_user_suite_source_mode_async(ctx, qid))
        profile = None
        profile_source_fallback = 'haruki_public'

        # 验证记录按当前 QQ、区服和选中的 UID 判断，u2 等账号分别检查。
        public_access_verified = True
        if require_verified_public:
            verified_uids = {str(item) for item in await get_user_verified_uids(ctx)}
            public_access_verified = str(uid) in verified_uids

        # 访问资格与取数来源分开判断：未验证不会开启 public 模式禁止的 OAuth。
        # 显式 oauth 模式失败时即终止，default 才允许按访问资格回退公开接口。
        if suite_mode != 'public' and can_use_oauth_suite(ctx, qid, uid, suite_mode=suite_mode):
            oauth_profile = await get_oauth_game_data(
                str(qid),
                ctx.region,
                'suite',
                str(uid),
                filter=filter,
            )
            if oauth_profile is not None:
                # 只要 OAuth 确实拿到了数据，就把真实 payload 交给下游。
                # 注意这里不能再只接受 dict：
                # - `/抓包状态` 这类单字段查询可能只拿到一个标量 `upload_time`
                # - 如果这里把标量当失败吞掉，就会错误回退到 Public-API
                profile = oauth_profile
                profile_source_fallback = 'haruki_oauth'

        if profile is None and suite_mode == 'oauth':
            raise ReplyException("当前抓包模式为 oauth，但 OAuth2 数据暂不可用")

        # OAuth 未取得结果时按访问资格回退，分别适配公开接口和旧后端的参数契约。
        if profile is None:
            assert_and_reply(public_access_verified, get_account_access_guide(ctx))
            req_url = url.format(uid=uid)
            try:
                if use_suite_api_public:
                    # suite Public-API 使用 key 参数做字段裁剪。
                    if filter:
                        if isinstance(filter, set):
                            key_list = sorted(filter)
                        else:
                            key_list = list(filter)
                        seen = set()
                        key_list = [k for k in key_list if not (k in seen or seen.add(k))]
                        req_url += f"?key={','.join(key_list)}"
                    profile = await request_gameapi(req_url)
                else:
                    legacy_mode = _get_legacy_suite_request_mode(suite_mode)
                    req_url += f"?mode={legacy_mode}"
                    if filter:
                        req_url += f"&filter={','.join(filter)}"
                    profile = await request_gameapi(req_url)
            except HttpError as e:
                logger.info(f"获取 {qid} {ctx.region} {uid} 抓包数据失败: {get_exc_desc(e)}")

                # suite Public-API 的 key 裁剪并不保证所有字段都支持。
                # 单字段裁剪报 400 时，回退到全量请求比直接判用户失败更稳。
                if use_suite_api_public and e.status_code == 400 and filter:
                    logger.warning(f"suite-api key参数请求失败，回退到全量请求: {req_url}")
                    profile = await request_gameapi(url.format(uid=uid))
                elif use_suite_api_public and e.status_code == 403:
                    raise ReplyException("用户未开启允许公开API访问或无权访问该玩家数据")
                elif e.status_code == 404:
                    detail = e.message if isinstance(e.message, dict) else {}
                    local_err = detail.get('local_err') if isinstance(detail, dict) else None
                    haruki_err = detail.get('haruki_err') if isinstance(detail, dict) else None
                    public_err = detail.get('message') if isinstance(detail, dict) else str(e.message or '').strip()

                    msg = f"获取你的{get_region_name(ctx.region)}Suite抓包数据失败，发送\"/抓包\"指令可获取帮助\n"
                    if local_err is not None:
                        msg += f"[本地数据] {local_err}\n"
                    if haruki_err is not None:
                        msg += f"[Haruki工具箱] {haruki_err}\n"
                    if not local_err and not haruki_err and public_err:
                        msg += f"[Haruki Public-API] {public_err}\n"
                    raise ReplyException(msg.strip())
                else:
                    raise e
            except Exception as e:
                logger.info(f"获取 {qid} {ctx.region} {uid} 抓包数据失败: {get_exc_desc(e)}")
                raise e

        # 某些 suite 后端在只请求单字段时，可能直接返回标量值而不是对象。
        # 这里统一包成 dict，避免下游继续区分两种返回结构。
        if filter and not isinstance(profile, dict):
            filter_keys = sorted(filter) if isinstance(filter, set) else list(filter)
            if len(filter_keys) == 1:
                profile = {filter_keys[0]: profile}

        if not profile:
            logger.info(f"获取 {qid} {ctx.region} {uid} 抓包数据失败: 找不到该玩家")
            raise ReplyException(f"找不到ID为 {uid} 的玩家")

        profile['source'] = normalize_suite_source_value(profile.get('source'), profile_source_fallback)
        # 记录本次查询目标，供展示层判断“是否属于自己查询”使用。
        # 这两个字段只在 Bot 进程内流转，不作为对外契约依赖。
        profile['_requested_qid'] = str(qid)
        profile['_requested_uid'] = str(uid)

        # 统一 upload_time 单位为毫秒（兼容秒级/毫秒级）
        normalize_upload_time_inplace(profile)
        
        # 默认关闭suite本地缓存（保留注释便于按需恢复）
        cache_path = f"{SEKAI_PROFILE_DIR}/suite_cache/{ctx.region}/{uid}.json"
        # if use_cache:
        #     dump_json(profile, cache_path)
        logger.info(f"获取 {qid} {ctx.region} {uid} 抓包数据成功")
        
    except Exception as e:
        # 获取失败的情况，尝试读取缓存
        if cache_path and os.path.exists(cache_path):
            profile = load_json(cache_path)
            profile['source'] = normalize_suite_source_value(profile.get('source'), 'haruki_public')
            profile['_requested_qid'] = str(qid)
            profile['_requested_uid'] = str(uid) if uid else str(profile.get('_requested_uid') or '')
            normalize_upload_time_inplace(profile)
            logger.info(f"从缓存获取 {qid} {ctx.region} {uid} 抓包数据")
            return profile, get_exc_desc(e) + "(使用先前的缓存数据)"
        else:
            logger.info(f"未找到 {qid} {ctx.region} {uid} 的缓存抓包数据")

        if reply_msg := get_temporary_gameapi_reply(
            "Haruki Public-API" if use_suite_api_public else "抓包数据服务",
            e,
        ):
            if raise_exc:
                raise ReplyException(reply_msg)
            return None, reply_msg

        if raise_exc:
            raise e
        else:
            return None, get_exc_desc(e)

    if strict and filter:
        missing_keys = [k for k in filter if k not in profile and k != 'userPlayerFrames']
        if missing_keys:
            raise ReplyException(format_suite_missing_fields_error(ctx, profile, missing_keys))
        
    return profile, ""

def get_detailed_profile_card_filter(*s: str) -> set[str]:
    """返回玩家资料卡及调用方所需的 Suite 字段。"""
    return {'userGamedata', 'userDecks', 'upload_time', 'userCards', 'userPlayerFrames', *s}

# 从玩家详细信息获取该玩家头像的PlayerAvatarInfo
async def get_player_avatar_info_by_detailed_profile(ctx: SekaiHandlerContext, detail_profile: dict) -> PlayerAvatarInfo:
    _, deck = _get_avatar_deck_from_detailed_profile(ctx, detail_profile)

    member_card_ids = [deck.get(f'member{i}') for i in range(1, 6)]
    if any(card_id in (None, '') for card_id in member_card_ids):
        raise ReplyException(format_suite_missing_fields_error(ctx, detail_profile, ['userDecks']))

    pcards = [find_by(detail_profile['userCards'], 'cardId', card_id) for card_id in member_card_ids]
    if any(not pcard for pcard in pcards):
        raise ReplyException(format_suite_missing_fields_error(ctx, detail_profile, ['userCards']))

    leader_pcard = pcards[0]
    card_id = leader_pcard['cardId']
    leader_after = (
        leader_pcard['defaultImage'] == "special_training"
        and leader_pcard['specialTrainingStatus'] == "done"
    )
    avatar_img = await get_card_thumbnail(ctx, card_id, leader_after, high_res=True)
    cid = (await ctx.md.cards.find_by_id(card_id))['characterId']
    unit = await get_unit_by_card_id(ctx, card_id)
    return PlayerAvatarInfo(card_id, cid, unit, avatar_img)

async def get_detailed_profile_card(ctx: SekaiHandlerContext, profile: dict, err_msg: str, mode=None, avatar_info: PlayerAvatarInfo = None) -> Frame:
    """生成玩家详细信息 Frame，展示来源模式与隐藏后的 ID，可复用已准备的头像。"""
    if profile:
        await _get_cloud_state(ctx, ctx.user_id)
        mode = _normalize_suite_source_mode(mode or get_user_suite_source_mode(ctx, ctx.user_id))
    with Frame().set_bg(roundrect_bg()).set_padding(16) as f:
        with HSplit().set_content_align('c').set_item_align('c').set_sep(14):
            if profile:
                # 调用方已准备回退头像时，保留该头像，避免再次依赖残缺的队伍字段。
                avatar_info = avatar_info or await get_player_avatar_info_by_detailed_profile(ctx, profile)

                frames = get_player_frames(ctx, profile['userGamedata']['userId'], profile)
                await get_avatar_widget_with_frame(ctx, avatar_info.img, 80, frames, uid=profile['userGamedata']['userId'])

                with VSplit().set_content_align('c').set_item_align('l').set_sep(5):
                    game_data = profile['userGamedata']
                    source = get_suite_source_display_name(profile.get('source', '?'))
                    if local_source := profile.get('local_source'):
                        source += f"({local_source})"
                    update_time = datetime.fromtimestamp(profile['upload_time'] / 1000)
                    update_time_text = update_time.strftime('%m-%d %H:%M:%S') + f" ({get_readable_datetime(update_time, show_original_time=False)})"
                    user_id = process_hide_uid(ctx, game_data['userId'], keep=6)
                    colored_text_box(
                        truncate(_get_suite_display_name_for_card(ctx, profile), 64),
                        TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=BLACK, use_shadow=True, shadow_offset=2),
                    )
                    TextBox(f"{ctx.region.upper()}: {user_id} Suite数据", TextStyle(font=DEFAULT_FONT, size=16, color=BLACK))
                    TextBox(f"更新时间: {update_time_text}", TextStyle(font=DEFAULT_FONT, size=16, color=BLACK))
                    TextBox(f"数据来源: {source}  获取模式: {mode}", TextStyle(font=DEFAULT_FONT, size=16, color=BLACK))
                    if warning_text := get_suite_public_warning_text(ctx, profile):
                        TextBox(warning_text, TextStyle(font=DEFAULT_FONT, size=16, color=RED))
            if err_msg:
                TextBox(f"获取数据失败: {err_msg}", TextStyle(font=DEFAULT_FONT, size=20, color=RED), line_count=3).set_w(300)
    return f

# 获取注册时间，无效uid返回None
def get_register_time(region: str, uid: str) -> datetime:
    try:
        if region in ['jp', 'en']:
            time = int(uid[:-3]) / 1024 / 4096
            return datetime.fromtimestamp(1600218000 + int(time))
        elif region in ['tw', 'cn', 'kr']:
            time = int(uid) / 1024 / 1024 / 4096
            return datetime.fromtimestamp(int(time))
    except ValueError:
        return None

# ================================ 新版个人信息卡（16:9） ================================ #

_V2_SCALE = 1.25


def _v2_s(v: float) -> int:
    """将 1600×900 基准设计坐标按当前输出倍率换算为整数像素。"""
    return round(v * _V2_SCALE)


_V2_CANVAS_W = _v2_s(1600)
_V2_CANVAS_H = _v2_s(900)

_V2_NATIVE_OUTER_W = 352
_V2_NATIVE_OUTER_H = 752
_V2_NATIVE_DX_L = 15
_V2_NATIVE_DX_R = 16
_V2_NATIVE_DY_T = 26
_V2_NATIVE_BASE_CORNER = 48
_V2_NATIVE_PORTRAIT_INSET = 3
_V2_NATIVE_PORTRAIT_RADIUS = 37

_V2_RIGHT_Y = _v2_s(42)
_V2_RIGHT_H = _v2_s(814)
_V2_FRAME_SCALE = _V2_RIGHT_H / (_V2_NATIVE_OUTER_H - _V2_NATIVE_DY_T - 14)
_V2_FRAME_OUTER_W = round(_V2_NATIVE_OUTER_W * _V2_FRAME_SCALE)
_V2_FRAME_OUTER_H = round(_V2_NATIVE_OUTER_H * _V2_FRAME_SCALE)
_V2_FRAME_DX_L = round(_V2_NATIVE_DX_L * _V2_FRAME_SCALE)
_V2_FRAME_DX_R = round(_V2_NATIVE_DX_R * _V2_FRAME_SCALE)
_V2_FRAME_DY_T = round(_V2_NATIVE_DY_T * _V2_FRAME_SCALE)
_V2_FRAME_X = _v2_s(14)
_V2_FRAME_Y = _V2_RIGHT_Y - _V2_FRAME_DY_T

_V2_MID_X = _v2_s(432)
_V2_MID_W = _v2_s(682)
_V2_COL_GAP = _v2_s(16)
_V2_FAR_X = _V2_MID_X + _V2_MID_W + _V2_COL_GAP
_V2_FAR_W = _v2_s(1572) - _V2_FAR_X

# 轻内存缓存：复用已按目标分辨率裁剪好的默认团背景和固定尺寸 CR 角色标，避免每次重缩放。
_V2_BG_FIT_CACHE: Dict[Tuple[str, int, int], Image.Image] = {}
_V2_CR_ICON_CACHE: Dict[Tuple[str, int, int], Image.Image] = {}

_V2_SLATE = (66, 70, 102, 232)
_V2_SLATE_TEXT = (50, 55, 84, 255)
_V2_TEAL = (44, 186, 186, 238)
_V2_TEAL_LIGHT = (78, 208, 218, 240)

_V2_UNITS_SPEC = [
    ("piapro", ["miku", "rin", "len", "luka", "meiko", "kaito"]),
    ("light_sound", ["ick", "saki", "hnm", "shiho"]),
    ("idol", ["mnr", "hrk", "airi", "szk"]),
    ("street", ["khn", "an", "akt", "toya"]),
    ("theme_park", ["tks", "emu", "nene", "rui"]),
    ("school_refusal", ["knd", "mfy", "ena", "mzk"]),
]


def _v2_draw_rounded_fill(
    img: Image.Image,
    box: Tuple[int, int, int, int],
    radius: int,
    fill,
    outline: Optional[Tuple[int, int, int, int]] = None,
    width: int = 1,
):
    """在独立透明图层绘制圆角形状再做 alpha 合成，避免 Pillow 直接覆盖底层透明通道。"""
    x0, y0, x1, y1 = int(round(box[0])), int(round(box[1])), int(round(box[2])), int(round(box[3]))
    w, h = max(1, x1 - x0 + 1), max(1, y1 - y0 + 1)
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if isinstance(fill, LinearGradient):
        c1, c2 = fill.c1, fill.c2
        c1 = c1 if len(c1) == 4 else (*c1, 255)
        c2 = c2 if len(c2) == 4 else (*c2, 255)
        gdr = ImageDraw.Draw(layer)
        for gx in range(w):
            t = gx / max(1, w - 1)
            col = tuple(round(c1[k] + (c2[k] - c1[k]) * t) for k in range(4))
            gdr.line([(gx, 0), (gx, h - 1)], fill=col)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
        layer.putalpha(mask)
        if outline is not None:
            ImageDraw.Draw(layer).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=None, outline=outline, width=width)
    else:
        col = fill if len(fill) == 4 else (*fill, 255)
        ImageDraw.Draw(layer).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=col, outline=outline, width=width)
    img.alpha_composite(layer, (x0, y0))


def _v2_draw_gradient_bar(
    img: Image.Image,
    box: Tuple[int, int, int, int],
    radius: int,
    c1: Tuple[int, int, int, int],
    c2: Tuple[int, int, int, int],
):
    x0, y0, x1, y1 = int(round(box[0])), int(round(box[1])), int(round(box[2])), int(round(box[3]))
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdr = ImageDraw.Draw(grad)
    for gx in range(w):
        t = gx / max(1, w - 1)
        col = tuple(round(c1[k] + (c2[k] - c1[k]) * t) for k in range(4))
        gdr.line([(gx, 0), (gx, h - 1)], fill=col)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    grad.putalpha(Image.composite(grad.getchannel("A"), Image.new("L", (w, h), 0), mask))
    img.alpha_composite(grad, (x0, y0))


def _v2_draw_alpha_line(img: Image.Image, p0: Tuple[int, int], p1: Tuple[int, int], fill: Tuple[int, int, int, int], width: int = 1):
    x0, y0 = min(p0[0], p1[0]), min(p0[1], p1[1])
    x1, y1 = max(p0[0], p1[0]), max(p0[1], p1[1])
    lw, lh = max(1, x1 - x0 + width), max(1, y1 - y0 + width)
    layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    ImageDraw.Draw(layer).line([(p0[0] - x0, p0[1] - y0), (p1[0] - x0, p1[1] - y0)], fill=fill, width=width)
    img.alpha_composite(layer, (x0, y0))


def _v2_draw_text_alpha(
    img: Image.Image,
    pos: Tuple[int, int],
    text: str,
    font,
    fill: Tuple[int, int, int, int],
    shadow: Optional[Tuple[int, int, int, int]] = None,
    offset: Tuple[int, int] = (1, 1),
    anchor: str = "la",
):
    """通过透明局部图层 alpha 合成绘制阴影与半透明文字，避免 Pillow 直接覆盖目标画布 alpha。"""
    if not text:
        return
    need_layer = shadow is not None or (len(fill) == 4 and fill[3] < 255)
    if not need_layer:
        ImageDraw.Draw(img).text(pos, text, font=font, fill=fill, anchor=anchor)
        return

    px, py = int(round(pos[0])), int(round(pos[1]))
    bbox = ImageDraw.Draw(img).textbbox((px, py), text, font=font, anchor=anchor)
    ox, oy = offset
    pad = 2
    x0 = max(0, min(img.width - 1, min(bbox[0], bbox[0] + ox) - pad))
    y0 = max(0, min(img.height - 1, min(bbox[1], bbox[1] + oy) - pad))
    x1 = min(img.width, max(bbox[2], bbox[2] + ox) + pad)
    y1 = min(img.height, max(bbox[3], bbox[3] + oy) + pad)
    lw, lh = max(1, x1 - x0), max(1, y1 - y0)

    # 先将阴影与主文字分别在独立透明层合成，再叠加到主画布，保证抗锯齿边缘和半透明阴影干净不发糊。
    if shadow is not None:
        sh_layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
        ImageDraw.Draw(sh_layer).text((px - x0 + ox, py - y0 + oy), text, font=font, fill=shadow, anchor=anchor)
        img.alpha_composite(sh_layer, (x0, y0))

    fg_layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    ImageDraw.Draw(fg_layer).text((px - x0, py - y0), text, font=font, fill=fill, anchor=anchor)
    img.alpha_composite(fg_layer, (x0, y0))


def _v2_region_luminance(img: Image.Image, box: Tuple[int, int, int, int]) -> float:
    """采样已绘制毛玻璃画布指定区域的感知亮度（0~255），用于局部深浅文字自适应。"""
    x0 = max(0, min(img.width - 1, int(round(box[0]))))
    y0 = max(0, min(img.height - 1, int(round(box[1]))))
    x1 = max(x0 + 1, min(img.width, int(round(box[2]))))
    y1 = max(y0 + 1, min(img.height, int(round(box[3]))))
    sample = img.crop((x0, y0, x1, y1)).convert("RGB").resize((8, 8), Image.Resampling.BILINEAR)
    px = list(sample.getdata())
    return sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b in px) / max(1, len(px))


def _v2_is_dark_region(img: Image.Image, box: Tuple[int, int, int, int], threshold: float = 138.0) -> bool:
    """判断毛玻璃局部区域是否偏暗。"""
    return _v2_region_luminance(img, box) < threshold


def _v2_draw_shadow_text(
    img: Image.Image,
    pos: Tuple[int, int],
    text: str,
    font,
    fill: Tuple[int, int, int, int],
    shadow: Tuple[int, int, int, int] = (0, 0, 0, 180),
    offset: Tuple[int, int] = (1, 2),
    anchor: str = "la",
):
    _v2_draw_text_alpha(img, pos, text, font, fill, shadow=shadow, offset=offset, anchor=anchor)


def _v2_draw_crisp_text(
    img: Image.Image,
    pos: Tuple[int, int],
    text: str,
    font,
    fill: Tuple[int, int, int, int],
    halo: bool = False,
    anchor: str = "la",
    shadow: Optional[Tuple[int, int, int, int]] = None,
    shadow_offset: Tuple[int, int] = (0, 1),
):
    eff_shadow = shadow if shadow is not None else ((255, 255, 255, 90) if halo else None)
    _v2_draw_text_alpha(img, pos, text, font, fill, shadow=eff_shadow, offset=shadow_offset, anchor=anchor)


def _v2_composite_shadow_box(
    dst: Image.Image,
    im: Image.Image,
    pos: Tuple[int, int],
    radius: int = 4,
    offset: Tuple[int, int] = (0, 3),
    alpha: int = 110,
):
    im = im.convert("RGBA")
    pad = radius * 2 + 4
    sh = Image.new("RGBA", (im.width + pad * 2, im.height + pad * 2), (0, 0, 0, 0))
    a = im.getchannel("A").point(lambda v: int(v * alpha / 255))
    sh.paste((12, 16, 28, 255), (pad, pad), a)
    sh = sh.filter(ImageFilter.GaussianBlur(radius))
    dst.alpha_composite(sh, (pos[0] - pad + offset[0], pos[1] - pad + offset[1]))
    dst.alpha_composite(im, pos)


# 暗底提亮后的 5 色图例点，避免深蓝背景下蓝/紫色块融入底图
_V2_LIFTED_TP_DOT_COLORS = {
    "卡牌": (118, 184, 255, 255),
    "区域道具": (184, 156, 255, 255),
    "角色": (244, 144, 190, 255),
    "MySEKAI": (86, 214, 200, 255),
    "称号": (248, 204, 96, 255),
}


def _v2_draw_pjsk_ribbon(
    img: Image.Image,
    x: int,
    y: int,
    w_top: int,
    h: int,
    slant: int,
    text: str,
    font,
    text_x: int,
    text_color: Tuple[int, int, int, int] = _V2_SLATE_TEXT,
    fill: Tuple[int, int, int, int] = (246, 249, 255, 165),
    outline: Tuple[int, int, int, int] = (170, 186, 212, 72),
):
    """绘制贴齐卡片左沿的斜切半透缎带标题底，与同卡信息盒保持一致透明度，并用 4 倍超采样消除斜边锯齿。"""
    ss = 4
    pad = 12
    cw = w_top + pad * 2
    ch = h + pad * 2
    hi_w, hi_h = cw * ss, ch * ss
    ox, oy = pad * ss, pad * ss
    wt, wb, hh = w_top * ss, (w_top - slant) * ss, h * ss
    poly = [(ox, oy), (ox + wt, oy), (ox + wb, oy + hh), (ox, oy + hh)]

    rib = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    ImageDraw.Draw(rib).polygon(poly, fill=fill)
    edge = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    ImageDraw.Draw(edge).line([poly[0], poly[1], poly[2], poly[3]], fill=outline, width=ss)
    rib = Image.alpha_composite(rib, edge)
    img.alpha_composite(rib.resize((cw, ch), Image.Resampling.LANCZOS), (x - pad, y - pad))

    ImageDraw.Draw(img).text((text_x, y + h // 2), text, font=font, fill=text_color, anchor="lm")


def _v2_draw_segmented_smooth_bar(
    img: Image.Image,
    box: Tuple[int, int, int, int],
    radius: int,
    segments: List[Tuple[int, Tuple[int, int, int, int]]],
    track_fill: Tuple[int, int, int, int],
):
    """绘制微凹半透外槽与零白线无缝衔接的多段综合力色带。"""
    x0, y0, x1, y1 = int(round(box[0])), int(round(box[1])), int(round(box[2])), int(round(box[3]))
    w, h = max(4, x1 - x0), max(4, y1 - y0)
    _v2_draw_rounded_fill(img, (x0, y0, x1, y1), radius=radius, fill=track_fill)

    inset = 1
    iw, ih = max(2, w - inset * 2), max(2, h - inset * 2)
    ir = max(1, radius - inset)
    bar = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
    dr = ImageDraw.Draw(bar)
    total = max(1, sum(v for v, _ in segments))
    cur = 0
    for idx, (val, col) in enumerate(segments):
        if val <= 0:
            continue
        seg_w = round(iw * val / total) if idx < len(segments) - 1 else (iw - cur)
        seg_w = max(5, seg_w) if idx < len(segments) - 1 else max(0, iw - cur)
        end_x = min(iw, cur + seg_w)
        if end_x > cur:
            dr.rectangle((cur, 0, end_x - 1, ih - 1), fill=col)
        cur = end_x

    sheen = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
    sdr = ImageDraw.Draw(sheen)
    for sy in range(ih):
        t = sy / max(1, ih - 1)
        if t < 0.45:
            a = int(round((1.0 - t / 0.45) * 46))
            sdr.line([(0, sy), (iw - 1, sy)], fill=(255, 255, 255, a))
        elif t > 0.65:
            a = int(round(((t - 0.65) / 0.35) * 28))
            sdr.line([(0, sy), (iw - 1, sy)], fill=(18, 24, 42, a))
    bar = Image.alpha_composite(bar, sheen)

    mask = Image.new("L", (iw, ih), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, iw - 1, ih - 1), radius=ir, fill=255)
    bar.putalpha(Image.composite(bar.getchannel("A"), Image.new("L", (iw, ih), 0), mask))
    img.alpha_composite(bar, (x0 + inset, y0 + inset))


def _v2_nine_slice_exact(base: Image.Image, target_w: int, target_h: int, c: int = _V2_NATIVE_BASE_CORNER) -> Image.Image:
    base = base.convert("RGBA")
    bw, bh = base.size
    mw, mh = max(1, target_w - 2 * c), max(1, target_h - 2 * c)
    res = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    res.alpha_composite(base.crop((0, 0, c, c)), (0, 0))
    res.alpha_composite(base.crop((bw - c, 0, bw, c)), (target_w - c, 0))
    res.alpha_composite(base.crop((0, bh - c, c, bh)), (0, target_h - c))
    res.alpha_composite(base.crop((bw - c, bh - c, bw, bh)), (target_w - c, target_h - c))
    res.alpha_composite(base.crop((c, 0, bw - c, c)).resize((mw, c), Image.Resampling.LANCZOS), (c, 0))
    res.alpha_composite(base.crop((c, bh - c, bw - c, bh)).resize((mw, c), Image.Resampling.LANCZOS), (c, target_h - c))
    res.alpha_composite(base.crop((0, c, c, bh - c)).resize((c, mh), Image.Resampling.LANCZOS), (0, c))
    res.alpha_composite(base.crop((bw - c, c, bw, bh - c)).resize((c, mh), Image.Resampling.LANCZOS), (target_w - c, c))
    return res


def _v2_extract_combination_part_ids(frame_entry: dict, default_cid: int) -> List[int]:
    """从玩家框记录中提取 WL2 六部件 ID，缺失时按角色编号回退同色六件。"""
    raw_ids = frame_entry.get("playerFramePartIds") or frame_entry.get("partIds")
    if isinstance(raw_ids, list) and len(raw_ids) >= 6:
        return [int(x) for x in raw_ids[:6]]
    raw_parts = frame_entry.get("playerFrameParts") or frame_entry.get("parts")
    if isinstance(raw_parts, list) and len(raw_parts) >= 6:
        sorted_parts = sorted(raw_parts, key=lambda x: x.get("seq", 0))
        pids = [int(x.get("playerFramePartId") or x.get("partId") or x.get("id")) for x in sorted_parts[:6] if isinstance(x, dict)]
        if len(pids) == 6:
            return pids
    fallback_id = 20000 + max(1, min(26, int(default_cid or 1)))
    return [fallback_id] * 6


async def _load_v2_vertical_frame(
    ctx: SekaiHandlerContext,
    uid: str,
    detail_profile: Optional[dict],
    leader_cid: int,
) -> Tuple[Optional[Image.Image], int]:
    """加载并合成游戏原生 352×752 比例的 WL1 / WL2 竖卡框，结果写入磁盘缓存。"""
    try:
        frames = get_player_frames(ctx, uid, detail_profile)
        frame_entry = find_by(frames, "playerFrameAttachStatus", "first") or find_by(frames, "playerFrameAttachStatus", "attach")
        if not frame_entry:
            return None, 14

        frame_id = int(frame_entry["playerFrameId"])
        frame = await ctx.md.player_frames.find_by_id(frame_id)
        if not frame:
            return None, 14
        frame_group = await ctx.md.player_frame_groups.find_by_id(frame["playerFrameGroupId"])
        if not frame_group:
            return None, 14

        asset_name = frame_group["assetbundleName"]
        is_combo = frame_group.get("playerFrameType") == "combination" or asset_name == "frame_0002"
        dyb_native = 11 if is_combo else 14
        ow, oh = _V2_NATIVE_OUTER_W, _V2_NATIVE_OUTER_H
        dxl, dxr, dyt = _V2_NATIVE_DX_L, _V2_NATIVE_DX_R, _V2_NATIVE_DY_T
        bw, bh = ow - dxl - dxr, oh - dyt - dyb_native

        if not is_combo:
            cache_path = f"{SEKAI_ASSET_DIR}/player_frames/{ctx.region}/v2_vertical_{asset_name}_{frame_id}.png"
            if os.path.exists(cache_path):
                return open_image(cache_path).convert("RGBA"), dyb_native

            base_dir = f"player_frame/{asset_name}/{frame_id}/vertical/"
            base, lb, rb, lt, rt, ct = await batch_gather(
                ctx.rip.img(base_dir + "frame_base.png", allow_error=False),
                ctx.rip.img(base_dir + "frame_leftbottom.png", allow_error=False),
                ctx.rip.img(base_dir + "frame_rightbottom.png", allow_error=False),
                ctx.rip.img(base_dir + "frame_lefttop.png", allow_error=False),
                ctx.rip.img(base_dir + "frame_righttop.png", allow_error=False),
                ctx.rip.img(base_dir + "frame_centertop.png", allow_error=False),
            )

            def _compose_wl1() -> Image.Image:
                canvas = Image.new("RGBA", (ow, oh), (0, 0, 0, 0))
                canvas.alpha_composite(_v2_nine_slice_exact(base, bw, bh), (dxl, dyt))
                for im_part, pos in [
                    (lb, (0, oh - 352)),
                    (rb, (ow - 72, oh - 352)),
                    (lt, (0, 0)),
                    (rt, (ow - 130, 0)),
                    (ct, ((ow - 108) // 2, 0)),
                ]:
                    canvas.alpha_composite(im_part.convert("RGBA"), pos)
                return canvas

            img = await run_in_pool(_compose_wl1)
            create_parent_folder(cache_path)
            img.save(cache_path)
            return img, dyb_native

        pids = _v2_extract_combination_part_ids(frame_entry, leader_cid)
        parts_sig = "_".join(str(pid) for pid in pids)
        cache_path = f"{SEKAI_ASSET_DIR}/player_frames/{ctx.region}/v2_vertical_{asset_name}_{frame_id}_{parts_sig}.png"
        if os.path.exists(cache_path):
            return open_image(cache_path).convert("RGBA"), dyb_native

        def _p(pid: int, fn: str) -> str:
            return f"player_frame/{asset_name}/{frame_id}/{pid}/vertical/{fn}"

        imgs = await batch_gather(
            ctx.rip.img(_p(pids[0], "frame_base.png"), allow_error=False),
            ctx.rip.img(_p(pids[3], "frame_parts4_left.png"), allow_error=False),
            ctx.rip.img(_p(pids[5], "frame_parts6_left.png"), allow_error=False),
            ctx.rip.img(_p(pids[4], "frame_parts5_right.png"), allow_error=False),
            ctx.rip.img(_p(pids[5], "frame_parts6_right.png"), allow_error=False),
            ctx.rip.img(_p(pids[0], "frame_parts1_left.png"), allow_error=False),
            ctx.rip.img(_p(pids[1], "frame_parts2_left.png"), allow_error=False),
            ctx.rip.img(_p(pids[0], "frame_parts1_right.png"), allow_error=False),
            ctx.rip.img(_p(pids[2], "frame_parts3_right.png"), allow_error=False),
            ctx.rip.img(_p(pids[0], "frame_parts1_center.png"), allow_error=False),
        )

        def _compose_wl2() -> Image.Image:
            canvas = Image.new("RGBA", (ow, oh), (0, 0, 0, 0))
            canvas.alpha_composite(_v2_nine_slice_exact(imgs[0], bw, bh), (dxl, dyt))
            placements = [
                (imgs[1], (0, oh - 352)),
                (imgs[2], (0, oh - 352)),
                (imgs[3], (ow - 72, oh - 352)),
                (imgs[4], (ow - 72, oh - 352)),
                (imgs[5], (0, 0)),
                (imgs[6], (0, 0)),
                (imgs[7], (ow - 130, 0)),
                (imgs[8], (ow - 130, 0)),
                (imgs[9], ((ow - 108) // 2, 0)),
            ]
            for im_part, pos in placements:
                canvas.alpha_composite(im_part.convert("RGBA"), pos)
            return canvas

        img = await run_in_pool(_compose_wl2)
        create_parent_folder(cache_path)
        img.save(cache_path)
        return img, dyb_native
    except Exception as e:
        logger.warning(f"加载新版竖卡框失败，回退无框样式: {get_exc_desc(e)}")
        return None, 14


async def _load_v2_leader_portrait(
    ctx: SekaiHandlerContext,
    leader_card: Optional[dict],
    after_training: bool,
    fallback_thumb: Optional[Image.Image],
    *,
    return_none_on_miss: bool = False,
) -> Optional[Image.Image]:
    """按匹配竖图、立绘抠图、整卡卡面、缩略图的顺序加载队长立绘。"""
    if leader_card:
        ab = leader_card["assetbundleName"]
        at_key = "after_training" if after_training else "normal"
        # 优先复用本地已有高清竖版匹配图，不触发跨服无效下载。
        for reg in dict.fromkeys([ctx.region, "jp", "cn"]):
            local_match = os.path.join(
                SEKAI_ASSET_DIR, "rip", reg, "character", "member_cutout", ab, f"{at_key}.assets", "sprite", "player_cell_matching.png"
            )
            if os.path.exists(local_match):
                try:
                    return await run_in_pool(lambda p: open_image(p).convert("RGBA"), local_match)
                except Exception:
                    pass
        for rel in (
            f"character/member_cutout/{ab}/{at_key}.png",
            f"character/member/{ab}/card_{at_key}.png",
        ):
            try:
                im = await ctx.rip.img(rel, use_cache=True)
                if im is not None and im != UNKNOWN_IMG:
                    return im.convert("RGBA")
            except Exception:
                pass
    if return_none_on_miss:
        return None
    if fallback_thumb is not None:
        return fallback_thumb.convert("RGBA")
    return Image.new("RGBA", (367, 814), (48, 54, 72, 255))


async def _load_v2_challenge_sticker(ctx: SekaiHandlerContext, chal_cid: Optional[int]) -> Optional[Image.Image]:
    """加载挑战 Live 角色官方 SD 贴纸，不可用时回退角色头像。"""
    if not chal_cid:
        return None
    rel = f"character/character_sd_l/chr_sp_{chal_cid}.png"
    try:
        im = await ctx.rip.img(rel, use_cache=True)
        if im is not None and im != UNKNOWN_IMG:
            return im.convert("RGBA")
    except Exception:
        pass
    for reg in ("cn", "jp"):
        local_p = os.path.join(SEKAI_ASSET_DIR, "rip", reg, "character", "character_sd_l", f"chr_sp_{chal_cid}.png")
        if os.path.exists(local_p):
            try:
                return open_image(local_p).convert("RGBA")
            except Exception:
                pass
    try:
        return get_chara_icon_by_chara_id(chal_cid).convert("RGBA")
    except Exception:
        return None


def _v2_make_top_cr_badge(icon_raw: Image.Image, gw: int, gh: int) -> Tuple[Image.Image, int]:
    """在官方 384×192 原分辨率上为最高 CR 角色叠加轻盈暖金微光、淡香槟金托底与细亮金描边。"""
    src = icon_raw.convert("RGBA")
    sw, sh = src.size
    pad_hi = 24
    cw, ch = sw + pad_hi * 2, sh + pad_hi * 2
    box = (pad_hi + 18, pad_hi + 28, pad_hi + 376, pad_hi + 164)
    rad = 68

    out = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))

    glow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(box, radius=rad, fill=(255, 208, 72, 165))
    glow = glow.filter(ImageFilter.GaussianBlur(8))
    glow.putalpha(glow.getchannel("A").point(lambda v: min(92, int(v * 0.46))))
    out.alpha_composite(glow)

    fill_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(fill_layer).rounded_rectangle(box, radius=rad, fill=(255, 242, 192, 148))
    out.alpha_composite(fill_layer)

    out.alpha_composite(src, (pad_hi, pad_hi))

    rim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(box, radius=rad, outline=(238, 184, 62, 205), width=4)
    out.alpha_composite(rim)

    pad_dst = round(pad_hi * gw / sw)
    return out.resize((gw + pad_dst * 2, gh + pad_dst * 2), Image.Resampling.LANCZOS), pad_dst


def _v2_extract_stats(basic_profile: dict) -> dict:
    """从基础资料中提取综合力构成、协力实绩、全角色 CR 与最高挑战 Live 记录。"""
    tp = basic_profile.get("totalPower") or {}
    mv = basic_profile.get("userMultiLiveTopScoreCount") or {}

    ranks: Dict[str, int] = {}
    top_chara, top_rank = None, -1
    user_charas = basic_profile.get("userCharacters") or []
    for _, members in _V2_UNITS_SPEC:
        for ch in members:
            cid = int(get_cid_by_nickname(ch))
            item = find_by(user_charas, "characterId", cid)
            rk = int(item.get("characterRank", 0)) if item else 0
            ranks[ch] = rk
            if rk > top_rank:
                top_rank = rk
                top_chara = ch

    chal_cid, chal_rank, chal_score = None, 0, 0
    solo_raw = basic_profile.get("userChallengeLiveSoloResult")
    if solo_raw:
        solo = sorted(solo_raw, key=lambda x: x.get("highScore", 0), reverse=True)[0] if isinstance(solo_raw, list) else solo_raw
        if isinstance(solo, dict) and solo.get("characterId"):
            chal_cid = int(solo["characterId"])
            chal_score = int(solo.get("highScore", 0))
            stages = find_by(basic_profile.get("userChallengeLiveSoloStages") or [], "characterId", chal_cid, mode="all") or []
            chal_rank = max((int(st.get("rank", 0)) for st in stages), default=0)

    return {
        "total_power": int(tp.get("totalPower", 0) or 0),
        "tp_parts": [
            ("卡牌", int(tp.get("basicCardTotalPower", 0) or 0), (88, 148, 232, 240)),
            ("区域道具", int(tp.get("areaItemBonus", 0) or 0), (144, 114, 218, 240)),
            ("角色", int(tp.get("characterRankBonus", 0) or 0), (226, 118, 166, 240)),
            (
                "MySEKAI",
                int(tp.get("mysekaiGateLevelBonus", 0) or 0) + int(tp.get("mysekaiFixtureGameCharacterPerformanceBonus", 0) or 0),
                (62, 186, 174, 240),
            ),
            ("称号", int(tp.get("honorBonus", 0) or 0), (228, 178, 68, 240)),
        ],
        "mvp": int(mv.get("mvp", 0) or 0),
        "super_star": int(mv.get("superStar", 0) or 0),
        "deck_id": (basic_profile.get("userDeck") or {}).get("deckId"),
        "deck_name": (basic_profile.get("userDeck") or {}).get("name") or "",
        "ranks": ranks,
        "top_chara": top_chara,
        "top_rank": max(0, top_rank),
        "chal_cid": chal_cid,
        "chal_rank": chal_rank,
        "chal_score": chal_score,
    }


def _v2_get_fitted_unit_bg(unit: Optional[str]) -> Image.Image:
    """按团体随机挑选默认背景并缓存裁剪后的目标分辨率 RGB 底图。"""
    bg_name = random.choice(GROUP_BG_NAMES.get(unit, COMMON_BG_NAMES)) if unit else random.choice(COMMON_BG_NAMES)
    key = (bg_name, _V2_CANVAS_W, _V2_CANVAS_H)
    cached = _V2_BG_FIT_CACHE.get(key)
    if cached is not None:
        return cached
    raw = get_default_static_image_res().get(bg_name).convert("RGB")
    fitted = ImageOps.fit(raw, (_V2_CANVAS_W, _V2_CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    _V2_BG_FIT_CACHE[key] = fitted
    return fitted


def _v2_get_resized_cr_icon(ctx: SekaiHandlerContext, ch: str, gw: int, gh: int) -> Image.Image:
    """缓存按新版面板尺寸缩放后的官方 CR 角色图标。"""
    key = (ch, gw, gh)
    cached = _V2_CR_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    im = ctx.static_imgs.get(f"chara_rank_icon/{ch}.png").convert("RGBA").resize((gw, gh), Image.Resampling.LANCZOS)
    _V2_CR_ICON_CACHE[key] = im
    return im


def _v2_draw_foreground(
    img: Image.Image,
    ctx: SekaiHandlerContext,
    basic_profile: dict,
    stats: dict,
    unit: str,
    use_custom_bg: bool,
    leader_portrait: Image.Image,
    frame_native: Optional[Image.Image],
    dyb_native: int,
    honor_imgs: List[Optional[Image.Image]],
    deck_card_imgs: List[Image.Image],
    chal_sticker: Optional[Image.Image],
    uid_display: str,
    watermark: str,
    hide_deck_name: bool = False,
    power_display_mode: str = "default_hidden",
) -> Image.Image:
    """在已绘制毛玻璃底层的 16:9 画布上按当前倍率同步合成全部前景卡片与文本。"""
    img = img.convert("RGBA")
    s = _v2_s
    hide_power = power_display_mode != "show"

    right_overall_dark = use_custom_bg and _v2_is_dark_region(
        img, (_V2_MID_X, _V2_RIGHT_Y, _V2_FAR_X + _V2_FAR_W, _V2_RIGHT_Y + _V2_RIGHT_H), threshold=132.0
    )

    if use_custom_bg:
        ink = {
            "primary": (20, 24, 34, 255),
            "secondary": (44, 52, 68, 255),
            "muted": (68, 76, 94, 255),
            "hairline": (255, 255, 255, 130),
            "hairline_dark": (25, 34, 52, 42),
            "soft_box": (246, 249, 255, 168 if right_overall_dark else 132),
            "soft_box_edge": (206, 218, 238, 78) if right_overall_dark else (170, 186, 212, 56),
            "bar_track": (40, 48, 68, 66),
            "use_halo": True,
        }
    else:
        ink = {
            "primary": (22, 26, 38, 255),
            "secondary": (46, 54, 72, 255),
            "muted": (72, 82, 102, 255),
            "hairline": (255, 255, 255, 125),
            "hairline_dark": (25, 34, 52, 34),
            "soft_box": (238, 243, 251, 165),
            "soft_box_edge": (166, 182, 208, 78),
            "bar_track": (44, 54, 74, 56),
            "use_halo": False,
        }

    # 1) 左侧竖卡（支持 WL2 / WL3 原生比例终章框与无框紧阴影默认态）
    frame_scaled = frame_native.resize((_V2_FRAME_OUTER_W, _V2_FRAME_OUTER_H), Image.Resampling.LANCZOS) if frame_native else None
    dyb = round(dyb_native * _V2_FRAME_SCALE)
    base_w = _V2_FRAME_OUTER_W - _V2_FRAME_DX_L - _V2_FRAME_DX_R
    base_h = _V2_FRAME_OUTER_H - _V2_FRAME_DY_T - dyb
    inset = max(1, round(_V2_NATIVE_PORTRAIT_INSET * _V2_FRAME_SCALE)) if frame_scaled else 0
    inner_w = base_w - 2 * inset
    inner_h = base_h - 2 * inset
    radius = round(_V2_NATIVE_PORTRAIT_RADIUS * _V2_FRAME_SCALE) if frame_scaled else s(22)

    fitted = ImageOps.fit(leader_portrait.convert("RGBA"), (inner_w, inner_h), method=Image.Resampling.LANCZOS, centering=(0.5, 0.22))
    grad = Image.new("RGBA", (inner_w, inner_h), (0, 0, 0, 0))
    dr_g = ImageDraw.Draw(grad)
    start_y = int(inner_h * 0.48)
    span = max(1, inner_h - start_y)
    for gy in range(start_y, inner_h):
        a = int(round(((gy - start_y) / span) ** 1.42 * 218))
        dr_g.line([(0, gy), (inner_w, gy)], fill=(12, 15, 26, a))
    fitted = Image.alpha_composite(fitted, grad)

    mask = Image.new("L", (inner_w, inner_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, inner_w - 1, inner_h - 1), radius=radius, fill=255)
    hero = Image.new("RGBA", (_V2_FRAME_OUTER_W, _V2_FRAME_OUTER_H), (0, 0, 0, 0))
    if frame_scaled is None:
        sh_im = Image.new("RGBA", (inner_w, inner_h), (0, 0, 0, 0))
        sh_im.paste((16, 22, 36, 255), (0, 0), mask)
        _v2_composite_shadow_box(hero, sh_im, (_V2_FRAME_DX_L, _V2_FRAME_DY_T), radius=s(8), offset=(0, s(4)), alpha=80)
    hero.paste(fitted, (_V2_FRAME_DX_L + inset, _V2_FRAME_DY_T + inset), mask)

    cx = _V2_FRAME_DX_L + base_w // 2
    y_bot = _V2_FRAME_DY_T + base_h - (s(42) if frame_scaled else s(30))

    target_mw = round(base_w * 0.84)
    # 头衔按 [主牌, 副牌1, 副牌2] 槽位排版；主牌为空或合成失败时，副牌仍按标准高度绘制，不顶替主牌拉伸。
    mh_raw = honor_imgs[0] if len(honor_imgs) > 0 else None
    sub_raws = [im for im in honor_imgs[1:3] if im is not None]
    if mh_raw is not None or sub_raws:
        honor_h = round(mh_raw.height * target_mw / mh_raw.width) if mh_raw is not None else round(80 * target_mw / 380)
        main_x0 = cx - target_mw // 2
        main_x1 = main_x0 + target_mw
        subs = [h.resize((round(h.width * honor_h / h.height), honor_h), Image.Resampling.LANCZOS) for h in sub_raws]
        if subs:
            sy_sub = y_bot - honor_h
            if len(subs) == 2:
                if subs[0].width + subs[1].width + s(10) > target_mw:
                    sc = (target_mw - s(10)) / (subs[0].width + subs[1].width)
                    subs = [s_im.resize((round(s_im.width * sc), round(s_im.height * sc)), Image.Resampling.LANCZOS) for s_im in subs]
                    sy_sub = y_bot - subs[0].height
                _v2_composite_shadow_box(hero, subs[0], (main_x0, sy_sub), radius=s(3), offset=(0, s(2)), alpha=105)
                _v2_composite_shadow_box(hero, subs[1], (main_x1 - subs[1].width, sy_sub), radius=s(3), offset=(0, s(2)), alpha=105)
            else:
                _v2_composite_shadow_box(hero, subs[0], (cx - subs[0].width // 2, sy_sub), radius=s(3), offset=(0, s(2)), alpha=105)
            y_bot = sy_sub - (s(7) if mh_raw is not None else s(13))
        if mh_raw is not None:
            mh = mh_raw.resize((target_mw, honor_h), Image.Resampling.LANCZOS)
            sy_main = y_bot - mh.height
            _v2_composite_shadow_box(hero, mh, (main_x0, sy_main), radius=s(3), offset=(0, s(2)), alpha=105)
            y_bot = sy_main - s(13)

    lv_raw = ctx.static_imgs.get("lv_rank_bg.png").convert("RGBA")
    lv_w = s(158)
    lv_h = round(lv_raw.height * lv_w / lv_raw.width)
    ly = y_bot - lv_h
    lx = cx - lv_w // 2
    hero.alpha_composite(lv_raw.resize((lv_w, lv_h), Image.Resampling.LANCZOS), (lx, ly))
    f_lv = get_font(DEFAULT_FONT, round(30 * lv_w / 180))
    ImageDraw.Draw(hero).text(
        (lx + round(112 * lv_w / 180), ly + lv_h // 2 - 1),
        str(basic_profile["user"]["rank"]),
        font=f_lv,
        fill=WHITE,
        anchor="lm",
    )
    y_bot = ly - s(9)

    _v2_draw_shadow_text(hero, (cx, y_bot), uid_display, get_font(DEFAULT_FONT, s(15)), (236, 241, 250, 255), offset=(1, 1), anchor="md")
    y_bot -= s(28)
    draw_unity_richtext_single_line_centered(
        hero,
        cx,
        y_bot,
        truncate(basic_profile["user"]["name"], 64),
        base_size=s(29),
        max_w=base_w - s(44),
        default_color=WHITE,
        default_bold=True,
        on_light_glass=False,
        force_shadow=(0, 0, 0, 195),
    )

    if frame_scaled is not None:
        hero.alpha_composite(frame_scaled, (0, 0))
    else:
        _v2_draw_rounded_fill(
            hero,
            (_V2_FRAME_DX_L, _V2_FRAME_DY_T, _V2_FRAME_DX_L + base_w - 1, _V2_FRAME_DY_T + base_h - 1),
            radius=radius,
            fill=(0, 0, 0, 0),
            outline=(24, 30, 48, 38),
            width=1,
        )
    img.alpha_composite(hero, (_V2_FRAME_X, _V2_FRAME_Y))

    # 2) 中列顶：简介卡（支持 Unity 富文本，空简介且无推特时居中显示队长所属团徽）
    gap_y = s(16)
    m1_y, m1_h = _V2_RIGHT_Y, s(180)
    m2_y, m2_h = m1_y + m1_h + gap_y, s(322)
    m3_y, m3_h = m2_y + m2_h + gap_y, _V2_RIGHT_Y + _V2_RIGHT_H - (m2_y + m2_h + gap_y)
    r1_y, r1_h = _V2_RIGHT_Y, s(180)
    r2_y, r2_h = r1_y + r1_h + gap_y, _V2_RIGHT_Y + _V2_RIGHT_H - (r1_y + r1_h + gap_y)

    user_profile = basic_profile.get("userProfile") or {}
    raw_word = user_profile.get("word") or ""
    twitter = (user_profile.get("twitterId") or "").strip()
    bx, by, bw_in, bh_in = _V2_MID_X + s(24), m1_y + s(20), _V2_MID_W - s(48), m1_h - s(40)
    cur_y, rem_h = by, bh_in
    if twitter:
        ph = s(26)
        f_tw = get_font(DEFAULT_FONT, s(14))
        tw_txt = f"@ {twitter}"
        x_sz = s(14)
        pw = int(round(s(10) + s(15) + s(6) + get_text_width(f_tw, tw_txt) + s(10)))
        _v2_draw_rounded_fill(img, (bx, cur_y, bx + pw, cur_y + ph), radius=s(6), fill=ink["soft_box"], outline=ink["soft_box_edge"], width=1)
        x_ic = ctx.static_imgs.get("x_icon.png").resize((x_sz, x_sz), Image.Resampling.LANCZOS).convert("RGBA")
        img.alpha_composite(x_ic, (bx + s(10), cur_y + (ph - x_sz) // 2))
        _v2_draw_crisp_text(img, (bx + s(30), cur_y + ph // 2), tw_txt, f_tw, ink["primary"], halo=False, anchor="lm")
        cur_y += ph + s(12)
        rem_h = (by + bh_in) - cur_y

    if raw_word.strip():
        plain_len = len(re.sub(r"<[^>]+>", "", raw_word).strip())
        has_size_tag = bool(re.search(r"<size\s*=", raw_word, re.I))
        if not twitter and not has_size_tag and "\n" not in raw_word and plain_len <= 18:
            bio_base = s(26)
        elif plain_len > 65 or raw_word.count("\n") >= 3:
            bio_base = s(21)
        else:
            bio_base = s(24)
        # 签名字号较大，降低暗底阈值避免灰蓝毛玻璃误翻白字；真暗底时采用柔和白配合轻投影。
        bio_dark = _v2_is_dark_region(img, (bx, cur_y, bx + bw_in, by + bh_in), threshold=118.0)
        draw_unity_richtext_multiline_box(
            img,
            bx,
            cur_y,
            bw_in,
            rem_h,
            raw_word,
            base_size=bio_base,
            default_color=(236, 241, 250, 245) if bio_dark else ink["primary"],
            on_light_glass=not bio_dark,
            center_if_single_line=True,
            min_size=s(14),
            max_size=s(62),
        )
    elif not twitter:
        logo = get_unit_logo(unit).convert("RGBA")
        lh = min(s(76), bh_in - s(18))
        lw = round(logo.width * lh / logo.height)
        logo = logo.resize((lw, lh), Image.Resampling.LANCZOS)
        logo.putalpha(logo.getchannel("A").point(lambda v: int(v * 0.68)))
        img.alpha_composite(logo, (bx + (bw_in - lw) // 2, by + (bh_in - lh) // 2))

    # 3) 中列中：6×3 乐曲完成表 + 斜切白缎带「协力实绩」+ 官方图标 MVP / SUPER STAR
    diffs = list(DIFF_COLORS.items())
    diff_count = basic_profile.get("userMusicDifficultyClearCount") or []
    ic_sz, ic_gap, col_gap, col_w = s(26), s(12), s(8), s(94)
    table_w = ic_sz + ic_gap + col_w * 6 + col_gap * 5
    x0 = _V2_MID_X + (_V2_MID_W - table_w) // 2
    hdr_h, row_h, row_gap = s(32), s(42), s(14)
    y0 = m2_y + s(24)
    grid_x = x0 + ic_sz + ic_gap
    f_diff = get_font(DEFAULT_BOLD_FONT, s(15))
    f_num = get_font(DEFAULT_FONT, s(22))

    dr = ImageDraw.Draw(img)
    for j, (diff, color) in enumerate(diffs):
        col_x = grid_x + j * (col_w + col_gap)
        _v2_draw_rounded_fill(img, (col_x, y0, col_x + col_w, y0 + hdr_h), radius=s(6), fill=color)
        dr.text((col_x + col_w // 2, y0 + hdr_h // 2), diff.upper(), font=f_diff, fill=WHITE, anchor="mm")

    rows = [
        ("icon_clear.png", "liveClear", "clear"),
        ("icon_fc.png", "fullCombo", "fc"),
        ("icon_ap.png", "allPerfect", "ap"),
    ]
    rows_top = y0 + hdr_h + s(13)
    m2_top_dark = use_custom_bg and _v2_is_dark_region(img, (grid_x, rows_top, x0 + table_w, rows_top + 3 * row_h + 2 * row_gap))
    a_even = (166 if m2_top_dark else 132) if use_custom_bg else 160
    a_odd = (122 if m2_top_dark else 82) if use_custom_bg else 112
    cell_border = ((200, 214, 236, 68) if m2_top_dark else (166, 182, 208, 48)) if use_custom_bg else (166, 182, 208, 72)
    for i, (icon_fn, field, res_key) in enumerate(rows):
        ry = rows_top + i * (row_h + row_gap)
        ic = ctx.static_imgs.get(icon_fn).resize((ic_sz, ic_sz), Image.Resampling.LANCZOS).convert("RGBA")
        img.alpha_composite(ic, (x0, ry + (row_h - ic_sz) // 2))
        for j, (diff, _) in enumerate(diffs):
            col_x = grid_x + j * (col_w + col_gap)
            cell_fill = (244, 248, 254, a_even) if j % 2 == 0 else (238, 243, 251, a_odd)
            _v2_draw_rounded_fill(img, (col_x, ry, col_x + col_w, ry + row_h), radius=s(6), fill=cell_fill, outline=cell_border, width=1)
            row_item = find_by(diff_count, "musicDifficultyType", diff)
            val = int(row_item.get(field, 0)) if row_item else 0
            _v2_draw_shadow_text(
                img,
                (col_x + col_w // 2, ry + row_h // 2),
                str(val),
                f_num,
                PLAY_RESULT_COLORS["not_clear"],
                shadow=PLAY_RESULT_COLORS[res_key],
                offset=(1, 1),
                anchor="mm",
            )

    sep_y = rows_top + 3 * row_h + 2 * row_gap + s(20)
    _v2_draw_alpha_line(img, (x0, sep_y), (x0 + table_w, sep_y), ink["hairline_dark"], width=1)
    _v2_draw_alpha_line(img, (x0, sep_y + 1), (x0 + table_w, sep_y + 1), ink["hairline"], width=1)

    foot_cy = sep_y + (m2_y + m2_h - sep_y) // 2
    rib_h = s(28)
    _v2_draw_pjsk_ribbon(
        img, x=_V2_MID_X, y=foot_cy - rib_h // 2, w_top=s(124), h=rib_h, slant=s(12),
        text="协力实绩", font=get_font(DEFAULT_BOLD_FONT, s(14)), text_x=x0 + s(2), text_color=_V2_SLATE_TEXT,
        fill=ink["soft_box"], outline=ink["soft_box_edge"],
    )

    f_val = get_font(DEFAULT_BOLD_FONT, s(25))
    f_u = get_font(DEFAULT_FONT, s(14))
    f_badge = get_font(DEFAULT_BOLD_FONT, s(14))
    rx = x0 + table_w
    pill_h = s(28)
    pill_r = pill_h // 2

    # 默认团体背景采用高模糊与高不透明度毛玻璃，使用 118.0 保持全卡深色字统一；自定义底图局部纹理复杂，保留 138.0 保障小字对比度。
    region_dark_thr = 138.0 if use_custom_bg else 118.0
    coop_dark = _v2_is_dark_region(img, (_V2_MID_X + s(170), sep_y, x0 + table_w, m2_y + m2_h), threshold=region_dark_thr)
    coop_val_col = (248, 250, 255, 255) if coop_dark else _V2_SLATE_TEXT
    coop_unit_col = (218, 226, 240, 255) if coop_dark else ink["muted"]
    coop_sh = (8, 12, 24, 175) if coop_dark else None
    coop_halo = (not coop_dark) and ink["use_halo"]

    ss_s = str(stats["super_star"])
    uw = get_text_width(f_u, "次")
    vw = get_text_width(f_val, ss_s)
    _v2_draw_crisp_text(img, (rx, foot_cy + s(2)), "次", f_u, coop_unit_col, halo=coop_halo, anchor="rm", shadow=coop_sh, shadow_offset=(1, 1))
    rx -= uw + s(4)
    _v2_draw_crisp_text(img, (rx, foot_cy - 1), ss_s, f_val, coop_val_col, halo=coop_halo, anchor="rm", shadow=coop_sh, shadow_offset=(1, 2))
    rx -= vw + s(10)

    ss_txt = "SUPER STAR"
    star_sz = s(19)
    ss_pw = s(7) + star_sz + s(6) + get_text_width(f_badge, ss_txt) + s(11)
    ss_px0 = int(round(rx - ss_pw))
    _v2_draw_rounded_fill(img, (ss_px0, foot_cy - pill_h // 2, int(round(rx)), foot_cy + pill_h // 2), radius=pill_r, fill=(230, 243, 255, 200))
    star_ic = ctx.static_imgs.get("icon_superstar.png").resize((star_sz, star_sz), Image.Resampling.LANCZOS).convert("RGBA")
    img.alpha_composite(star_ic, (ss_px0 + s(7), foot_cy - star_sz // 2))
    _v2_draw_crisp_text(img, (ss_px0 + s(7) + star_sz + s(6), foot_cy), ss_txt, f_badge, (62, 82, 142, 255), halo=False, anchor="lm")
    rx = ss_px0 - s(24)

    mvp_s = str(stats["mvp"])
    vw2 = get_text_width(f_val, mvp_s)
    _v2_draw_crisp_text(img, (rx, foot_cy + s(2)), "次", f_u, coop_unit_col, halo=coop_halo, anchor="rm", shadow=coop_sh, shadow_offset=(1, 1))
    rx -= uw + s(4)
    _v2_draw_crisp_text(img, (rx, foot_cy - 1), mvp_s, f_val, coop_val_col, halo=coop_halo, anchor="rm", shadow=coop_sh, shadow_offset=(1, 2))
    rx -= vw2 + s(10)

    mvp_txt = "MVP"
    mvp_tw = get_text_width(f_badge, mvp_txt)
    circ_r = s(11)
    circ_d = circ_r * 2
    mvp_pw = s(4) + circ_d + s(9) + mvp_tw + s(11)
    mvp_px0 = int(round(rx - mvp_pw))
    _v2_draw_rounded_fill(img, (mvp_px0, foot_cy - pill_h // 2, int(round(rx)), foot_cy + pill_h // 2), radius=pill_r, fill=(255, 241, 200, 210))
    _v2_draw_rounded_fill(img, (mvp_px0 + s(4), foot_cy - circ_r, mvp_px0 + s(4) + circ_d, foot_cy + circ_r), radius=circ_r, fill=(236, 178, 48, 242))
    tr_sz = s(14)
    tr_ic = ctx.static_imgs.get("icon_mvp.png").resize((tr_sz, tr_sz), Image.Resampling.LANCZOS).convert("RGBA")
    img.alpha_composite(tr_ic, (mvp_px0 + s(4) + (circ_d - tr_sz) // 2, foot_cy - tr_sz // 2))
    _v2_draw_crisp_text(img, (round((mvp_px0 + s(4) + circ_d + rx) / 2), foot_cy), mvp_txt, f_badge, (154, 94, 12, 255), halo=False, anchor="mm")

    # 4) 中列底：当前组合卡 + 综合力胶囊 + 无白线无缝构成条
    dx0, dy0 = _V2_MID_X + s(20), m3_y + s(20)
    dw_in = _V2_MID_W - s(40)
    if hide_deck_name:
        deck_id = stats.get("deck_id")
        deck_title = f"队伍{deck_id}" if deck_id is not None else "当前队伍"
    else:
        deck_title = stats["deck_name"] or "当前组合"

    title_right_limit = dx0 + dw_in
    if not hide_power and stats["total_power"] > 0:
        f_tp_lbl, f_tp_val = get_font(DEFAULT_FONT, s(14)), get_font(DEFAULT_BOLD_FONT, s(19))
        tp_val = f"{stats['total_power']:,}"
        tp_pw = int(round(s(14) + get_text_width(f_tp_lbl, "综合力") + s(8) + get_text_width(f_tp_val, tp_val) + s(14)))
        tp_x = dx0 + dw_in - tp_pw
        title_right_limit = tp_x - s(16)
        _v2_draw_rounded_fill(img, (tp_x, dy0 - 1, dx0 + dw_in, dy0 + s(29)), radius=s(8), fill=ink["soft_box"], outline=ink["soft_box_edge"], width=1)
        _v2_draw_crisp_text(img, (tp_x + s(14), dy0 + s(14)), "综合力", f_tp_lbl, ink["secondary"], halo=False, anchor="lm")
        _v2_draw_crisp_text(img, (dx0 + dw_in - s(14), dy0 + s(14)), tp_val, f_tp_val, _V2_SLATE_TEXT, halo=False, anchor="rm")

    f_deck = get_font(DEFAULT_BOLD_FONT, s(19))
    max_title_w = max(s(80), title_right_limit - dx0)
    if get_text_width(f_deck, deck_title) > max_title_w:
        trimmed = deck_title
        while trimmed and get_text_width(f_deck, trimmed + "…") > max_title_w:
            trimmed = trimmed[:-1]
        deck_title = (trimmed + "…") if trimmed else deck_title[:1]

    deck_title_dark = _v2_is_dark_region(img, (dx0, dy0, dx0 + s(260), dy0 + s(32)), threshold=region_dark_thr)
    _v2_draw_crisp_text(
        img,
        (dx0, dy0 + s(14)),
        deck_title,
        f_deck,
        (236, 241, 250, 245) if deck_title_dark else ink["primary"],
        halo=(not deck_title_dark) and ink["use_halo"],
        anchor="lm",
        shadow=(8, 12, 24, 82) if deck_title_dark else None,
        shadow_offset=(0, 1),
    )

    csz = s(122)
    cgap = (dw_in - csz * 5) // 4
    total_cw = csz * 5 + cgap * 4
    cx_start = dx0 + (dw_in - total_cw) // 2
    cy0 = dy0 + s(46)
    for i, cimg in enumerate(deck_card_imgs[:5]):
        _v2_composite_shadow_box(img, cimg.resize((csz, csz), Image.Resampling.LANCZOS), (cx_start + i * (csz + cgap), cy0), radius=s(5), offset=(0, s(3)), alpha=105)

    tp_show = [x for x in stats["tp_parts"] if x[1] > 0]
    if hide_power:
        hint_top = cy0 + csz + s(8)
        hint_bot = m3_y + m3_h - s(8)
        hint_cy = (hint_top + hint_bot) // 2
        hint_dark = _v2_is_dark_region(img, (dx0, hint_top, dx0 + dw_in, hint_bot), threshold=region_dark_thr)
        power_hint = (
            "综合力构成已隐藏"
            if power_display_mode == "hidden"
            else "综合力及构成默认隐藏，可发送 /显示综合力 开启"
        )
        _v2_draw_crisp_text(
            img,
            (dx0 + dw_in // 2, hint_cy),
            power_hint,
            get_font(DEFAULT_FONT, s(18)),
            (234, 240, 252, 235) if hint_dark else (54, 62, 82, 232),
            halo=False,
            anchor="mm",
            shadow=(8, 12, 24, 96) if hint_dark else None,
            shadow_offset=(0, 1),
        )
    elif tp_show:
        by0 = cy0 + csz + s(20)
        bar_h = s(10)
        leg_dark = _v2_is_dark_region(img, (dx0, by0 - s(2), dx0 + dw_in, m3_y + m3_h - s(8)), threshold=region_dark_thr)
        _v2_draw_segmented_smooth_bar(
            img,
            (dx0, by0, dx0 + dw_in, by0 + bar_h),
            radius=bar_h // 2,
            segments=[(v, c) for _, v, c in tp_show],
            track_fill=(220, 232, 252, 62) if leg_dark else ink["bar_track"],
        )
        f_leg = get_font(DEFAULT_BOLD_FONT, s(13))
        sw_sz = s(10)
        leg_items = [(lbl, f"{lbl} {val:,}", col, sw_sz + s(6) + get_text_width(f_leg, f"{lbl} {val:,}")) for lbl, val, col in tp_show]
        gap_leg = (dw_in - sum(x[3] for x in leg_items)) / max(1, len(leg_items) - 1) if len(leg_items) > 1 else 0
        leg_col = (255, 255, 255, 255) if leg_dark else (36, 44, 60, 255)
        leg_sh = (8, 12, 24, 115) if leg_dark else ((255, 255, 255, 85) if use_custom_bg else None)
        sw_outline = (255, 255, 255, 165) if leg_dark else None
        row_cy = by0 + bar_h + s(21)
        lx = float(dx0)
        for lbl, txt, col, item_w in leg_items:
            ix = round(lx)
            dot_col = _V2_LIFTED_TP_DOT_COLORS.get(lbl, col) if leg_dark else col
            _v2_draw_rounded_fill(img, (ix, row_cy - sw_sz // 2, ix + sw_sz, row_cy + sw_sz - sw_sz // 2), radius=s(3), fill=dot_col, outline=sw_outline, width=1)
            _v2_draw_crisp_text(img, (ix + sw_sz + s(6), row_cy), txt, f_leg, leg_col, halo=False, anchor="lm", shadow=leg_sh, shadow_offset=(0, 1))
            lx += item_w + gap_leg

    # 5) 右列顶：CHALLENGE LIVE（无圆形遮罩，SD 贴纸垂直居中）
    if chal_sticker is not None:
        st_src = chal_sticker.convert("RGBA")
        bbox = st_src.getbbox()
        if bbox:
            st_src = st_src.crop(bbox)
        sc = min(s(94) / max(1, st_src.width), min(r1_h - s(38), s(130)) / max(1, st_src.height))
        sw, sh = max(1, round(st_src.width * sc)), max(1, round(st_src.height * sc))
        st_im = st_src.resize((sw, sh), Image.Resampling.LANCZOS)
        layer = Image.new("RGBA", (_V2_FAR_W, r1_h), (0, 0, 0, 0))
        sx = max(s(10), s(64) - sw // 2)
        sy = (r1_h - sh) // 2
        _v2_composite_shadow_box(layer, st_im, (sx, sy), radius=s(3), offset=(0, s(2)), alpha=45)
        card_mask = Image.new("L", (_V2_FAR_W, r1_h), 0)
        ImageDraw.Draw(card_mask).rounded_rectangle((0, 0, _V2_FAR_W - 1, r1_h - 1), radius=s(15), fill=255)
        layer.putalpha(Image.composite(layer.getchannel("A"), Image.new("L", (_V2_FAR_W, r1_h), 0), card_mask))
        img.alpha_composite(layer, (_V2_FAR_X, r1_y))

    crx = _V2_FAR_X + s(132)
    crw = _V2_FAR_X + _V2_FAR_W - crx - s(18)
    cry = r1_y + s(25)
    ch_tag_w, ch_tag_h = s(136), s(25)
    _v2_draw_rounded_fill(img, (crx, cry, crx + ch_tag_w, cry + ch_tag_h), radius=s(6), fill=_V2_SLATE)
    ImageDraw.Draw(img).text((crx + ch_tag_w // 2, cry + ch_tag_h // 2), "CHALLENGE LIVE", font=get_font(DEFAULT_BOLD_FONT, s(12)), fill=WHITE, anchor="mm")

    st_w, st_lbl_w = s(100), s(54)
    st_x = crx + crw - st_w
    _v2_draw_rounded_fill(img, (st_x, cry, crx + crw, cry + ch_tag_h), radius=s(6), fill=ink["soft_box"], outline=ink["soft_box_edge"], width=1)
    _v2_draw_rounded_fill(img, (st_x, cry, st_x + st_lbl_w, cry + ch_tag_h), radius=s(6), fill=_V2_SLATE)
    ImageDraw.Draw(img).text((st_x + st_lbl_w // 2, cry + ch_tag_h // 2), "STAGE", font=get_font(DEFAULT_BOLD_FONT, s(11)), fill=WHITE, anchor="mm")
    ImageDraw.Draw(img).text((st_x + st_lbl_w + (st_w - st_lbl_w) // 2, cry + ch_tag_h // 2), str(stats["chal_rank"]), font=get_font(DEFAULT_BOLD_FONT, s(16)), fill=_V2_SLATE_TEXT, anchor="mm")

    sbox_y, sbox_h = cry + s(38), s(58)
    _v2_draw_rounded_fill(img, (crx, sbox_y, crx + crw, sbox_y + sbox_h), radius=s(9), fill=ink["soft_box"], outline=ink["soft_box_edge"], width=1)
    _v2_draw_crisp_text(img, (crx + s(12), sbox_y + sbox_h // 2), "HIGH SCORE", get_font(DEFAULT_BOLD_FONT, s(14)), ink["secondary"], halo=False, anchor="lm")
    _v2_draw_crisp_text(img, (crx + crw - s(14), sbox_y + sbox_h // 2), f"{stats['chal_score']:,}", get_font(DEFAULT_BOLD_FONT, s(28)), _V2_SLATE_TEXT, halo=False, anchor="rm")

    gy, gh = sbox_y + sbox_h + s(15), s(8)
    ratio = min(1.0, stats["chal_score"] / 3_000_000)
    chal_scale_dark = _v2_is_dark_region(img, (crx, gy - s(2), crx + crw, gy + s(26)), threshold=region_dark_thr)
    _v2_draw_rounded_fill(img, (crx, gy, crx + crw, gy + gh), radius=gh // 2, fill=(220, 232, 252, 58) if chal_scale_dark else ink["bar_track"])
    if stats["chal_score"] > 0:
        fill_w = max(s(8), round((crw - 2) * ratio))
        _v2_draw_gradient_bar(img, (crx + 1, gy + 1, crx + 1 + fill_w, gy + gh - 1), radius=max(1, gh // 2 - 1), c1=_V2_TEAL, c2=_V2_TEAL_LIGHT)
    chal_lbl_col = (228, 236, 250, 255) if chal_scale_dark else ink["muted"]
    chal_lbl_sh = (8, 12, 24, 165) if chal_scale_dark else None
    chal_lbl_halo = (not chal_scale_dark) and ink["use_halo"]
    for frac, lbl, anc in [(0.0, "0", "la"), (1 / 3, "1M", "ma"), (2 / 3, "2M", "ma"), (1.0, "3M", "ra")]:
        _v2_draw_crisp_text(img, (crx + round(crw * frac), gy + s(12)), lbl, get_font(DEFAULT_FONT, s(11)), chal_lbl_col, halo=chal_lbl_halo, anchor=anc, shadow=chal_lbl_sh, shadow_offset=(1, 1))

    # 6) 右列底：CHARACTER RANK（斜切白缎带 + 右沿齐平暖金胶囊 + 轻盈最高高亮）
    gw, gh_ic, hgap = s(95), s(48), s(8)
    grid_w = gw * 4 + hgap * 3
    cr_x0 = _V2_FAR_X + (_V2_FAR_W - grid_w) // 2
    vis_left = cr_x0 + s(4)
    vis_right = cr_x0 + grid_w - s(3)
    hy = r2_y + s(18)

    _v2_draw_pjsk_ribbon(
        img, x=_V2_FAR_X, y=hy, w_top=s(182), h=rib_h, slant=s(13),
        text="CHARACTER RANK", font=get_font(DEFAULT_BOLD_FONT, s(13)), text_x=vis_left, text_color=_V2_SLATE_TEXT,
        fill=ink["soft_box"], outline=ink["soft_box_edge"],
    )

    top_txt = f"最高 Lv.{stats['top_rank']}"
    f_top = get_font(DEFAULT_BOLD_FONT, s(12))
    tw = int(round(get_text_width(f_top, top_txt))) + s(22)
    top_pill_pad = s(2)
    top_pill_r = (rib_h - top_pill_pad * 2) // 2
    _v2_draw_gradient_bar(img, (vis_right - tw, hy + top_pill_pad, vis_right, hy + rib_h - top_pill_pad), radius=top_pill_r, c1=(255, 244, 198, 240), c2=(250, 212, 112, 240))
    _v2_draw_rounded_fill(img, (vis_right - tw, hy + top_pill_pad, vis_right, hy + rib_h - top_pill_pad), radius=top_pill_r, fill=(0, 0, 0, 0), outline=(226, 166, 42, 165), width=1)
    ImageDraw.Draw(img).text((vis_right - tw // 2, hy + rib_h // 2), top_txt, font=f_top, fill=(138, 76, 8, 255), anchor="mm")

    f_rk = get_font(DEFAULT_FONT, s(20))
    f_rk_top = get_font(DEFAULT_BOLD_FONT, s(22))

    def _place_cr_badge(ch: str, bx_i: int, by_i: int):
        rk = stats["ranks"][ch]
        is_top = ch == stats["top_chara"] and stats["top_rank"] > 0
        if is_top:
            ic_raw = ctx.static_imgs.get(f"chara_rank_icon/{ch}.png").convert("RGBA")
            top_im, gpad = _v2_make_top_cr_badge(ic_raw, gw, gh_ic)
            img.alpha_composite(top_im, (bx_i - gpad, by_i - gpad))
        else:
            img.alpha_composite(_v2_get_resized_cr_icon(ctx, ch, gw, gh_ic), (bx_i, by_i))
        col = (128, 62, 4, 255) if is_top else (42, 46, 58, 255)
        ImageDraw.Draw(img).text((bx_i + round(gw * 0.67), by_i + gh_ic // 2), str(rk), font=f_rk_top if is_top else f_rk, fill=col, anchor="mm")

    cur_cr_y = r2_y + s(60)
    vs_row_gap = s(10)
    for idx, ch in enumerate(_V2_UNITS_SPEC[0][1]):
        r_i, c_i = divmod(idx, 3)
        _place_cr_badge(ch, cr_x0 + c_i * (gw + hgap), cur_cr_y + r_i * (gh_ic + vs_row_gap))

    tot_x0 = cr_x0 + 3 * (gw + hgap) + s(4)
    tot_x1 = vis_right
    tot_y = cur_cr_y + s(6)
    tot_h = gh_ic * 2 + vs_row_gap - s(12)
    _v2_draw_rounded_fill(img, (tot_x0, tot_y, tot_x1, tot_y + tot_h), radius=s(12), fill=ink["soft_box"], outline=ink["soft_box_edge"], width=1)
    total_cr = sum(stats["ranks"].values())
    tot_cx = (tot_x0 + tot_x1) // 2
    _v2_draw_crisp_text(img, (tot_cx, tot_y + s(19)), "TOTAL CR", get_font(DEFAULT_BOLD_FONT, s(10)), ink["muted"], halo=False, anchor="mm")
    _v2_draw_crisp_text(img, (tot_cx, tot_y + s(48)), f"{total_cr:,}", get_font(DEFAULT_BOLD_FONT, s(22)), _V2_SLATE_TEXT, halo=False, anchor="mm")
    _v2_draw_crisp_text(img, (tot_cx, tot_y + s(75)), f"AVG {total_cr / 26:.1f}", get_font(DEFAULT_FONT, s(11)), ink["secondary"], halo=False, anchor="mm")

    cr_sep_y = cur_cr_y + gh_ic * 2 + vs_row_gap + s(22)
    _v2_draw_alpha_line(img, (vis_left, cr_sep_y), (vis_right, cr_sep_y), ink["hairline_dark"], width=1)
    _v2_draw_alpha_line(img, (vis_left, cr_sep_y + 1), (vis_right, cr_sep_y + 1), ink["hairline"], width=1)

    u_start = cr_sep_y + s(24)
    avail_h = (r2_y + r2_h - s(24)) - u_start
    row_step = (avail_h - gh_ic) // 4
    for ui, (_, members) in enumerate(_V2_UNITS_SPEC[1:]):
        ry = u_start + ui * row_step
        for mi, ch in enumerate(members):
            _place_cr_badge(ch, cr_x0 + mi * (gw + hgap), ry)

    _v2_draw_shadow_text(img, (s(1572), s(880)), watermark, get_font(DEFAULT_FONT, s(13)), (255, 255, 255, 235), shadow=(40, 44, 54, 210), offset=(1, 1), anchor="rm")
    return img


async def _compose_profile_image_v2(
    ctx: SekaiHandlerContext,
    basic_profile: dict,
    bg_settings: ProfileBgSettings,
    detail_profile: Optional[dict],
    avatar_info: PlayerAvatarInfo,
    pcards: List[dict],
) -> Image.Image:
    """绘制新版固定 16:9（2000×1125）个人信息卡片。"""
    uid = str(basic_profile["user"]["userId"])
    stats = _v2_extract_stats(basic_profile)
    use_custom_bg = bg_settings.image is not None

    # 并发加载头衔、主队卡牌、WL 竖卡框和挑战 Live 贴纸。
    honors = basic_profile.get("userProfileHonors") or []

    async def _safe_honor(h: Optional[dict], is_main: bool):
        if not h:
            return None
        try:
            return await compose_full_honor_image(ctx, h, is_main, basic_profile)
        except Exception:
            logger.print_exc("合成头衔图片失败")
            return None

    card_ids = [pcard["cardId"] for pcard in pcards if pcard]
    cards = await ctx.md.cards.collect_by_ids(card_ids)
    leader_card = cards[0] if cards else None
    leader_after = bool(pcards[0]["after_training"]) if pcards and pcards[0] else False

    deck_pairs = [
        (i, card, pcard)
        for i, (card, pcard) in enumerate(zip(cards, pcards))
        if card and pcard
    ]

    async def _load_v2_deck_cards():
        prepared = await prepare_assets({
            i: (lambda card=card, pcard=pcard: get_card_full_thumbnail(ctx, card, pcard=pcard, high_res=True))
            for i, card, pcard in deck_pairs
        })
        return [prepared[i] for i, _, _ in deck_pairs]

    deck_task = _load_v2_deck_cards()
    honors_task = batch_gather(
        _safe_honor(find_by(honors, "seq", 1), True),
        _safe_honor(find_by(honors, "seq", 2), False),
        _safe_honor(find_by(honors, "seq", 3), False),
    )
    frame_task = _load_v2_vertical_frame(ctx, uid, detail_profile, avatar_info.cid)
    chal_task = _load_v2_challenge_sticker(ctx, stats["chal_cid"])
    portrait_task = _load_v2_leader_portrait(
        ctx, leader_card, leader_after, None, return_none_on_miss=True
    )

    deck_card_imgs, honor_raws, (frame_native, dyb_native), chal_sticker, leader_portrait = await batch_gather(
        deck_task, honors_task, frame_task, chal_task, portrait_task
    )
    # 保留固定三槽位，避免主牌为空时副牌前移顶替主牌位。
    honor_imgs = list(honor_raws)
    if leader_portrait is None:
        leader_portrait = (
            deck_card_imgs[0].convert("RGBA")
            if deck_card_imgs
            else Image.new("RGBA", (367, 814), (48, 54, 72, 255))
        )

    if use_custom_bg:
        fitted_bg = ImageOps.fit(
            bg_settings.image.convert("RGB"), (_V2_CANVAS_W, _V2_CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5)
        )
    else:
        fitted_bg = _v2_get_fitted_unit_bg(avatar_info.unit)

    gap_y = _v2_s(16)
    m1_y, m1_h = _V2_RIGHT_Y, _v2_s(180)
    m2_y, m2_h = m1_y + m1_h + gap_y, _v2_s(322)
    m3_y, m3_h = m2_y + m2_h + gap_y, _V2_RIGHT_Y + _V2_RIGHT_H - (m2_y + m2_h + gap_y)
    r1_y, r1_h = _V2_RIGHT_Y, _v2_s(180)
    r2_y, r2_h = r1_y + r1_h + gap_y, _V2_RIGHT_Y + _V2_RIGHT_H - (r1_y + r1_h + gap_y)
    glass_blur = max(1, round(bg_settings.blur * _V2_SCALE)) if bg_settings.blur > 0 else 0
    glass_radius = _v2_s(15)

    p = Painter(size=(_V2_CANVAS_W, _V2_CANVAS_H))
    p.paste(fitted_bg, (0, 0), (_V2_CANVAS_W, _V2_CANVAS_H))
    for box_pos, box_sz in [
        ((_V2_MID_X, m1_y), (_V2_MID_W, m1_h)),
        ((_V2_MID_X, m2_y), (_V2_MID_W, m2_h)),
        ((_V2_MID_X, m3_y), (_V2_MID_W, m3_h)),
        ((_V2_FAR_X, r1_y), (_V2_FAR_W, r1_h)),
        ((_V2_FAR_X, r2_y), (_V2_FAR_W, r2_h)),
    ]:
        p.blurglass_roundrect(box_pos, box_sz, (255, 255, 255, bg_settings.alpha), radius=glass_radius, blur=glass_blur)
    glass_canvas = await p.get()

    uid_display = f"{ctx.region.upper()}: {process_hide_uid(ctx, basic_profile['user']['userId'], keep=6)}"
    update_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    wm_body = get_redesigned_watermark()
    watermark = f"DT: {update_time}  {wm_body}"
    if use_custom_bg:
        watermark += "  This background is user-uploaded."
    target_qid = _resolve_profile_target_qid(ctx)
    hide_deck_name = is_user_hide_deck_name(ctx, target_qid)
    power_display_mode = get_user_power_display_mode(ctx, target_qid)

    return await run_in_pool(
        _v2_draw_foreground,
        glass_canvas,
        ctx,
        basic_profile,
        stats,
        avatar_info.unit,
        use_custom_bg,
        leader_portrait,
        frame_native,
        dyb_native,
        honor_imgs,
        deck_card_imgs,
        chal_sticker,
        uid_display,
        watermark,
        hide_deck_name,
        power_display_mode,
    )


_DETAIL_PROFILE_UNSET = object()


async def compose_profile_image(
    ctx: SekaiHandlerContext,
    basic_profile: dict,
    vertical: bool = None,
    legacy: bool = None,
    *,
    bg_settings: ProfileBgSettings = None,
    detail_profile: Any = _DETAIL_PROFILE_UNSET,
) -> Image.Image:
    """按玩家偏好或本次指令参数绘制新版 16:9、旧版横屏或竖版个人信息图片。"""
    uid = str(basic_profile['user']['userId'])

    decks = basic_profile['userDeck']
    pcards = [find_by(basic_profile['userCards'], 'cardId', decks[f'member{i}']) for i in range(1, 6)]
    for pcard in pcards:
        pcard['after_training'] = pcard['defaultImage'] == "special_training" and pcard['specialTrainingStatus'] == "done"

    async def _get_bg():
        return bg_settings if bg_settings is not None else await get_profile_bg_settings(ctx)

    async def _get_detail():
        if detail_profile is not _DETAIL_PROFILE_UNSET:
            return detail_profile
        dp, _ = await get_detailed_profile(
            ctx, ctx.user_id, raise_exc=False, ignore_hide=True,
            filter=['upload_time', 'userPlayerFrames'],
            strict=False,
        )
        return dp

    bg_settings, detail_profile, avatar_info = await asyncio.gather(
        _get_bg(),
        _get_detail(),
        get_player_avatar_info_by_basic_profile(ctx, basic_profile),
    )

    if vertical is True:
        use_vertical, use_legacy = True, False
    elif legacy is True:
        use_vertical, use_legacy = False, True
    elif vertical is False:
        use_vertical, use_legacy = False, bool(legacy) if legacy is not None else False
    elif legacy is False:
        use_vertical, use_legacy = False, False
    else:
        use_vertical, use_legacy = bg_settings.vertical, bg_settings.legacy

    if not use_vertical and not use_legacy:
        return await _compose_profile_image_v2(ctx, basic_profile, bg_settings, detail_profile, avatar_info, pcards)

    vertical = use_vertical

    bg = ImageBg(bg_settings.image, blur=False, fade=0) if bg_settings.image else random_unit_bg(avatar_info.unit)
    ui_bg = roundrect_bg(fill=(255, 255, 255, bg_settings.alpha), blurglass=True, blurglass_kwargs={'blur': bg_settings.blur})

    async def draw_honor():
        with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_padding((16, 0)):
            honors = basic_profile["userProfileHonors"]
            async def compose_honor_image_nothrow(*args):
                try: return await compose_full_honor_image(*args)
                except: 
                    logger.print_exc("合成头衔图片失败")
                    return None
            honor_imgs = await asyncio.gather(*[
                compose_honor_image_nothrow(ctx, find_by(honors, 'seq', 1), True, basic_profile),
                compose_honor_image_nothrow(ctx, find_by(honors, 'seq', 2), False, basic_profile),
                compose_honor_image_nothrow(ctx, find_by(honors, 'seq', 3), False, basic_profile)
            ])
            for img in honor_imgs:
                if img: 
                    ImageBox(img, size=(None, 48), shadow=True)

    # 在进入 Canvas 前预先并发准备主队 5 张卡图，避免在画布上下文中串行加载。
    legacy_card_ids = [pcard['cardId'] for pcard in pcards]
    legacy_cards = await ctx.md.cards.collect_by_ids(legacy_card_ids)
    legacy_deck_pairs = list(enumerate(zip(legacy_cards, pcards)))
    legacy_deck_prepared = await prepare_assets({
        i: (lambda card=card, pcard=pcard: get_card_full_thumbnail(ctx, card, pcard=pcard, high_res=True))
        for i, (card, pcard) in legacy_deck_pairs
    })
    legacy_deck_card_imgs = [legacy_deck_prepared[i] for i, _ in legacy_deck_pairs]

    async def draw_deck(vertical: bool):
        with HSplit().set_content_align('c').set_item_align('c').set_sep(6 if not vertical else 16).set_padding((16, 0)):
            for img in legacy_deck_card_imgs:
                ImageBox(img, size=(90, 90), image_size_mode='fill', shadow=True)

    # 按背景与毛玻璃透明度估算卡片底面亮度，用于原版复用 Unity 富文本时的默认深浅字色匹配。
    _bg_sample = bg.img.convert("RGB").resize((16, 16), Image.Resampling.BILINEAR)
    _px = list(_bg_sample.getdata())
    _bg_lum = sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b in _px) / max(1, len(_px))
    _eff_lum = _bg_lum * (1.0 - bg_settings.alpha / 255.0) + 255.0 * (bg_settings.alpha / 255.0)
    legacy_light_glass = _eff_lum >= 128.0
    legacy_text_color = (30, 34, 46, 255) if legacy_light_glass else (255, 255, 255, 255)
    legacy_name_shadow = (255, 255, 255, 130) if legacy_light_glass else (0, 0, 0, 175)

    # 个人信息部分
    async def draw_info(vertical: bool): 
        with VSplit().set_bg(ui_bg).set_content_align('c').set_item_align('c').set_sep(32).set_padding((32, 35)) as ret:
            # 名片
            with HSplit().set_content_align('c').set_item_align('c').set_sep(32).set_padding((32, 0)):
                frames = get_player_frames(ctx, uid, detail_profile)
                await get_avatar_widget_with_frame(ctx, avatar_info.img, 128, frames, uid=uid)

                with VSplit().set_content_align('c').set_item_align('l').set_sep(16):
                    game_data = basic_profile['user']
                    raw_name = truncate(game_data['name'], 64)
                    name_img, name_w, name_h = render_unity_richtext_single_line_image(
                        raw_name,
                        base_size=32,
                        max_w=280,
                        default_color=legacy_text_color,
                        default_bold=True,
                        on_light_glass=legacy_light_glass,
                        force_shadow=legacy_name_shadow,
                        scale=1.5,
                    )
                    ImageBox(name_img, size=(name_w, name_h))
                    TextBox(f"{ctx.region.upper()}: {process_hide_uid(ctx, game_data['userId'], keep=6)}", TextStyle(font=DEFAULT_FONT, size=20, color=ADAPTIVE_WB))
                    with Frame():
                        ImageBox(ctx.static_imgs.get("lv_rank_bg.png"), size=(180, None))
                        TextBox(f"{game_data['rank']}", TextStyle(font=DEFAULT_FONT, size=30, color=WHITE)).set_offset((110, 7))\
                        
            # 头衔（竖版）
            if vertical:
                await draw_honor()

            # 推特
            with Frame().set_content_align('l').set_w(450):
                tw_id = basic_profile['userProfile'].get('twitterId', '')
                tw_id_box = TextBox('        @ ' + tw_id, TextStyle(font=DEFAULT_FONT, size=20, color=ADAPTIVE_WB), line_count=1)
                tw_id_box.set_wrap(False).set_bg(ui_bg).set_line_sep(2).set_padding(10).set_w(300).set_content_align('l')
                x_icon = ctx.static_imgs.get("x_icon.png").resize((24, 24)).convert('RGBA')
                ImageBox(x_icon, image_size_mode='original').set_offset((16, 0))

            # 留言（复用 Unity 富文本渲染，兼容色码/字号/粗斜体并静默清洗未知标签）
            user_word = basic_profile['userProfile'].get('word', '') or ''
            word_img, word_w, word_h = render_unity_richtext_multiline_image(
                user_word,
                box_w=414,
                box_h=88,
                base_size=20,
                default_color=legacy_text_color,
                on_light_glass=legacy_light_glass,
                scale=1.5,
            )
            with Frame().set_bg(ui_bg).set_padding((18, 16)).set_w(450).set_content_align('lt'):
                ImageBox(word_img, size=(word_w, word_h))

            # 头衔（横版）
            if not vertical:
                await draw_honor()
            
            # 卡组（横版）
            if not vertical:
                await draw_deck(vertical)
            
        return ret

    # 打歌部分
    async def draw_play(vertical: bool): 
        with HSplit().set_content_align('c').set_item_align('t').set_sep(12).set_bg(ui_bg).set_padding(32) as ret:
            hs, vs, gw, gh = 8, 12, 90, 25
            with VSplit().set_sep(vs):
                Spacer(gh, gh)
                ImageBox(ctx.static_imgs.get(f"icon_clear.png"), size=(gh, gh))
                ImageBox(ctx.static_imgs.get(f"icon_fc.png"), size=(gh, gh))
                ImageBox(ctx.static_imgs.get(f"icon_ap.png"), size=(gh, gh))
            with Grid(col_count=6).set_sep(hsep=hs, vsep=vs):
                for diff, color in DIFF_COLORS.items():
                    t = TextBox(diff.upper(), TextStyle(font=DEFAULT_BOLD_FONT, size=16, color=WHITE))
                    t.set_bg(RoundRectBg(fill=color, radius=3)).set_size((gw, gh)).set_content_align('c')
                diff_count = basic_profile['userMusicDifficultyClearCount']
                scores = ['liveClear', 'fullCombo', 'allPerfect']
                play_result = ['clear', 'fc', 'ap']
                for i, score in enumerate(scores):
                    for j, diff in enumerate(DIFF_COLORS.keys()):
                        bg_color = (255, 255, 255, 150) if j % 2 == 0 else (255, 255, 255, 100)
                        count = find_by(diff_count, 'musicDifficultyType', diff)[score]
                        TextBox(str(count), TextStyle(
                                DEFAULT_FONT, 20, PLAY_RESULT_COLORS['not_clear'], use_shadow=True,
                                shadow_color=PLAY_RESULT_COLORS[play_result[i]], shadow_offset=1,
                            )).set_bg(RoundRectBg(fill=bg_color, radius=3)).set_size((gw, gh)).set_content_align('c')
        return ret
    
    # 养成部分
    async def draw_chara(vertical: bool):
        with VSplit().set_sep(16).set_item_bg(ui_bg) as ret:
            with Frame().set_content_align('rb'):
                hs, vs, gw, gh = 8, 7, 96, 48
                # 角色等级
                with Grid(col_count=6).set_sep(hsep=hs, vsep=vs).set_padding(32):
                    chara_list = [
                        "miku", "rin", "len", "luka", "meiko", "kaito", 
                        "ick", "saki", "hnm", "shiho", None, None,
                        "mnr", "hrk", "airi", "szk", None, None,
                        "khn", "an", "akt", "toya", None, None,
                        "tks", "emu", "nene", "rui", None, None,
                        "knd", "mfy", "ena", "mzk", None, None,
                    ]
                    for chara in chara_list:
                        if chara is None:
                            Spacer(gw, gh)
                            continue
                        cid = int(get_cid_by_nickname(chara))
                        rank = find_by(basic_profile['userCharacters'], 'characterId', cid)['characterRank']
                        with Frame().set_size((gw, gh)):
                            chara_img = ctx.static_imgs.get(f'chara_rank_icon/{chara}.png')
                            ImageBox(chara_img, size=(gw, gh), use_alphablend=True)
                            t = TextBox(str(rank), TextStyle(font=DEFAULT_FONT, size=20, color=(40, 40, 40, 255)))
                            t.set_size((60, 48)).set_content_align('c').set_offset((34, 0))
                
                # 挑战Live等级
                if 'userChallengeLiveSoloResult' in basic_profile:
                    solo_live_result = basic_profile['userChallengeLiveSoloResult']
                    if isinstance(solo_live_result, list):
                        solo_live_result = sorted(solo_live_result, key=lambda x: x['highScore'], reverse=True)[0]
                    cid, score = solo_live_result['characterId'], solo_live_result['highScore']
                    stages = find_by(basic_profile['userChallengeLiveSoloStages'], 'characterId', cid, mode='all')
                    stage_rank = max([stage['rank'] for stage in stages])
                    
                    with VSplit().set_content_align('c').set_item_align('c').set_padding((32, 64)).set_sep(12):
                        t = TextBox(f"CHALLENGE LIVE", TextStyle(font=DEFAULT_FONT, size=18, color=(50, 50, 50, 255)))
                        t.set_bg(roundrect_bg(radius=6)).set_padding((10, 7))
                        with Frame():
                            chara_img = ctx.static_imgs.get(f'chara_rank_icon/{get_character_first_nickname(cid)}.png')
                            ImageBox(chara_img, size=(100, 50), use_alphablend=True)
                            t = TextBox(str(stage_rank), TextStyle(font=DEFAULT_FONT, size=22, color=(40, 40, 40, 255)), overflow='clip')
                            t.set_size((50, 50)).set_content_align('c').set_offset((40, 0))
                        t = TextBox(f"SCORE {score}", TextStyle(font=DEFAULT_FONT, size=18, color=(50, 50, 50, 255)))
                        t.set_bg(roundrect_bg(radius=6)).set_padding((10, 7))

            # 卡组（竖版）
            if vertical:
                with Frame().set_content_align('c').set_padding(32):
                    await draw_deck(vertical)
        return ret

    if vertical is None:
        vertical = bg_settings.vertical

    with Canvas(bg=bg).set_padding(BG_PADDING) as canvas:
        if not vertical:
            with HSplit().set_content_align('lt').set_item_align('lt').set_sep(16):
                info_panel = await draw_info(vertical)
                with VSplit().set_content_align('c').set_item_align('c').set_sep(16):
                    play_panel = await draw_play(vertical)
                    chara_panel = await draw_chara(vertical)
                    right_panel = VSplit.get_current_widget()
                left_height = info_panel._get_self_size()[1]
                right_height = right_panel._get_self_size()[1]
                gap_count = max(1, len(info_panel.items) - 1)
                original_sep = info_panel.sep
                target_sep = max(0, original_sep + (right_height - left_height) // gap_count)
                info_panel.set_sep(target_sep)
                info_panel.set_h(max(right_height, left_height + (target_sep - original_sep) * gap_count))
                for panel in (info_panel, chara_panel, right_panel):
                    panel._calc_w = panel._calc_h = None
        else:
            with VSplit().set_content_align('c').set_item_align('c').set_sep(16).set_item_bg(ui_bg):
                (await draw_info(vertical)).set_bg(None)
                (await draw_play(vertical)).set_bg(None)
                (await draw_chara(vertical)).set_bg(None).set_omit_parent_bg(True)

    update_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    text = f"DT: {update_time}  " + DEFAULT_WATERMARK_CFG.get()
    if bg_settings.image:
        text = text + f"  This background is user-uploaded."
    add_watermark(canvas, text)
    return await canvas.get_img(1.5)

# 个人信息背景设置
async def set_profile_bg_settings(
    ctx: SekaiHandlerContext,
    image: Optional[Image.Image] = None,
    remove_image: bool = False,
    blur: Optional[int] = None,
    alpha: Optional[int] = None,
    vertical: Optional[bool] = None,
    legacy: Optional[bool] = None,
    force: bool = False
):
    uid = await get_uid_and_check_verified(ctx, force)
    region = ctx.region
    image_path = PROFILE_BG_IMAGE_PATH.format(region=region, uid=uid)

    settings: Dict[str, Dict[str, Any]] = profile_bg_settings_db.get(region, {})
    
    if remove_image:
        if os.path.exists(image_path):
            os.remove(image_path)
    elif image:
        w, h = image.size
        w1, h1 = config.get('profile.bg_image_size.horizontal')
        w2, h2 = config.get('profile.bg_image_size.vertical')
        scale = -1
        if w > w1 and h > h1:
            scale = max(scale, w1 / w, h1 / h)
        if w > w2 and h > h2:
            scale = max(scale, w2 / w, h2 / h)
        if scale < 0:
            scale = 1
        target_w, target_h = int(w * scale), int(h * scale)
        assert_and_reply(min(target_w, target_h) < 10000, "上传图片的横纵比过大或过小")
        image = image.convert('RGB')
        if image.width > target_w:
            image = image.resize((target_w, target_h), Image.LANCZOS)
        save_kwargs = config.get('profile.bg_image_save_kwargs', {})
        create_parent_folder(image_path)
        image.save(image_path, **save_kwargs)
        settings.setdefault(uid, {})['vertical'] = target_w < target_h
        if 'blur' not in settings.get(uid, {}):
            settings.setdefault(uid, {})['blur'] = 1
        if 'alpha' not in settings.get(uid, {}):
            settings.setdefault(uid, {})['alpha'] = 50

    if blur is not None:
        blur = max(0, min(10, blur))
        settings.setdefault(uid, {})['blur'] = blur

    if alpha is not None:
        alpha = max(0, min(255, alpha))
        settings.setdefault(uid, {})['alpha'] = alpha

    if vertical is not None:
        settings.setdefault(uid, {})['vertical'] = vertical

    if legacy is not None:
        settings.setdefault(uid, {})['legacy'] = legacy

    profile_bg_settings_db.set(region, settings)

async def get_profile_bg_settings(ctx: SekaiHandlerContext, *, uid: str = None) -> ProfileBgSettings:
    """读取当前绑定账号的个人信息背景设置，并尝试在线程池中加载自定义背景图。"""
    if uid is None:
        uid = await get_player_bind_id(ctx)
    region = ctx.region
    img_path = PROFILE_BG_IMAGE_PATH.format(region=region, uid=uid)

    def _load_bg_image() -> Optional[Image.Image]:
        if not os.path.isfile(img_path):
            return None
        try:
            return open_image(img_path)
        except Exception:
            return None

    image = await run_in_pool(_load_bg_image)
    raw_settings = profile_bg_settings_db.get(region, {}).get(uid, {})
    ret = ProfileBgSettings(
        image=image,
        blur=raw_settings.get('blur'),
        alpha=raw_settings.get('alpha'),
        vertical=bool(raw_settings.get('vertical', False)),
        legacy=bool(raw_settings.get('legacy', False)),
    )
    if ret.alpha is None:
        ret.alpha = WIDGET_BG_COLOR_CFG.get()[3]
    if ret.blur is None:
        ret.blur = 4
    return ret

def get_player_frames(ctx: SekaiHandlerContext, uid: str, detail_profile: Optional[dict] = None) -> List[dict]:
    """读取玩家框缓存，用较新的显式框列表更新缓存，空列表表示卸框。"""
    uid = str(uid)
    all_cached_frames = player_frame_db.get(ctx.region, {})
    cached_frames = all_cached_frames.get(uid, {})
    if detail_profile and 'userPlayerFrames' in detail_profile:
        upload_time = detail_profile.get('upload_time', 0)
        frames = detail_profile['userPlayerFrames']
        if upload_time > cached_frames.get('upload_time', 0):
            cached_frames = {
                'upload_time': upload_time,
                'frames': frames
            }
            all_cached_frames[uid] = cached_frames
            player_frame_db.set(ctx.region, all_cached_frames)
    return cached_frames.get('frames', [])

_PLAYER_FRAME_TASKS: Dict[Tuple[str, int], asyncio.Task] = {}


async def get_player_frame_image(ctx: SekaiHandlerContext, frame_id: int, frame_w: int) -> Image.Image | None:
    """获取或并发合成玩家头像框图片并原子缓存到磁盘，失败时返回 None。"""
    try:
        frame = await ctx.md.player_frames.find_by_id(frame_id)
        frame_group = await ctx.md.player_frame_groups.find_by_id(frame['playerFrameGroupId'])
        asset_name = frame_group['assetbundleName']
        asset_path = f"player_frame/{asset_name}/{frame_id}/"

        cache_path = f"{SEKAI_ASSET_DIR}/player_frames/{ctx.region}/{asset_name}_{frame_id}.png"

        scale = 1.5
        corner = 20
        corner2 = 50
        w = 700
        border = 100
        border2 = 80
        inner_w = w - 2*border

        if os.path.exists(cache_path):
            img = open_image(cache_path)
        else:
            task_key = (ctx.region, int(frame_id))
            task = _PLAYER_FRAME_TASKS.get(task_key)
            if task is None:
                async def _build_and_cache_frame() -> Image.Image:
                    parts = await prepare_assets({
                        'base': lambda: ctx.rip.img(asset_path + "horizontal/frame_base.png", allow_error=False),
                        'ct': lambda: ctx.rip.img(asset_path + "vertical/frame_centertop.png", allow_error=False),
                        'lb': lambda: ctx.rip.img(asset_path + "vertical/frame_leftbottom.png", allow_error=False),
                        'lt': lambda: ctx.rip.img(asset_path + "vertical/frame_lefttop.png", allow_error=False),
                        'rb': lambda: ctx.rip.img(asset_path + "vertical/frame_rightbottom.png", allow_error=False),
                        'rt': lambda: ctx.rip.img(asset_path + "vertical/frame_righttop.png", allow_error=False),
                    })
                    base = parts['base']
                    ct = parts['ct']
                    lb = parts['lb']
                    lt = parts['lt']
                    rb = parts['rb']
                    rt = parts['rt']

                    try:
                        ct = (await run_in_pool(shrink_image, ct, 10, 0)).image
                    except Exception as e:
                        logger.warning(f"合成playerFrame_{frame_id}时为ct执行shrink失败（可能导致错位）: {get_exc_desc(e)}")

                    ct = resize_keep_ratio(ct, scale, mode='scale')
                    lt = resize_keep_ratio(lt, scale, mode='scale')
                    lb = resize_keep_ratio(lb, scale, mode='scale')
                    rt = resize_keep_ratio(rt, scale, mode='scale')
                    rb = resize_keep_ratio(rb, scale, mode='scale')

                    bw = base.width
                    base_lt = base.crop((0, 0, corner, corner))
                    base_rt = base.crop((bw-corner, 0, bw, corner))
                    base_lb = base.crop((0, bw-corner, corner, bw))
                    base_rb = base.crop((bw-corner, bw-corner, bw, bw))
                    base_l = base.crop((0, corner, corner, bw-corner))
                    base_r = base.crop((bw-corner, corner, bw, bw-corner))
                    base_t = base.crop((corner, 0, bw-corner, corner))
                    base_b = base.crop((corner, bw-corner, bw-corner, bw))

                    p = Painter(size=(w, w))

                    p.move_region((border, border), (inner_w, inner_w))
                    p.paste(base_lt, (0, 0), (corner2, corner2))
                    p.paste(base_rt, (inner_w-corner2, 0), (corner2, corner2))
                    p.paste(base_lb, (0, inner_w-corner2), (corner2, corner2))
                    p.paste(base_rb, (inner_w-corner2, inner_w-corner2), (corner2, corner2))
                    p.paste(base_l.resize((corner2, inner_w-2*corner2)), (0, corner2))
                    p.paste(base_r.resize((corner2, inner_w-2*corner2)), (inner_w-corner2, corner2))
                    p.paste(base_t.resize((inner_w-2*corner2, corner2)), (corner2, 0))
                    p.paste(base_b.resize((inner_w-2*corner2, corner2)), (corner2, inner_w-corner2))
                    p.restore_region()

                    p.paste(lb, (border2, w-border2-lb.height))
                    p.paste(rb, (w-border2-rb.width, w-border2-rb.height))
                    p.paste(lt, (border2, border2))
                    p.paste(rt, (w-border2-rt.width, border2))
                    p.paste(ct, ((w-ct.width)//2, border2-ct.height//2))

                    composed = await p.get()
                    create_parent_folder(cache_path)
                    tmp_path = f"{cache_path}.{os.getpid()}.{id(composed)}.tmp.png"
                    try:
                        composed.save(tmp_path, format="PNG")
                        os.replace(tmp_path, cache_path)
                    except Exception:
                        try:
                            if os.path.exists(tmp_path):
                                os.remove(tmp_path)
                        except OSError:
                            pass
                        raise
                    return composed

                # 创建任务与写入映射之间没有 await，并发未命中同一头像框时只会启动一次合成。
                task = asyncio.create_task(_build_and_cache_frame())
                _PLAYER_FRAME_TASKS[task_key] = task

                def _cleanup_frame_task(done_task: asyncio.Task, key: Tuple[str, int] = task_key):
                    if _PLAYER_FRAME_TASKS.get(key) is done_task:
                        _PLAYER_FRAME_TASKS.pop(key, None)
                    if not done_task.cancelled():
                        done_task.exception()

                task.add_done_callback(_cleanup_frame_task)
            img = await asyncio.shield(task)

        scaled = resize_keep_ratio(img, frame_w / inner_w, mode='scale')
        return scaled.copy() if scaled is img else scaled

    except:
        logger.print_exc(f"获取playerFrame {frame_id} 失败")
        return None
    
# ================================ 自定义头像框 ================================ #

def get_custom_avatar_catalog() -> list[CustomAvatarFrame]:
    """读取可选的预置框，目录不可读时保留游戏头像框显示。"""
    try:
        return load_custom_avatar_catalog(CUSTOM_AVATAR_FRAME_DIR)
    except Exception as e:
        logger.warning(f"读取自定义头像框目录失败: {get_exc_desc(e)}")
        return []


def get_selected_custom_avatar_frame(region: str, uid: str | int) -> CustomAvatarFrame | None:
    """查询被展示游戏账号的框，未选择或对应框下架时返回None。"""
    ident = custom_avatar_frame_db.get('selected', {}).get(custom_avatar_selection_key(region, uid))
    if ident is None:
        return None
    return next((frame for frame in get_custom_avatar_catalog() if frame.id == ident), None)


def save_custom_avatar_selection(region: str, uid: str | int, frame: CustomAvatarFrame | None):
    """保存或清除一个账号的选择，不改动游戏头像框数据。"""
    # 读、改、写之间没有await，避免同一事件循环中的不同账号设置互相覆盖。
    selected = dict(custom_avatar_frame_db.get('selected', {}))
    key = custom_avatar_selection_key(region, uid)
    if frame is None:
        selected.pop(key, None)
    else:
        selected[key] = frame.id
    custom_avatar_frame_db.set('selected', selected)


async def compose_custom_avatar_frame_list(ctx: SekaiHandlerContext, uid: str | int | None = None) -> Image.Image:
    """沿用PJSK表情的紧凑网格展示透明框，uid仅用于标记已选编号。"""
    frames = get_custom_avatar_catalog()
    assert_and_reply(frames, "当前还没有可选头像框")
    selected = get_selected_custom_avatar_frame(ctx.region, uid) if uid is not None else None
    previews = []
    for frame in frames:
        try:
            image = await run_in_pool(render_custom_avatar_border, frame, 100)
            if selected and selected.id == frame.id:
                # 已选框还需能通过实际套框链路，蒙版损坏时不标为正在使用。
                # 校验使用透明占位图，不查询游戏个人信息或读取玩家头像。
                await run_in_pool(render_custom_avatar, Image.new('RGBA', (1, 1)), frame, 80)
            previews.append((frame, image))
        except Exception as e:
            logger.warning(f"读取头像框 {frame.id} 失败: {get_exc_desc(e)}")
            previews.append((frame, None))
    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(8).set_item_align('l').set_bg(roundrect_bg()).set_padding(8):
            TextBox(
                "选择头像框：“/设置头像框 编号”\n"
                "恢复游戏内头像框：“/清除头像框”\n"
                "绿色编号表示正在使用的头像框",
                TextStyle(font=DEFAULT_FONT, size=20, color=BLACK), use_real_line_count=True,
            ).set_padding(16).set_bg(roundrect_bg())
            with Grid(col_count=min(5, len(previews))).set_sep(4, 4).set_item_bg(roundrect_bg()):
                for frame, image in previews:
                    with VSplit().set_padding(4).set_sep(4).set_item_align('c').set_content_align('c'):
                        if image:
                            ImageBox(image, size=(None, 100), use_alphablend=True, shadow=True)
                        else:
                            TextBox('素材暂不可用', TextStyle(font=DEFAULT_FONT, size=16, color=(100, 100, 100, 255))).set_size((100, 100))
                        color = (0, 150, 0, 255) if image is not None and selected and selected.id == frame.id else (200, 0, 0, 255)
                        TextBox(f"{frame.id:03d}", TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=color))
                        TextBox(frame.name, TextStyle(font=DEFAULT_FONT, size=14, color=BLACK), line_count=2).set_w(160).set_wrap(True).set_content_align('c')
    add_watermark(canvas)
    return await canvas.get_img()


async def get_avatar_widget_with_frame(
    ctx: SekaiHandlerContext, avatar_img: Image.Image, avatar_w: int, frame_data: list[dict],
    *, uid: str | int,
) -> Frame:
    """按被展示账号选择头像框，成功使用自定义框时跳过游戏框和节日框。

    uid必须为图片中被展示账号的游戏UID。
    """
    custom_frame = get_selected_custom_avatar_frame(ctx.region, uid)
    if custom_frame:
        try:
            image, offset = await run_in_pool(render_custom_avatar, avatar_img, custom_frame, avatar_w)
            # 与游戏框相同，只占头像大小的位置，装饰和阴影向外绘制，不改变资料卡尺寸和昵称位置。
            with Frame().set_size((avatar_w, avatar_w)).set_content_align('lt').set_allow_draw_outside(True) as ret:
                ImageBox(image, use_alphablend=True, shadow=True).set_offset(offset)
            return ret
        except Exception as e:
            logger.warning(f"绘制自定义头像框 {custom_frame.id} 失败，回退游戏框: {get_exc_desc(e)}")
    frame_img = None
    try:
        if frame := find_by(frame_data, 'playerFrameAttachStatus', "first"):
            frame_img = await get_player_frame_image(ctx, frame['playerFrameId'], avatar_w + 5)
    except:
        pass

    # 期间限定框
    term_limit_frame_img: Image.Image = None
    try:
        for limited_time_frame in config.get('profile.limited_time_custom_frames', []):
            now = datetime.now()
            for period in limited_time_frame.get('periods', []):
                start = datetime.strptime(period[0], '%m-%d %H:%M').replace(year=now.year)
                end = datetime.strptime(period[1], '%m-%d %H:%M').replace(year=now.year)
                if start <= now <= end:
                    term_limit_frame_img = ctx.static_imgs.get(limited_time_frame['path'], allow_error=False)
                    term_limit_frame_img = resize_keep_ratio(term_limit_frame_img, avatar_w, scale=limited_time_frame.get('scale', 1.0))
                    break
            if term_limit_frame_img:
                break
    except Exception as e:
        logger.warning(f"获取期间限定头像框失败: {get_exc_desc(e)}")
        term_limit_frame_img = None

    with Frame().set_size((avatar_w, avatar_w)).set_content_align('c').set_allow_draw_outside(True) as ret:
        ImageBox(avatar_img, size=(avatar_w, avatar_w), use_alphablend=False, shadow=True)
        if frame_img:
            ImageBox(frame_img, use_alphablend=True, shadow=True)
        if term_limit_frame_img:
            ImageBox(term_limit_frame_img, use_alphablend=True, shadow=True)
    return ret

# ================================ 角色等级任务总览 ================================ #

CHAR_MISSION_SHORT_NAMES = {
    "play_live": "队长次数",
    "play_live_ex": "队长次数 EX",
    "waiting_room": "休息室次数",
    "waiting_room_ex": "休息室次数 EX",
    "collect_costume_3d": "服装",
    "collect_stamp": "表情",
    "read_area_talk": "区域对话",
    "read_card_episode_first": "卡面剧情前篇",
    "read_card_episode_second": "卡面剧情后篇",
    "collect_another_vocal": "Another Vocal",
    "area_item_level_up_character": "单人道具升级",
    "area_item_level_up_unit": "团体道具升级",
    "area_item_level_up_reality_world": "属性花树升级",
    "area_item_level_up_all_character": "心愿树升级",
    "collect_member": "卡面",
    "skill_level_up_rare": "★4与生日卡 技能升级",
    "skill_level_up_standard": "★1~★3 技能升级",
    "master_rank_up_rare": "★4与生日卡 专精突破",
    "master_rank_up_standard": "★1~★3 专精突破",
    "collect_character_archive_voice": "台词",
    "collect_mysekai_fixture": "MySekai 家具",
    "collect_mysekai_canvas": "MySekai 画布",
    "read_mysekai_fixture_unique_character_talk": "MySekai 对话",
}

CHAR_MISSION_UNIT_WORDS = {
    "collect_member": "张",
    "collect_stamp": "个",
    "collect_costume_3d": "件",
    "collect_character_archive_voice": "条",
    "collect_another_vocal": "首",
    "read_area_talk": "条",
    "read_card_episode_first": "篇",
    "read_card_episode_second": "篇",
    "skill_level_up_rare": "级",
    "skill_level_up_standard": "级",
    "master_rank_up_rare": "次",
    "master_rank_up_standard": "次",
    "area_item_level_up_character": "次",
    "area_item_level_up_unit": "次",
    "area_item_level_up_reality_world": "次",
    "area_item_level_up_all_character": "次",
    "read_mysekai_fixture_unique_character_talk": "条",
    "collect_mysekai_fixture": "件",
    "collect_mysekai_canvas": "张",
    "play_live": "次",
    "play_live_ex": "次",
    "waiting_room": "次",
    "waiting_room_ex": "次",
}

CHAR_MISSION_EX_TYPES = {"play_live_ex", "waiting_room_ex"}
CHAR_MISSION_EX_BASE_TYPES = {"play_live", "waiting_room"}

CHAR_MISSION_GROUP_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "收集与剧情",
        (
            "collect_member",
            "collect_stamp",
            "collect_costume_3d",
            "collect_character_archive_voice",
            "collect_another_vocal",
            "read_area_talk",
            "read_card_episode_first",
            "read_card_episode_second",
        ),
    ),
    (
        "卡牌养成",
        (
            "skill_level_up_rare",
            "skill_level_up_standard",
            "master_rank_up_rare",
            "master_rank_up_standard",
        ),
    ),
    (
        "世界道具与烤森",
        (
            "area_item_level_up_character",
            "area_item_level_up_unit",
            "area_item_level_up_reality_world",
            "area_item_level_up_all_character",
            "read_mysekai_fixture_unique_character_talk",
            "collect_mysekai_fixture",
            "collect_mysekai_canvas",
        ),
    ),
)

# 14 项可核验余量任务的文案模板（含日服心愿树升级）：(绿标, 红标不足, 红标零余量, 快捷动作, 快捷依据, 排序成本层级)
_CR_HEADROOM_TEMPLATES: dict[str, tuple[str, str, str, str, str, int]] = {
    "collect_another_vocal": (
        "可换 {avail} 首", "仅 {avail} 首可换", "实装已集齐",
        "再换 {gap:,} 首", "当前还有 {avail:,} 首实装未换", 3,
    ),
    "read_area_talk": (
        "未读 {avail} 条", "仅 {avail} 条未读", "当前无未读",
        "再读 {gap:,} 条", "地图现有 {avail:,} 条已解锁未读", 0,
    ),
    "read_card_episode_first": (
        "未读 {avail} 篇", "仅 {avail} 篇未读", "持有已读完",
        "再读 {gap:,} 篇", "已持有卡尚有 {avail:,} 篇未读", 0,
    ),
    "read_card_episode_second": (
        "未读 {avail} 篇", "仅 {avail} 篇未读", "持有已读完",
        "再读 {gap:,} 篇", "已持有卡尚有 {avail:,} 篇未读", 1,
    ),
    "skill_level_up_rare": (
        "可升 {avail} 级", "仅 {avail} 级可升", "持有已升满",
        "再升 {gap:,} 级", "已持有卡尚有 {avail:,} 级可升", 3,
    ),
    "skill_level_up_standard": (
        "可升 {avail} 级", "仅 {avail} 级可升", "持有已升满",
        "再升 {gap:,} 级", "已持有卡尚有 {avail:,} 级可升", 2,
    ),
    "master_rank_up_rare": (
        "可升 {avail} 次", "仅 {avail} 次可升", "持有已升满",
        "再升 {gap:,} 次", "已持有卡尚有 {avail:,} 次可升", 3,
    ),
    "master_rank_up_standard": (
        "可升 {avail} 次", "仅 {avail} 次可升", "持有已升满",
        "再升 {gap:,} 次", "已持有卡尚有 {avail:,} 次可升", 2,
    ),
    "area_item_level_up_character": (
        "可升 {avail} 次", "仅 {avail} 次可升", "道具已升满",
        "再升 {gap:,} 次", "当前角色道具尚可升 {avail:,} 次", 1,
    ),
    "area_item_level_up_unit": (
        "可升 {avail} 次", "仅 {avail} 次可升", "道具已升满",
        "再升 {gap:,} 次", "所属团体道具尚可升 {avail:,} 次", 1,
    ),
    "area_item_level_up_reality_world": (
        "可升 {avail} 次", "仅 {avail} 次可升", "道具已升满",
        "再升 {gap:,} 次", "属性花树尚可升 {avail:,} 次", 1,
    ),
    "area_item_level_up_all_character": (
        "可升 {avail} 次", "仅 {avail} 次可升", "道具已升满",
        "再升 {gap:,} 次", "想いの大樹尚可升 {avail:,} 次", 1,
    ),
    "read_mysekai_fixture_unique_character_talk": (
        "未读 {avail} 条", "仅 {avail} 条未读", "当前无未读",
        "再读 {gap:,} 条", "烤森现有 {avail:,} 条已解锁未读", 0,
    ),
    "collect_mysekai_canvas": (
        "可做 {avail} 张", "仅 {avail} 张可做", "持有已做完",
        "再做 {gap:,} 张", "已持有卡尚有 {avail:,} 张未做画布", 2,
    ),
}

# 角色等级任务总览图布局与配色常量
_CR_PANEL_W = 1120
_CR_INNER_W = 1076
_CR_CARD_BG = (255, 255, 255, 140)
_CR_CARD_BG_EMPHASIS = (255, 255, 255, 175)
_CR_CARD_BG_BLUE = (228, 242, 255, 178)
_CR_CARD_BG_GREEN = (218, 248, 232, 176)
_CR_INK_1 = (20, 22, 28, 255)
_CR_INK_2 = (44, 50, 62, 255)
_CR_INK_3 = (72, 80, 96, 255)
_CR_TRACK_BG = (76, 90, 112, 74)
_CR_TAG_OK_BG = (212, 246, 228, 238)
_CR_TAG_BLUE_BG = (214, 236, 255, 242)
_CR_TAG_ROSE_BG = (254, 224, 230, 238)
_CR_TAG_VIOLET_BG = (236, 224, 254, 238)
_CR_COL_BLUE = (22, 90, 204, 255)
_CR_COL_JADE = (14, 134, 76, 255)
_CR_COL_JADE_BAR = (36, 178, 112, 255)
_CR_COL_AMBER_BAR = (238, 174, 42, 255)
_CR_COL_ORANGE_BAR = (242, 138, 54, 255)
_CR_COL_ROSE = (196, 44, 68, 255)
_CR_COL_ROSE_BAR = (232, 86, 102, 255)
_CR_COL_VIOLET = (114, 48, 194, 255)
_CR_COL_VIOLET_BAR = (146, 94, 224, 255)

_CR_OVERVIEW_REQUIRED_SUITE_KEYS = (
    "userGamedata",
    "userDecks",
    "upload_time",
    "userCards",
    "userCharacterMissionV2s",
    "userCharacterMissionV2Statuses",
    "userCharacters",
)
_CR_OVERVIEW_OPTIONAL_SUITE_KEYS = (
    "userAreas",
    "userMusicVocals",
    "userActionSets",
    "userReleaseConditions",
    "userMysekaiCanvases",
    "userMysekaiCharacterTalks",
)

# 按区服缓存 MasterData 只读衍生索引，保留当前表引用以对象身份校验，避免热更新后 id() 地址复用命中旧索引。
_CR_MD_CACHE: dict[tuple[str, str], tuple[tuple[object, ...], object]] = {}


def _cr_cached_index(region: str, name: str, tables: tuple[object, ...], builder):
    """缓存只读 MasterData 衍生索引，以底层表对象身份 (is) 作为失效依据。"""
    key = (region, name)
    cached = _CR_MD_CACHE.get(key)
    if (
        cached is not None
        and len(cached[0]) == len(tables)
        and all(old is new for old, new in zip(cached[0], tables))
    ):
        return cached[1]
    built = builder()
    _CR_MD_CACHE[key] = (tables, built)
    return built


def _char_mission_short_name(mission_type: str) -> str:
    return CHAR_MISSION_SHORT_NAMES.get(mission_type, mission_type)


def _char_mission_unit_word(mission_type: str) -> str:
    return CHAR_MISSION_UNIT_WORDS.get(mission_type, "次")


def _get_pg_requirement_by_seq(
    pg_seq_requirements: dict[int, list[tuple[int, int]]],
    parameter_group_id: int,
    seq: int,
) -> int:
    if seq <= 0:
        return 0
    req = 0
    for item_seq, item_req in pg_seq_requirements.get(parameter_group_id, []):
        if item_seq > seq:
            break
        req = item_req
    return req


def _build_cr_pg_index(parameter_groups: list[dict]) -> dict:
    """整理角色任务参数组索引，保留需求、经验与第 31 回目起水晶奖励。"""
    pg_seq_requirements: dict[int, list[tuple[int, int]]] = {}
    pg_seq_rules: dict[int, list[tuple[int, int, int, int]]] = {}
    pg_max_requirement: dict[int, int] = {}
    pg_seq_exp: dict[tuple[int, int], int] = {}
    for item in parameter_groups:
        pgid = int(item["id"])
        seq = int(item["seq"])
        req = int(item["requirement"])
        exp = int(item.get("exp", 0))
        qty = int(item.get("quantity", 0))
        pg_seq_requirements.setdefault(pgid, []).append((seq, req))
        pg_seq_rules.setdefault(pgid, []).append((seq, req, exp, qty))
        if req > pg_max_requirement.get(pgid, 0):
            pg_max_requirement[pgid] = req
        pg_seq_exp[(pgid, seq)] = exp
    for items in pg_seq_requirements.values():
        items.sort(key=lambda x: x[0])
    for items in pg_seq_rules.values():
        items.sort(key=lambda x: x[0])
    return {
        "seq_req": pg_seq_requirements,
        "seq_rules": pg_seq_rules,
        "max_req": pg_max_requirement,
        "seq_exp": pg_seq_exp,
    }


def _get_ex_round_rule(pg_seq_rules: dict[int, list[tuple[int, int, int, int]]], pgid: int, round_no: int) -> tuple[int, int, int]:
    """返回指定 EX 回目的 (本轮需求, 经验奖励, 水晶奖励)。"""
    req = exp = qty = 0
    for seq, item_req, item_exp, item_qty in pg_seq_rules.get(pgid, ()):
        if seq > round_no:
            break
        req, exp, qty = item_req, item_exp, item_qty
    return req, exp, qty


def _calc_ex_round_and_progress(
    pg_seq_rules: dict[int, list[tuple[int, int, int, int]]],
    total: int,
    pgid: int,
) -> tuple[int, int, int, int, int]:
    """根据 EX 累计次数返回 (当前回目, 本轮已累计, 本轮需求, 本轮经验, 本轮水晶)。"""
    rem = max(0, int(total))
    round_no = 1
    while True:
        req, exp, qty = _get_ex_round_rule(pg_seq_rules, pgid, round_no)
        if req <= 0 or rem < req:
            return round_no, rem, req, exp, qty
        rem -= req
        round_no += 1


def _build_cr_cards_index(cards: list[dict], card_episodes: list[dict]) -> dict[int, dict[int, tuple[bool, int, int, int | None, int | None]]]:
    """按角色归类卡牌稀有度、实装时间、剧情篇数及前后篇 ID（兼容无剧情联动卡与乱序剧情列表）。"""
    ep_counts: dict[int, int] = {}
    ep_part_ids: dict[int, list[int | None]] = {}
    for ep in card_episodes:
        cid_card = ep.get("cardId")
        if cid_card is None:
            continue
        card_id = int(cid_card)
        ep_counts[card_id] = ep_counts.get(card_id, 0) + 1
        ep_id = ep.get("id")
        if ep_id is not None:
            pair = ep_part_ids.setdefault(card_id, [None, None])
            part = ep.get("cardEpisodePartType")
            seq = ep.get("seq")
            if part == "first_part" or (part is None and seq == 1):
                pair[0] = int(ep_id)
            elif part == "second_part" or (part is None and seq == 2):
                pair[1] = int(ep_id)
    by_cid: dict[int, dict[int, tuple[bool, int, int, int | None, int | None]]] = {}
    for card in cards:
        cid = int(card.get("characterId", 0))
        card_id = int(card["id"])
        is_rare = card.get("cardRarityType") in ("rarity_4", "rarity_birthday")
        release_at = int(card.get("releaseAt") or 0)
        ep1_id, ep2_id = ep_part_ids.get(card_id, [None, None])
        by_cid.setdefault(cid, {})[card_id] = (is_rare, release_at, ep_counts.get(card_id, 0), ep1_id, ep2_id)
    return by_cid


def _build_cr_area_items_index(area_item_levels: list[dict]) -> dict:
    """按目标维度建立区域道具满级映射，兼容虚拟歌手多道具与日服心愿树。"""
    chara_items: dict[int, dict[int, int]] = {}
    unit_items: dict[str, dict[int, int]] = {}
    attr_items: dict[int, int] = {}
    all_items: dict[int, int] = {}
    for row in area_item_levels:
        aid = int(row["areaItemId"])
        lv = int(row["level"])
        target, val = get_area_item_target(row)
        if target == "chara" and val is not None:
            bucket = chara_items.setdefault(int(val), {})
            if lv > bucket.get(aid, 0):
                bucket[aid] = lv
        elif target == "unit" and val:
            bucket = unit_items.setdefault(str(val), {})
            if lv > bucket.get(aid, 0):
                bucket[aid] = lv
        elif target == "attr":
            if lv > attr_items.get(aid, 0):
                attr_items[aid] = lv
        elif target == "all":
            if lv > all_items.get(aid, 0):
                all_items[aid] = lv
    return {
        "chara": chara_items,
        "unit": unit_items,
        "attr": attr_items,
        "all": all_items,
    }


def _build_cr_anvo_index(music_vocals: list[dict]) -> dict[int, tuple[tuple[int, int], ...]]:
    """按角色提取可计入角色等级任务的 Another Vocal 版本 (ID, 公开时间)（含单人与合唱版本）。"""
    by_cid: dict[int, dict[int, int]] = {}
    for row in music_vocals:
        if row.get("musicVocalType") != "another_vocal":
            continue
        vid = row.get("id")
        if vid is None:
            continue
        vid_i = int(vid)
        pub_at = int(row.get("archivePublishedAt") or 0)
        for ch in (row.get("characters") or ()):
            if ch.get("characterType", "game_character") != "game_character":
                continue
            cid = ch.get("characterId")
            if cid is not None:
                by_cid.setdefault(int(cid), {})[vid_i] = pub_at
    return {cid: tuple(sorted(items.items())) for cid, items in by_cid.items()}


def _build_cr_action_sets_index(action_sets: list[dict]) -> dict[int, list[tuple[int, int, int]]]:
    """按角色提取常驻可归档区域对话的 (对话ID, 解锁条件ID, 公开时间)。"""
    by_cid: dict[int, list[tuple[int, int, int]]] = {}
    for row in action_sets:
        if row.get("actionSetType") != "normal" or row.get("archiveDisplayType") == "none" or not row.get("scenarioId"):
            continue
        aid = int(row["id"])
        rc_id = int(row.get("releaseConditionId") or 1)
        pub_at = int(row.get("archivePublishedAt") or 0)
        for cid in row.get("characterIds") or ():
            by_cid.setdefault(int(cid), []).append((aid, rc_id, pub_at))
    return by_cid


def _build_cr_mysekai_talks_index(
    game_character_units: list[dict],
    unit_groups: list[dict],
    talks: list[dict],
    conditions: list[dict],
    condition_groups: list[dict],
) -> dict[int, tuple[frozenset[int], int]]:
    """建立烤森家具专属对话映射：talkId -> (涉及角色集合, 归档去重组ID)。"""
    gcu_to_cid = {int(x["id"]): int(x["gameCharacterId"]) for x in game_character_units if "id" in x and "gameCharacterId" in x}
    grp_to_cids: dict[int, frozenset[int]] = {}
    for g in unit_groups:
        cids = set()
        for k, v in g.items():
            if k.startswith("gameCharacterUnitId") and v:
                cid = gcu_to_cid.get(int(v))
                if cid is not None:
                    cids.add(cid)
        if cids:
            grp_to_cids[int(g["id"])] = frozenset(cids)

    fixture_cond_ids = {
        int(c["id"]) for c in conditions
        if c.get("mysekaiCharacterTalkConditionType") == "mysekai_fixture_id"
    }
    fixture_cond_groups: set[int] = set()
    for cg in condition_groups:
        if int(cg.get("mysekaiCharacterTalkConditionId", 0)) in fixture_cond_ids:
            fixture_cond_groups.add(int(cg["groupId"]))

    talk_index: dict[int, tuple[frozenset[int], int]] = {}
    for t in talks:
        cgid = t.get("mysekaiCharacterTalkConditionGroupId")
        if cgid is None or int(cgid) not in fixture_cond_groups:
            continue
        cids = grp_to_cids.get(int(t.get("mysekaiGameCharacterUnitGroupId", 0)))
        if not cids:
            continue
        tid = int(t["id"])
        arch_gid = int(t.get("characterArchiveMysekaiCharacterTalkGroupId") or tid)
        talk_index[tid] = (cids, arch_gid)
    return talk_index


def _compute_cr_mission_headroom(
    profile: dict,
    cid: int,
    *,
    ref_time_ms: int,
    cards_index: dict[int, dict[int, tuple]] | None = None,
    area_items_index: dict | None = None,
    anvo_index: dict[int, tuple[tuple[int, int], ...]] | None = None,
    action_sets_index: dict[int, list[tuple[int, int, int]]] | None = None,
    mysekai_talks_index: dict[int, tuple[frozenset[int], int]] | None = None,
    mission_progress: dict[str, int] | None = None,
) -> dict[str, int]:
    """按 Suite 当前已持有与已解锁数据计算各任务可直接推进余量。

    仅对 Suite 与 MasterData 均具备有效字段的任务返回非空整数；
    当可选列表被数据源裁剪为空列表且与已有任务进度矛盾时自动省略，避免误导推荐。
    """
    avail: dict[str, int] = {}
    prog_by_type = mission_progress or {}

    if profile.get("userCards") is not None and cards_index is not None:
        char_cards = cards_index.get(cid, {})
        owned_cards = {
            int(uc["cardId"]): uc
            for uc in (profile.get("userCards") or [])
            if int(uc.get("cardId", 0)) in char_cards
        }
        ep1 = ep2 = slv_r = slv_s = mr_r = mr_s = 0
        for card_id, uc in owned_cards.items():
            card_meta = char_cards[card_id]
            is_rare = card_meta[0]
            ep_cnt = card_meta[2]
            ep1_id = card_meta[3] if len(card_meta) >= 5 else None
            ep2_id = card_meta[4] if len(card_meta) >= 5 else None
            ueps = uc.get("episodes") or []
            uep_by_id = {
                int(e["cardEpisodeId"]): e
                for e in ueps
                if e.get("cardEpisodeId") is not None
            }
            if ep_cnt >= 1:
                ep1_obj = uep_by_id.get(ep1_id) if (ep1_id is not None and uep_by_id) else (ueps[0] if len(ueps) >= 1 else None)
                if ep1_obj is None or ep1_obj.get("scenarioStatus") != "already_read":
                    ep1 += 1
            if ep_cnt >= 2:
                ep2_obj = uep_by_id.get(ep2_id) if (ep2_id is not None and uep_by_id) else (ueps[1] if len(ueps) >= 2 else None)
                if ep2_obj is None or ep2_obj.get("scenarioStatus") != "already_read":
                    ep2 += 1
            slv_rem = max(0, 4 - int(uc.get("skillLevel", 1)))
            mr_rem = max(0, 5 - int(uc.get("masterRank", 0)))
            if is_rare:
                slv_r += slv_rem
                mr_r += mr_rem
            else:
                slv_s += slv_rem
                mr_s += mr_rem
        avail["read_card_episode_first"] = ep1
        avail["read_card_episode_second"] = ep2
        avail["skill_level_up_rare"] = slv_r
        avail["skill_level_up_standard"] = slv_s
        avail["master_rank_up_rare"] = mr_r
        avail["master_rank_up_standard"] = mr_s

        if profile.get("userMysekaiCanvases") is not None:
            raw_canvases = profile.get("userMysekaiCanvases") or []
            if raw_canvases or prog_by_type.get("collect_mysekai_canvas", 0) == 0:
                made_canvases = {
                    int(c["cardId"])
                    for c in raw_canvases
                    if c.get("cardId") is not None
                }
                avail["collect_mysekai_canvas"] = sum(1 for card_id in owned_cards if card_id not in made_canvases)

    if profile.get("userAreas") and area_items_index is not None:
        user_ai_lv: dict[int, int] = {}
        for area in (profile.get("userAreas") or []):
            for ai in (area.get("areaItems") or []):
                aid = int(ai["areaItemId"])
                lv = int(ai.get("level", 0))
                if lv > user_ai_lv.get(aid, 0):
                    user_ai_lv[aid] = lv
        chara_caps = area_items_index["chara"].get(cid, {})
        if chara_caps:
            avail["area_item_level_up_character"] = sum(max(0, cap - user_ai_lv.get(aid, 0)) for aid, cap in chara_caps.items())
        unit_key = CID_UNIT_MAP.get(cid)
        unit_caps = area_items_index["unit"].get(unit_key, {}) if unit_key else {}
        if unit_caps:
            avail["area_item_level_up_unit"] = sum(max(0, cap - user_ai_lv.get(aid, 0)) for aid, cap in unit_caps.items())
        attr_caps = area_items_index["attr"]
        if attr_caps:
            avail["area_item_level_up_reality_world"] = sum(max(0, cap - user_ai_lv.get(aid, 0)) for aid, cap in attr_caps.items())
        all_caps = area_items_index["all"]
        if all_caps:
            avail["area_item_level_up_all_character"] = sum(max(0, cap - user_ai_lv.get(aid, 0)) for aid, cap in all_caps.items())

    if profile.get("userMusicVocals") is not None and anvo_index is not None:
        raw_vocals = profile.get("userMusicVocals") or []
        if raw_vocals or prog_by_type.get("collect_another_vocal", 0) == 0:
            user_vocals = {
                int(v["musicVocalId"])
                for v in raw_vocals
                if v.get("musicVocalId") is not None
            }
            char_vocals = anvo_index.get(cid, ())
            avail["collect_another_vocal"] = sum(
                1 for vid, pub_at in char_vocals if pub_at <= ref_time_ms and vid not in user_vocals
            )

    # 部分区服 Suite 会将 userActionSets / userReleaseConditions 裁剪为空列表，空表且已有阅读进度时跳过核验。
    raw_action_sets = profile.get("userActionSets")
    raw_release_conds = profile.get("userReleaseConditions")
    if (
        raw_action_sets is not None
        and raw_release_conds
        and action_sets_index is not None
        and (raw_action_sets or prog_by_type.get("read_area_talk", 0) == 0)
    ):
        read_ids = {
            int(r["id"])
            for r in raw_action_sets
            if r.get("status") == "already_read" and r.get("id") is not None
        }
        unlocked_rcs = {
            int(r["releaseConditionId"])
            for r in raw_release_conds
            if r.get("releaseConditionId") is not None
        }
        avail["read_area_talk"] = sum(
            1
            for aid, rc_id, pub_at in action_sets_index.get(cid, ())
            if pub_at <= ref_time_ms and aid not in read_ids and (rc_id <= 1 or rc_id in unlocked_rcs)
        )

    if profile.get("userMysekaiCharacterTalks") is not None and mysekai_talks_index is not None:
        raw_ms_talks = profile.get("userMysekaiCharacterTalks") or []
        if raw_ms_talks or prog_by_type.get("read_mysekai_fixture_unique_character_talk", 0) == 0:
            read_groups: set[int] = set()
            unread_groups: set[int] = set()
            for ut in raw_ms_talks:
                tid = ut.get("mysekaiCharacterTalkId")
                if tid is None:
                    continue
                info = mysekai_talks_index.get(int(tid))
                if info is None or cid not in info[0]:
                    continue
                if ut.get("isRead"):
                    read_groups.add(info[1])
                else:
                    unread_groups.add(info[1])
            avail["read_mysekai_fixture_unique_character_talk"] = len(unread_groups - read_groups)

    return avail


def _resolve_cr_headroom_tag(
    mission_type: str,
    avail: int | None,
    gap: int | None,
) -> tuple[str | None, str | None, str | None, str | None, int]:
    """根据余量与下档差值生成卡片标签与顶部快捷推荐文案。

    Returns:
        (tag_text, tag_kind, shortcut_action, shortcut_proof, cost_tier)
        tag_kind 取值为 "ready" / "short" / "blocked" / None。
    """
    if avail is None or gap is None or gap <= 0:
        return None, None, None, None, 9
    tpl = _CR_HEADROOM_TEMPLATES.get(mission_type)
    if tpl is None:
        return None, None, None, None, 9
    ready_tpl, short_tpl, zero_tpl, act_tpl, proof_tpl, cost_tier = tpl
    if avail >= gap:
        return (
            ready_tpl.format(avail=avail),
            "ready",
            act_tpl.format(gap=gap),
            proof_tpl.format(avail=avail),
            cost_tier,
        )
    if avail > 0:
        return short_tpl.format(avail=avail), "short", None, None, cost_tier
    return zero_tpl, "blocked", None, None, cost_tier


def _resolve_cr_header_status(
    cur_lv: int,
    cur_exp: int,
    cur_total_exp: int,
    pending_exp: int,
    final_lv: int,
    final_exp: int,
    char_level_total_exp: dict[int, int],
) -> dict:
    """按当前等级与未领取经验生成顶部标题栏的 4 种标准状态文案与进度比例。"""
    max_lv = max(char_level_total_exp.keys(), default=cur_lv)
    cur_need = max(1, char_level_total_exp.get(cur_lv + 1, char_level_total_exp.get(cur_lv, 0)) - char_level_total_exp.get(cur_lv, 0))
    final_need = max(1, char_level_total_exp.get(final_lv + 1, char_level_total_exp.get(final_lv, 0)) - char_level_total_exp.get(final_lv, 0))

    if cur_lv >= max_lv:
        exp_text = f"累计经验 {cur_total_exp:,}"
        if pending_exp > 0:
            exp_text += f"   待领取 +{pending_exp:,} EXP"
        return {
            "after_lv_badge": None,
            "exp_text": exp_text,
            "status_badge": "已达当前等级上限",
            "status_ok": True,
            "bar_ratio": 1.0,
        }

    if pending_exp <= 0:
        remain = max(0, cur_need - cur_exp)
        return {
            "after_lv_badge": None,
            "exp_text": f"当前经验 {cur_exp:,} / {cur_need:,}",
            "status_badge": f"升至 Lv.{cur_lv + 1} 还差 {remain:,} EXP",
            "status_ok": False,
            "bar_ratio": min(max(cur_exp / cur_need, 0.0), 1.0),
        }

    exp_text = f"当前 {cur_exp:,} / {cur_need:,}   待领取 +{pending_exp:,} EXP"
    if final_lv >= max_lv:
        return {
            "after_lv_badge": f"领后 Lv.{max_lv}",
            "exp_text": exp_text,
            "status_badge": "已达当前等级上限",
            "status_ok": True,
            "bar_ratio": 1.0,
        }

    final_remain = max(0, final_need - final_exp)
    return {
        "after_lv_badge": f"领后 Lv.{final_lv}" if final_lv > cur_lv else None,
        "exp_text": exp_text,
        "status_badge": f"领后升至 Lv.{final_lv + 1} 还差 {final_remain:,} EXP",
        "status_ok": False,
        "bar_ratio": min(max(final_exp / final_need, 0.0), 1.0),
    }


def _cr_progress_ramp_color(ratio: float) -> tuple[int, int, int, int]:
    if ratio >= 0.75:
        return _CR_COL_JADE_BAR
    if ratio >= 0.50:
        return _CR_COL_AMBER_BAR
    if ratio >= 0.25:
        return _CR_COL_ORANGE_BAR
    return _CR_COL_ROSE_BAR


def _render_cr_ticked_bars(
    specs: list[tuple[str, float, int, int, tuple[int, int, int, int], int]],
) -> dict[str, Image.Image]:
    """在工作线程中批量绘制 2x 抗锯齿分格胶囊进度条，避免阻塞事件循环。"""
    result: dict[str, Image.Image] = {}
    s = 2
    for key, ratio, width, height, fill_rgba, ticks in specs:
        w, h = width * s, height * s
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        r = h // 2
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=_CR_TRACK_BG)
        clamped = max(0.0, min(1.0, float(ratio)))
        if clamped > 0:
            fw = max(h, int(round(w * clamped)))
            draw.rounded_rectangle((0, 0, min(fw, w) - 1, h - 1), radius=r, fill=fill_rgba)
        for idx in range(1, ticks):
            tx_pos = int(round(w * idx / ticks))
            tcol = (255, 255, 255, 165) if (idx / ticks) <= clamped else (255, 255, 255, 92)
            draw.rectangle((tx_pos, 2 * s, tx_pos + s - 1, h - 2 * s - 1), fill=tcol)
        result[key] = im.resize((width, height), Image.Resampling.LANCZOS)
    return result


async def _load_cr_md_table(ctx: SekaiHandlerContext, name: str, *, optional: bool = False):
    """读取单张 MasterData 表；失败时在线程池回退本地缓存文件，可选表容错返回 None。"""
    try:
        return await ctx.md.get(name)
    except Exception as exc:
        local_path = pjoin(MASTER_DB_CACHE_DIR, ctx.region, f"{name}.json")
        if os.path.exists(local_path):
            logger.warning(f"获取 MasterData [{ctx.region}.{name}] 失败，回退到本地文件: {get_exc_desc(exc)}")
            try:
                return await run_local_io(load_json, local_path)
            except Exception as fb_exc:
                if optional:
                    logger.warning(f"回退读取可选 MasterData [{ctx.region}.{name}] 失败，跳过该项: {get_exc_desc(fb_exc)}")
                    return None
                raise fb_exc
        if optional:
            logger.debug(f"跳过可选 MasterData [{ctx.region}.{name}]: {get_exc_desc(exc)}")
            return None
        raise exc


async def _prepare_cr_overview_masterdata(ctx: SekaiHandlerContext) -> dict:
    """并发预取 /cr任务 总览所需的必选与可选余量 MasterData 表。"""
    required_names = (
        "characterMissionV2s",
        "characterMissionV2ParameterGroups",
        "gameCharacters",
        "levels",
    )
    optional_names = (
        "cards",
        "cardEpisodes",
        "areaItemLevels",
        "musicVocals",
        "actionSets",
        "gameCharacterUnits",
        "mysekaiGameCharacterUnitGroups",
        "mysekaiCharacterTalks",
        "mysekaiCharacterTalkConditions",
        "mysekaiCharacterTalkConditionGroups",
    )
    tasks = [
        *(_load_cr_md_table(ctx, name, optional=False) for name in required_names),
        *(_load_cr_md_table(ctx, name, optional=True) for name in optional_names),
    ]
    values = await asyncio.gather(*tasks)
    all_names = required_names + optional_names
    return dict(zip(all_names, values))


async def compose_character_rank_mission_overview_image(
    ctx: SekaiHandlerContext,
    profile: dict,
    err_msg: str,
    cid: int,
    *,
    md_bundle: dict | None = None,
    avatar_info: PlayerAvatarInfo | None = None,
    bg: Any = None,
) -> Image.Image:
    """绘制单角色等级任务总览图，结合 Suite 数据展示可推进任务余量。"""
    md = md_bundle if md_bundle is not None else await _prepare_cr_overview_masterdata(ctx)
    master_missions = md["characterMissionV2s"]
    parameter_groups = md["characterMissionV2ParameterGroups"]
    game_characters = md["gameCharacters"]
    levels_all = md["levels"]

    pg_index = _cr_cached_index(
        ctx.region,
        "cr_pg_index",
        (parameter_groups,),
        lambda: _build_cr_pg_index(parameter_groups),
    )
    pg_seq_requirements = pg_index["seq_req"]
    pg_seq_rules = pg_index["seq_rules"]
    pg_max_requirement = pg_index["max_req"]
    pg_seq_exp = pg_index["seq_exp"]

    char_missions = [m for m in master_missions if int(m.get("characterId", 0)) == cid]
    char_missions.sort(key=lambda x: int(x["id"]))
    assert_and_reply(char_missions, f"找不到角色ID={cid}的任务数据")

    chara = next((c for c in game_characters if int(c.get("id", 0)) == cid), None)
    chara_name = (
        f"{chara.get('firstName', '')}{chara.get('givenName', '')}"
        if chara else (get_character_first_nickname(cid) or str(cid))
    )
    short_nick = get_character_first_nickname(cid) or chara_name

    user_v2s = [item for item in (profile.get("userCharacterMissionV2s") or []) if item.get("characterId") == cid]
    user_statuses = [item for item in (profile.get("userCharacterMissionV2Statuses") or []) if item.get("characterId") == cid]
    user_items = [*user_v2s, *user_statuses]

    char_levels = sorted(
        (x for x in levels_all if x.get("levelType") == "character"),
        key=lambda x: int(x["level"]),
    )
    char_level_total_exp = {int(x["level"]): int(x["totalExp"]) for x in char_levels}

    user_char = find_by(profile.get("userCharacters", []), "characterId", cid)
    assert_and_reply(user_char, "你的Suite数据来源没有提供userCharacters数据")
    cur_lv = int(user_char.get("characterRank", 1))
    cur_total_exp = int(user_char.get("totalExp", 0))
    if user_char.get("exp") is not None:
        cur_exp = int(user_char.get("exp", 0))
    else:
        cur_exp = max(0, cur_total_exp - char_level_total_exp.get(cur_lv, 0))

    ex_pgids = {
        int(m["parameterGroupId"])
        for m in char_missions
        if m.get("characterMissionType") in CHAR_MISSION_EX_TYPES
    }
    pending_exp = 0
    for s in user_statuses:
        if s.get("missionStatus") != "achieved":
            continue
        pgid = int(s.get("parameterGroupId", 0))
        seq = int(s.get("seq", 0))
        exp_val = pg_seq_exp.get((pgid, seq))
        if exp_val is None and pgid in ex_pgids:
            _, exp_val, _ = _get_ex_round_rule(pg_seq_rules, pgid, seq)
        pending_exp += exp_val or 0

    final_total_exp = cur_total_exp + pending_exp
    final_lv = 1
    final_lv_total = 0
    for lv_item in char_levels:
        if int(lv_item["totalExp"]) <= final_total_exp:
            final_lv = int(lv_item["level"])
            final_lv_total = int(lv_item["totalExp"])
        else:
            break
    final_exp = final_total_exp - final_lv_total

    header_status = _resolve_cr_header_status(
        cur_lv, cur_exp, cur_total_exp, pending_exp, final_lv, final_exp, char_level_total_exp,
    )

    user_by_mission: dict[int, dict[str, int]] = {}
    user_by_type_progress: dict[str, int] = {}
    for item in user_items:
        mission_id = item.get("missionId")
        if mission_id is not None:
            cur = user_by_mission.setdefault(int(mission_id), {"progress": 0, "seq": 0})
            if item.get("progress") is not None:
                cur["progress"] = max(cur["progress"], int(item["progress"]))
            if item.get("seq") is not None:
                cur["seq"] = max(cur["seq"], int(item["seq"]))
        m_type = item.get("characterMissionType")
        progress = item.get("progress")
        if m_type and progress is not None:
            user_by_type_progress[m_type] = max(user_by_type_progress.get(m_type, 0), int(progress))

    ex_received_max_seq_by_mission: dict[int, int] = {}
    ex_received_max_seq_by_pg: dict[int, int] = {}
    for item in user_statuses:
        seq = item.get("seq")
        if seq is None:
            continue
        seq_i = int(seq)
        mission_id = item.get("missionId")
        if mission_id is not None:
            mid = int(mission_id)
            ex_received_max_seq_by_mission[mid] = max(ex_received_max_seq_by_mission.get(mid, 0), seq_i)
        pg_val = item.get("parameterGroupId")
        if pg_val is not None:
            pg_i = int(pg_val)
            ex_received_max_seq_by_pg[pg_i] = max(ex_received_max_seq_by_pg.get(pg_i, 0), seq_i)

    # 利用衍生缓存索引执行轻量 Suite 余量核验（热态耗时 < 0.5 ms）。
    ref_time_ms = to_unix_millis(profile.get("upload_time")) or int(datetime.now().timestamp() * 1000)
    cards_idx = (
        _cr_cached_index(ctx.region, "cr_cards", (md["cards"], md["cardEpisodes"]), lambda: _build_cr_cards_index(md["cards"], md["cardEpisodes"]))
        if md.get("cards") is not None and md.get("cardEpisodes") is not None else None
    )
    area_idx = (
        _cr_cached_index(ctx.region, "cr_area_items", (md["areaItemLevels"],), lambda: _build_cr_area_items_index(md["areaItemLevels"]))
        if md.get("areaItemLevels") is not None else None
    )
    anvo_idx = (
        _cr_cached_index(ctx.region, "cr_anvo", (md["musicVocals"],), lambda: _build_cr_anvo_index(md["musicVocals"]))
        if md.get("musicVocals") is not None else None
    )
    action_idx = (
        _cr_cached_index(ctx.region, "cr_action_sets", (md["actionSets"],), lambda: _build_cr_action_sets_index(md["actionSets"]))
        if md.get("actionSets") is not None else None
    )
    ms_talk_tables = (
        md.get("gameCharacterUnits"),
        md.get("mysekaiGameCharacterUnitGroups"),
        md.get("mysekaiCharacterTalks"),
        md.get("mysekaiCharacterTalkConditions"),
        md.get("mysekaiCharacterTalkConditionGroups"),
    )
    ms_talk_idx = (
        _cr_cached_index(ctx.region, "cr_ms_talks", ms_talk_tables, lambda: _build_cr_mysekai_talks_index(*ms_talk_tables))
        if all(t is not None for t in ms_talk_tables) else None
    )
    headroom_map = _compute_cr_mission_headroom(
        profile,
        cid,
        ref_time_ms=ref_time_ms,
        cards_index=cards_idx,
        area_items_index=area_idx,
        anvo_index=anvo_idx,
        action_sets_index=action_idx,
        mysekai_talks_index=ms_talk_idx,
        mission_progress=user_by_type_progress,
    )

    by_type: dict[str, dict] = {}
    shortcuts_pool: list[tuple[tuple, str, str, str, str]] = []
    for mission in char_missions:
        mission_id = int(mission["id"])
        m_type = mission["characterMissionType"]
        pgid = int(mission["parameterGroupId"])
        is_ex = m_type in CHAR_MISSION_EX_TYPES

        if is_ex:
            progress_raw = user_by_type_progress.get(m_type, 0)
            received_seq = max(
                ex_received_max_seq_by_mission.get(mission_id, 0),
                ex_received_max_seq_by_pg.get(pgid, 0),
            )
            cleared_total = sum(_get_ex_round_rule(pg_seq_rules, pgid, i)[0] for i in range(1, received_seq + 1))
            if progress_raw > 0:
                current = cleared_total + progress_raw if progress_raw < cleared_total else progress_raw
            else:
                current = cleared_total
            round_no, in_round, round_need, round_exp, round_qty = _calc_ex_round_and_progress(pg_seq_rules, current, pgid)
            by_type[m_type] = {
                "mission_id": mission_id,
                "mission_type": m_type,
                "current": current,
                "round_no": round_no,
                "in_round": in_round,
                "round_need": round_need,
                "round_exp": round_exp,
                "round_qty": round_qty,
                "ratio": min(in_round / max(round_need, 1), 1.0),
            }
            continue

        current = 0
        if m_type in user_by_type_progress:
            current = user_by_type_progress[m_type]
        elif mission_id in user_by_mission and user_by_mission[mission_id]["progress"] > 0:
            current = user_by_mission[mission_id]["progress"]
        elif mission_id in user_by_mission and user_by_mission[mission_id]["seq"] > 0:
            current = _get_pg_requirement_by_seq(pg_seq_requirements, pgid, user_by_mission[mission_id]["seq"])

        upper = pg_max_requirement.get(pgid, 0)
        ratio = 0.0 if upper <= 0 else min(current / upper, 1.0)
        next_need = None
        next_exp = None
        for _, req, seq_exp, _ in pg_seq_rules.get(pgid, ()):
            if req > current:
                next_need = req
                next_exp = seq_exp
                break

        gap = (next_need - current) if next_need is not None else None
        avail = headroom_map.get(m_type)
        tag_txt, tag_kind, act_txt, proof_txt, cost_tier = _resolve_cr_headroom_tag(m_type, avail, gap)
        title = _char_mission_short_name(m_type)
        unit_word = _char_mission_unit_word(m_type)

        by_type[m_type] = {
            "mission_id": mission_id,
            "mission_type": m_type,
            "title": title,
            "unit_word": unit_word,
            "current": current,
            "upper": upper,
            "ratio": ratio,
            "next_need": next_need,
            "next_exp": next_exp,
            "gap": gap,
            "tag_txt": tag_txt,
            "tag_kind": tag_kind,
        }
        if tag_kind == "ready" and act_txt and proof_txt and gap is not None:
            exp_val = max(int(next_exp or 1), 1)
            rank_key = (cost_tier, gap / exp_val, gap, -exp_val, mission_id)
            shortcuts_pool.append((rank_key, title, act_txt, f"奖励 +{next_exp or 0} EXP", proof_txt))

    shortcuts_pool.sort(key=lambda x: x[0])
    shortcuts = [(t, a, g, p) for _, t, a, g, p in shortcuts_pool[:4]]

    # 组织固定 3 个常规任务组，并为未来新增的未知任务类型保留安全兜底分组。
    assigned_types = set(CHAR_MISSION_EX_TYPES) | set(CHAR_MISSION_EX_BASE_TYPES)
    render_groups: list[tuple[str, list[dict]]] = []
    for grp_title, grp_types in CHAR_MISSION_GROUP_SPECS:
        rows = [by_type[mt] for mt in grp_types if mt in by_type]
        assigned_types.update(grp_types)
        if rows:
            render_groups.append((grp_title, rows))
    extra_rows = [
        item for mt, item in sorted(by_type.items(), key=lambda kv: kv[1]["mission_id"])
        if mt not in assigned_types
    ]
    if extra_rows:
        render_groups.append(("其他任务", extra_rows))

    # 汇总全部进度条规格并在工作线程一次性渲染，避免主事件循环重复创建 PIL 位图。
    col_w = (_CR_INNER_W - 14) // 2
    bar_w = col_w - 28
    bar_specs: list[tuple[str, float, int, int, tuple[int, int, int, int], int]] = [
        ("header", header_status["bar_ratio"], _CR_INNER_W, 10, _CR_COL_VIOLET_BAR, 10),
    ]
    for _, rows in render_groups:
        for row in rows:
            bar_specs.append((row["mission_type"], row["ratio"], bar_w, 9, _cr_progress_ramp_color(row["ratio"]), 5))
    for base_t, ex_t in (("play_live", "play_live_ex"), ("waiting_room", "waiting_room_ex")):
        if base_t in by_type:
            b = by_type[base_t]
            bar_specs.append((base_t, b["ratio"], bar_w, 9, _cr_progress_ramp_color(b["ratio"]), 5))
        if ex_t in by_type:
            e = by_type[ex_t]
            bar_specs.append((ex_t, e["ratio"], bar_w, 7, _CR_COL_VIOLET_BAR, 5))

    bars = await run_in_pool_until_complete(_render_cr_ticked_bars, bar_specs)
    chara_icon = get_chara_icon_by_chara_id(cid)

    def _tx(size: int = 15, bold: bool = False, color=_CR_INK_1) -> TextStyle:
        return TextStyle(font=DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size=size, color=color)

    def _otext(text: str, size: int = 15, bold: bool = False, color=_CR_INK_1) -> TextBox:
        return TextBox(text, _tx(size, bold, color), overflow="clip", optical_center=True).set_padding(0).set_omit_parent_bg(True)

    def _soft_tag(label: str, fg: tuple, bg_rgba: tuple, font_size: int = 12, pad=(8, 2)):
        return _otext(label, font_size, True, fg).set_padding(pad).set_bg(RoundRectBg(bg_rgba, 6))

    def _lr_row(width: int, left_fn, right_fn, row_h: int = 22):
        with Frame().set_size((width, row_h)).set_content_align("l"):
            with HSplit().set_h(row_h).set_sep(6).set_item_align("c").set_content_align("l"):
                left_fn()
            with HSplit().set_size((width, row_h)).set_sep(6).set_item_align("c").set_content_align("r"):
                right_fn()

    def _section_header(title: str, right_text: str = ""):
        row_h = 28
        with Frame().set_size((_CR_INNER_W, row_h)).set_content_align("l"):
            with HSplit().set_h(row_h).set_sep(10).set_item_align("c").set_content_align("l"):
                _otext(title, 20, True, _CR_INK_1)
            if right_text:
                with HSplit().set_size((_CR_INNER_W, row_h)).set_item_align("c").set_content_align("r"):
                    _otext(right_text, 13, False, _CR_INK_2)

    def _draw_mission_card(item: dict):
        is_max = item["next_need"] is None
        is_ready = (item["tag_kind"] == "ready") and not is_max
        card_bg = _CR_CARD_BG_GREEN if is_max else (_CR_CARD_BG_EMPHASIS if is_ready else _CR_CARD_BG)
        uw = item["unit_word"]

        def draw_left():
            _otext(item["title"], 15, True, _CR_INK_1)
            if not is_max and item["tag_txt"]:
                if item["tag_kind"] == "ready":
                    _soft_tag(item["tag_txt"], _CR_COL_JADE, _CR_TAG_OK_BG, 11, (7, 2))
                else:
                    _soft_tag(item["tag_txt"], _CR_COL_ROSE, _CR_TAG_ROSE_BG, 11, (7, 2))

        def draw_right():
            if is_max:
                _soft_tag("已满档", _CR_COL_JADE, _CR_TAG_OK_BG, 12, (8, 2))
                return
            gap_str = f"还差 {item['gap']:,} {uw}"
            if is_ready:
                _soft_tag(gap_str, _CR_COL_BLUE, _CR_TAG_BLUE_BG, 12, (8, 2))
            else:
                _otext(gap_str, 13, False, _CR_INK_2)

        def draw_bottom_left():
            upper = item["upper"]
            pct = (min(item["current"] / upper, 1.0) * 100.0) if upper > 0 else 0.0
            _otext(f"{item['current']:,} / {upper:,} ({pct:.1f}%)", 12, False, _CR_INK_2)

        def draw_bottom_right():
            if is_max:
                _otext("已达全部档位上限", 12, False, _CR_COL_JADE)
            else:
                exp_s = "?" if item["next_exp"] is None else str(item["next_exp"])
                _otext(f"下一档 {item['next_need']:,} {uw}（+{exp_s} EXP）", 12, False, _CR_INK_3)

        with VSplit().set_w(col_w).set_padding((14, 10)).set_sep(7).set_bg(RoundRectBg(card_bg, 10)).set_item_align("l"):
            _lr_row(bar_w, draw_left, draw_right, row_h=22)
            ImageBox(bars[item["mission_type"]], size=(bar_w, 9))
            _lr_row(bar_w, draw_bottom_left, draw_bottom_right, row_h=17)

    canvas_bg = bg if bg is not None else SEKAI_BLUE_BG
    with Canvas(bg=canvas_bg).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(_CR_PANEL_W).set_sep(14).set_content_align("lt").set_item_align("lt"):
            await get_detailed_profile_card(ctx, profile, err_msg, avatar_info=avatar_info)

            # 顶部角色等级总览 + 已核验可直接推进建议（无推进项时自动收起）
            with VSplit().set_w(_CR_PANEL_W).set_padding((22, 16)).set_sep(12).set_bg(roundrect_bg()).set_item_align("l"):
                with Frame().set_size((_CR_INNER_W, 40)).set_content_align("l"):
                    with HSplit().set_h(40).set_sep(12).set_item_align("c").set_content_align("l"):
                        ImageBox(chara_icon, size=(38, 38), use_alphablend=True)
                        _otext(f"{chara_name}  角色等级任务", 21, True, _CR_INK_1)
                        _soft_tag(f"Lv.{cur_lv}", _CR_COL_VIOLET, _CR_TAG_VIOLET_BG, 14, (10, 3))
                        if header_status["after_lv_badge"]:
                            _soft_tag(header_status["after_lv_badge"], _CR_COL_JADE, _CR_TAG_OK_BG, 13, (9, 3))
                    with HSplit().set_size((_CR_INNER_W, 40)).set_sep(12).set_item_align("c").set_content_align("r"):
                        _otext(header_status["exp_text"], 14, True, _CR_INK_2)
                        if header_status["status_ok"]:
                            _soft_tag(header_status["status_badge"], _CR_COL_JADE, _CR_TAG_OK_BG, 13, (10, 3))
                        else:
                            _soft_tag(header_status["status_badge"], _CR_COL_BLUE, _CR_TAG_BLUE_BG, 13, (10, 3))

                ImageBox(bars["header"], size=(_CR_INNER_W, 10))

                if shortcuts:
                    _lr_row(
                        _CR_INNER_W,
                        lambda: _otext("当前可直接推进", 15, True, _CR_INK_1),
                        lambda: _otext("按当前持有卡牌、区域道具与已解锁对话余量筛选", 12, False, _CR_INK_2),
                        row_h=20,
                    )
                    n_sc = len(shortcuts)
                    sc_cols = max(n_sc, 2)
                    sw = (_CR_INNER_W - 12 * (sc_cols - 1)) // sc_cols
                    with HSplit().set_w(_CR_INNER_W).set_sep(12).set_item_align("t").set_content_align("l"):
                        for sc_name, act_txt, gain_txt, proof_txt in shortcuts:
                            with VSplit().set_w(sw).set_padding((13, 10)).set_sep(5).set_bg(RoundRectBg(_CR_CARD_BG_BLUE, 10)).set_item_align("l"):
                                _otext(sc_name, 14, True, _CR_INK_1)
                                _lr_row(
                                    sw - 26,
                                    lambda a=act_txt: _otext(a, 13, True, _CR_COL_BLUE),
                                    lambda gn=gain_txt: _otext(gn, 13, True, _CR_COL_JADE),
                                    row_h=18,
                                )
                                _otext(proof_txt, 12, False, _CR_INK_3)

            # 常规任务分组（每组独立单层毛玻璃面板，2 列等宽网格）
            for grp_title, grp_rows in render_groups:
                ready_cnt = sum(1 for r in grp_rows if r["tag_kind"] == "ready" and r["next_need"] is not None)
                right_summary = (
                    f"共 {len(grp_rows)} 项   当前可直接升档 {ready_cnt} 项"
                    if ready_cnt > 0 else f"共 {len(grp_rows)} 项"
                )
                with VSplit().set_w(_CR_PANEL_W).set_padding((22, 16)).set_sep(10).set_bg(roundrect_bg()).set_item_align("l"):
                    _section_header(grp_title, right_summary)
                    with Grid(col_count=2).set_sep(14, 10):
                        for item in grp_rows:
                            _draw_mission_card(item)
                        if len(grp_rows) % 2 == 1:
                            Spacer(w=col_w, h=1)

            # 队长与休息室（含 EX 无限回目次进度条）
            ex_pairs = [
                (by_type[bt], by_type.get(et))
                for bt, et in (("play_live", "play_live_ex"), ("waiting_room", "waiting_room_ex"))
                if bt in by_type
            ]
            if ex_pairs:
                with VSplit().set_w(_CR_PANEL_W).set_padding((22, 16)).set_sep(10).set_bg(roundrect_bg()).set_item_align("l"):
                    _section_header("队长与休息室", f"共 {len(ex_pairs)} 项   含 EX 无限回目")
                    with HSplit().set_w(_CR_INNER_W).set_sep(14).set_item_align("t").set_content_align("l"):
                        for base_item, ex_item in ex_pairs:
                            is_base_max = base_item["next_need"] is None
                            uw = base_item["unit_word"]
                            with VSplit().set_w(col_w).set_padding((14, 11)).set_sep(7).set_bg(RoundRectBg(_CR_CARD_BG, 10)).set_item_align("l"):
                                _lr_row(
                                    bar_w,
                                    lambda t=base_item["title"]: _otext(t, 15, True, _CR_INK_1),
                                    lambda b=base_item, mx=is_base_max, u=uw: (
                                        _soft_tag("已满档", _CR_COL_JADE, _CR_TAG_OK_BG, 12, (8, 2))
                                        if mx else _otext(f"还差 {b['gap']:,} {u}", 13, False, _CR_INK_2)
                                    ),
                                    row_h=20,
                                )
                                ImageBox(bars[base_item["mission_type"]], size=(bar_w, 9))
                                _lr_row(
                                    bar_w,
                                    lambda b=base_item: _otext(
                                        f"{b['current']:,} / {b['upper']:,} ({(min(b['current']/b['upper'], 1.0)*100.0) if b['upper'] > 0 else 0.0:.1f}%)",
                                        12, False, _CR_INK_2,
                                    ),
                                    lambda b=base_item, mx=is_base_max, u=uw: (
                                        _otext("已达全部档位上限", 12, False, _CR_COL_JADE)
                                        if mx else _otext(f"下一档 {b['next_need']:,} {u}（+{b['next_exp'] or 0} EXP）", 12, False, _CR_INK_3)
                                    ),
                                    row_h=17,
                                )
                                if ex_item is not None:
                                    Spacer(w=1, h=2)
                                    ex_rem = max(0, ex_item["round_need"] - ex_item["in_round"])
                                    if ex_item["round_exp"] > 0:
                                        ex_goal_txt = f"本轮目标 {ex_item['round_need']:,} {uw}（+{ex_item['round_exp']} EXP）"
                                    elif ex_item["round_qty"] > 0:
                                        ex_goal_txt = f"本轮目标 {ex_item['round_need']:,} {uw}（+{ex_item['round_qty']} 水晶）"
                                    else:
                                        ex_goal_txt = f"本轮目标 {ex_item['round_need']:,} {uw}"
                                    _lr_row(
                                        bar_w,
                                        lambda rno=ex_item["round_no"]: (
                                            _otext("EX 任务", 13, True, _CR_INK_2),
                                            _soft_tag(f"第 {rno} 回目", _CR_COL_VIOLET, _CR_TAG_VIOLET_BG, 11, (7, 1)),
                                        ),
                                        lambda rem=ex_rem, u=uw: _otext(f"本轮还差 {rem:,} {u}", 12, False, _CR_INK_2),
                                        row_h=20,
                                    )
                                    ImageBox(bars[ex_item["mission_type"]], size=(bar_w, 7))
                                    _lr_row(
                                        bar_w,
                                        lambda e=ex_item, u=uw: _otext(f"本轮 {e['in_round']:,} / {e['round_need']:,} {u}", 12, False, _CR_INK_3),
                                        lambda gtxt=ex_goal_txt: _otext(gtxt, 12, False, _CR_INK_3),
                                        row_h=16,
                                    )

            # 底栏命令引导（左对齐紧凑单行）
            with Frame().set_w(_CR_PANEL_W).set_padding((22, 12)).set_bg(roundrect_bg()):
                with HSplit().set_size((_CR_INNER_W, 20)).set_item_align("c").set_content_align("l"):
                    _otext(
                        f"发送“/cr任务 {short_nick} all 服装”查看单任务全档位，发送“/cr任务 {short_nick} all 队长”查看 EX 全回目",
                        13, False, _CR_INK_1,
                    )

    add_watermark(canvas, get_redesigned_watermark())
    return await canvas.get_img()


# ======================= 指令处理 ======================= #

# 绑定id或查询绑定id
pjsk_bind = SekaiCmdHandler([
    "/pjsk bind", "/pjsk id",
    "/绑定", "/pjsk 绑定"
], parse_uid_arg=False)
pjsk_bind.check_cdrate(cd).check_wblist(gbl)
@pjsk_bind.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()
    args = ''.join([c for c in args if c.isdigit()])
    await _get_cloud_state(ctx, ctx.user_id)
    
    # 查询已绑定账号。

    if not args:
        has_any = False
        msg = ""
        for region in ALL_SERVER_REGIONS:
            region_ctx = SekaiHandlerContext.from_region(region)
            # 跨服读取绑定时传递消息身份，使超级用户豁免与普通查询保持一致。
            region_ctx.event = ctx.event
            # 绑定列表是“查看自己绑定了什么”，不应被某个历史 UID 黑名单中断；
            # 真正查询数据时仍会按默认逻辑检查 UID 黑名单。
            main_uid = await get_player_bind_id(region_ctx, ctx.user_id, check_bind=False, check_blacklist=False)

            lines = []
            for i in range(await get_player_bind_count(region_ctx, ctx.user_id)):
                uid = await get_player_bind_id(region_ctx, ctx.user_id, index=i, check_blacklist=False)
                is_main = (uid == main_uid)
                uid = process_hide_uid(ctx, uid, keep=6)
                line = f"[{i+1}] {uid}"
                if is_main:
                    line = "*" + line
                lines.append(line)

            if lines:
                has_any = True
                msg += f"【{get_region_name(region)}】\n" + '\n'.join(lines) + '\n'

        if not has_any:
            return await ctx.asend_reply_msg("你还没有绑定过游戏ID，请使用\"/绑定 游戏ID\"进行绑定")
        
        msg += """
标注星号的是查询时默认的主账号，其他账号需要手动指定，例如"/个人信息 u2"查询第二个账号的个人信息
""".strip()
        return await ctx.asend_fold_msg_adaptive(msg.strip())

    # 绑定指定游戏账号。

    # 检查是否在黑名单中
    assert_and_reply(not await check_uid_in_blacklist(args), SEKAI_GAME_ACCOUNT_UNAVAILABLE)
    
    # 检查有效的服务器
    checked_regions = []
    async def check_bind(region: str) -> Optional[Tuple[str, str, str]]:
        try:
            region_ctx = SekaiHandlerContext.from_region(region)
            if not get_gameapi_config(region_ctx).profile_api_url:
                return None
            # 检查格式
            if not validate_uid(region_ctx, args):
                return region, None, f"ID格式错误"
            checked_regions.append(get_region_name(region))
            profile = await get_basic_profile(region_ctx, args, use_cache=False, use_remote_cache=False, raise_when_no_found=False)
            if not profile:
                return region, None, "找不到该ID的玩家"
            user_name = profile['user']['name']
            return region, user_name, None
        except Exception as e:
            logger.warning(f"在 {region} 服务器尝试绑定失败: {get_exc_desc(e)}")
            return region, None, "内部错误，请稍后重试"
        
    check_results = await asyncio.gather(*[check_bind(region) for region in ALL_SERVER_REGIONS])
    check_results = [res for res in check_results if res]
    ok_check_results = [res for res in check_results if res[2] is None]

    if not ok_check_results:
        reply_text = f"所有支持的服务器尝试绑定失败，请检查ID是否正确"
        for region, _, err_msg in check_results:
            if err_msg:
                reply_text += f"\n{get_region_name(region)}: {err_msg}"
        return await ctx.asend_reply_msg(reply_text)
    
    if len(ok_check_results) > 1:
        await ctx.asend_reply_msg(f"该ID在多个服务器都存在！默认绑定找到的第一个服务器")
    region, user_name, _ = ok_check_results[0]
    qid = str(ctx.user_id)
    uid = args

    region_ctx = SekaiHandlerContext.from_region(region)
    last_bind_main_id = await get_player_bind_id(region_ctx, ctx.user_id, check_bind=False)

    # 检查绑定次数限制
    if not check_superuser(ctx.event):
        date = get_date_str()
        all_daily_info = bind_history_db.get(f"{region}_daily", {})
        daily_info = all_daily_info.get(qid, { 'date': date, 'ids': [] })
        if daily_info['date'] != date:
            daily_info = { 'date': date, 'ids': [] }

        today_ids = set(daily_info.get('ids', []))
        today_ids.add(uid)
        if last_bind_main_id:
            today_ids.add(last_bind_main_id) # 当前绑定的id也算在内

        daily_info['ids'] = list(today_ids)
        if len(daily_info['ids']) > DAILY_BIND_LIMITS.get().get(region, 1e9):
            return await ctx.asend_reply_msg(f"你今日绑定{get_region_name(region)}帐号的数量已达上限")
        all_daily_info[qid] = daily_info
        bind_history_db.set(f"{region}_daily", all_daily_info)

    msg = f"{get_region_name(region)}绑定成功: {user_name}"

    # 如果以前没有绑定过其他区服，设置默认服务器
    other_bind = None
    for r in ALL_SERVER_REGIONS:
        if r == region: continue
        other_bind = other_bind or await get_player_bind_id(SekaiHandlerContext.from_region(r), ctx.user_id, check_bind=False)
    default_region = get_user_default_region(ctx.user_id, None)
    if not other_bind and not default_region:
        msg += f"\n已设置你的默认服务器为{get_region_name(region)}，如需修改可使用\"/pjsk服务器\""
        set_user_default_region(ctx.user_id, region)
    if default_region and default_region != region:
        msg += f"\n你的默认服务器为{get_region_name(default_region)}，查询{get_region_name(region)}需加前缀{region}，或使用\"/pjsk服务器\"修改默认服务器"

    # 如果该区服以前没有绑定过，设置默认隐藏id
    assert_and_reply(not await check_qid_in_blacklist(ctx.user_id), SEKAI_QQ_UNAVAILABLE)

    if not last_bind_main_id:
        if is_cloud_account_enabled():
            try:
                await cloud_account_api.call_async(cloud_account_api.set_preferences, region, ctx.user_id, hide_id=True, operator=str(ctx.user_id))
            except Exception as e:
                raise ReplyException(f"云端写入默认隐藏ID设置失败: {e}")
        else:
            lst = profile_db.get("hide_id_list", {})
            if region not in lst:
                lst[region] = []
            if ctx.user_id not in lst[region]:
                lst[region].append(ctx.user_id)
            profile_db.set("hide_id_list", lst)

    # 进行绑定
    bind_msg = await add_player_bind_id(region_ctx, ctx.user_id, uid, set_main=True)
    msg += "\n" + bind_msg

    # 保存绑定历史
    bind_history = bind_history_db.get("history", {})
    if qid not in bind_history:
        bind_history[qid] = []
    bind_history[qid].append({
        "time": int(time.time() * 1000),
        "region": region,
        "uid": uid,
    })
    bind_history_db.set("history", bind_history)
    
    return await ctx.asend_reply_msg(msg.strip())


# 解绑id
pjsk_unbind = SekaiCmdHandler([
    "/pjsk unbind", "/pjsk解绑", "/解绑",
], parse_uid_arg=False)
pjsk_unbind.check_cdrate(cd).check_wblist(gbl)
@pjsk_unbind.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip().lower()
    qid = ctx.user_id
    try:
        args = args.replace('u', '')
        index = int(args) - 1
    except:
        raise ReplyException(f"""
解除第x个账号绑定:"{ctx.original_trigger_cmd} x"
发送"/绑定"查询已绑定的账号
""".strip())
    
    msg = await remove_player_bind_id(ctx, qid, index=index)
    return await ctx.asend_reply_msg(msg)


# 设置主账号
pjsk_set_main = SekaiCmdHandler([
    "/pjsk set main", "/pjsk主账号", "/设置主账号", "/主账号",
], parse_uid_arg=False)
pjsk_set_main.check_cdrate(cd).check_wblist(gbl)
@pjsk_set_main.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()
    qid = ctx.user_id
    try:
        args = args.replace('u', '')
        index = int(args) - 1
    except:
        raise ReplyException(f"""
使用方式: 
设置主账号为你第x个绑定的账号: {ctx.original_trigger_cmd} x
""".strip())
    
    msg = await set_player_main_bind_id(ctx, qid, index=index)
    return await ctx.asend_reply_msg(msg)


# 交换绑定账号顺序
pjsk_swap_bind = SekaiCmdHandler([
    "/pjsk swap bind", "/pjsk交换绑定", 
    "/交换绑定", "/绑定交换", "/交换账号", "/交换账号顺序",
], parse_uid_arg=False)
pjsk_swap_bind.check_cdrate(cd).check_wblist(gbl)
@pjsk_swap_bind.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip().split()
    qid = ctx.user_id
    try:
        index1 = int(args[0].replace('u', '')) - 1
        index2 = int(args[1].replace('u', '')) - 1
    except:
        raise ReplyException(f"""
使用方式:
交换你绑定的第x个和第y个账号的位置: {ctx.original_trigger_cmd} x y
""".strip())
    
    msg = await swap_player_bind_id(ctx, qid, index1=index1, index2=index2)
    return await ctx.asend_reply_msg(msg)


# 隐藏抓包信息
pjsk_hide_suite = SekaiCmdHandler([
    "/pjsk hide suite",
    "/pjsk隐藏抓包", "/隐藏抓包",
])
pjsk_hide_suite.check_cdrate(cd).check_wblist(gbl)
@pjsk_hide_suite.handle()
async def _(ctx: SekaiHandlerContext):
    if is_cloud_account_enabled():
        try:
            await cloud_account_api.call_async(cloud_account_api.set_preferences, ctx.region, ctx.user_id, hide_suite=True, operator=str(ctx.user_id))
        except Exception as e:
            raise ReplyException(f"云端设置隐藏抓包失败: {e}")
    else:
        lst = profile_db.get("hide_suite_list", {})
        if ctx.region not in lst:
            lst[ctx.region] = []
        if ctx.user_id not in lst[ctx.region]:
            lst[ctx.region].append(ctx.user_id)
        profile_db.set("hide_suite_list", lst)
    return await ctx.asend_reply_msg(f"已隐藏{get_region_name(ctx.region)}抓包信息")
    

# 展示抓包信息
pjsk_show_suite = SekaiCmdHandler([
    "/pjsk show suite",
    "/pjsk显示抓包", "/pjsk展示抓包", "/展示抓包",
])
pjsk_show_suite.check_cdrate(cd).check_wblist(gbl)
@pjsk_show_suite.handle()
async def _(ctx: SekaiHandlerContext):
    if is_cloud_account_enabled():
        try:
            await cloud_account_api.call_async(cloud_account_api.set_preferences, ctx.region, ctx.user_id, hide_suite=False, operator=str(ctx.user_id))
        except Exception as e:
            raise ReplyException(f"云端取消隐藏抓包失败: {e}")
    else:
        lst = profile_db.get("hide_suite_list", {})
        if ctx.region not in lst:
            lst[ctx.region] = []
        if ctx.user_id in lst[ctx.region]:
            lst[ctx.region].remove(ctx.user_id)
        profile_db.set("hide_suite_list", lst)
    return await ctx.asend_reply_msg(f"已展示{get_region_name(ctx.region)}抓包信息")


# 隐藏id信息
pjsk_hide_id = SekaiCmdHandler([
    "/pjsk hide id",
    "/pjsk隐藏id", "/pjsk隐藏ID", "/隐藏id", "/隐藏ID",
])
pjsk_hide_id.check_cdrate(cd).check_wblist(gbl)
@pjsk_hide_id.handle()
async def _(ctx: SekaiHandlerContext):
    if is_cloud_account_enabled():
        try:
            await cloud_account_api.call_async(cloud_account_api.set_preferences, ctx.region, ctx.user_id, hide_id=True, operator=str(ctx.user_id))
        except Exception as e:
            raise ReplyException(f"云端设置隐藏ID失败: {e}")
    else:
        lst = profile_db.get("hide_id_list", {})
        if ctx.region not in lst:
            lst[ctx.region] = []
        if ctx.user_id not in lst[ctx.region]:
            lst[ctx.region].append(ctx.user_id)
        profile_db.set("hide_id_list", lst)
    return await ctx.asend_reply_msg(f"已隐藏{get_region_name(ctx.region)}ID信息")


# 展示id信息
pjsk_show_id = SekaiCmdHandler([
    "/pjsk show id",
    "/pjsk显示id", "/pjsk显示ID", "/pjsk展示id", "/pjsk展示ID",
    "/展示id", "/展示ID", "/显示id", "/显示ID",
])
pjsk_show_id.check_cdrate(cd).check_wblist(gbl)
@pjsk_show_id.handle()
async def _(ctx: SekaiHandlerContext):
    if is_cloud_account_enabled():
        try:
            await cloud_account_api.call_async(cloud_account_api.set_preferences, ctx.region, ctx.user_id, hide_id=False, operator=str(ctx.user_id))
        except Exception as e:
            raise ReplyException(f"云端取消隐藏ID失败: {e}")
    else:
        lst = profile_db.get("hide_id_list", {})
        if ctx.region not in lst:
            lst[ctx.region] = []
        if ctx.user_id in lst[ctx.region]:
            lst[ctx.region].remove(ctx.user_id)
        profile_db.set("hide_id_list", lst)
    return await ctx.asend_reply_msg(f"已展示{get_region_name(ctx.region)}ID信息")


# 隐藏个人信息队伍名称
pjsk_hide_deck_name = SekaiCmdHandler([
    "/pjsk hide deck name",
    "/pjsk隐藏队名", "/隐藏队名",
])
pjsk_hide_deck_name.check_cdrate(cd).check_wblist(gbl)
@pjsk_hide_deck_name.handle()
async def _(ctx: SekaiHandlerContext):
    lst = profile_db.get("hide_deck_name_list", {})
    if ctx.region not in lst:
        lst[ctx.region] = []
    if ctx.user_id not in lst[ctx.region]:
        lst[ctx.region].append(ctx.user_id)
    profile_db.set("hide_deck_name_list", lst)
    return await ctx.asend_reply_msg(f"已隐藏{get_region_name(ctx.region)}个人信息队伍名称")


# 显示个人信息队伍名称
pjsk_show_deck_name = SekaiCmdHandler([
    "/pjsk show deck name",
    "/pjsk显示队名", "/pjsk展示队名", "/显示队名", "/展示队名",
])
pjsk_show_deck_name.check_cdrate(cd).check_wblist(gbl)
@pjsk_show_deck_name.handle()
async def _(ctx: SekaiHandlerContext):
    lst = profile_db.get("hide_deck_name_list", {})
    if ctx.region not in lst:
        lst[ctx.region] = []
    if ctx.user_id in lst[ctx.region]:
        lst[ctx.region].remove(ctx.user_id)
    profile_db.set("hide_deck_name_list", lst)
    return await ctx.asend_reply_msg(f"已显示{get_region_name(ctx.region)}个人信息队伍名称")


# 隐藏个人信息综合力与构成
pjsk_hide_power = SekaiCmdHandler([
    "/pjsk hide power",
    "/pjsk隐藏综合力", "/隐藏综合力",
])
pjsk_hide_power.check_cdrate(cd).check_wblist(gbl)
@pjsk_hide_power.handle()
async def _(ctx: SekaiHandlerContext):
    show_lst = profile_db.get("show_power_list", {})
    if ctx.region in show_lst and ctx.user_id in show_lst[ctx.region]:
        show_lst[ctx.region].remove(ctx.user_id)
        profile_db.set("show_power_list", show_lst)
    hide_lst = profile_db.get("hide_power_list", {})
    if ctx.region not in hide_lst:
        hide_lst[ctx.region] = []
    if ctx.user_id not in hide_lst[ctx.region]:
        hide_lst[ctx.region].append(ctx.user_id)
    profile_db.set("hide_power_list", hide_lst)
    return await ctx.asend_reply_msg(f"已隐藏{get_region_name(ctx.region)}个人信息综合力与构成")


# 显示个人信息综合力与构成
pjsk_show_power = SekaiCmdHandler([
    "/pjsk show power",
    "/pjsk显示综合力", "/pjsk展示综合力", "/显示综合力", "/展示综合力",
])
pjsk_show_power.check_cdrate(cd).check_wblist(gbl)
@pjsk_show_power.handle()
async def _(ctx: SekaiHandlerContext):
    show_lst = profile_db.get("show_power_list", {})
    if ctx.region not in show_lst:
        show_lst[ctx.region] = []
    if ctx.user_id not in show_lst[ctx.region]:
        show_lst[ctx.region].append(ctx.user_id)
    profile_db.set("show_power_list", show_lst)
    hide_lst = profile_db.get("hide_power_list", {})
    if ctx.region in hide_lst and ctx.user_id in hide_lst[ctx.region]:
        hide_lst[ctx.region].remove(ctx.user_id)
        profile_db.set("hide_power_list", hide_lst)
    return await ctx.asend_reply_msg(f"已显示{get_region_name(ctx.region)}个人信息综合力与构成")


# 查询单角色角色等级任务总览
pjsk_character_rank_mission = SekaiCmdHandler([
    "/cr任务", "/角色等级任务",
])
pjsk_character_rank_mission.check_cdrate(cd).check_wblist(gbl)
@pjsk_character_rank_mission.handle()
async def _(ctx: SekaiHandlerContext):
    help_msg = f"""
使用方式:
1. {ctx.original_trigger_cmd} 角色名
2. {ctx.original_trigger_cmd} 角色名 all 任务名
示例:
{ctx.original_trigger_cmd} miku
{ctx.original_trigger_cmd} miku all 队长次数
发送“/cr任务 help”获取详细帮助
""".strip()
    raw_args = ctx.get_args().strip()
    assert_and_reply(raw_args, help_msg)
    if raw_args.lower() in ("help", "帮助"):
        help_text = f"""
# CR任务

查询指定角色的角色等级任务进度，或查看某个任务的全量档位表。  
需要📡抓包数据。  
支持服务器: `所有`

## 基础用法

- `{ctx.original_trigger_cmd} miku`
- `{ctx.original_trigger_cmd} miku all 队长次数`

## 查询模式

- `角色名`
  查询该角色的角色任务总览
- `角色名 all 任务名`
  查询该任务的全量档位、达成需求与累计EXP

## 说明

- `队长次数` 和 `休息室次数` 在 `all` 视图下会同时显示普通任务和EX任务
- 其他任务在 `all` 视图下只显示对应单个任务表

## 可用任务名示例

- `队长次数` `队长`
- `休息室次数` `休息室` `控制室`
- `服装` `衣装`
- `表情` `贴纸`
- `区域对话`
- `前篇` `前编`
- `后篇` `后编`
- `anvo`
- `单人道具` `单人家具`
- `团体道具` `团家具`
- `属性花树` `树花` `属性家具` `属性道具` `植物`
- `心愿树` `大树` `想いの大樹`
- `卡面` `图鉴` `成员`
- `4星技能` `四星技能` `四星slv` `4星slv`
- `低星技能` `低星slv`
- `4星专精` `四星专精` `四星突破` `4星突破` `4星mr` `四星mr`
- `低星专精` `低星突破` `低星mr`
- `台词` `语音`
- `ms家具` `烤森家具`
- `ms画布` `烤森画布`
- `ms对话` `烤森对话`
""".strip()
        return await ctx.asend_reply_msg(await get_image_cq(
            await markdown_to_image(help_text, width=760),
            low_quality=True, quality=85, subsampling=2,
        ))
    nickname, rest = extract_nickname_from_args(raw_args)
    assert_and_reply(nickname, f"未识别到角色名称\n{help_msg}")
    cid = get_cid_by_nickname(nickname)
    assert_and_reply(cid is not None, f"角色名无效: {nickname}")

    rest = rest.strip()
    if rest:
        from .education import (
            extract_character_rank_all_flag,
            extract_character_rank_mission_type,
            compose_character_rank_mission_all_image,
        )
        show_all, rest = extract_character_rank_all_flag(rest)
        if show_all:
            mission_type, rest = extract_character_rank_mission_type(rest)
            assert_and_reply(mission_type is not None and not rest.strip(), f"未识别到角色等级任务名\n{help_msg}")
            return await ctx.asend_reply_msg(await get_image_cq(
                await compose_character_rank_mission_all_image(ctx, ctx.user_id, cid, mission_type),
                low_quality=True, quality=85, subsampling=2,
            ))
        assert_and_reply(False, f"参数无法解析: {rest}\n{help_msg}")

    # Suite 网络拉取与 MasterData 预取并发执行；可选余量字段用 strict=False，避免未开烤森账号报错。
    cr_suite_filter = get_detailed_profile_card_filter(
        "userCharacterMissionV2s",
        "userCharacterMissionV2Statuses",
        "userCharacters",
        *_CR_OVERVIEW_OPTIONAL_SUITE_KEYS,
    )
    profile_task = asyncio.create_task(
        get_detailed_profile(
            ctx,
            ctx.user_id,
            filter=cr_suite_filter,
            raise_exc=True,
            strict=False,
        )
    )
    md_task = asyncio.create_task(_prepare_cr_overview_masterdata(ctx))
    try:
        profile, err_msg = await profile_task
    except Exception:
        md_task.cancel()
        await asyncio.gather(md_task, return_exceptions=True)
        raise
    md_bundle = await md_task

    missing = [key for key in _CR_OVERVIEW_REQUIRED_SUITE_KEYS if profile.get(key) is None]
    if missing:
        raise ReplyException(format_suite_missing_fields_error(ctx, profile, missing))

    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_character_rank_mission_overview_image(
            ctx, profile, err_msg, cid, md_bundle=md_bundle,
        ),
        low_quality=True, quality=85, subsampling=2,
    ))


# 查询个人名片
pjsk_info = SekaiCmdHandler([
    "/pjsk profile",
    "/个人信息", "/名片", "/pjsk 个人信息", "/pjsk 名片",
])
pjsk_info.check_cdrate(cd).check_wblist(gbl)
@pjsk_info.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()
    vertical, legacy, args = _parse_profile_layout_args(args)

    uid = await get_player_bind_id(ctx)
    # 绑定账号确认后，将基础资料、自定义背景读取与可选 Suite 头像框查询并发执行。
    bg_task = asyncio.create_task(get_profile_bg_settings(ctx, uid=uid))
    detail_task = asyncio.create_task(
        get_detailed_profile(
            ctx, ctx.user_id, raise_exc=False, ignore_hide=True,
            filter=['upload_time', 'userPlayerFrames'],
            strict=False,
        )
    )
    try:
        profile = await get_basic_profile(ctx, uid, use_cache=True, use_remote_cache=False)
        bg_settings, (detail_profile, _) = await asyncio.gather(bg_task, detail_task)
    except BaseException:
        for task in (bg_task, detail_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(bg_task, detail_task, return_exceptions=True)
        raise
    logger.info(f"绘制名片 region={ctx.region} uid={uid}")
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_profile_image(
            ctx,
            profile,
            vertical=vertical,
            legacy=legacy,
            bg_settings=bg_settings,
            detail_profile=detail_profile,
        ),
        low_quality=True, quality=95,
    ))


# 查询注册时间
pjsk_reg_time = SekaiCmdHandler([
    "/pjsk reg time",
    "/注册时间", "/pjsk 注册时间", "/查时间",
])
pjsk_reg_time.check_cdrate(cd).check_wblist(gbl)
@pjsk_reg_time.handle()
async def _(ctx: SekaiHandlerContext):
    uid = await get_player_bind_id(ctx)
    reg_time = get_register_time(ctx.region, uid)
    elapsed = datetime.now() - reg_time
    region_name = get_region_name(ctx.region)
    return await ctx.asend_reply_msg(f"{region_name}注册时间: {reg_time.strftime('%Y-%m-%d %H:%M:%S')} ({elapsed.days}天前)")


# 检查profile服务器状态
pjsk_check_service = SekaiCmdHandler([
    "/pjsk check service", "/pcs", "/pjsk检查服务状态",
])
pjsk_check_service.check_cdrate(cd).check_wblist(gbl)
@pjsk_check_service.handle()
async def _(ctx: SekaiHandlerContext):
    url = get_gameapi_config(ctx).api_status_url
    assert_and_reply(url, f"暂无 {ctx.region} 的查询服务器")
    try:
        data = await request_gameapi(url)
        assert data['status'] == 'ok'
    except Exception as e:
        logger.print_exc(f"profile查询服务状态异常")
        return await ctx.asend_reply_msg(f"profile查询服务异常: {str(e)}")
    return await ctx.asend_reply_msg("profile查询服务正常")


# ================================ Suite 用户命令 ================================ #
# 这里统一收拢 suite 新链路相关的用户入口：
# - `/抓包模式`：控制 suite_source_mode
# - `/授权`：发起 Haruki OAuth2 授权
# - `/抓包信息`：按“当前实际会走的单一链路”展示状态


# 设置 suite 抓包来源模式
pjsk_data_mode = SekaiCmdHandler([
    "/pjsk data mode",
    "/pjsk抓包模式", "/pjsk抓包获取模式", "/抓包模式",
])
pjsk_data_mode.check_cdrate(cd).check_wblist(gbl)
@pjsk_data_mode.handle()
async def _(ctx: SekaiHandlerContext):
    suite_source_modes = profile_db.get("suite_source_modes", {})
    cur_mode = await get_user_suite_source_mode_async(ctx, ctx.user_id)
    help_text = f"""
你的{get_region_name(ctx.region)}Suite数据获取模式: {cur_mode}
---
使用\"{ctx.original_trigger_cmd} 模式名\"来切换模式，可用模式名如下:
【default】（推荐）
自己查自己时先走Haruki Oauth2，失败再回退Haruki Public-API
【oauth】
自己查自己时只走Haruki Oauth2，不再回退Public-API
【public】
统一只走Haruki Public-API（数据可能被他人直接获取）
""".strip()

    ats = ctx.get_at_qids()
    if ats and ats[0] != int(ctx.bot.self_id):
        qid = ats[0]
        assert_and_reply(check_superuser(ctx.event), "只有超级管理能修改别人的模式")
    else:
        qid = ctx.user_id

    raw_args = ctx.get_args().strip().lower()
    if not raw_args:
        return await ctx.asend_reply_msg(help_text)
    assert_and_reply(raw_args in VALID_SUITE_SOURCE_MODES or raw_args in VALID_DATA_MODES, help_text)

    normalized_mode = _normalize_suite_source_mode(raw_args)
    if is_cloud_account_enabled():
        try:
            await cloud_account_api.call_async(cloud_account_api.set_preferences,
                ctx.region,
                qid,
                suite_source_mode=normalized_mode,
                operator=str(ctx.user_id),
            )
        except Exception as e:
            raise ReplyException(f"云端切换Suite抓包模式失败: {e}")
    else:
        if ctx.region not in suite_source_modes:
            suite_source_modes[ctx.region] = {}
        suite_source_modes[ctx.region][str(qid)] = normalized_mode
        profile_db.set("suite_source_modes", suite_source_modes)

    compat_note = ""
    if raw_args != normalized_mode:
        compat_note = f"\n（输入的旧模式 {raw_args} 已自动归一化为 {normalized_mode}）"

    if qid == ctx.user_id:
        return await ctx.asend_reply_msg(
            f"切换{get_region_name(ctx.region)}Suite抓包模式:\n{cur_mode} -> {normalized_mode}{compat_note}"
        )
    return await ctx.asend_reply_msg(
        f"切换 {qid} 的{get_region_name(ctx.region)}Suite抓包模式:\n{cur_mode} -> {normalized_mode}{compat_note}"
    )


# ================================ 授权链接投递 ================================ #
OAUTH_AUTHORIZE_GROUP_GUIDE = (
    "请私聊 Bot 发送 /授权 获取链接；如需在本群发送，请使用 /授权 force。"
)


async def reply_oauth_authorize_link(ctx: SekaiHandlerContext, url: str, force: bool = False):
    """私聊直接发送授权链接；群内只有明确指定 force 才允许发送。"""
    if is_group_msg(ctx.event) and not force:
        return await ctx.asend_reply_msg(OAUTH_AUTHORIZE_GROUP_GUIDE)

    message = f"请复制到浏览器中打开以下链接完成 Haruki OAuth2 授权（链接 10 分钟内有效）：\n{url}"
    if is_group_msg(ctx.event):
        message = "请勿转发授权链接。\n" + message
    return await ctx.asend_reply_msg(message)


sekai_oauth_authorize = SekaiCmdHandler([
    "/授权", "/sekai授权", "/pjsk授权",
], parse_uid_arg=False, parse_data_mode_arg=False)
sekai_oauth_authorize.check_cdrate(cd).check_wblist(gbl)
@sekai_oauth_authorize.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip().lower()
    assert_and_reply(args in {'', 'force'}, "参数错误，请使用 /授权 或 /授权 force")
    force = args == 'force'
    if is_group_msg(ctx.event) and not force:
        # 普通群聊只给引导，不生成 pending state，也不清理账号缓存或请求 Cloud。
        return await ctx.asend_reply_msg(OAUTH_AUTHORIZE_GROUP_GUIDE)

    qid = str(ctx.user_id)
    try:
        # 授权前先清掉本进程中的旧状态，减少“刚授权成功但短时间还走旧缓存”的错觉。
        clear_oauth_runtime_cache(qid)
        cloud_account_api.invalidate_state_cache(qid=qid)
        url = await build_authorize_url(qid)
    except Exception as e:
        raise ReplyException(f"生成授权链接失败: {e}")

    return await reply_oauth_authorize_link(ctx, url, force=force)


# 查询 suite 抓包数据状态
pjsk_check_data = SekaiCmdHandler([
    "/pjsk check data",
    "/pjsk抓包", "/pjsk抓包状态", "/pjsk抓包数据", "/pjsk抓包查询", "/抓包数据", "/抓包状态", "/抓包信息",
])
pjsk_check_data.check_cdrate(cd).check_wblist(gbl)
@pjsk_check_data.handle()
async def _(ctx: SekaiHandlerContext):
    cqs = extract_cq_code(ctx.get_msg())
    qid = int(cqs['at'][0]['qq']) if 'at' in cqs else ctx.user_id
    uid = await get_player_bind_id(ctx)
    suite_mode = await get_user_suite_source_mode_async(ctx, qid)

    msg = f"{process_hide_uid(ctx, uid, keep=6)}({ctx.region.upper()}) Suite数据\n"
    profile, err = await get_detailed_profile(
        ctx,
        qid,
        raise_exc=False,
        mode=suite_mode,
        filter=["upload_time"],
        strict=False,
    )

    if err:
        source_label = get_suite_expected_source_name(ctx, qid, str(uid), suite_mode)
        err = err[err.find(']') + 1:].strip() if ']' in err else err
        msg += f"[{source_label}]\n获取失败: {err}\n"
    else:
        source_label = get_suite_source_display_name(profile.get("source"))
        msg += f"[{source_label}]\n"
        upload_time = datetime.fromtimestamp(profile["upload_time"] / 1000)
        upload_time_text = upload_time.strftime("%m-%d %H:%M:%S") + f"({get_readable_datetime(upload_time, show_original_time=False)})"
        if local_source := profile.get("local_source"):
            upload_time_text = local_source + " " + upload_time_text
        msg += f"{upload_time_text}\n"
        if warning_text := get_suite_public_warning_text(ctx, profile):
            msg += f"{warning_text}\n"

    if oauth_status_text := get_suite_oauth_status_text(ctx, qid, str(uid), suite_mode, profile, err):
        msg += f"{oauth_status_text}\n"

    msg += f"---\n"
    msg += f"该指令查询Suite数据，查询Mysekai数据请使用\"/{ctx.region}msd\"\n"
    msg += f"发送\"/抓包\"获取抓包教程"

    return await ctx.asend_reply_msg(msg.strip())






# 添加游戏id到黑名单
pjsk_blacklist = CmdHandler([
    "/pjsk blacklist add", "/pjsk add blacklist",
    "/pjsk黑名单添加", "/pjsk添加黑名单",
], logger)
pjsk_blacklist.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_blacklist.handle()
async def _(ctx: HandlerContext):
    region, uid, reason = _parse_uid_blacklist_args(ctx.get_args().strip())
    if is_cloud_account_enabled():
        try:
            await cloud_account_api.call_async(cloud_account_api.add_blacklist,
                "uid",
                uid,
                region=region,
                reason=reason or None,
                operator=str(ctx.user_id),
            )
        except Exception as e:
            raise ReplyException(f"添加游戏ID黑名单失败: {e}")
    else:
        blacklist = [str(item) for item in profile_db.get("blacklist", [])]
        if uid in blacklist:
            return await ctx.asend_reply_msg(f"ID {uid} 已在黑名单中")
        blacklist.append(uid)
        profile_db.set("blacklist", blacklist)
    extra = f"\n原因: {reason}" if reason else ""
    return await ctx.asend_reply_msg(f"已将 {region.upper()} 游戏ID {uid} 加入黑名单{extra}")
    assert_and_reply(args, "请提供要添加的游戏ID")
    blacklist = profile_db.get("blacklist", [])
    if args in blacklist:
        return await ctx.asend_reply_msg(f"ID {args} 已在黑名单中")
    blacklist.append(args)
    profile_db.set("blacklist", blacklist)
    return await ctx.asend_reply_msg(f"ID {args} 已添加到黑名单中")


# 移除游戏id到黑名单
pjsk_blacklist_remove = CmdHandler([
    "/pjsk blacklist remove", "/pjsk blacklist del", "/pjsk remove blacklist", "/pjsk del blacklist",
    "/pjsk黑名单移除", "/pjsk移除黑名单", "/pjsk删除黑名单",
], logger)
pjsk_blacklist_remove.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_blacklist_remove.handle()
async def _(ctx: HandlerContext):
    region, uid, _ = _parse_uid_blacklist_args(ctx.get_args().strip())
    if is_cloud_account_enabled():
        try:
            removed = await cloud_account_api.call_async(cloud_account_api.remove_blacklist,
                "uid",
                uid,
                region=region,
                operator=str(ctx.user_id),
            )
        except Exception as e:
            raise ReplyException(f"移除游戏ID黑名单失败: {e}")
        if not removed:
            return await ctx.asend_reply_msg(f"{region.upper()} 游戏ID {uid} 不在黑名单中")
    else:
        blacklist = [str(item) for item in profile_db.get("blacklist", [])]
        if uid not in blacklist:
            return await ctx.asend_reply_msg(f"ID {uid} 不在黑名单中")
        blacklist.remove(uid)
        profile_db.set("blacklist", blacklist)
    return await ctx.asend_reply_msg(f"已将 {region.upper()} 游戏ID {uid} 移出黑名单")
    assert_and_reply(args, "请提供要移除的游戏ID")
    blacklist = profile_db.get("blacklist", [])
    if args not in blacklist:
        return await ctx.asend_reply_msg(f"ID {args} 不在黑名单中")
    blacklist.remove(args)
    profile_db.set("blacklist", blacklist)
    return await ctx.asend_reply_msg(f"ID {args} 已从黑名单中移除")


# 验证用户游戏帐号
pjsk_qid_blacklist = CmdHandler([
    "/pjsk qid blacklist add", "/pjsk add qid blacklist",
    "/pjsk qq blacklist add", "/pjsk add qq blacklist",
], logger)
pjsk_qid_blacklist.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_qid_blacklist.handle()
async def _(ctx: HandlerContext):
    qid, reason = _parse_qid_blacklist_args(ctx.get_args().strip())
    if is_cloud_account_enabled():
        try:
            await cloud_account_api.call_async(cloud_account_api.add_blacklist,
                "qid",
                qid,
                reason=reason or None,
                operator=str(ctx.user_id),
            )
        except Exception as e:
            raise ReplyException(f"添加QQ黑名单失败: {e}")
    else:
        blacklist = _get_local_qid_blacklist()
        if qid in blacklist:
            return await ctx.asend_reply_msg(f"QQ {qid} 已在黑名单中")
        blacklist.append(qid)
        profile_db.set("qid_blacklist", blacklist)
    extra = f"\n原因: {reason}" if reason else ""
    return await ctx.asend_reply_msg(f"已将 QQ {qid} 加入黑名单{extra}")


pjsk_qid_blacklist_remove = CmdHandler([
    "/pjsk qid blacklist remove", "/pjsk qid blacklist del",
    "/pjsk remove qid blacklist", "/pjsk del qid blacklist",
    "/pjsk qq blacklist remove", "/pjsk qq blacklist del",
], logger)
pjsk_qid_blacklist_remove.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_qid_blacklist_remove.handle()
async def _(ctx: HandlerContext):
    qid, _ = _parse_qid_blacklist_args(ctx.get_args().strip())
    if is_cloud_account_enabled():
        try:
            removed = await cloud_account_api.call_async(cloud_account_api.remove_blacklist,
                "qid",
                qid,
                operator=str(ctx.user_id),
            )
        except Exception as e:
            raise ReplyException(f"移除QQ黑名单失败: {e}")
        if not removed:
            return await ctx.asend_reply_msg(f"QQ {qid} 不在黑名单中")
    else:
        blacklist = _get_local_qid_blacklist()
        if qid not in blacklist:
            return await ctx.asend_reply_msg(f"QQ {qid} 不在黑名单中")
        blacklist.remove(qid)
        profile_db.set("qid_blacklist", blacklist)
    return await ctx.asend_reply_msg(f"已将 QQ {qid} 移出黑名单")


pjsk_blacklist_list = CmdHandler([
    "/pjsk blacklist list", "/pjsk list blacklist",
    "/pjsk黑名单列表", "/pjsk查看黑名单",
], logger)
pjsk_blacklist_list.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_blacklist_list.handle()
async def _(ctx: HandlerContext):
    return await ctx.asend_fold_msg_adaptive(await _format_uid_blacklist_list_text())


pjsk_qid_blacklist_list = CmdHandler([
    "/pjsk qid blacklist list", "/pjsk list qid blacklist",
    "/pjsk qq blacklist list", "/pjsk list qq blacklist",
], logger)
pjsk_qid_blacklist_list.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_qid_blacklist_list.handle()
async def _(ctx: HandlerContext):
    return await ctx.asend_fold_msg_adaptive(await _format_qid_blacklist_list_text())


verify_game_account = SekaiCmdHandler([
    "/pjsk verify", "/pjsk验证",
])
verify_game_account.check_cdrate(cd).check_wblist(gbl).check_cdrate(verify_rate_limit)
@verify_game_account.handle()
async def _(ctx: SekaiHandlerContext):
    await ctx.block_region(key=str(ctx.user_id))
    await verify_user_game_account(ctx)


# 查询用户验证过的游戏ID列表
get_verified_uids = SekaiCmdHandler([
    "/pjsk verify list", "/pjsk验证列表", "/pjsk验证状态", 
])
get_verified_uids.check_cdrate(cd).check_wblist(gbl)
@get_verified_uids.handle()
async def _(ctx: SekaiHandlerContext):
    uids = await get_user_verified_uids(ctx)
    msg = ""
    region_name = get_region_name(ctx.region)
    if not uids:
        msg += f"你还没有验证过任何{region_name}游戏ID\n"
    else:
        msg += f"你验证过的{region_name}游戏ID:\n"
        for uid in uids:
            msg += process_hide_uid(ctx, uid, keep=6) + "\n"
    msg += f"---\n"
    msg += f"使用\"/{ctx.region}pjsk验证\"进行验证"
    return await ctx.asend_reply_msg(msg)


# 上传个人信息背景图片
upload_profile_bg = SekaiCmdHandler([
    "/pjsk upload profile bg", "/pjsk upload profile background",
    "/上传个人信息背景", "/上传个人信息图片", "/上传个人背景", "/上传个人信息",
])
upload_profile_bg.check_cdrate(cd).check_wblist(gbl).check_cdrate(profile_bg_upload_rate_limit)
@upload_profile_bg.handle()
async def _(ctx: SekaiHandlerContext):
    await ctx.block_region(key=str(ctx.user_id))

    args = ctx.get_args().strip()
    force = False
    if 'force' in args and check_superuser(ctx.event):
        force = True
        args = args.replace('force', '').strip()

    uid = await get_uid_and_check_verified(ctx, force)
    img_url = await ctx.aget_image_urls(return_first=True)
    res = await image_safety_check(img_url)
    if res.suggest_block():
        raise ReplyException(f"图片审核结果: {res.message}")
    img = await download_image(img_url)
    await set_profile_bg_settings(ctx, image=img, force=force)

    msg = f"背景设置成功，使用\"/{ctx.region}调整个人信息\"可以调整界面方向、模糊、透明度\n"
    if res.suggest_review():
        msg += f"图片审核结果: {res.message}"
        logger.warning(f"用户 {ctx.user_id} 上传的个人信息背景图片需要人工审核: {res.message}")
        review_log_path = f"{SEKAI_PROFILE_DIR}/profile_bg_review.log"
        with open(review_log_path, 'a', encoding='utf-8') as f:
            f.write(f"{datetime.now().isoformat()} {ctx.user_id} set {ctx.region} {uid}\n")

    try:
        img_cq = await get_image_cq(
            await compose_profile_image(ctx, await get_basic_profile(ctx, uid)),
            low_quality=True, quality=85, subsampling=2,
        )
        msg = img_cq + msg.strip()
    except Exception as e:
        logger.print_exc(f"绘制个人信息背景图片失败: {get_exc_desc(e)}")
        msg += f"绘制个人信息背景图片失败: {get_exc_desc(e)}"

    return await ctx.asend_reply_msg(msg)


# 清空个人信息背景图片
clear_profile_bg = SekaiCmdHandler([
    "/pjsk clear profile bg", "/pjsk clear profile background",
    "/清空个人信息背景", "/清除个人信息背景",  "/清空个人信息图片", "/清除个人信息图片", 
])
clear_profile_bg.check_cdrate(cd).check_wblist(gbl)
@clear_profile_bg.handle()
async def _(ctx: SekaiHandlerContext):
    await ctx.block_region(key=str(ctx.user_id))

    args = ctx.get_args().strip()
    force = False
    if 'force' in args and check_superuser(ctx.event):
        force = True
        args = args.replace('force', '').strip()

    await set_profile_bg_settings(ctx, remove_image=True, force=force)
    return await ctx.asend_reply_msg(f"已清空{get_region_name(ctx.region)}个人信息背景图片")


# 调整个人信息背景设置
adjust_profile_bg = SekaiCmdHandler([
    "/pjsk adjust profile", "/pjsk adjust profile bg", "/pjsk adjust profile background",
    "/调整个人信息背景", "/调整个人信息", "/设置个人信息", "/设置个人信息背景",
])
adjust_profile_bg.check_cdrate(cd).check_wblist(gbl)
@adjust_profile_bg.handle()
async def _(ctx: SekaiHandlerContext):
    await ctx.block_region(key=str(ctx.user_id))

    args = ctx.get_args().strip()
    force = False
    if 'force' in args and check_superuser(ctx.event):
        force = True
        args = args.replace('force', '').strip()

    uid = await get_uid_and_check_verified(ctx, force)
    HELP = f"""
调整版式(新版默认 / 旧版横屏 / 竖屏):
{ctx.original_trigger_cmd} 新版 / 旧版 / 竖屏
调整界面模糊度(0为无模糊):
{ctx.original_trigger_cmd} 模糊 0~10
调整界面透明度(0为不透明):
{ctx.original_trigger_cmd} 透明 0~100
""".strip()
    
    args = ctx.get_args().strip()
    if not args:
        settings = await get_profile_bg_settings(ctx)
        msg = f"当前{get_region_name(ctx.region)}个人信息背景设置:\n"
        msg += f"ID: {process_hide_uid(ctx, uid, keep=6)}\n"
        msg += f"版式: {_format_profile_layout_name(settings.vertical, settings.legacy)}\n"
        msg += f"模糊度: {settings.blur}\n"
        msg += f"透明度: {100 - int(settings.alpha * 100 // 255)}\n"
        msg += f"---\n"
        msg += HELP
        return await ctx.asend_reply_msg(msg.strip())

    vertical, legacy, blur, alpha = None, None, None, None
    try:
        args = args.replace('度', '').replace('%', '')
        vertical, legacy, args = _parse_profile_layout_args(args)

        if '全模糊' in args:
            blur = 10
        elif '无模糊' in args or '不模糊' in args:
            blur = 0
        elif '模糊' in args:
            numarg = args.split('模糊')[1].strip()
            num = ''
            for c in numarg:
                if c.isdigit():
                    num += c
                elif num:
                    break
            blur = int(num)

        if '不透明' in args:
            alpha = 255
        elif '全透明' in args:
            alpha = 0
        elif '透明' in args:
            numarg = args.split('透明')[1].strip()
            num = ''
            for c in numarg:
                if c.isdigit():
                    num += c
                elif num:
                    break
            alpha = (100 - int(num)) * 255 // 100
    except:
        raise ReplyException(HELP)
    
    if blur is not None:
        assert_and_reply(0 <= blur <= 10, "模糊度必须在0到10之间")
    if alpha is not None:
        assert_and_reply(0 <= alpha <= 255, "透明度必须在0到100之间")
    
    await set_profile_bg_settings(ctx, vertical=vertical, legacy=legacy, blur=blur, alpha=alpha, force=force)
    settings = await get_profile_bg_settings(ctx)

    msg = f"当前设置: {_format_profile_layout_name(settings.vertical, settings.legacy)} 透明度{100 - int(settings.alpha * 100 / 255)} 模糊度{settings.blur}\n"

    try:
        img_cq = await get_image_cq(
            await compose_profile_image(ctx, await get_basic_profile(ctx, uid)),
            low_quality=True, quality=85, subsampling=2,
        )
        msg = img_cq + msg.strip()
    except Exception as e:
        logger.print_exc(f"绘制个人信息背景图片失败: {get_exc_desc(e)}")
        msg += f"绘制个人信息背景图片失败: {get_exc_desc(e)}"
    return await ctx.asend_reply_msg(msg.strip())


# 查询用户统计
pjsk_user_sta = CmdHandler([
    "/pjsk user sta", "/用户统计",
], logger)
pjsk_user_sta.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_user_sta.handle()
async def _(ctx: HandlerContext):
    args = ctx.get_args().strip()
    group_mode = False
    detail_mode = False
    if '群' in args or 'group' in args:
        group_mode = True
    if '详细' in args or 'detail' in args:
        detail_mode = True
    bind_list: Dict[str, Dict[str, str | list[str]]] = await _get_bind_list_snapshot()
    suite_total, mysekai_total, qid_set = 0, 0, set()
    suite_source_total: dict[str, int] = {}
    mysekai_source_total: dict[str, int] = {}

    msg = "所有群聊统计:\n" if not group_mode else "当前群聊统计:\n"
    group_qids = set([str(m['user_id']) for m in await get_group_users(ctx.bot, ctx.group_id)])

    for region in ALL_SERVER_REGIONS:
        qids = set(bind_list.get(region, {}).keys())
        uids = set()
        if group_mode:
            qids = qids.intersection(group_qids)
            for qid in qids:
                for uid in to_list(bind_list.get(region, {}).get(qid, [])):
                    uids.add(uid)
        qid_set.update(qids)

        suites = [
            s for s in glob.glob(config.get("suite_path").format(region=region))
            if os.path.isfile(s) and not is_aux_user_data_file(s)
        ]
        if group_mode:
            suites = [s for s in suites if get_uid_from_user_data_file(s) in uids]
        suite_total += len(suites)

        mysekais = [
            m for m in glob.glob(config.get("mysekai_path").format(region=region))
            if os.path.isfile(m) and not is_aux_user_data_file(m)
        ]
        if group_mode:
            mysekais = [m for m in mysekais if get_uid_from_user_data_file(m) in uids]
        mysekai_total += len(mysekais)

        msg += f"【{get_region_name(region)}】\n绑定 {len(qids)} | Suite {len(suites)} | MySekai {len(mysekais)}\n"

        if detail_mode:
            suite_source_num: dict[str, int] = {}
            mysekai_source_num: dict[str, int] = {}
            def get_detail():
                for p in suites:
                    local_source = get_user_data_local_source(p)
                    suite_source_num[local_source] = suite_source_num.get(local_source, 0) + 1
                for k, v in suite_source_num.items():
                    suite_source_total[k] = suite_source_total.get(k, 0) + v
                for p in mysekais:
                    local_source = get_user_data_local_source(p)
                    mysekai_source_num[local_source] = mysekai_source_num.get(local_source, 0) + 1
                for k, v in mysekai_source_num.items():
                    mysekai_source_total[k] = mysekai_source_total.get(k, 0) + v
            await run_in_pool(get_detail)
            msg += "Suite来源: " + " | ".join([f"{k} {v}" for k, v in suite_source_num.items()]) + "\n"
            msg += "MySekai来源: " + " | ".join([f"{k} {v}" for k, v in mysekai_source_num.items()]) + "\n"


    msg += f"---\n【总计】\n绑定 {len(qid_set)} | Suite {suite_total} | MySekai {mysekai_total}"
    if detail_mode:
        msg += "\nSuite来源: " + " | ".join([f"{k} {v}" for k, v in suite_source_total.items()])
        msg += "\nMySekai来源: " + " | ".join([f"{k} {v}" for k, v in mysekai_source_total.items()])

    return await ctx.asend_fold_msg_adaptive(msg.strip())


# 查询绑定历史
pjsk_bind_history = CmdHandler([
    "/pjsk bind history", "/pjsk bind his", "/绑定历史", "/绑定记录",
], logger, priority=1)
pjsk_bind_history.check_cdrate(cd).check_wblist(gbl).check_superuser()
@pjsk_bind_history.handle()
async def _(ctx: HandlerContext):
    args = ctx.get_args().strip()
    uid = None
    for region in ALL_SERVER_REGIONS:
        if validate_uid(SekaiHandlerContext.from_region(region), args):
            uid = args
            break

    if not uid:
        if ats := ctx.get_at_qids():
            qid = str(ats[0])
        else:
            qid = args

    bind_history = bind_history_db.get("history", {})
    if uid:
        # 游戏ID查QQ号
        has_any = False
        msg = f"当前绑定游戏ID{uid}的QQ用户:\n"
        bind_list_snapshot = await _get_bind_list_snapshot()
        for region in ALL_SERVER_REGIONS:
            bind_list: Dict[str, str | list[str]] = bind_list_snapshot.get(region, {})
            for qid, items in bind_list.items():
                if uid in to_list(items):
                    msg += f"{qid}\n"
                    has_any = True
        if not has_any:
            msg += "无\n"

        has_any = False
        msg += f"曾经绑定过{uid}的QQ用户:\n"
        for qid, items in bind_history.items():
            for item in items:
                if item['uid'] == uid:
                    time = datetime.fromtimestamp(item['time'] / 1000).strftime('%Y-%m-%d %H:%M:%S')
                    msg += f"[{time}] {qid}"
                    has_any = True
        if not has_any:
            msg += "无\n"
            
    else:
        # QQ号查游戏ID
        has_any = False
        msg = f"用户{qid}当前绑定:\n"
        for region in ALL_SERVER_REGIONS:
            region_ctx = SekaiHandlerContext.from_region(region)
            # 管理员代查继承原消息身份，使用统一入口中的 SUPERUSER 豁免。
            region_ctx.event = ctx.event
            # 管理员查绑定关系时也只展示关系本身，避免单个黑名单 UID 让整页不可读。
            main_uid = await get_player_bind_id(region_ctx, qid, check_bind=False, check_blacklist=False)
            lines = []
            for i in range(await get_player_bind_count(region_ctx, qid)):
                uid = await get_player_bind_id(region_ctx, qid, index=i, check_blacklist=False)
                is_main = (uid == main_uid)
                line = f"[{i+1}] {uid}"
                if is_main:
                    line = "*" + line
                lines.append(line)
            if lines:
                has_any = True
                msg += f"【{get_region_name(region)}】\n" + '\n'.join(lines) + '\n'
        if not has_any:
            msg += "无\n"

        has_any = False
        msg += f"用户{qid}的绑定历史:\n"
        items = bind_history.get(qid, [])
        for item in items:
            time = datetime.fromtimestamp(item['time'] / 1000).strftime('%Y-%m-%d %H:%M:%S')
            msg += f"[{time}]\n{item['region']} {item['uid']}\n"
            has_any = True
        if not has_any:
            msg += "无\n"

    return await ctx.asend_fold_msg_adaptive(msg.strip())


# 创建游客账号
pjsk_create_guest_account = SekaiCmdHandler([
    "/pjsk create guest", "/pjsk register", "/pjsk注册",
], regions=['jp', 'en'])
guest_account_create_rate_limit = RateLimit(file_db, logger, 2, 'd', rate_limit_name='注册游客账号')
pjsk_create_guest_account.check_cdrate(cd).check_wblist(gbl).check_cdrate(guest_account_create_rate_limit)
@pjsk_create_guest_account.handle()
async def _(ctx: SekaiHandlerContext):
    region_name = get_region_name(ctx.region)
    url = get_gameapi_config(ctx).create_account_api_url
    assert_and_reply(url, f"不支持注册{region_name}帐号")
    data = await request_gameapi(url, method="POST")
    return await ctx.asend_fold_msg([
        f"注册{region_name}帐号成功，引继码和引继密码如下，登陆后请及时重新生成引继码",
        data['inherit_id'],
        data['inherit_pw'],
    ])



# ================================ 头像框指令 ================================ #

def prepare_custom_avatar_command(ctx: SekaiHandlerContext) -> str:
    """提取末尾的账号参数，不把素材全名内部的数字当作游戏ID。"""
    args, account_arg = split_custom_avatar_args(ctx.get_args())
    ctx.uid_arg = account_arg
    return args


custom_avatar_list = SekaiCmdHandler(['/头像框列表', '/头像框预览', '/pjsk frame list', '/pjsk frame preview'], parse_uid_arg=False, parse_data_mode_arg=False)
custom_avatar_list.check_cdrate(cd).check_wblist(gbl)
@custom_avatar_list.handle()
async def _(ctx: SekaiHandlerContext):
    args = prepare_custom_avatar_command(ctx)
    assert_and_reply(not args, '用法：/头像框列表 [u2]，也可使用 /头像框预览')
    uid = await get_player_bind_id(ctx, check_bind=False)
    return await ctx.asend_reply_msg(await get_image_cq(await compose_custom_avatar_frame_list(ctx, uid=uid)))


custom_avatar_set = SekaiCmdHandler(['/设置头像框', '/pjsk frame set'], parse_uid_arg=False, parse_data_mode_arg=False)
custom_avatar_set.check_cdrate(cd).check_wblist(gbl)
@custom_avatar_set.handle()
async def _(ctx: SekaiHandlerContext):
    args = prepare_custom_avatar_command(ctx)
    assert_and_reply(args, '用法：/设置头像框 编号或素材全名 [u2]')
    try:
        frame = resolve_custom_avatar_frame(get_custom_avatar_catalog(), args)
    except ValueError as e:
        raise ReplyException(str(e)) from e
    uid = await get_uid_and_check_verified(ctx, force=check_superuser(ctx.event))
    # 素材能正常解码后才保存选择，缺失或损坏时保留之前的设置。
    try:
        await run_in_pool(render_custom_avatar, Image.new('RGBA', (80, 80)), frame, 80)
    except Exception as e:
        raise ReplyException('该头像框素材暂不可用，请选择其他编号') from e
    save_custom_avatar_selection(ctx.region, uid, frame)
    return await ctx.asend_reply_msg(f"已为{get_region_name(ctx.region)}账号 {process_hide_uid(ctx, uid, keep=6)}设置头像框 {frame.id:03d}：{frame.name}")


custom_avatar_clear = SekaiCmdHandler(['/清除头像框', '/pjsk frame clear'], parse_uid_arg=False, parse_data_mode_arg=False)
custom_avatar_clear.check_cdrate(cd).check_wblist(gbl)
@custom_avatar_clear.handle()
async def _(ctx: SekaiHandlerContext):
    args = prepare_custom_avatar_command(ctx)
    assert_and_reply(not args, '用法：/清除头像框 [u2]')
    uid = await get_uid_and_check_verified(ctx, force=check_superuser(ctx.event))
    save_custom_avatar_selection(ctx.region, uid, None)
    return await ctx.asend_reply_msg(f"已清除{get_region_name(ctx.region)}账号 {process_hide_uid(ctx, uid, keep=6)}的自定义头像框，恢复游戏头像框")

