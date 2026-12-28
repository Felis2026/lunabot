from ...utils import *
from ..common import *
from ..handler import *
from ..asset import *
from ..draw import *


HONOR_DIFF_SCORE_MAP = {
    3009: ("easy", "fullCombo"),
    3010: ("normal", "fullCombo"),
    3011: ("hard", "fullCombo"),
    3012: ("expert", "fullCombo"),
    3013: ("master", "fullCombo"),
    3014: ("master", "allPerfect"),
    4700: ("append", "fullCombo"),
    4701: ("append", "allPerfect"),
}

# ======================= 处理逻辑 ======================= #

# 从cuid获取cid
async def get_cid_by_cuid(ctx: SekaiHandlerContext, cuid: int):
    return (await ctx.md.game_character_units.find_by_id(cuid))['gameCharacterId']

# 获取某个vs对应团的cuid
async def get_vs_cuid(ctx: SekaiHandlerContext, cid: int, unit: str):
    for item in await ctx.md.game_character_units.get():
        if item['gameCharacterId'] == cid and item['unit'] == unit:
            return item['id']
    raise ValueError(f"未找到vs {cid} 在组合 {unit} 的cuid")


async def _load_bond_chara_sd_image(ctx: SekaiHandlerContext, cuid: int) -> Image.Image:
    """加载羁绊牌 Q 版角色立绘，本区缺失本地资源时回退复用日服或国服本地缓存。"""
    asset_path = f"bonds_honor/character/chr_sd_{cuid:02d}_01.png"
    if ctx.rip.get_local_asset_cache_path(asset_path):
        img = await ctx.rip.img(asset_path, allow_error=True, default=None)
        if img is not None:
            return img
    # 羁绊牌角色 Q 版立绘不含区服文字，各区服素材一致，可直接复用本地已有区服文件。
    for fallback_region in ("jp", "cn"):
        if fallback_region == ctx.region:
            continue
        try:
            fallback_rip = RegionRipAssetManger.get(fallback_region)
            local_path = fallback_rip.get_local_asset_cache_path(asset_path)
            if local_path:
                return open_image(local_path)
        except Exception:
            continue
    return await ctx.rip.img(asset_path)


async def _safe_get_optional_md_rows(wrapper: RegionMasterDataWrapper) -> list[dict]:
    """读取仅部分区服实装的可选主数据表，缺失或失败时返回空列表。"""
    try:
        rows = await wrapper.get()
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


async def _load_honor_medal_image(ctx: SekaiHandlerContext, medal_tier: int) -> Image.Image | None:
    """加载角色称号 10 阶进位金色勋章，优先读本地静态图，缺失时回退解包资源。"""
    tier = max(1, int(medal_tier))
    candidates = [tier] if tier == 1 else [tier, 1]
    for idx in candidates:
        try:
            return ctx.static_imgs.get(f"honor/icon_degree_medal{idx}.png", allow_error=False)
        except Exception:
            pass
        img = await ctx.rip.img(
            f"honor_medal/medal/icon_degree_medal{idx}.png",
            allow_error=True,
            default=None,
            timeout=3,
            cache_missing_secs=300,
        )
        if img is not None:
            return img
    return None


