from PIL import ImageDraw
from zoneinfo import ZoneInfo

from ...utils import *
from ...llm import translate_text, ChatSession, get_model_preset, ChatSessionResponse
from ..common import *
from ..handler import *
from ..asset import *
from ..draw import *
from .profile import (
    get_detailed_profile, 
    get_detailed_profile_card, 
    get_detailed_profile_card_filter,
    get_player_avatar_info_by_detailed_profile,
    has_after_training,
    only_has_after_training,
    get_card_thumbnail,
    get_card_full_thumbnail,
    get_unit_by_card_id,
)
from .event import (
    get_event_detail, 
    get_event_banner_img, 
    extract_ban_event,
    get_card_supply_type,
    get_card_supply_type_resolver,
)


SEARCH_SINGLE_CARD_HELP = """
查单张卡的方式:
1. 直接使用卡牌ID
2. 角色昵称+负数 代表角色新卡，例如 mnr-1 代表mnr最新一张卡
""".strip()

SEARCH_MULTI_CARD_HELP = """
查询多张卡牌的筛选参数:
角色昵称：miku
团/团oc/团vs/纯vs：mmj mmjoc mmjv 纯v
稀有度/属性/技能：4 四星 生日 蓝 蓝星 判 分 p分
限定类型: 非限 限定 期间限定 fes
年份: 25年 去年
活动id或者箱活缩写: event123 mnr1
以上参数可以混合使用，用空格分隔
""".strip()


@dataclass
class SkillEffectInfo:
    id: int
    type: str
    judge_type: str
    unit_count: int
    cond_type: str
    durations: List[int]
    value_type: str
    values: List[int]
    values2: List[int]
    activate_rank: int
    enhance_value: int
    
@dataclass
class SkillInfo:
    type: str
    detail: str


DETAIL_SKILL_KEYWORDS_IDS = [
    (
        ["大分"],
        [4],
    ),
    (
        ["p分", "P分"],
        [11],
    ),
    (
        ["判分"], 
        [13]
    ),
    (
        ["血分"],
        [12]
    ),
    (
        ["组分", "团分"],
        [15, 16, 17, 18, 19]
    ),
]


# ======================= 处理逻辑 ======================= #

# 获取sd图
async def get_character_sd_image(cuid: int) -> Image.Image:
    return await SekaiHandlerContext.from_region('jp').rip.img(f"character/character_sd_l/chr_sp_{cuid}.png")

# 解析查单张卡的参数
async def search_single_card(ctx: SekaiHandlerContext, args: str) -> dict:
    args = args.strip()
    for nickname, cid in get_character_nickname_data().nickname_ids:
        if nickname in args:
            seq = args.replace(nickname, "").strip()
            chara_cards = await ctx.md.cards.find_by("characterId", cid, mode="all")
            chara_cards.sort(key=lambda x: x['releaseAt'])
            if seq.removeprefix('-').isdigit(): 
                seq = int(seq)
                assert_and_reply(seq < 0, "卡牌序号只能为负数")
                assert_and_reply(-seq <= len(chara_cards), f"角色{nickname}只有{len(chara_cards)}张卡")
                card = chara_cards[seq]
                return card
    assert_and_reply(
        args.isdigit(), 
        f"无法解析的参数: {args}\n" + SEARCH_SINGLE_CARD_HELP,
    )
    card = await ctx.md.cards.find_by_id(int(args))
    assert_and_reply(card, f"找不到卡牌{ctx.region.upper()}-{args}")
    return card

# 解析查多张卡的参数 返回筛选后的cards列表和剩余参数
async def search_multi_cards(ctx: SekaiHandlerContext, args: str, cards: List[dict]=None, contain_leak=True) -> Tuple[List[dict], str]:
    args = args.lower().strip()

    if cards is None:
        cards = await ctx.md.cards.get()

    # 筛选leak
    only_leak = False
    if 'leak' in args:
        only_leak = True
        args = args.replace('leak', '', 1).strip()

    year, args = extract_year(args)

    # 活动id
    event = None
    if m := re.match(r"event(\d+)", args):
        event_id = int(m.group(1))
        event = await ctx.md.events.find_by_id(event_id)
        args = args.replace(f"event{event_id}", "").strip()
    # 箱活
    if not event:
        event, args = await extract_ban_event(ctx, args)
    # 获取活动卡牌
    event_card_ids = None
    if event is not None:
        event_card_ids = [card['id'] for card in await get_cards_of_event(ctx, event['id'])]

    # 详细的技能类型
    skill_ids = None
    for keywords, sids in DETAIL_SKILL_KEYWORDS_IDS:
        for keyword in keywords:
            if keyword in args:
                skill_ids = sids
                args = args.replace(keyword, "").strip()
                break

    attr, args = extract_card_attr(args)
    supply, args = extract_card_supply(args)
    skill, args = extract_card_skill(args)

    vs_unit, args = extract_vs_unit(args)
    oc_unit, args = extract_oc_unit(args)
    unit, args = extract_unit(args)
    target_unit, target_main_unit, target_support_unit = None, None, None
    if vs_unit is not None:
        target_unit = None
        target_main_unit = "piapro"
        target_support_unit = "none" if vs_unit == "piapro" else vs_unit
    elif oc_unit is not None:
        target_unit = None
        target_main_unit = oc_unit
        target_support_unit = "none"
    else:
        target_unit = unit
        target_main_unit = None
        target_support_unit = None

    rare, args = extract_card_rare(args)
    nickname, args = extract_nickname_from_args(args)
    chara_id = get_cid_by_nickname(nickname)

    # 先执行纯内存同步条件过滤，再为命中候选批量查日服供应类型与技能类型。
    now = datetime.now()
    target_year = int(year) if year is not None else None
    target_chara_id = int(chara_id) if chara_id is not None else None
    search_supplies = None
    if supply is not None:
        if supply == "festival_limited":
            search_supplies = {"bloom_festival_limited", "colorful_festival_limited"}
        elif supply == "all_limited":
            search_supplies = set(CARD_SUPPLIES_SHOW_NAMES.keys())
        elif supply == "not_limited":
            search_supplies = {"normal"}
        else:
            search_supplies = {supply}

    candidates = []
    for card in cards:
        card_id = card["id"]
        card_sid = card["skillId"]
        card_cid = card["characterId"]
        card_unit = CID_UNIT_MAP.get(card_cid, None)
        card_support_unit = card['supportUnit']
        release_time = datetime.fromtimestamp(card["releaseAt"] / 1000)

        if contain_leak:
            if only_leak and release_time <= now: 
                continue
        elif release_time > now:
            continue

        if event_card_ids is not None and card_id not in event_card_ids: continue
        if skill_ids is not None and card_sid not in skill_ids: continue
        if attr is not None and card["attr"] != attr: continue
        if target_unit is not None and target_unit not in (card_unit, card_support_unit): continue
        if target_main_unit is not None and card_unit != target_main_unit: continue
        if target_support_unit is not None and card_support_unit != target_support_unit: continue
        if target_year is not None and release_time.year != target_year: continue
        if vs_unit is not None and card_support_unit != vs_unit: continue
        if rare is not None and card["cardRarityType"] != rare: continue
        if target_chara_id is not None and card_cid != target_chara_id: continue

        candidates.append(card)

    if not candidates:
        return [], args.strip()

    resolve_supply = await get_card_supply_type_resolver()
    skills_by_id = await ctx.md.skills.get_indexed("id") if hasattr(ctx.md.skills, "get_indexed") else None

    ret = []
    for card in candidates:
        supply_type = resolve_supply(card["id"])
        card["supply_show_name"] = CARD_SUPPLIES_SHOW_NAMES.get(supply_type, None)
        if search_supplies is not None and supply_type not in search_supplies:
            continue

        matched_skills = skills_by_id.get(card["skillId"]) if skills_by_id is not None else None
        if matched_skills:
            skill_type = matched_skills[0]["descriptionSpriteName"]
        else:
            skill_type = (await ctx.md.skills.find_by_id(card["skillId"]))["descriptionSpriteName"]
        card["skill_type"] = skill_type
        if skill is not None and skill_type != skill:
            continue

        ret.append(card)

    return ret, args.strip()

# 获取角色名称
async def get_character_name_by_id(ctx: SekaiHandlerContext, cid: int, space_first_last = False) -> str:
    character = await ctx.md.game_characters.find_by_id(cid)
    if space_first_last:
        return f"{character.get('firstName', '')} {character.get('givenName', '')}"
    return f"{character.get('firstName', '')}{character.get('givenName', '')}"

