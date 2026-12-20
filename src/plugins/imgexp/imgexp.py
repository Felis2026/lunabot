from ..utils import *
from urllib.parse import quote
from PicImageSearch import SauceNAO, Network

config = Config('imgexp')
logger = get_logger('ImgExp')

IMGEXP_BG_PRESET = "sekai.bg_preset.blue"
IMGEXP_BG_PADDING = 20
IMGEXP_GLASS_COLOR = (255, 255, 255, 100)
IMGEXP_GLASS_RADIUS = 10
IMGEXP_CHIP_COLOR = (255, 255, 255, 155)
IMGEXP_SOURCE_CHIP_COLOR = (255, 255, 255, 175)
IMGEXP_SIM_HIGH_BG = (218, 244, 228, 220)
IMGEXP_SIM_HIGH_INK = (22, 121, 74, 255)
IMGEXP_SIM_MID_BG = (222, 239, 255, 220)
IMGEXP_SIM_MID_INK = (15, 102, 189, 255)
IMGEXP_INK_PRIMARY = (22, 22, 22, 255)
IMGEXP_INK_BODY = (48, 48, 48, 255)
IMGEXP_INK_MUTED = (96, 100, 108, 255)
IMGEXP_THUMB_SIZE = 112
IMGEXP_THUMB_RADIUS = 6
IMGEXP_THUMB_STROKE = (0, 0, 0, 24)


@dataclass
class ImageSearchResultItem:
    title: str
    url: str
    source: Optional[str] = None
    source_icon: Optional[Image.Image] = None
    similarity: Optional[float] = None
    thumbnail: Optional[Image.Image] = None

@dataclass
class ImageSearchResult:
    source: str
    results: Optional[list[ImageSearchResultItem]] = None
    error: Optional[str] = None


async def download_batch_thumbnails(urls: list[str]) -> list[Image.Image]:
    async def download_nothrow(url):
        if not url: return None
        try:
            return await download_image(url)
        except Exception as e:
            logger.warning(f'下载缩略图 {url} 失败: {e}')
            return None
    return await asyncio.gather(*[download_nothrow(url) for url in urls])
    

async def search_saucenao(
    img_url: str, 
    limit: int = 10,
    min_similarity: int = 60
) -> ImageSearchResult:
    try:
        if limit == 0: 
            return ImageSearchResult(source='SauceNAO', results=[])
        logger.info("开始从SauceNAO搜索图片...")
        async with Network(timeout=20, proxies=None) as client:
            saucenao = SauceNAO(client=client, api_key=config.get('saucenao_apikey'), numres=limit)
            results = await saucenao.search(url=img_url)
            results = [
                item for item in results.raw 
                if item.similarity >= min_similarity and item.url and item.thumbnail
            ]
            thumbnails = await download_batch_thumbnails([item.thumbnail for item in results])
            results = [ImageSearchResultItem(
                title=item.title,
                url=item.url,
                similarity=item.similarity,
                thumbnail=thumbnail
            ) for item, thumbnail in zip(results, thumbnails)]
            results.sort(key=lambda x: x.similarity, reverse=True)
            logger.info(f"从SauceNAO搜索到 {len(results)} 个结果")
            return ImageSearchResult(source='SauceNAO', results=results)
        
    except Exception as e:
        logger.print_exc(f'从SauceNAO搜索图片 {img_url} 失败')
        return ImageSearchResult(source='SauceNAO', results=[], error=f"搜索失败: {e}")


async def search_googlelens(
    img_url: str,
    limit: int = 10,
) -> list[ImageSearchResultItem]:
    try:
        if limit == 0:
            return ImageSearchResult(source='GoogleLens', results=[])
        logger.info("开始从GoogleLens搜索图片...")

        serp_apikey = config.get('serp_apikey')
        img_url = quote(img_url, safe='')
        serp_url = f'https://serpapi.com/search.json?engine=google_lens&url={img_url}&api_key={serp_apikey}'
        
        async with get_client_session().get(serp_url) as response:
            if response.status != 200:
                raise Exception(f"HTTP {response.status} {response.reason}: {await response.text()}")
            
            results = (await response.json()).get('visual_matches', [])
            results = [item for item in results if item.get('title') and item.get('link')][:limit]

            source_icon_urls = [item.get('source_icon') for item in results]
            source_icons = await download_batch_thumbnails(source_icon_urls)

            thumbnail_urls = [item.get('thumbnail') for item in results]
            thumbnails = await download_batch_thumbnails(thumbnail_urls)

            results = [ImageSearchResultItem(
                title=item['title'],
                url=item['link'],
                source=item.get('source'),
                source_icon=source_icon,
                thumbnail=thumbnail,
            ) for item, source_icon, thumbnail in zip(results, source_icons, thumbnails)]

            return ImageSearchResult(source='GoogleLens', results=results)
    
    except Exception as e:
        logger.print_exc(f'从GoogleLens搜索图片 {img_url} 失败')
        return ImageSearchResult(source='GoogleLens', results=[], error=f"搜索失败: {e}")