async def _resolve_character_custom_layers(
    ctx: SekaiHandlerContext,
    group_id: int,
    rarity_idx: int,
    hlv: int,
    is_main: bool,
    bg_id: int | None,
    word_id: int | None,
) -> tuple[Image.Image | None, Image.Image | None]:
    """解析角色称号的自定义底图与字样（如日服 CR 180「推し」样式）。

    仅在底图与（主款式所需）字样均成功加载时返回自定义图层，任一缺失返回 (None, None)，
    确保调用方完整回退旧版内置文字底图，不会出现无字空牌或文字重叠。
    """
    bgs_wrapper = getattr(ctx.md, "honor_backgrounds", None)
    words_wrapper = getattr(ctx.md, "honor_words", None)
    if bgs_wrapper is None:
        return None, None

    bgs = await _safe_get_optional_md_rows(bgs_wrapper)
    group_bgs = sorted(
        [r for r in bgs if r.get("honorGroupId") == group_id],
        key=lambda r: (r.get("seq", 0), r.get("id", 0)),
    )
    if not group_bgs:
        return None, None

    words = await _safe_get_optional_md_rows(words_wrapper) if (is_main and words_wrapper is not None) else []
    group_words = sorted(
        [r for r in words if r.get("honorGroupId") == group_id],
        key=lambda r: (r.get("seq", 0), r.get("id", 0)),
    )

    bg_row = None
    word_row = None
    if bg_id:
        bg_row = next((r for r in bgs if r.get("id") == bg_id), None)
    if is_main and word_id:
        word_row = next((r for r in words if r.get("id") == word_id), None)

    if bg_row is None:
        if word_row is not None:
            target_seq = word_row.get("seq", 1)
            bg_row = next((r for r in group_bgs if r.get("seq") == target_seq), group_bgs[0])
        elif hlv >= 11:
            # 未显式指定样式且达到 11 阶（CR 180）时，优先采用高序号新样式（style_02）。
            high_bgs = [r for r in group_bgs if r.get("seq", 0) >= 2]
            if not high_bgs:
                return None, None
            bg_row = high_bgs[-1]
        else:
            return None, None

    if is_main and word_row is None:
        if not group_words:
            return None, None
        target_seq = bg_row.get("seq", 1)
        word_row = next((r for r in group_words if r.get("seq") == target_seq), group_words[0])

    ms = "main" if is_main else "sub"
    bg_ab = bg_row.get("assetbundleName")
    if not bg_ab:
        return None, None
    bg_img = await ctx.rip.img(
        f"honor_background/{bg_ab}/degree_{ms}.png",
        allow_error=True,
        default=None,
        timeout=3,
        cache_missing_secs=300,
    )
    if bg_img is None:
        return None, None

    if not is_main:
        return bg_img.copy(), None

    word_ab = word_row.get("assetbundleName") if word_row else None
    if not word_ab:
        return None, None
    word_img = await ctx.rip.img(
        f"honor_word/{word_ab}_{rarity_idx:02d}.png",
        allow_error=True,
        default=None,
        timeout=3,
        cache_missing_secs=300,
    )
    if word_img is None:
        return None, None

    return bg_img.copy(), word_img