# 获取某个活动的卡牌
async def get_cards_of_event(ctx: SekaiHandlerContext, event_id: int) -> List[dict]:
    cids = [ec['cardId'] for ec in await ctx.md.event_cards.find_by("eventId", event_id, mode='all')]
    assert_and_reply(cids, f"活动ID={event_id}不存在")
    cards = await ctx.md.cards.collect_by_ids(cids)
    return cards

# 合成卡牌列表图片
async def compose_card_list_image(ctx: SekaiHandlerContext, cards: List[Dict], qid: int):
    if qid:
        profile, pmsg = await get_detailed_profile(ctx, qid, filter=get_detailed_profile_card_filter('userCards'), raise_exc=True)
        if profile:
            box_card_ids = set([uc['cardId'] for uc in profile['userCards']])
            cards = [c for c in cards if c['id'] in box_card_ids]

    assert_and_reply(len(cards) > 0,    f"找不到符合条件的卡牌")
    assert_and_reply(len(cards) < 90,   f"卡牌数量过多({len(cards)})，请缩小查询范围，或者使用\"/卡牌一览\"")

    if len(cards) == 1:
        return await compose_card_detail_image(ctx, cards[0]['id'])

    async def get_thumb_nothrow(card):
        try: 
            if qid:
                pcard = find_by(profile['userCards'], "cardId", card['id'])
                img = await get_card_full_thumbnail(ctx, card, pcard=pcard)
                return img, None
            normal = await get_card_full_thumbnail(ctx, card, False) if not only_has_after_training(card) else None
            after = await get_card_full_thumbnail(ctx, card, True) if has_after_training(card) else None
            return normal, after
        except: 
            logger.print_exc(f"获取卡牌{card['id']}完整缩略图失败")
            return UNKNOWN_IMG, UNKNOWN_IMG
    thumb_requests = {}
    for card in cards:
        cid = card['id']
        if cid not in thumb_requests:
            thumb_requests[cid] = lambda card=card: get_thumb_nothrow(card)
    thumbs_by_id = await prepare_assets(thumb_requests)
    card_and_thumbs = [
        (card, thumbs_by_id[card['id']])
        for card in cards
        if thumbs_by_id[card['id']] is not None
    ]
    card_and_thumbs.sort(key=lambda x: (x[0]['releaseAt'], x[0]['id']), reverse=True)

    bg_unit = await get_unit_by_card_id(ctx, cards[0]['id'])
    
    sz = 100
    def draw_card(card, img):
        with Frame().set_content_align('rt'):
            ImageBox(img, size=(sz, sz), shadow=True)
            supply_name = card['supply_show_name']
            if supply_name in ['期间限定', 'WL限定', '联动限定']:
                ImageBox(ctx.static_imgs.get(f"card/term_limited.png"), size=(int(sz*0.6), None))
            elif supply_name in ['CFes限定', 'BFes限定']:
                ImageBox(ctx.static_imgs.get(f"card/fes_limited.png"), size=(int(sz*0.6), None))

    with Canvas(bg=random_unit_bg(bg_unit)).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(16).set_content_align('lt').set_item_align('lt'):
            if qid:
                await get_detailed_profile_card(ctx, profile, pmsg)

            with Grid(col_count=3).set_bg(roundrect_bg()).set_padding(16):
                for i, (card, (normal, after)) in enumerate(card_and_thumbs):

                    bg = roundrect_bg()
                    if card["supply_show_name"]: 
                        bg.fill = (255, 250, 220, 200)
                    
                    with Frame().set_content_align('lb').set_bg(bg):
                        if datetime.fromtimestamp(card['releaseAt'] / 1000) > datetime.now():
                            TextBox("LEAK", TextStyle(font=DEFAULT_BOLD_FONT, size=20, color=(200, 0, 0))).set_offset((4, -4))

                        with Frame().set_content_align('rb'):
                            skill_type_img = ctx.static_imgs.get(f"skill_{card['skill_type']}.png")
                            ImageBox(skill_type_img, image_size_mode='fit').set_w(32).set_margin(8)

                            with VSplit().set_content_align('c').set_item_align('c').set_sep(5).set_padding(8):
                                GW = 300
                                with HSplit().set_content_align('c').set_w(GW).set_padding(8).set_sep(16):
                                    if normal is not None:
                                        draw_card(card, normal)
                                    if after is not None:
                                        draw_card(card, after)

                                name_text = card['prefix']
                                TextBox(name_text, TextStyle(font=DEFAULT_BOLD_FONT, size=20, color=BLACK)).set_w(GW).set_content_align('c')

                                id_text = f"ID:{card['id']}"
                                if card["supply_show_name"]:
                                    id_text += f"【{card['supply_show_name']}】"
                                TextBox(id_text, TextStyle(font=DEFAULT_FONT, size=20, color=BLACK)).set_w(GW).set_content_align('c')

    add_watermark(canvas)
    return await canvas.get_img()

async def get_card_image(ctx: SekaiHandlerContext, cid_or_card: int, after_training: bool, allow_error: bool = True, *, decode_in_pool: bool = True) -> Image.Image:
    """获取普通或特训卡面，默认在线程池读取并完整解码。

    卡面解码与谱面读写共用六路额度；decode_in_pool=False 供同步解码调用使用。
    """
    image_type = "after_training" if after_training else "normal"
    if isinstance(cid_or_card, int):
        card = await ctx.md.cards.find_by_id(cid_or_card)
        if not card: raise Exception(f"找不到ID为{cid_or_card}的卡牌") 
    else:
        card = cid_or_card
    options = dict(timeout=30, allow_error=allow_error)
    if decode_in_pool:
        options['decode_in_pool'] = True
        options['decode_limit'] = LOCAL_IMAGE_IO_LIMIT
    return await ctx.rip.img(f"character/member/{card['assetbundleName']}_rip/card_{image_type}.png", **options)

# 获取卡面立绘图片
async def get_card_cutout_image(ctx: SekaiHandlerContext, cid: int, after_training: bool, allow_error: bool = True) -> str:
    image_type = "after_training" if after_training else "normal"
    card = await ctx.md.cards.find_by_id(cid)
    if not card: raise Exception(f"找不到ID为{cid}的卡牌") 
    return await ctx.rip.img(f"character/member_cutout_trm/{card['assetbundleName']}/{image_type}.png", timeout=30, allow_error=allow_error)

# 合成卡牌剧情总结文本版
async def compose_card_story_summary_msg_list(
    ctx: SekaiHandlerContext, 
    card: dict,
    card_thumbs: list[Image.Image],
    card_thumbs_cq: str,
    eps: list[dict],
    summary: dict,
) -> List[str]:
    cid = card['id']
    title = card['prefix']
    cn_title = await translate_text(title, additional_info="该文本是偶像抽卡游戏中卡牌的标题", default=title)

    msg_lists = []

    msg_lists.append(f"""
【{cid}】{title} - {cn_title} 
{card_thumbs_cq}
!! 剧透警告 !!
!! 内容由AI生成，不保证完全准确 !!
""".strip() + "\n" * 16)
    
    for i, ep in enumerate(eps, 1):
        with Canvas(bg=SEKAI_BLUE_BG).set_padding(8) as canvas:
            row_count = int(math.sqrt(len(ep['cids'])))
            with Grid(row_count=row_count).set_sep(2, 2):
                for cid in ep['cids']:
                    if not cid: continue
                    icon = get_chara_icon_by_chara_id(cid, raise_exc=False)
                    if not icon: continue
                    ImageBox(icon, size=(32, 32), use_alphablend=True)

        text = summary.get(ep['title'], {}).get('summary', '')
        text = add_watermark_to_text(text, STORYSUMMARY_WATERMARK)
        msg_lists.append(f"""
【{ep['title']}】
{await get_image_cq(await canvas.get_img())}
{text}
""".strip())

        chara_talk_count_text = "【角色对话次数】\n"
        for name, count in ep['talk_count']:
            chara_talk_count_text += f"{name}: {count}\n"
        msg_lists.append(chara_talk_count_text.strip())

    additional_info_text = ""
    for i, ep in enumerate(eps, 1):
        additional_info_text += f"EP#{i} {summary.get(ep['title'], {}).get('additional_info', '')}\n"

    msg_lists.append(f"""
以上内容由Lunabot生成
{additional_info_text.strip()}
使用\"/卡牌剧情 卡牌id\"查询对应活动总结
使用\"/卡牌剧情 卡牌id refresh\"可刷新AI活动总结
""".strip())
        
    return msg_lists