def _prepare_imgexp_thumbs(results: List[ImageSearchResult]) -> List[List[Optional[Image.Image]]]:
    """在工作线程中裁切并圆角化各候选缩略图，无缩略图时保留 None。"""
    prepared_groups: List[List[Optional[Image.Image]]] = []
    for result in results:
        group: List[Optional[Image.Image]] = []
        for item in result.results or []:
            if item.thumbnail is None:
                group.append(None)
                continue
            thumb = round_image_with_stroke(
                item.thumbnail,
                size=(IMGEXP_THUMB_SIZE, IMGEXP_THUMB_SIZE),
                radius=IMGEXP_THUMB_RADIUS,
                stroke_color=IMGEXP_THUMB_STROKE,
                fit=True,
            )
            group.append(thumb)
        prepared_groups.append(group)
    return prepared_groups


def _imgexp_text_style(size: int, bold: bool = False, color=IMGEXP_INK_PRIMARY) -> TextStyle:
    return TextStyle(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size, color)


def _build_imgexp_canvas(
    results: List[ImageSearchResult],
    prepared_thumbs: List[List[Optional[Image.Image]]],
    *,
    dt: Optional[datetime] = None,
) -> Canvas:
    """按两层毛玻璃组件结构拼装以图搜图结果画布。"""
    panel_w = 820
    outer_w = panel_w + 16 * 2
    header_inner_w = panel_w - 40
    card_pad_x, card_pad_y = 14, 12
    card_gap = 14
    info_w = panel_w - card_pad_x * 2 - IMGEXP_THUMB_SIZE - card_gap - 8

    title_font = get_font(DEFAULT_BOLD_FONT, 17)
    url_font = get_font(DEFAULT_FONT, 14)
    err_font = get_font(DEFAULT_FONT, 15)

    total_hits = sum(len(result.results or []) for result in results)
    glass_bg = RoundRectBg(IMGEXP_GLASS_COLOR, IMGEXP_GLASS_RADIUS, blurglass=True)
    chip_bg = RoundRectBg(IMGEXP_CHIP_COLOR, 8)
    source_chip_bg = RoundRectBg(IMGEXP_SOURCE_CHIP_COLOR, 6)
    sim_high_bg = RoundRectBg(IMGEXP_SIM_HIGH_BG, 6)
    sim_mid_bg = RoundRectBg(IMGEXP_SIM_MID_BG, 6)
    empty_thumb_bg = RoundRectBg((255, 255, 255, 140), IMGEXP_THUMB_RADIUS)

    with Canvas(bg=get_daylight_bg(IMGEXP_BG_PRESET, dt=dt)).set_padding(IMGEXP_BG_PADDING) as canvas:
        with VSplit().set_w(outer_w).set_padding(16).set_sep(14).set_item_align("l").set_bg(glass_bg):
            # 顶栏毛玻璃面板
            with VSplit().set_w(panel_w).set_padding((20, 14)).set_sep(6).set_item_align("l").set_bg(glass_bg):
                with Frame().set_size((header_inner_w, 34)).set_content_align("l"):
                    with HSplit().set_sep(14).set_item_align("b"):
                        TextBox("以图搜图结果", _imgexp_text_style(24, bold=True))
                        TextBox(f"共找到 {total_hits} 条匹配", _imgexp_text_style(16, color=IMGEXP_INK_BODY))
                    with Frame().set_size((header_inner_w, 34)).set_content_align("r"):
                        pill_badge(
                            f"{len(results)} 个图源",
                            size=15,
                            bold=True,
                            color=IMGEXP_INK_BODY,
                            bg=chip_bg,
                            padding=(12, 4),
                        )

            # 分图源区块：标题落在外层毛玻璃，结果条目独立毛玻璃，保持两层通透层级。
            for result, group_thumbs in zip(results, prepared_thumbs):
                items = result.results or []
                with VSplit().set_w(panel_w).set_sep(8).set_item_align("l"):
                    with Frame().set_size((panel_w, 26)).set_padding((4, 0)).set_content_align("l"):
                        TextBox(result.source, _imgexp_text_style(18, bold=True))
                        with Frame().set_size((panel_w - 8, 26)).set_content_align("r"):
                            status_text = "检索失败" if result.error else f"{len(items)} 条结果"
                            TextBox(status_text, _imgexp_text_style(14, color=IMGEXP_INK_BODY))

                    if result.error:
                        with VSplit().set_w(panel_w).set_padding((16, 12)).set_sep(4).set_item_align("l").set_bg(glass_bg):
                            for line in wrap_text_by_width(result.error, err_font, panel_w - 40, max_lines=4):
                                TextBox(line, _imgexp_text_style(15, color=RED))
                    elif not items:
                        with VSplit().set_w(panel_w).set_padding((16, 14)).set_item_align("l").set_bg(glass_bg):
                            TextBox("未找到匹配结果", _imgexp_text_style(15, color=IMGEXP_INK_MUTED))
                    else:
                        with VSplit().set_w(panel_w).set_sep(10).set_item_align("l"):
                            for i, (item, thumb) in enumerate(zip(items, group_thumbs)):
                                with HSplit().set_w(panel_w).set_padding((card_pad_x, card_pad_y)).set_sep(card_gap).set_item_align("c").set_content_align("l").set_bg(glass_bg):
                                    if thumb is not None:
                                        ImageBox(thumb, size=(IMGEXP_THUMB_SIZE, IMGEXP_THUMB_SIZE), use_alphablend=True)
                                    else:
                                        with Frame().set_size((IMGEXP_THUMB_SIZE, IMGEXP_THUMB_SIZE)).set_content_align("c").set_bg(empty_thumb_bg):
                                            TextBox("无缩略图", _imgexp_text_style(14, color=IMGEXP_INK_MUTED), optical_center=True)
                                    with VSplit().set_w(info_w).set_sep(6).set_item_align("l").set_content_align("l"):
                                        with HSplit().set_sep(8).set_item_align("c").set_content_align("l"):
                                            TextBox(f"#{i + 1}", _imgexp_text_style(18, bold=True), optical_center=True)
                                            if item.similarity is not None:
                                                high = item.similarity >= 90
                                                s_bg = sim_high_bg if high else sim_mid_bg
                                                s_ink = IMGEXP_SIM_HIGH_INK if high else IMGEXP_SIM_MID_INK
                                                pill_badge(
                                                    f"相似度 {item.similarity:.1f}%",
                                                    size=13,
                                                    bold=True,
                                                    color=s_ink,
                                                    bg=s_bg,
                                                    padding=(8, 2),
                                                )
                                            if item.source:
                                                pill_badge(
                                                    item.source,
                                                    size=13,
                                                    bold=True,
                                                    color=IMGEXP_INK_BODY,
                                                    bg=source_chip_bg,
                                                    padding=(8, 2),
                                                    icon=item.source_icon,
                                                    icon_size=16,
                                                    sep=5,
                                                )
                                        if item.title:
                                            for line in wrap_text_by_width(item.title, title_font, info_w - 4, max_lines=2):
                                                TextBox(line, _imgexp_text_style(17, bold=True))
                                        if item.url:
                                            for line in wrap_text_by_width(item.url, url_font, info_w - 4, max_lines=2):
                                                TextBox(line, _imgexp_text_style(14, color=IMGEXP_INK_MUTED))

    return canvas