async def compose_full_honor_image(
    ctx: SekaiHandlerContext,
    profile_honor: Dict,
    is_main: bool,
    profile=None,
    *,
    quiet: bool = False,
):
    """合成单枚完整称号图片（支持普通、活动排名、World Link、应援及羁绊称号）。"""
    if not quiet:
        logger.info(f"合成头衔 profile_honor={profile_honor}, is_main={is_main}")
    if profile_honor is None:
        ms = 'm' if is_main else 's'
        img = ctx.static_imgs.get(f'honor/empty_honor_{ms}.png')
        padding = 3
        bg = Image.new('RGBA', (img.size[0] + padding * 2, img.size[1] + padding * 2), (0, 0, 0, 0))
        bg.paste(img, (padding, padding), img)
        return bg
    hid = profile_honor['honorId']
    htype = profile_honor.get('profileHonorType', 'normal')
    hwid = profile_honor.get('bondsHonorWordId', 0)
    hlv = int(profile_honor.get('honorLevel') or 0)
    ms = "main" if is_main else "sub"

    async def add_frame(img: Image.Image, rarity: str, frame_name: str=None, level: int=None):
        RARE_MAP = {'low': 1, 'middle': 2, 'high': 3, 'highest': 4}
        r = RARE_MAP.get(rarity, 1)
        try:
            assert frame_name
            start_rare = 2
            # WL、国服巡游应援祭与日服新版活动特殊框从花牌（3 阶）起提供，避免羽牌重复触发 404。
            if frame_name.startswith(('event', 'honor_bg_supportv2', 'honor_frame_event')):
                start_rare = 3
            assert r >= start_rare
            frame = await ctx.rip.img(
                f'honor_frame/{frame_name}/frame_degree_{ms[0]}_{r}.png',
                allow_error=False,
                cache_missing_secs=300,
            )
        except:
            frame = ctx.static_imgs.get(f'honor/frame_degree_{ms[0]}_{r}.png')
        img.paste(frame, (8, 0) if rarity == 'low' else (0, 0), frame)
        # 添加生日牌子的等级标志
        if frame_name and frame_name.startswith('honor_frame_birthday'):
            icon = await ctx.rip.img(f'honor_frame/{frame_name}/frame_degree_level_{r}.png')
            w, h = img.size
            sz = 18
            icon = icon.resize((sz, sz))
            for i in range(level):
                img.paste(icon, (int(w / 2 - sz * level / 2 + i * sz), h - sz), icon)

    def add_lv_star(img: Image.Image, lv):
        if lv <= 0:
            return
        # 每满 10 阶由左上角金色勋章进位，左下角 5 槽菱形按 1–10 阶循环绘制。
        lv = ((lv - 1) % 10) + 1
        lv_img = ctx.static_imgs.get('honor/icon_degreeLv.png')
        lv6_img = ctx.static_imgs.get('honor/icon_degreeLv6.png')
        for i in range(0, min(lv, 5)):
            img.paste(lv_img, (50 + 16 * i, 61), lv_img)
        for i in range(5, lv):
            img.paste(lv6_img, (50 + 16 * (i - 5), 61), lv6_img)

    def add_fcap_lv(img: Image.Image, profile):
        try:
            diff_count = profile['userMusicDifficultyClearCount']
            diff, score = HONOR_DIFF_SCORE_MAP[hid]
            lv = str(find_by(diff_count, 'musicDifficultyType', diff)[score])
        except:
            lv = "?"
        font = get_font(path=DEFAULT_BOLD_FONT, size=22)
        text_w, _ = get_text_size(font, lv)
        offset = 215 if is_main else 37
        draw = ImageDraw.Draw(img)
        draw.text((offset + 50 - text_w // 2, 46), lv, font=font, fill=WHITE)

    def get_bond_bg(c1, c2, is_main, swap):
        if swap: c1, c2 = c2, c1
        suffix = '_sub' if not is_main else ''
        img1 = ctx.static_imgs.get(f'honor/bonds/{c1}{suffix}.png').copy()
        img2 = ctx.static_imgs.get(f'honor/bonds/{c2}{suffix}.png').copy()
        x = 190 if is_main else 90
        img2 = img2.crop((x, 0, img2.width, img2.height))
        img1.paste(img2, (x, 0))
        return img1
  
    if htype == 'normal':
        # 普通牌子
        honor = await ctx.md.honors.find_by_id(hid)
        group_id = honor['groupId']
        try:
            level_honor = find_by(honor['levels'], 'level', hlv)
            asset_name = level_honor['assetbundleName']
            rarity = level_honor['honorRarity']
        except:
            asset_name = honor['assetbundleName']
            rarity = honor['honorRarity']

        group = await ctx.md.honor_groups.find_by_id(group_id)
        bg_asset_name = group.get('backgroundAssetbundleName', None)
        gtype = group['honorType']
        gname = group['name']
        frame_name = group.get('frameName', None)
        rarity_idx = {'low': 1, 'middle': 2, 'high': 3, 'highest': 4}.get(rarity, 1)

        custom_bg_id = profile_honor.get('honorBackgroundId') or None
        custom_word_id = profile_honor.get('honorWordId') or None
        custom_img = None
        custom_word_img = None
        if gtype == 'character' and (custom_bg_id or custom_word_id or hlv >= 11):
            custom_img, custom_word_img = await _resolve_character_custom_layers(
                ctx,
                group_id,
                rarity_idx,
                hlv,
                is_main,
                custom_bg_id,
                custom_word_id,
            )

        if custom_img is not None:
            img = custom_img
            rank_img = None
        elif gtype == 'rank_match':
            img = (await ctx.rip.img(f"rank_live/honor/{bg_asset_name or asset_name}_rip/degree_{ms}.png")).copy()
            rank_img = await ctx.rip.img(
                f"rank_live/honor/{asset_name}_rip/{ms}.png",
                allow_error=True,
                default=None,
                timeout=3,
                cache_missing_secs=300,
            )
        else:
            img = (await ctx.rip.img(f"honor/{bg_asset_name or asset_name}_rip/degree_{ms}.png")).copy()
            # 仅存在独立底图资源的活动排名与国服回响活动称号需要叠加排名图层，
            # 避免单图生日纪念、Connect Live 等非排名 event 称号白查不存在的 rank 图层。
            if gtype in ('event', 'sekai_echo') and bg_asset_name:
                rank_img = await ctx.rip.img(
                    f"honor/{asset_name}_rip/rank_{ms}.png",
                    allow_error=True,
                    default=None,
                    timeout=3,
                    cache_missing_secs=300,
                )
            else:
                rank_img = None

        if custom_word_img is not None:
            img.alpha_composite(custom_word_img, (0, 0))

        await add_frame(img, rarity, frame_name, hlv)
        if rank_img:
            if gtype == 'rank_match':   # 排位
                img.paste(rank_img, (190, 0) if is_main else (17, 42), rank_img)
            elif rank_img.size == img.size or ("event" in asset_name and 'top' in asset_name):  # WL 或满幅排名图层
                img.paste(rank_img, (0, 0), rank_img)
            else:   # 普通活动
                img.paste(rank_img, (190, 0) if is_main else (34, 42), rank_img)

        if hid in HONOR_DIFF_SCORE_MAP.keys():
            scroll_img = await ctx.rip.img(f"honor/{asset_name}_rip/scroll.png", allow_error=True)
            if scroll_img:
                img.paste(scroll_img, (215, 3) if is_main else (37, 3), scroll_img)
            add_fcap_lv(img, profile)
        elif gtype == 'character' or gtype == 'achievement':
            # 日服角色称号达到 11 阶（CR 180）起在左上角叠加金色勋章标识每满 10 阶进位。
            if hlv >= 11 and (group.get('isMedalDisplayed') or gtype == 'character'):
                medal_img = await _load_honor_medal_image(ctx, (hlv - 1) // 10)
                if medal_img is not None:
                    if is_main:
                        img.alpha_composite(medal_img, (0, 0))
                    else:
                        medal_sub = medal_img.resize((48, 54), Image.Resampling.LANCZOS)
                        img.alpha_composite(medal_sub, (4, 0))
            add_lv_star(img, hlv)
        return img
    
    elif htype == 'bonds':
        # 羁绊牌子
        bhonor = await ctx.md.bonds_honnors.find_by_id(hid)
        cuid1 = bhonor['gameCharacterUnitId1']
        cuid2 = bhonor['gameCharacterUnitId2']
        rarity = bhonor['honorRarity']
        view_type = profile_honor.get('bondsHonorViewType') or 'normal'
        rev = 'reverse' in view_type

        img = get_bond_bg(cuid1, cuid2, is_main, rev)

        if 'unit_virtual_singer' in view_type:
            # 先将vs的id换到第一个
            swapped = False
            if cuid2 > 20:
                cuid1, cuid2 = cuid2, cuid1
                swapped = True
            # 找到vs对应的cuid
            cuid1 = await get_vs_cuid(ctx, cuid1, CID_UNIT_MAP[cuid2])
            # 换回去
            if swapped:
                cuid1, cuid2 = cuid2, cuid1

        c1_img = await _load_bond_chara_sd_image(ctx, cuid1)
        c2_img = await _load_bond_chara_sd_image(ctx, cuid2)
        # 当前人物素材保留完整画布，旧偏移表与其坐标不匹配。
        # 主牌和副牌均按画布中心定位，避免人物偏移后被中线裁掉。
        c1_face = c1_img.size[0] // 2
        c2_face = c2_img.size[0] // 2

        if rev: 
            c1_img, c2_img = c2_img, c1_img
            c1_face, c2_face = c2_face, c1_face

        w, h = img.size
        scale = 0.8
        c1_img = resize_keep_ratio(c1_img, scale, mode='scale')
        c2_img = resize_keep_ratio(c2_img, scale, mode='scale')
        c1w, c1h = c1_img.size
        c2w, c2h = c2_img.size
        c1_face = int(c1_face * scale)
        c2_face = int(c2_face * scale)

        offset_to_mid = 120 if is_main else 30
        mid = w // 2
        c1_face_x = mid - offset_to_mid
        c2_face_x = mid + offset_to_mid

        overlap1 = (c1_face_x - c1_face + c1w) - mid
        if overlap1 > 0:
            c1_img = c1_img.crop((0, 0, c1w - overlap1, c1h))
        overlap2 = mid - (c2_face_x - c2_face)
        if overlap2 > 0:
            c2_img = c2_img.crop((overlap2, 0, c2w, c2h))
            c2_face -= overlap2

        img.paste(c1_img, (c1_face_x - c1_face, h - c1h), c1_img)
        img.paste(c2_img, (c2_face_x - c2_face, h - c2h), c2_img)

        _, _, _, mask = ctx.static_imgs.get(f"honor/mask_degree_{ms}.png").split()
        img.putalpha(mask)

        await add_frame(img, rarity)

        if is_main:
            # bondsHonorWords 才是羁绊花牌字样资源名的权威来源。
            # 旧版按角色和 ID 拼接的规则仍保留作兜底，兼容旧缓存或缺失字段的区服数据。
            wordbundlename = None
            try:
                bword = await ctx.md.bonds_honor_words.find_by_id(hwid)
                if bword and bword.get('assetbundleName'):
                    tier_suffix = max(1, hid % 100)
                    wordbundlename = f"{bword['assetbundleName']}_{tier_suffix:02d}"
            except Exception:
                wordbundlename = None
            if not wordbundlename:
                cid1 = await get_cid_by_cuid(ctx, cuid1)
                cid2 = await get_cid_by_cuid(ctx, cuid2)
                if abs(hid - hwid) < 100:
                    wordbundlename = f"honorname_{cid1:02d}{cid2:02d}_{(hwid%100):02d}_01"
                else:
                    if hwid % 10 == 1:
                        wordbundlename = f"honorname_{cid1:02d}{cid2:02d}_default_{cuid1:02d}{cid2:02d}_01"
                    else:
                        wordbundlename = f"honorname_{cid1:02d}{cid2:02d}_default_{cid2:02d}{cuid1:02d}_01"
            word_img = await ctx.rip.img(f"bonds_honor/word/{wordbundlename}.png")
            img.paste(word_img, (int(190-(word_img.size[0]/2)), int(40-(word_img.size[1]/2))), word_img)

        add_lv_star(img, hlv)
        return img

    raise NotImplementedError()
    