# 合成卡牌剧情总结图片版
async def compose_card_story_summary_image(
    ctx: SekaiHandlerContext, 
    card: dict,
    card_thumbs: list[Image.Image],
    card_thumbs_cq: str,
    eps: list[dict],
    summary: dict,
) -> Image.Image:
    cid = card['id']
    title = card['prefix']
    cn_title = await translate_text(title, additional_info="该文本是偶像抽卡游戏中卡牌的标题", default=title)

    style1 = TextStyle(font=DEFAULT_BOLD_FONT, size=25, color=(0, 0, 0))
    style2 = TextStyle(font=DEFAULT_FONT, size=20, color=(0, 0, 0))

    w = 720
    line_sep = 5

    with Canvas(bg=SEKAI_BLUE_BG_DAY).set_padding(BG_PADDING) as canvas:
        with VSplit().set_sep(8).set_item_align('lt').set_content_align('lt').set_item_bg(roundrect_bg()):
            with HSplit().set_padding(16).set_sep(16).set_item_align('l').set_content_align('l'):
                for thumb in card_thumbs:
                    ImageBox(thumb, size=(80, None), shadow=True)
                with VSplit().set_padding(0).set_sep(4).set_item_align('l').set_content_align('l'):
                    TextBox(f"#{cid} {title}", style1)
                    TextBox(f"{cn_title} - 卡牌故事剧情总结", style1)
                    TextBox("内容由AI生成，请勿转载到其他地方", style2.replace(color=(200, 0, 0)))

            for i, ep in enumerate(eps, 1):
                with VSplit().set_padding(16).set_sep(16).set_item_align('lt').set_content_align('lt'):
                    TextBox(f"第{i}章 {summary.get(f'ep_{i}_title', ep['title'])}", style1)
                    with VSplit().set_padding(0).set_sep(8).set_item_align('lt').set_content_align('lt'):
                        with HSplit().set_sep(2):
                            for cid in ep['cids']:
                                if not cid: continue
                                icon = get_chara_icon_by_chara_id(cid, raise_exc=False)
                                if not icon: continue
                                ImageBox(icon, size=(32, 32), use_alphablend=True)
                        text = summary.get(ep['title'], {}).get('summary', '')
                        text = add_watermark_to_text(text, STORYSUMMARY_WATERMARK)
                        TextBox(text, style2, use_real_line_count=True, line_sep=line_sep).set_w(w)

                    TextBox(f"角色对话次数", style1.replace(size=22))
                    chara_talk_count_text = ""
                    for name, count in ep['talk_count']:
                        chara_talk_count_text += f"{name}: {count} | "
                    chara_talk_count_text = chara_talk_count_text.strip().rstrip('|')
                    TextBox(chara_talk_count_text, style2, use_real_line_count=True, line_sep=line_sep).set_w(w)
        
    add_watermark(canvas)
    return await canvas.get_img(cache_key=f"card_story_{ctx.region}_{cid}")

# 获取卡牌剧情总结，返回待发送的消息列表或图片
async def get_card_story_summary(ctx: SekaiHandlerContext, card: dict, refresh: bool, summary_model: List[str], save: bool) -> list[str] | Image.Image:
    cid = card['id']
    
    card_thumbs = []
    if not only_has_after_training(card):
        card_thumbs.append(await get_card_full_thumbnail(ctx, card, False))
    if has_after_training(card):
        card_thumbs.append(await get_card_full_thumbnail(ctx, card, True))
    card_thumbs_cq = await get_image_cq(resize_keep_ratio(concat_images(card_thumbs, 'h'), 80, mode='short'))

    summary_db = get_file_db(f"{SEKAI_DATA_DIR}/story_summary/card/{ctx.region}/{cid}.json", logger)
    summary = summary_db.get_copy("summary", {})
    if not summary or refresh:
        await ctx.asend_reply_msg(f"{card_thumbs_cq}正在生成卡面剧情总结...")

    ## 读取数据
    stories = await ctx.md.card_episodes.find_by("cardId", cid, mode='all')
    stories.sort(key=lambda x: x['seq'])
    eps = []
    for i, story in enumerate(stories, 1):
        asset_name = story['assetbundleName']
        scenario_id = story['scenarioId']
        ep_title = story['title']
        # 更新器会把同名 ScenarioSceneData 存根写到正式文件名，按剧情字段选取 __dup 导出中的真实数据
        ep_data = await ctx.rip.json(
            f"character/member/{asset_name}_rip/{scenario_id}.asset",
            allow_error=False,
            required_keys=('AppearCharacters', 'Snippets'),
        )
        cids = set([
            (await ctx.md.characters_2ds.find_by_id(item['Character2dId'])).get('characterId', None)
            for item in ep_data['AppearCharacters']
        ])

        snippets = []
        chara_talk_count = {}
        for snippet in ep_data['Snippets']:
            action = snippet['Action']
            ref_idx = snippet['ReferenceIndex']
            if action == 1:     # 对话
                talk = ep_data['TalkData'][ref_idx]
                names = talk['WindowDisplayName'].split('・')
                snippets.append((names, talk['Body']))
                for name in names:
                    chara_talk_count[name] = chara_talk_count.get(name, 0) + 1
            elif action == 6:   # 标题特效
                effect = ep_data['SpecialEffectData'][ref_idx]
                if effect['EffectType'] == 8:
                    snippets.append((None, effect['StringVal']))

        eps.append({
            'title': ep_title,
            'cids': cids,
            'snippets': snippets,
            'talk_count': sorted(chara_talk_count.items(), key=lambda x: x[1], reverse=True),
        })
    
    assert_and_reply(eps, f"ID={cid}没有剧情")

    ## 获取总结
    if not summary or refresh:
        for i, ep in enumerate(eps, 1):
            # 获取剧情文本
            raw_story = ""
            for names, text in ep['snippets']:
                if names:
                    raw_story += f"---\n{' & '.join(names)}:\n{text}\n"
                else:
                    raw_story += f"---\n({text})\n"
            raw_story += "\n"

            summary_prompt_template = Path(f"{SEKAI_CONFIG_DIR}/story_summary/card_story_summary_prompt.txt").read_text()
            summary_prompt = summary_prompt_template.format(raw_story=raw_story,)

            timeout = config.get('story_summary.card.timeout')
            retry_num = config.get('story_summary.card.retry')
            output_len_limit = config.get('story_summary.card.output_len_limit')
            
            @retry(stop=stop_after_attempt(retry_num), wait=wait_fixed(1), reraise=True)
            async def do_summary():
                try:
                    session = ChatSession()
                    session.append_user_content(summary_prompt, verbose=False)
                    
                    def process(resp: ChatSessionResponse):
                        resp_text = resp.result
                        if len(resp_text) > output_len_limit:
                            raise Exception(f"生成文本超过长度限制({len(resp_text)}>{output_len_limit})")
                        start_idx = resp_text.find("{")
                        end_idx = resp_text.rfind("}") + 1
                        data = loads_json(resp_text[start_idx:end_idx])

                        ep_summary = {}
                        ep_summary['summary'] = data['summary']

                        additional_info = f"生成模型: {resp.model.get_full_name()} | {resp.prompt_tokens}+{resp.completion_tokens} tokens"
                        if resp.quota > 0:
                            price_unit = resp.model.get_price_unit()
                            if resp.cost == 0.0:
                                additional_info += f" | 0/{resp.quota:.2f}{price_unit}"
                            elif resp.cost >= 0.0001:
                                additional_info += f" | {resp.cost:.4f}/{resp.quota:.2f}{price_unit}"
                            else:
                                additional_info += f" | <0.0001/{resp.quota:.2f}{price_unit}"
                        ep_summary['additional_info'] = additional_info
                        return ep_summary
                    
                    return await session.get_response(summary_model, process_func=process, timeout=timeout)

                except Exception as e:
                    logger.warning(f"生成剧情总结失败: {e}")
                    await ctx.asend_reply_msg(f"生成剧情总结失败, 重新生成中...")
                    raise Exception(f"生成剧情总结失败: {e}")

            summary[ep['title']] = await do_summary()
        if save:
            summary_db.set("summary", summary)

    ## 生成回复
    compose_method = compose_card_story_summary_image if config.get('story_summary.output_as_image') \
                    else compose_card_story_summary_msg_list
    return await compose_method(
        ctx, card, card_thumbs, card_thumbs_cq,
        eps, summary,
    )

# ================================ 卡库分组与收集进度 ================================ #

