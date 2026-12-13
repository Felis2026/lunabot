from ...utils import *
from ..common import *
from ..handler import *
from ..asset import *
from ..draw import *
from .music import *
from .deck import musicmetas_json
from src.pjsekai import scores as pjsekai_scores

# ======================= 处理逻辑 ======================= #

CHART_CACHE_PATH = SEKAI_ASSET_DIR + "/chart/{region}/{mid}_{diff}.png"
CHART_ASSET_DIR = f"{SEKAI_ASSET_DIR}/chart_asset"
CHART_CSS_DIR = "src/pjsekai/scores/css"

NOTE_SIZES = {
    'easy': 2.0,
    'normal': 1.5,
    'hard': 1.25,
    'expert': 1.0,
    'master': 0.875,
    'append': 0.875,
}


def _read_chart_cache(path: str, use_cache: bool, return_cache_path: bool = False) -> Image.Image | str | None:
    """准备缓存目录，命中时按调用方式返回文件路径或完整解码图片。"""
    create_parent_folder(path)
    if use_cache and os.path.exists(path):
        if return_cache_path:
            return path
        return open_image(path)
    return None


def _build_chart_cache_suffix(difficulty: str, skill: bool, playlevel: str) -> str:
    """将难度、技能开关与当前展示等级编码为 URL 安全的谱面缓存后缀。"""
    base_suffix = f"{difficulty}_skill" if skill else difficulty
    level_tag = str(playlevel or '').strip().replace('+', 'p')
    if level_tag and level_tag != '?':
        return f"{base_suffix}_lv{level_tag}"
    return base_suffix


def _cleanup_stale_chart_caches(cache_path: str, music_id: int, difficulty: str, skill: bool) -> None:
    """删除同一谱面旧等级或无等级后缀的过期 PNG 缓存，避免难度改级后残留旧图。"""
    cache_dir = Path(cache_path).parent
    current_name = Path(cache_path).name
    base_suffix = f"{difficulty}_skill" if skill else difficulty
    stale_candidates = [cache_dir / f"{music_id}_{base_suffix}.png"]
    stale_candidates.extend(cache_dir.glob(f"{music_id}_{base_suffix}_lv*.png"))
    for candidate in stale_candidates:
        if candidate.name == current_name:
            continue
        try:
            candidate.unlink()
        except OSError:
            pass


def _finish_chart_image(
    image,
    random_clip_length_rate,
    max_resolution,
    cache_path,
    stale_cleanup_key: tuple[int, str, bool] | None = None,
):
    """按既有规则裁剪、缩放谱面，并原子提交 PNG 缓存。"""
    import uuid

    if random_clip_length_rate:
        image = image.crop((0, 0, image.size[0], image.size[1] - 260))
    if image.size[0] * image.size[1] > max_resolution[0] * max_resolution[1]:
        image = resize_keep_ratio(image, max_size=max_resolution[0] * max_resolution[1], mode='wxh')
    if cache_path is not None:
        temp_path = f"{cache_path}.{uuid.uuid4().hex}.tmp"
        try:
            image.save(temp_path, format='PNG')
            os.replace(temp_path, cache_path)
            if stale_cleanup_key is not None:
                _cleanup_stale_chart_caches(cache_path, *stale_cleanup_key)
        finally:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass
    return image