async def render_search_results(
    results: List[ImageSearchResult],
    *,
    dt: Optional[datetime] = None,
) -> Image.Image:
    """渲染以图搜图毛玻璃结果图并及时释放中间缩略图副本。"""
    prepared_thumbs = await run_in_pool(_prepare_imgexp_thumbs, results)
    try:
        canvas = _build_imgexp_canvas(results, prepared_thumbs, dt=dt)
        return await canvas.get_img()
    finally:
        for group in prepared_thumbs:
            for thumb in group:
                if thumb is not None:
                    thumb.close()


async def search_image(
    img_url: str,
    img_size: int,
) -> Tuple[Image.Image, List[ImageSearchResult]]:
    SIZE_LIMIT_MB = 15
    if img_size > SIZE_LIMIT_MB * 1024 * 1024:
        raise ReplyException(f"图片大小超过{SIZE_LIMIT_MB}MB，请先缩小后再进行搜索")

    saucenao_result = await search_saucenao(img_url)
    if saucenao_result.results and saucenao_result.results[0].similarity >= 90:
        logger.info("从SauceNAO搜索到高相似度图片，跳过GoogleLens搜索")
        results = [saucenao_result]
    else:
        results = [saucenao_result, await search_googlelens(img_url)]

    return await render_search_results(results), results