def _extract_box_view_args(args: str) -> tuple[str, bool, str]:
    """先提取独立显示参数，避免与原角色、属性、稀有度筛选互相误识别。"""
    remaining, layouts = [], set()
    show_unowned = False
    for token in args.split():
        keyword = token.lower()
        if keyword in {'缺卡', '未拥有', '未持有', 'unowned'}:
            show_unowned = True
        elif keyword in {'属性', '属性分组', 'attr'}:
            layouts.add('attribute')
        elif keyword in {'时间', '获取时间', 'time'}:
            layouts.add('time')
        else:
            remaining.append(token)
    assert_and_reply(len(layouts) <= 1, '属性分组与获取时间不能同时使用')
    layout = next(iter(layouts), 'character')
    assert_and_reply(not (show_unowned and layout == 'time'), '缺卡不能与获取时间同时使用')
    return ' '.join(remaining), show_unowned, layout


def _group_box_cards(cards: list[dict]) -> list[tuple[int, list[dict]]]:
    """按角色和原卡牌顺序分组，不修改 MasterData 中的记录。"""
    groups = {}
    for card in cards:
        groups.setdefault(card['characterId'], []).append(card)
    return sorted((chara_id, sorted(values, key=lambda card: (card['cardRarityType'], card['releaseAt'], card['id'])))
                  for chara_id, values in groups.items())


def _get_box_geometry(groups: list[tuple]) -> tuple[int, int, int]:
    """沿用卡库的行列平衡算法，返回行数上限、卡牌尺寸和间距。"""
    maximum = max((len(cards) for _, cards in groups), default=1)
    best_height, best_value = 1, float('inf')
    for height in range(1, maximum + 1):
        rows = max((min(len(cards), height) for _, cards in groups), default=1)
        columns = sum(math.ceil(len(cards) / height) for _, cards in groups)
        value = max(columns, rows * 0.5) if columns > 9 else max(columns * 0.5, rows)
        if value < best_value:
            best_height, best_value = height, value
    columns = sum(math.ceil(len(cards) / best_height) for _, cards in groups)
    # 卡片仍按原有面积区间从 100px 收敛到 48px，不缩放整张画布。
    area = columns * (best_height + 4)
    interp = min(1.0, max(0.0, (area - 9 * 5) / (26 * 50 - 9 * 5)))
    return best_height, int(100 + (48 - 100) * interp), int(8 + (4 - 8) * interp)


def _get_box_group_width(groups: list[tuple], height: int, size: int, gap: int) -> int:
    """计算角色分列宽度，包含列间距但不包含面板内边距。"""
    widths = [size * math.ceil(len(cards) / height) + gap * (math.ceil(len(cards) / height) - 1)
              for _, cards in groups]
    return sum(widths) + 4 * max(0, len(widths) - 1)


def _get_box_attribute_columns(character_count: int) -> int:
    """返回属性视图的列数，单角色为每行上限，多角色为每个角色的固定列数。"""
    if character_count == 1:
        return 9
    if character_count <= 4:
        return 3
    if character_count <= 13:
        return 2
    return 1