# 生成谱面图片
async def generate_music_chart(
    ctx: SekaiHandlerContext, 
    music_id: int,
    difficulty: str,
    need_reply: bool = True,
    random_clip_length_rate: float = None,
    style_sheet: str = 'black',
    use_cache: bool = True,
    refresh: bool = False,
    skill: bool = False,
    return_cache_path: bool = False,
) -> Image.Image | str:
    """生成或读取谱面，return_cache_path用于直接发送PNG缓存。

    返回路径时必须启用use_cache；默认返回独立图片，供猜谱等功能裁剪。
    """
    if return_cache_path and not use_cache:
        raise ValueError('返回谱面路径需要启用缓存')
    playlevel = '?'
    if diff_info := await get_music_diff_info(ctx, music_id):
        playlevel = diff_info.format_level(difficulty, '?')

    if use_cache:
        await ctx.block_region(f"chart_{music_id}_{difficulty}_{skill}")
    # 带技能与不带技能的缓存分开，并纳入当前展示等级以在改级或新增 + 评级时自动失效
    cache_path_suffix = _build_chart_cache_suffix(difficulty, skill, playlevel)
    cache_path = CHART_CACHE_PATH.format(region=ctx.region, mid=music_id, diff=cache_path_suffix)
    async with LOCAL_IMAGE_IO_LIMIT:
        cached_image = await run_local_io(_read_chart_cache, cache_path, use_cache and not refresh, return_cache_path)
    if cached_image is not None:
        return cached_image

    # 获取信息
    music = await ctx.md.musics.find_by_id(music_id)
    assert_and_reply(music, f'曲目 {music_id} 不存在')

    music_title = music['title']
    cn_title = await get_music_trans_title(music_id, 'cn', None)
    if cn_title:
        music_title += f'({cn_title})'

    if music['composer'] == music['arranger']:
        artist = music['composer']
    elif music['composer'] in music['arranger'] or music['composer'] == '-':
        artist = music['arranger']
    elif music['arranger'] in music['composer'] or music['arranger'] == '-':
        artist = music['composer']
    else:
        artist = '%s / %s' % (music['composer'], music['arranger'])

    logger.info(f'生成谱面图片 mid={music_id} {difficulty}')
    if need_reply:
        # desc = "谱面图片" if not skill else "技能预览图片"
        desc = "谱面图片"
        await ctx.asend_reply_msg(f'正在生成【{ctx.region.upper()}-{music_id}】{music_title} - {difficulty.upper()} {playlevel} 的{desc}...')

    asset_name = music['assetbundleName']
    jacket = await ctx.rip.img(f"music/jacket/{asset_name}_rip/{asset_name}.png")
    jacket = get_image_b64(jacket)

    note_host = os.path.abspath(f'{CHART_ASSET_DIR}/notes')

    sus_path = await ctx.rip.get_asset_cache_path(f"music/music_score/{music_id:04d}_01_rip/{difficulty}", allow_error=False)
    
    # music_meta 显示技能时同时可以显示技能的加成效果和fever的效果
    music_meta = None
    if skill:
        music_metas = find_by(await musicmetas_json.get(), "music_id", music_id, mode='all')
        if music_metas:
            music_meta = find_by(music_metas, "difficulty", difficulty)
        # assert_and_reply(music_meta, f'歌曲{music_id}难度{difficulty}暂无技能信息')

    with TempFilePath('svg') as svg_path:
        def get_svg(style_sheet):
            score = pjsekai_scores.Score.open(sus_path, encoding='UTF-8')

            if random_clip_length_rate is not None:
                clip_len = int(len(score.notes) * random_clip_length_rate)
                clip_start = random.randint(0, len(score.notes) - clip_len)
                start_note_bar = score.notes[clip_start].bar
                score.notes = score.notes[clip_start: clip_start + clip_len]
                for note in score.notes:
                    note.bar -= start_note_bar
                score.events = []
                score._init_notes()
                score._init_events()    

            score.meta = pjsekai_scores.score.Meta(
                title=f"[{ctx.region.upper()}-{music_id}] {music_title}",
                artist=artist,
                difficulty=difficulty,
                playlevel=str(playlevel),
                jacket=jacket,
                songid=str(music_id),
            )
            style_sheet = Path(f'{CHART_CSS_DIR}/{style_sheet}.css').read_text()
            drawing = pjsekai_scores.Drawing(
                score=score,
                style_sheet=style_sheet,
                note_host=f'file://{note_host}',
                skill=skill,
                music_meta=music_meta,
                target_segment_seconds=config.get('chart.target_segment_seconds'),
            )
            drawing.svg().saveas(svg_path)
        await run_in_pool(get_svg, style_sheet)

        # 渲染svg
        img = await download_and_convert_svg(f"file://{os.path.abspath(svg_path)}")
        MAX_RES = config.get('chart.max_resolution')
        async with LOCAL_IMAGE_IO_LIMIT:
            img = await run_local_io(
                _finish_chart_image, img, random_clip_length_rate, MAX_RES,
                cache_path if use_cache else None,
                (music_id, difficulty, skill) if use_cache else None,
            )
        logger.info(f'生成 mid={music_id} {difficulty} 谱面图片完成')
        if return_cache_path:
            img.close()
            return cache_path
        return img


# ======================= 指令处理 ======================= #

# 谱面查询
pjsk_chart = SekaiCmdHandler([
    "/pjsk chart",
    "/谱面查询", "/铺面查询", "/谱面预览", "/铺面预览", "/谱面", "/铺面", "/查谱面", "/查铺面", "/查谱",
    "/技能预览", 
])
pjsk_chart.check_cdrate(cd).check_wblist(gbl)
@pjsk_chart.handle()
async def _(ctx: SekaiHandlerContext):
    query = ctx.get_args().strip()
    assert_and_reply(query, MUSIC_SEARCH_HELP)
    
    refresh = False
    if 'refresh' in query:
        refresh = True
        query = query.replace('refresh', '').strip()
    
    skill = True
    diff, query = extract_diff(query)
    ret, query_ctx, used_fallback = await search_music_with_jp_fallback(
        ctx,
        query,
        MusicSearchOptions(diff=diff),
    )

    mid, title = ret.music['id'], ret.music['title']

    msg = ""
    try:
        msg = await get_image_cq(
            await generate_music_chart(
                query_ctx, mid, diff, 
                need_reply=not used_fallback,
                refresh=refresh, 
                use_cache=True,
                style_sheet=config.get('chart.style_sheet_name'),
                skill=skill,
                return_cache_path=True,
            ),
            send_url_as_is=True,
        )
    except Exception as e:
        logger.print_exc(f"获取 mid={mid} {diff} 的谱面失败")
        return await ctx.asend_reply_msg(f"获取指定曲目\"{title}\"难度{diff}的谱面失败: {e}")
        
    msg += ret.candidate_msg
    if used_fallback:
        msg = format_jp_fallback_reply(msg)
    return await ctx.asend_reply_msg(msg.strip())