def _draw_box_progress_bar(width: int, height: int, ratio: float, color):
    """使用原绘图控件绘制收集进度条。"""
    with Frame().set_size((width, height)).set_content_align('l'):
        Spacer(w=width, h=height).set_bg(RoundRectBg(fill=(200, 200, 200, 140), radius=height // 2))
        filled = int(width * max(0.0, min(1.0, ratio)))
        if filled:
            Spacer(w=max(2, filled), h=height).set_bg(RoundRectBg(fill=color, radius=height // 2))


def _draw_box_progress_avatar(chara_id: int, size: int, ratio: float, color):
    """原角色头像外增加进度环，使用角色 MasterData 配色。"""
    ring_width = max(4, size // 12)
    padding = ring_width + max(2, size // 28)
    inner_size = max(1, size - padding * 2)
    image = Image.new('RGBA', (size, size))
    avatar = get_chara_icon_by_chara_id(chara_id).resize((inner_size, inner_size), Image.Resampling.LANCZOS)
    mask = Image.new('L', (inner_size, inner_size))
    ImageDraw.Draw(mask).ellipse((0, 0, inner_size - 1, inner_size - 1), fill=255)
    image.paste(avatar, (padding, padding), mask)
    drawing = ImageDraw.Draw(image)
    offset = ring_width // 2
    bounds = (offset, offset, size - offset - 1, size - offset - 1)
    drawing.arc(bounds, -90, 270, fill=(160, 160, 160, 190), width=ring_width)
    if ratio > 0:
        drawing.arc(bounds, -90, -90 + 360 * min(1.0, ratio), fill=color, width=ring_width)
    ImageBox(image, size=(size, size))


def _get_box_card_created_time(pcard: dict) -> datetime | None:
    """解析毫秒获取时间；缺失或异常时间保留在未知时间分组中。"""
    try:
        timestamp = float(pcard.get('createdAt', 0))
        if timestamp > 0:
            return datetime.fromtimestamp(timestamp / 1000, ZoneInfo('Asia/Shanghai'))
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return None


# ================================ 卡库数据与原缩略图 ================================ #

async def compose_box_image(
    ctx: SekaiHandlerContext, qid: int, cards: list[dict], show_id: bool, show_box: bool,
    use_after_training=True, show_unowned=False, layout='character',
):
    """绘制筛选后的卡库，支持缺卡、属性分组与持有卡获取时间线。"""
    assert_and_reply(layout in {'character', 'attribute', 'time'}, '不支持的卡库排版')
    assert_and_reply(not (show_unowned and (show_box or layout == 'time')), '缺卡不能与 box 或获取时间同时使用')
    profile, pmsg = None, ''
    if qid:
        profile, pmsg = await get_detailed_profile(
            ctx, qid, filter=get_detailed_profile_card_filter('userCards'),
            raise_exc=show_box or show_unowned or layout == 'time',
        )
    assert_and_reply(profile or not (show_box or show_unowned or layout == 'time'), '此显示方式需要抓包数据')
    pcards = {pcard['cardId']: pcard for pcard in profile['userCards']} if profile else {}
    # 统计分母始终取完整筛选集，不能在过滤未持有卡或切换视图后缩小。
    all_cards = [dict(card, has=card['id'] in pcards) for card in cards]
    visible = [card for card in all_cards
               if (not show_box or card['has']) and (not show_unowned or not card['has'])
               and (layout != 'time' or card['has'])]
    assert_and_reply(visible, '没有符合条件的未持有卡牌' if show_unowned else '没有符合条件的卡牌')

    async def load_thumbnail(card):
        if pcard := pcards.get(card['id']):
            return await get_card_full_thumbnail(ctx, card, pcard=pcard)
        after_training = only_has_after_training(card) or (has_after_training(card) and use_after_training)
        return await get_card_full_thumbnail(ctx, card, after_training)

    thumb_requests = {}
    for card in visible:
        cid = card['id']
        if cid not in thumb_requests:
            thumb_requests[cid] = lambda card=card: load_thumbnail(card)
    card_imgs_by_id = await prepare_assets(thumb_requests)
    visible = [
        dict(card, img=card_imgs_by_id[card['id']])
        for card in visible
        if card_imgs_by_id[card['id']] is not None
    ]
    assert_and_reply(visible, '没有可显示的卡牌图片')
    chara_cards = _group_box_cards(visible)
    geometry = _get_box_geometry(chara_cards)
    best_height, size, gap = geometry
    chara_colors = {
        chara_id: color_code_to_rgb((await ctx.md.game_character_units.find_by_id(chara_id))['colorCode'])
        for chara_id, _ in chara_cards
    }
    progress_avatar_image = None
    if profile and layout == 'character' and len(chara_cards) == 1:
        chara_id = chara_cards[0][0]
        progress_avatar_image = await SekaiHandlerContext.from_region('jp').rip.img(
            f'bonds_honor/character/chr_sd_{chara_id:02d}_01.png', default=None)
        if progress_avatar_image is not None:
            bounds = progress_avatar_image.getbbox()
            progress_avatar_image = progress_avatar_image.crop(bounds) if bounds else None

    def style(font_size, bold=False, auxiliary=False):
        return TextStyle(font=DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size=font_size,
                         color=(100, 100, 100) if auxiliary else BLACK)

    def draw_card(card):
        # 卡面与 ID 必须作为一个网格项，否则开启 id 会把列数翻倍并挤出面板。
        with VSplit().set_w(size).set_sep(0).set_content_align('lt').set_item_align('lt'):
            with Frame().set_content_align('rt'):
                ImageBox(card['img'], size=(size, size))
                supply_name = card.get('supply_show_name')
                if supply_name in ['期间限定', 'WL限定', '联动限定']:
                    ImageBox(ctx.static_imgs.get('card/term_limited.png'), size=(int(size * 0.6), None))
                elif supply_name in ['CFes限定', 'BFes限定']:
                    ImageBox(ctx.static_imgs.get('card/fes_limited.png'), size=(int(size * 0.6), None))
                if not card['has'] and profile:
                    Spacer(w=size, h=size).set_bg(RoundRectBg(fill=(0, 0, 0, 120), radius=2))
            if show_id:
                TextBox(str(card['id']), style(12)).set_w(size)

    def draw_character(chara_id, group, selected, show_count=True, fixed_columns=None):
        """绘制角色头像与卡牌分列，指定列数时为各角色预留相同宽度。"""
        columns = fixed_columns or max(1, math.ceil(len(group) / best_height))
        rows = max(1, min(best_height, len(group)))
        width = size * columns + gap * (columns - 1)
        total = sum(card['characterId'] == chara_id for card in selected)
        owned = sum(card['characterId'] == chara_id and card['has'] for card in selected)
        with VSplit().set_content_align('t').set_item_align('c').set_sep(3) as character_column:
            if fixed_columns:
                character_column.set_w(width)
            if show_count and profile:
                TextBox(str(len(group) if show_unowned else owned), style(max(11, int(size * 0.2)), bold=True)).set_w(width).set_content_align('c')
            if profile:
                _draw_box_progress_avatar(chara_id, size, owned / total if total else 0, chara_colors[chara_id])
            else:
                ImageBox(get_chara_icon_by_chara_id(chara_id), size=(size, size))
            Spacer(w=width, h=max(4, gap)).set_bg(FillBg(chara_colors[chara_id]))
            grid = Grid(col_count=columns) if fixed_columns else Grid(row_count=rows, vertical=rows > columns)
            with grid.set_content_align('lt').set_item_align('lt').set_sep(gap, gap):
                for card in group:
                    draw_card(card)

    def draw_single_progress(chara_id, width):
        """绘制角色形象与居中的各稀有度收集进度。"""
        selected = [card for card in all_cards if card['characterId'] == chara_id]
        avatar_size = 144 if progress_avatar_image is not None else 56
        progress_width = min(620, width - 32 - 2 * (avatar_size + 16))
        with HSplit().set_w(width).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_content_align('c').set_item_align('c'):
            with Frame().set_size((avatar_size, avatar_size)).set_content_align('c'):
                if progress_avatar_image is not None:
                    scale = min(avatar_size / progress_avatar_image.width, avatar_size / progress_avatar_image.height)
                    display_size = (max(1, int(progress_avatar_image.width * scale)),
                                    max(1, int(progress_avatar_image.height * scale)))
                    ImageBox(progress_avatar_image, size=display_size)
                else:
                    ImageBox(get_chara_icon_by_chara_id(chara_id), size=(56, 56))
            with VSplit().set_w(progress_width).set_sep(8).set_content_align('c').set_item_align('c'):
                TextBox('收集进度', style(20, bold=True)).set_w(progress_width).set_content_align('c')
                for rarity in [names[0] for names in CARD_RARE_NAMES]:
                    rarity_cards = [card for card in selected if card['cardRarityType'] == rarity]
                    if not rarity_cards:
                        continue
                    with HSplit().set_sep(0).set_content_align('c').set_w(progress_width):
                        if rarity == 'rarity_birthday':
                            ImageBox(ctx.static_imgs.get('card/rare_birthday.png'), size=(14, 14))
                        else:
                            for _ in range(int(rarity.rsplit('_', 1)[1])):
                                ImageBox(ctx.static_imgs.get('card/rare_star_normal.png'), size=(14, 14))
                    owned = sum(card['has'] for card in rarity_cards)
                    TextBox(f'{owned}/{len(rarity_cards)}', style(15)).set_w(progress_width).set_content_align('c')
                    _draw_box_progress_bar(progress_width, 8, owned / len(rarity_cards), chara_colors[chara_id])
            Spacer(w=avatar_size)

    attribute_names = [('cute', '可爱'), ('cool', '帅气'), ('pure', '纯真'), ('happy', '快乐'), ('mysterious', '神秘')]
    attribute_groups = [(attr, label, _group_box_cards([card for card in visible if card['attr'] == attr]))
                        for attr, label in attribute_names]
    attribute_groups = [entry for entry in attribute_groups if entry[2]]
    months = {}
    if layout == 'time':
        for card in visible:
            card['created_time'] = _get_box_card_created_time(pcards[card['id']])
        visible.sort(key=lambda card: (card['created_time'] is None,
                                     card['created_time'].timestamp() if card['created_time'] else 0, card['id']))
        for card in visible:
            label = card['created_time'].strftime('%Y.%m') if card['created_time'] else '获取时间未知'
            months.setdefault(label, []).append(card)
        best_height, size, gap = _get_box_geometry(list(months.items()))

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16):
            if qid:
                await get_detailed_profile_card(ctx, profile, pmsg)
            if layout == 'time':
                widths = {label: max(58, (size + 4) * math.ceil(len(group) / best_height)
                                    + gap * (math.ceil(len(group) / best_height) - 1)) for label, group in months.items()}
                width = max(480, sum(widths.values()) + 4 * (len(months) - 1) + 32)
                with VSplit().set_w(width).set_padding(16).set_sep(16).set_bg(roundrect_bg()).set_content_align('lt').set_item_align('lt'):
                    with HSplit().set_sep(20).set_item_align('c'):
                        TextBox('卡牌一览', style(26, bold=True))
                        TextBox(f'获取时间 · {len(visible)} 张', style(17, auxiliary=True))
                    with HSplit().set_sep(4).set_content_align('lt').set_item_align('lt'):
                        for label, group in months.items():
                            month_width = widths[label]
                            with VSplit().set_w(month_width).set_sep(8).set_content_align('t').set_item_align('c'):
                                TextBox(label, style(max(11, int(size * 0.2)), bold=True)).set_w(month_width).set_content_align('c')
                                with Frame().set_size((month_width, 18)).set_content_align('c'):
                                    Spacer(w=month_width, h=2).set_bg(FillBg((100, 100, 100, 100)))
                                    Spacer(w=8, h=8).set_bg(RoundRectBg(fill=(100, 100, 100), radius=4))
                                TextBox(f'{len(group)} 张', style(12, auxiliary=True)).set_w(month_width).set_content_align('c')
                                with Grid(col_count=max(1, math.ceil(len(group) / best_height))).set_sep(gap, gap).set_content_align('lt'):
                                    for card in group:
                                        with VSplit().set_padding(2).set_sep(2).set_content_align('c').set_item_align('c'):
                                            draw_card(card)
                                            day = f"{card['created_time'].day:02d}日" if card['created_time'] else '未知'
                                            TextBox(day, style(11, auxiliary=True)).set_w(size).set_content_align('c')
            elif layout == 'attribute':
                single_character = len(chara_cards) == 1
                if single_character:
                    column_count = min(_get_box_attribute_columns(1), max(len(group[0][1]) for _, _, group in attribute_groups))
                    content_width = column_count * size + (column_count - 1) * gap
                else:
                    fixed_columns = _get_box_attribute_columns(len(chara_cards))
                    character_width = fixed_columns * size + (fixed_columns - 1) * gap
                    content_width = len(chara_cards) * character_width + 4 * (len(chara_cards) - 1)
                panels = []
                for attr, label, group in attribute_groups:
                    selected = [card for card in all_cards if card['attr'] == attr]
                    with VSplit().set_padding(16).set_sep(8).set_bg(roundrect_bg()).set_content_align('lt').set_item_align('lt') as panel:
                        with HSplit().set_sep(8).set_content_align('l').set_item_align('c'):
                            icon = ctx.static_imgs.get(f'card/attr_icon_{attr}.png')
                            ImageBox(icon, size=(24, 24))
                            TextBox(label, style(20, bold=True)).set_w(90)
                            if profile:
                                owned = sum(card['has'] for card in selected)
                                TextBox(f'{owned}/{len(selected)}', style(18, bold=True)).set_w(96).set_content_align('r')
                                color = icon.convert('RGB').resize((1, 1)).getpixel((0, 0))
                                _draw_box_progress_bar(260, 12, owned / len(selected), color)
                        if single_character:
                            with Grid(col_count=column_count).set_sep(gap, gap).set_content_align('lt').set_item_align('lt'):
                                for card in group[0][1]:
                                    draw_card(card)
                        else:
                            grouped_cards = dict(group)
                            with HSplit().set_sep(4).set_content_align('lt').set_item_align('lt'):
                                for chara_id, _ in chara_cards:
                                    draw_character(chara_id, grouped_cards.get(chara_id, []), selected, fixed_columns=fixed_columns)
                    panels.append(panel)
                # 表头与卡牌区共同决定宽度，所有属性面板保持左右对齐。
                width = max(480, content_width + 32, *(panel._get_content_size()[0] + panel.hpadding * 2 for panel in panels))
                for panel in panels:
                    panel.set_w(width)
            else:
                width = max(480, _get_box_group_width(chara_cards, *geometry) + 32)
                if len(chara_cards) == 1 and profile:
                    draw_single_progress(chara_cards[0][0], width)
                with HSplit().set_w(width).set_padding(16).set_sep(4).set_bg(roundrect_bg()).set_content_align('lt').set_item_align('lt'):
                    for chara_id, group in chara_cards:
                        draw_character(chara_id, group, all_cards, len(chara_cards) != 1)

    add_watermark(canvas)
    return await canvas.get_img()

# 获取指定ID的技能信息
async def get_skill_info(ctx: SekaiHandlerContext, sid: int, card: dict):
    skill = await ctx.md.skills.find_by_id(sid)
    assert_and_reply(skill, f"技能ID={sid}不存在")
    skill_type = skill['descriptionSpriteName']
    skill_detail = skill['description']
    # 格式化技能描述
    try:
        effects: Dict[int, SkillEffectInfo] = {}
        for effect in skill['skillEffects']:
            durations, value_type, values, values2 = [], None, [], []
            for detail in effect['skillEffectDetails']:
                durations.append(detail['activateEffectDuration'])
                value_type = detail['activateEffectValueType']
                values.append(detail['activateEffectValue'])
                values2.append(detail.get('activateEffectValue2'))
            effects[effect['id']] = SkillEffectInfo(
                id=effect['id'],
                type=effect['skillEffectType'],
                durations=durations,
                value_type=value_type,
                values=values,
                values2=values2,
                enhance_value=effect.get('skillEnhance', {}).get('activateEffectValue'),
                activate_rank=effect.get('activateCharacterRank'),
                judge_type=effect.get('activateNotesJudgmentType'),
                unit_count=effect.get('activateUnitCount'),
                cond_type=effect.get('conditionType'),
            )
        
        chara_name = await get_character_name_by_id(ctx, card['characterId']) 

        def keep_one_if_all_same(lst: List) -> List:
            if len(lst) == 0: return lst
            if len(set(lst)) == 1:
                return [lst[0]]
            return lst

        def choose_values2_if_exists(e: SkillEffectInfo) -> List[int]:
            if e.values2 and e.values2[0] is not None:
                return e.values2
            return e.values

        def do_format(s: str) -> str:
            # 按顺序匹配所有的 {{...}}
            while True:
                m = re.search(r"{{(.*?)}}", s)
                if not m: break
                key = m.group(1)
                replace = None
                try:
                    ids, op = key.split(';')
                    ids = [int(i) for i in ids.split(',')]
                    # d, v, e, m, c 单个 effect_id 情况
                    if len(ids) == 1:
                        id = ids[0]
                        match op:
                            # d: 作用时间
                            case "d": 
                                durations = keep_one_if_all_same(effects[id].durations)
                                replace = "/".join([str(d) for d in durations])
                            # v: 加成值
                            case "v": 
                                values = keep_one_if_all_same(effects[id].values)
                                replace = "/".join([str(v) for v in values])
                            # e: 增强？
                            case "e": 
                                replace = str(effects[id].enhance_value)
                            # m: 满编的时候的编成增强？
                            case "m": 
                                values = keep_one_if_all_same(effects[id].values)
                                replace = "/".join([str(v + effects[id].enhance_value * 5) for v in values])
                            # c: 角色名
                            case "c": 
                                replace = chara_name
                            # abort
                            case _: 
                                raise Exception()
                    
                    # r, s, v, u, o 多个 effect_id 情况
                    else:
                        assert len(ids) == 2
                        x, y = ids
                        match op:
                            # v: 加成相加
                            case 'v':
                                values = [xv + yv for xv, yv in zip(effects[x].values, effects[y].values)]
                                values = keep_one_if_all_same(values)
                                replace = "/".join([str(v) for v in values])
                            # r: 当前的角色等级加成
                            case 'r': 
                                replace = "..."
                            # s: 当前的角色等级加成 + 正常加成值
                            case 's': 
                                replace = "..."
                            # o: 满编的时候的最大编成增强 + 正常加成值
                            case 'o': 
                                values = [xv + yv for xv, yv in zip(choose_values2_if_exists(effects[x]), choose_values2_if_exists(effects[y]))]
                                values = keep_one_if_all_same(values)
                                replace = "/".join([str(v) for v in values])
                            # u: 满编的时候的最大编成增强
                            case 'u':
                                values = [xv + yv for xv, yv in zip(effects[x].values, effects[y].values)]
                                values = keep_one_if_all_same(values)
                                replace = "/".join([str(v) for v in values])
                            # abort
                            case _: 
                                raise Exception()

                except Exception as e:
                    logger.print_exc(f"格式化技能描述 {key} 失败")
                    replace = " ? "
                s = s.replace("{{" + key + "}}", replace)
            return s
        
        skill_detail = do_format(skill_detail)
        
    except Exception as e:
        logger.print_exc(f"技能描述格式化失败")

    return SkillInfo(skill_type, skill_detail)

# 合成卡牌详情
async def compose_card_detail_image(ctx: SekaiHandlerContext, card_id: int):
    card = await ctx.md.cards.find_by_id(card_id)
    assert_and_reply(card, f"卡牌ID={card_id}不存在")

    # ----------------------- 数据收集 ----------------------- #
    # 基础信息
    title = card['prefix']
    chara_name = await get_character_name_by_id(ctx, card['characterId'])
    release_time = datetime.fromtimestamp(card['releaseAt'] / 1000)
    supply_type_name = CARD_SUPPLIES_SHOW_NAMES.get(await get_card_supply_type(ctx, card_id), "常驻")
    if card['cardRarityType'] == 'rarity_birthday':
        supply_type_name = "生日"

    # 缩略图
    thumbs = []
    if not only_has_after_training(card):
        thumbs.append(await get_card_full_thumbnail(ctx, card_id, False))
    if has_after_training(card):
        thumbs.append(await get_card_full_thumbnail(ctx, card_id, True))
    
    # 团头、角色头像
    chara_id = card['characterId']
    unit = await get_unit_by_card_id(ctx, card_id)
    chara_icon = get_chara_icon_by_chara_id(chara_id)
    unit_logo = get_unit_logo(unit)

    # 卡面
    card_images = []
    if not only_has_after_training(card):
        card_images.append(await get_card_image(ctx, card_id, False))
    if has_after_training(card):
        card_images.append(await get_card_image(ctx, card_id, True))

    # 综合力
    power1, power2, power3 = 0, 0, 0
    card_params = card['cardParameters']
    if isinstance(card_params, list):   # 日服综合力数据格式
        for item in card_params:
            ptype = item['cardParameterType']
            match ptype:
                case 'param1': power1 = max(power1, item['power'])
                case 'param2': power2 = max(power2, item['power'])
                case 'param3': power3 = max(power3, item['power'])
    else:   # 国服综合力数据格式
        power1 = max(card_params['param1'])
        power2 = max(card_params['param2'])
        power3 = max(card_params['param3'])
    # 特训综合力
    if 'specialTrainingPower1BonusFixed' in card: power1 += card['specialTrainingPower1BonusFixed']
    if 'specialTrainingPower2BonusFixed' in card: power2 += card['specialTrainingPower2BonusFixed']
    if 'specialTrainingPower3BonusFixed' in card: power3 += card['specialTrainingPower3BonusFixed']
    power_total = power1 + power2 + power3
        
    # 技能
    SKILL_TRANS_PROMPT = "该文本是偶像抽卡游戏中卡牌的技能描述，如果角色名存在请保留不变"
    skill_name = card['cardSkillName']
    skill_info: SkillInfo = await get_skill_info(ctx, card['skillId'], card)
    skill_type_icon = ctx.static_imgs.get(f"skill_{skill_info.type}.png")
    skill_detail = skill_info.detail
    skill_detail_cn: str = None
    if ctx.region in NEED_TRANSLATE_REGIONS:
        for r in TRANSLATED_REGIONS:
            try:
                skill_info = await get_skill_info(SekaiHandlerContext.from_region(r), card['skillId'], card)
                skill_detail_cn = skill_info.detail
                break
            except:
                pass
        if not skill_detail_cn:
            skill_detail_cn = await translate_text(skill_detail, additional_info=SKILL_TRANS_PROMPT, default=None)
    if 'specialTrainingSkillId' in card:
        sp_skill_name = card['specialTrainingSkillName']
        sp_skill_info = await get_skill_info(ctx, card['specialTrainingSkillId'], card)
        sp_skill_type_icon = ctx.static_imgs.get(f"skill_{sp_skill_info.type}.png")
        sp_skill_detail = sp_skill_info.detail
        sp_skill_detail_cn: str = None
        if ctx.region in NEED_TRANSLATE_REGIONS:
            if r in TRANSLATED_REGIONS:
                try:
                    sp_skill_info = await get_skill_info(SekaiHandlerContext.from_region(r), card['specialTrainingSkillId'], card)
                    sp_skill_detail_cn = sp_skill_info.detail
                except:
                    pass
            if not sp_skill_detail_cn:
                sp_skill_detail_cn = await translate_text(sp_skill_detail, additional_info=SKILL_TRANS_PROMPT, default=None)

    # 关联活动
    event_card = await ctx.md.event_cards.find_by("cardId", card_id)
    event_detail = None
    if event_card:
        event_detail = await get_event_detail(ctx, event_card['eventId'], require_assets=['banner'])

    # 关联卡池
    from .gacha import get_gacha_banner, get_gacha_by_card_id
    gacha = await get_gacha_by_card_id(ctx, card_id)
    if gacha:
        gacha_id = gacha.id
        gacha_name = gacha.name
        gacha_start = gacha.start_at
        gacha_end = gacha.end_at
        gacha_banner_img = await get_gacha_banner(ctx, gacha_id)

    # 衣装
    cos3d_ids = await ctx.md.card_costume3ds.find_by("cardId", card_id, mode='all')
    cos3ds = await ctx.md.costume3ds.collect_by_ids([cos3d['costume3dId'] for cos3d in cos3d_ids])
    cos3d_imgs = []
    for cos3d in cos3ds:
        asset_name = get_multi_keys(cos3d, ['assetbundleName', '_assetbundleName'])
        cos3d_imgs.append(ctx.rip.img(f"thumbnail/costume_rip/{asset_name}.png"))
    cos3d_imgs = await batch_gather(*cos3d_imgs)

    # ----------------------- 绘图 ----------------------- #
    title_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=BLACK)
    label_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(50, 50, 50))
    text_style = TextStyle(font=DEFAULT_FONT, size=24, color=(70, 70, 70))
    small_style = TextStyle(font=DEFAULT_FONT, size=18, color=(70, 70, 70))
    tip_style = TextStyle(font=DEFAULT_FONT, size=18, color=(0, 0, 0))

    with Canvas(bg=random_unit_bg(unit)).set_padding(BG_PADDING) as canvas:
        with HSplit().set_sep(16).set_content_align('lt').set_item_align('lt'):
            # 左侧: 卡面+关联活动+关联卡池+提示
            with VSplit().set_padding(0).set_sep(16).set_content_align('lt').set_item_align('lt').set_item_bg(roundrect_bg()):
                # 卡面
                with VSplit().set_padding(16).set_sep(8).set_content_align('lt').set_item_align('lt'):
                    for img in card_images:
                        if img is UNKNOWN_IMG:
                            # 卡面槽位保持横版比例，缺图时按同一宽高绘制占位。
                            ImageBox(missing_image_for_slot(500, 281), size=(500, 281), shadow=True)
                        else:
                            ImageBox(img, size=(500, None), shadow=True)

                # 关联活动
                if event_detail:
                    with VSplit().set_padding(16).set_sep(12).set_content_align('lt').set_item_align('lt'):
                        with HSplit().set_padding(0).set_sep(8).set_content_align('l').set_item_align('l'):
                            TextBox("当期活动", label_style)
                            TextBox(f"【{event_detail.eid}】{event_detail.name}", small_style).set_w(360)
                        with HSplit().set_padding(0).set_sep(8).set_content_align('lt').set_item_align('lt'):
                            ImageBox(event_detail.event_banner, size=(250, None))
                            with VSplit().set_content_align('c').set_item_align('c').set_sep(6):
                                TextBox(f"开始时间: {event_detail.start_time.strftime('%Y-%m-%d %H:%M')}", small_style)
                                TextBox(f"结束时间: {event_detail.end_time.strftime('%Y-%m-%d %H:%M')}",   small_style)
                                Spacer(h=4)
                                with HSplit().set_padding(0).set_sep(8).set_content_align('l').set_item_align('l'):
                                    if event_detail.bonus_attr:
                                        ImageBox(get_attr_icon(event_detail.bonus_attr), size=(32, None))
                                    if event_detail.unit:
                                        ImageBox(get_unit_icon(event_detail.unit), size=(32, None))
                                    if event_detail.banner_cid:
                                        ImageBox(get_chara_icon_by_chara_id(event_detail.banner_cid), size=(32, None))

                # 关联卡池
                if gacha:
                    with VSplit().set_padding(16).set_sep(12).set_content_align('lt').set_item_align('lt'):
                        with HSplit().set_padding(0).set_sep(8).set_content_align('l').set_item_align('l'):
                            TextBox("当期卡池", label_style)
                            TextBox(f"【{gacha_id}】{gacha_name}", small_style).set_w(360)
                        with HSplit().set_padding(0).set_sep(8).set_content_align('lt').set_item_align('lt'):
                            ImageBox(gacha_banner_img, size=(250, None))
                            with VSplit().set_content_align('c').set_item_align('c').set_sep(6):
                                TextBox(f"开始时间: {gacha_start.strftime('%Y-%m-%d %H:%M')}", small_style)
                                TextBox(f"结束时间: {gacha_end.strftime('%Y-%m-%d %H:%M')}",   small_style)

            
            # 右侧: 标题+限定类型+综合力+技能+发布时间+缩略图+衣装
            w = 600
            with VSplit().set_padding(0).set_sep(16).set_content_align('lt').set_item_align('lt').set_item_bg(roundrect_bg()):
                # 标题
                with HSplit().set_padding(16).set_sep(32).set_content_align('c').set_item_align('c').set_w(w):
                    ImageBox(unit_logo, size=(None, 64))
                    with VSplit().set_content_align('c').set_item_align('c').set_sep(12):
                        TextBox(title, title_style).set_w(w - 260).set_content_align('c')
                        with HSplit().set_content_align('c').set_item_align('c').set_sep(8):
                            ImageBox(chara_icon, size=(None, 32))
                            TextBox(chara_name, title_style)

                with VSplit().set_padding(16).set_sep(8).set_item_bg(roundrect_bg()).set_content_align('l').set_item_align('l'):
                    # 卡牌ID 限定类型
                    with HSplit().set_padding(16).set_sep(8).set_content_align('l').set_item_align('l'):
                        TextBox("ID", label_style)
                        TextBox(f"{card_id} ({ctx.region.upper()})", text_style)
                        Spacer(w=32)
                        TextBox("限定类型", label_style)
                        TextBox(supply_type_name, text_style)

                    # 综合力
                    with HSplit().set_padding(16).set_sep(8).set_content_align('lb').set_item_align('lb'):
                        TextBox("综合力", label_style)
                        TextBox(f"{power_total} ({power1}/{power2}/{power3}) (满级0破无剧情)", text_style)

                    # 技能
                    with VSplit().set_padding(16).set_sep(8).set_content_align('l').set_item_align('l'):
                        with HSplit().set_padding(0).set_sep(8).set_content_align('l').set_item_align('l'):
                            TextBox("技能", label_style)
                            ImageBox(skill_type_icon, size=(32, 32))
                            TextBox(skill_name, text_style).set_w(w - 24 * 2 - 32 - 16)
                        TextBox(skill_detail, text_style, use_real_line_count=True).set_w(w)
                        if skill_detail_cn:
                            TextBox(skill_detail_cn.removesuffix("。"), text_style, use_real_line_count=True).set_w(w)

                    # 特训技能
                    if 'specialTrainingSkillId' in card:
                        with VSplit().set_padding(16).set_sep(8).set_content_align('l').set_item_align('l'):
                            with HSplit().set_padding(0).set_sep(8).set_content_align('l').set_item_align('l'):
                                TextBox("特训后技能", label_style)
                                ImageBox(sp_skill_type_icon, size=(32, 32))
                                TextBox(sp_skill_name, text_style).set_w(w - 24 * 5 - 32 - 16)
                            TextBox(sp_skill_detail, text_style, use_real_line_count=True).set_w(w)
                            if sp_skill_detail_cn:
                                TextBox(sp_skill_detail_cn.removesuffix("。"), text_style, use_real_line_count=True).set_w(w)

                    # 发布时间
                    with HSplit().set_padding(16).set_sep(8).set_content_align('lb').set_item_align('lb'):
                        TextBox("发布时间", label_style)
                        TextBox(release_time.strftime("%Y-%m-%d %H:%M:%S"), text_style)

                    # 缩略图
                    with HSplit().set_padding(16).set_sep(16).set_content_align('l').set_item_align('l'):
                        TextBox("缩略图", label_style)
                        for img in thumbs:
                            ImageBox(img, size=(100, None), shadow=True)

                    # 衣装
                    if len(cos3d_imgs) > 0:
                        with HSplit().set_padding(16).set_sep(16).set_content_align('l').set_item_align('l'):
                            TextBox("衣装", label_style)
                            with Grid(col_count=5).set_sep(8, 8):
                                for img in cos3d_imgs:
                                    ImageBox(img, size=(80, None), shadow=True)

                    # 提示
                    with VSplit().set_padding(12).set_sep(6).set_content_align('l').set_item_align('l'):
                        TextBox(f"发送“/查卡面 {card_id}”获取卡面原图, 发送“/卡面剧情 {card_id}”获取AI剧情总结", tip_style)

    add_watermark(canvas)
    return await canvas.get_img()


# ======================= 指令处理 ======================= #

# ================================ 跨服Fallback辅助 ================================ #

def should_try_single_card_jp_fallback(ctx: SekaiHandlerContext, exc: Exception) -> bool:
    """
    仅在单卡查询表现为“国服没有这张卡 / 国服卡数不够”时补查日服。
    """
    if not ctx.can_fallback_to_jp():
        return False

    text = str(exc)
    return "找不到卡牌" in text or ("只有" in text and "张卡" in text)


async def search_single_card_with_jp_fallback(
    ctx: SekaiHandlerContext,
    args: str,
) -> tuple[dict, SekaiHandlerContext, bool]:
    """
    先按当前区服查单卡；若满足无前缀 CN miss 条件，则自动补查 JP。
    """
    try:
        return await search_single_card(ctx, args), ctx, False
    except Exception as exc:
        if not should_try_single_card_jp_fallback(ctx, exc):
            raise

        jp_ctx = ctx.copy_for_region("jp")
        try:
            return await search_single_card(jp_ctx, args), jp_ctx, True
        except Exception:
            raise exc

# 角色别名查询
pjsk_chara_alias = SekaiCmdHandler([
    "/pjsk chara alias",
    "/角色别名", '/查角色别名',
])
pjsk_chara_alias.check_cdrate(cd).check_wblist(gbl)
@pjsk_chara_alias.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()
    assert_and_reply(args, "请输入要查询的角色名或别名")
    cid = get_cid_by_nickname(args)
    assert_and_reply(cid, f"没有找到角色名或别名为\"{args}\"的角色")
    nicknames = get_nicknames_by_chara_id(cid)
    await ctx.asend_reply_msg(f"角色ID.{cid}的别名:\n{', '.join(nicknames)}")
    

# 卡牌查询
pjsk_card = SekaiCmdHandler([
    "/card", "/pjsk card", "/pjsk member", 
    "/查卡", "/查卡牌", "/卡牌列表", "/cards", "/pjsk cards",
])
pjsk_card.check_cdrate(cd).check_wblist(gbl)
@pjsk_card.handle()
async def _(ctx: SekaiHandlerContext):
    raw_args = ctx.get_args().strip()
    card, card_ctx, used_fallback = None, ctx, False
    cards = await ctx.md.cards.get()
    
    ## 尝试解析：单独查某张卡
    try: 
        card, card_ctx, used_fallback = await search_single_card_with_jp_fallback(ctx, raw_args)
    except Exception as e:
        if '找不到卡牌' in str(e) or ('只有' in str(e) and '张卡' in str(e)):
            raise e
        card = None
    if card:
        logger.info(f"查询卡牌: id={card['id']}")
        msg = await get_image_cq(
            await compose_card_detail_image(card_ctx, card['id']),
            low_quality=True, quality=85, subsampling=2,
        )
        if used_fallback:
            msg = format_jp_fallback_reply(msg)
        return await ctx.asend_reply_msg(msg)
        
    ## 尝试解析：查多张卡
    res, args = await search_multi_cards(ctx, raw_args, cards, contain_leak=True)
    box = False
    if 'box' in args:
        args = args.replace('box', '').strip()
        box = True
    assert_and_reply(not args, f"无法解析的参数:\"{args}\"")

    if not box and not res and ctx.can_fallback_to_jp():
        jp_ctx = ctx.copy_for_region("jp")
        jp_cards = await jp_ctx.md.cards.get()
        jp_res, jp_args = await search_multi_cards(jp_ctx, raw_args, jp_cards, contain_leak=True)
        if 'box' in jp_args:
            jp_args = jp_args.replace('box', '').strip()
        if not jp_args and jp_res:
            logger.info(f"国服卡牌筛选无结果，已回退到日服并搜索到{len(jp_res)}个卡牌")
            return await ctx.asend_reply_msg(format_jp_fallback_reply(await get_image_cq(
                await compose_card_list_image(jp_ctx, jp_res, None),
                low_quality=True, quality=85, subsampling=2,
            )))

    logger.info(f"搜索到{len(res)}个卡牌")

    qid = ctx.user_id if box else None
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_card_list_image(ctx, res, qid),
        low_quality=True, quality=85, subsampling=2,
    ))
        
        
# 卡面查询
pjsk_card_img = SekaiCmdHandler([
    "/pjsk card img",
    "/查卡面", "/卡面", 
])
pjsk_card_img.check_cdrate(cd).check_wblist(gbl)
@pjsk_card_img.handle()
async def _(ctx: SekaiHandlerContext):
    card, card_ctx, used_fallback = await search_single_card_with_jp_fallback(ctx, ctx.get_args().strip())
    msg = ""
    if not only_has_after_training(card):
        msg += await get_image_cq(await get_card_image(card_ctx, card['id'], False, False))
    if has_after_training(card):
        msg += await get_image_cq(await get_card_image(card_ctx, card['id'], True, False))
    if used_fallback:
        msg = format_jp_fallback_reply(msg)
    return await ctx.asend_reply_msg(msg)


# 卡牌剧情查询
pjsk_card_story = SekaiCmdHandler([
    "/pjsk card story",
    "/卡牌剧情", "/卡面剧情", "/卡剧情", '/卡牌故事', '/卡面故事', '/卡故事',
], regions=['jp'])
pjsk_card_story.check_cdrate(cd).check_wblist(gbl)
@pjsk_card_story.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()
    refresh = False
    save = True

    if 'refresh' in args:
        args = args.replace('refresh', '').strip()
        refresh = True

    model = get_model_preset("sekai.story_summary.card")
    if 'model:' in args:
        assert_and_reply(check_superuser(ctx.event), "仅超级用户可指定模型")
        model = args.split('model:')[1].strip()
        args = args.split('model:')[0].strip()
        refresh = True
        save = False

    card = await search_single_card(ctx, args)
    await ctx.block_region(str(card['id']))

    resp = await get_card_story_summary(ctx, card, refresh, model, save)
    if isinstance(resp, Image.Image):
        return await ctx.asend_reply_msg(await get_image_cq(resp, low_quality=True, quality=85, subsampling=2))
    else:
        return await ctx.asend_fold_msg(resp)


# 查询卡牌一览
pjsk_box = SekaiCmdHandler([
    "/pjsk box",
    "/卡牌一览", "/卡面一览", "/卡一览",
])
pjsk_box.check_cdrate(cd).check_wblist(gbl)
@pjsk_box.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()
    args, show_unowned, layout = _extract_box_view_args(args)
    cards, args = await search_multi_cards(ctx, args, contain_leak=False)

    show_id = False
    if 'id' in args:
        show_id = True
        args = args.replace('id', '').strip()
        
    show_box = False
    if 'box' in args:
        show_box = True
        args = args.replace('box', '').strip()

    assert_and_reply(not (show_box and show_unowned), '缺卡不能与 box 同时使用')

    use_after_training = True
    if 'before' in args:
        use_after_training = False
        args = args.replace('before', '').strip()

    assert_and_reply(not args, f"无法解析的参数:\"{args}\"")
    assert_and_reply(cards, "没有找到符合条件的卡牌")
    
    await ctx.asend_reply_msg(await get_image_cq(
        await compose_box_image(ctx, ctx.user_id, cards, show_id, show_box, use_after_training,
                                show_unowned=show_unowned, layout=layout),
        low_quality=True, quality=85, subsampling=2,
    ))

