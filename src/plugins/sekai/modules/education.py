from ...utils import *
import hashlib
import json
from ..common import *
from ..handler import *
from ..asset import *
from ..draw import *
from .resbox import get_res_box_info, get_res_icon
from .profile import (
    get_detailed_profile,
    get_detailed_profile_card,
    get_detailed_profile_card_filter,
    get_player_avatar_info_by_detailed_profile,
    CHAR_MISSION_SHORT_NAMES,
    _draw_single_progress,
)

# ================================ CR任务全量档位兼容层 ================================ #
# /cr任务 的 overview 画面仍在 profile.py 内，但 all 视图的参数解析和详览绘图
# 原本应由 education.py 提供。
# 当前仓库在整合时只接入了 profile 侧调用，遗漏了这里的实现，导致运行时 ImportError。

CHARACTER_RANK_ALL_KEYWORDS = ("all", "全部", "全量", "总表", "表格")
CHARACTER_RANK_MISSION_TYPE_ALIASES = {
    "play_live": ["队长次数", "角色次数", "队长游玩次数", "角色游玩次数", "队长", "队长次数ex", "队长次数(ex)", "队长次数（ex）", "角色次数ex"],
    "waiting_room": ["休息室次数", "休息室", "控制室", "休息室次数ex", "休息室次数(ex)", "休息室次数（ex）"],
    "collect_costume_3d": ["服装", "衣装", "服装数量", "衣装数量"],
    "collect_stamp": ["表情", "贴纸", "贴纸数量", "表情数量"],
    "read_area_talk": ["区域对话"],
    "read_card_episode_first": ["卡面剧情前篇", "前篇", "前编"],
    "read_card_episode_second": ["卡面剧情后篇", "后篇", "后编"],
    "collect_another_vocal": ["another vocal", "anvo"],
    "area_item_level_up_character": ["单人家具升级次数", "单人家具", "单人道具"],
    "area_item_level_up_unit": ["团家具升级次数", "团家具"],
    "area_item_level_up_reality_world": ["属性道具（树&花）升级次数", "树花", "属性家具", "属性道具", "植物"],
    "collect_member": ["卡面", "图鉴", "成员"],
    "skill_level_up_rare": ["技能等级升级次数（★4&生日卡）", "4星技能", "四星技能", "四星slv", "4星slv"],
    "skill_level_up_standard": ["技能等级升级次数（★1~★3）", "低星技能", "低星slv"],
    "master_rank_up_rare": ["专精等级升级次数（★4&生日卡）", "4星专精", "四星专精", "四星突破", "4星突破", "4星mr", "四星mr"],
    "master_rank_up_standard": ["专精等级升级次数（★1~★3）", "低星专精", "低星突破", "低星mr"],
    "collect_character_archive_voice": ["台词", "语音"],
    "collect_mysekai_fixture": ["mysekai家具数量", "ms家具", "烤森家具"],
    "collect_mysekai_canvas": ["mysekai画布数量", "ms画布", "烤森画布"],
    "read_mysekai_fixture_unique_character_talk": ["mysekai对话", "ms对话", "烤森对话"],
}
for mission_type, short_name in CHAR_MISSION_SHORT_NAMES.items():
    normalized = short_name.lower().replace(" ", "").replace("（", "(").replace("）", ")")
    CHARACTER_RANK_MISSION_TYPE_ALIASES.setdefault(mission_type, []).append(normalized)
    CHARACTER_RANK_MISSION_TYPE_ALIASES[mission_type].append(mission_type.lower())


def _normalize_cr_mission_query(text: str) -> str:
    return text.strip().lower().replace(" ", "").replace("（", "(").replace("）", ")")


def extract_character_rank_all_flag(args: str) -> tuple[bool, str]:
    normalized_keywords = {_normalize_cr_mission_query(keyword) for keyword in CHARACTER_RANK_ALL_KEYWORDS}
    tokens = args.split()
    for i, token in enumerate(tokens):
        if _normalize_cr_mission_query(token) in normalized_keywords:
            return True, " ".join(tokens[:i] + tokens[i + 1:]).strip()

    normalized = _normalize_cr_mission_query(args)
    for keyword in CHARACTER_RANK_ALL_KEYWORDS:
        if _normalize_cr_mission_query(keyword) in normalized:
            return True, args.replace(keyword, "", 1).strip()
    return False, args.strip()


def extract_character_rank_mission_type(args: str) -> tuple[Optional[str], str]:
    normalized = _normalize_cr_mission_query(args)
    pairs: list[tuple[str, str]] = []
    for mission_type, aliases in CHARACTER_RANK_MISSION_TYPE_ALIASES.items():
        for alias in aliases:
            pairs.append((mission_type, alias))
    pairs.sort(key=lambda x: len(x[1]), reverse=True)
    for mission_type, alias in pairs:
        if alias in normalized:
            return mission_type, ""
    return None, args.strip()


async def compose_character_rank_mission_all_image(
    ctx: SekaiHandlerContext,
    qid: int,
    cid: int,
    mission_type: str,
) -> Image.Image:
    async def get_masterdata_with_local_fallback(name: str):
        try:
            return await ctx.md.get(name)
        except Exception as e:
            local_path = pjoin(MASTER_DB_CACHE_DIR, ctx.region, f"{name}.json")
            if os.path.exists(local_path):
                logger.warning(f"获取 MasterData [{ctx.region}.{name}] 失败，回退到本地文件: {get_exc_desc(e)}")
                return load_json(local_path)
            raise e

    profile, err_msg = await get_detailed_profile(
        ctx,
        qid,
        filter=get_detailed_profile_card_filter("userCharacterMissionV2s", "userCharacterMissionV2Statuses", "userCharacters"),
        raise_exc=True,
    )

    master_missions = await get_masterdata_with_local_fallback("characterMissionV2s")
    parameter_groups = await get_masterdata_with_local_fallback("characterMissionV2ParameterGroups")

    user_v2s = [item for item in (profile.get("userCharacterMissionV2s", []) or []) if item.get("characterId") == cid]
    user_statuses = [item for item in (profile.get("userCharacterMissionV2Statuses", []) or []) if item.get("characterId") == cid]

    chara = await ctx.md.game_characters.find_by_id(cid)
    chara_name = f"{chara.get('firstName', '')}{chara.get('givenName', '')}" if chara else (get_character_first_nickname(cid) or str(cid))

    def build_section(target_mission_type: str) -> dict:
        mission = find_by_predicate(
            [m for m in master_missions if int(m.get("characterId", 0)) == cid],
            lambda x: x.get("characterMissionType") == target_mission_type,
        )
        assert_and_reply(mission is not None, f"找不到该角色的任务类型: {target_mission_type}")

        pgid = int(mission["parameterGroupId"])
        group_rows = sorted(
            [item for item in parameter_groups if int(item.get("id", 0)) == pgid],
            key=lambda x: int(x["seq"]),
        )
        assert_and_reply(group_rows, f"找不到任务参数组: {pgid}")

        pg_seq_requirements = [(int(item["seq"]), int(item["requirement"])) for item in group_rows]
        pg_seq_req_exp = [(int(item["seq"]), int(item["requirement"]), int(item.get("exp", 0))) for item in group_rows]

        def get_ex_round_requirement(round_no: int) -> int:
            req = 0
            for seq, requirement in pg_seq_requirements:
                if seq > round_no:
                    break
                req = requirement
            return req

        def get_ex_round_exp(round_no: int) -> int:
            exp = 0
            for seq, _, seq_exp in pg_seq_req_exp:
                if seq > round_no:
                    break
                exp = seq_exp
            return exp

        def calc_ex_round_and_progress(total: int) -> tuple[int, int, int]:
            total = max(0, int(total))
            round_no = 1
            while True:
                req = get_ex_round_requirement(round_no)
                if req <= 0 or total < req:
                    return round_no, total, req
                total -= req
                round_no += 1

        def calc_ex_exp_limit_30_rounds() -> int:
            return sum(get_ex_round_requirement(i) for i in range(1, 31))

        progress_raw = 0
        for item in user_v2s:
            if item.get("characterMissionType") == target_mission_type and item.get("progress") is not None:
                progress_raw = max(progress_raw, int(item["progress"]))

        is_ex = target_mission_type.endswith("_ex")
        current_total = progress_raw
        if is_ex:
            completed_seq_list: list[int] = []
            for item in user_statuses:
                if int(item.get("parameterGroupId", 0)) != pgid:
                    continue
                if item.get("seq") is None:
                    continue
                completed_seq_list.append(int(item["seq"]))
            received_seq = max(completed_seq_list) if completed_seq_list else 0
            cleared_total = sum(get_ex_round_requirement(i) for i in range(1, received_seq + 1))
            if progress_raw < cleared_total:
                current_total = cleared_total + progress_raw
            elif progress_raw == 0:
                current_total = cleared_total

        reached_seq = 0
        current_round_no = None
        current_round_progress = None
        current_round_need = None
        next_need = None
        next_exp = None
        acc_req = 0
        acc_exp = 0
        display_rows = []
        if is_ex:
            current_round_no, current_round_progress, current_round_need = calc_ex_round_and_progress(current_total)
            reached_seq = current_round_no
            max_round = max(
                current_round_no,
                max((int(item.get("seq", 0)) for item in user_statuses if int(item.get("parameterGroupId", 0)) == pgid), default=0),
                max((int(item["seq"]) for item in group_rows), default=0),
            )
            for round_no in range(1, max_round + 1):
                req = get_ex_round_requirement(round_no)
                exp = get_ex_round_exp(round_no)
                acc_req += req
                acc_exp += exp
                display_rows.append({
                    "seq": round_no,
                    "requirement": req,
                    "acc_requirement": acc_req,
                    "exp": exp,
                    "acc_exp": acc_exp,
                })
            if current_round_need and current_round_need > 0 and current_round_progress is not None:
                next_need = current_total + max(current_round_need - current_round_progress, 0)
                next_exp = get_ex_round_exp(current_round_no)
        else:
            for row in group_rows:
                seq = int(row["seq"])
                req = int(row["requirement"])
                exp = int(row.get("exp", 0))
                acc_req = req
                acc_exp += exp
                if current_total >= req:
                    reached_seq = seq
                elif next_need is None:
                    next_need = req
                    next_exp = exp
                display_rows.append({
                    "seq": seq,
                    "requirement": req,
                    "acc_requirement": req,
                    "exp": exp,
                    "acc_exp": acc_exp,
                })

        return {
            "mission_type": target_mission_type,
            "title": CHAR_MISSION_SHORT_NAMES.get(target_mission_type, target_mission_type),
            "is_ex": is_ex,
            "current_total": current_total,
            "reached_seq": reached_seq,
            "current_round_no": current_round_no,
            "current_round_progress": current_round_progress,
            "current_round_need": current_round_need,
            "upper": calc_ex_exp_limit_30_rounds() if is_ex else (max((int(row["requirement"]) for row in group_rows), default=0)),
            "ratio": min(current_total / max(calc_ex_exp_limit_30_rounds(), 1), 1.0) if is_ex else (
                min(current_total / max((max((int(row["requirement"]) for row in group_rows), default=1)), 1), 1.0)
            ),
            "next_need": next_need,
            "next_exp": next_exp,
            "display_rows": display_rows,
        }

    section_types = [mission_type]
    if mission_type == "play_live":
        section_types = ["play_live", "play_live_ex"]
    elif mission_type == "waiting_room":
        section_types = ["waiting_room", "waiting_room_ex"]
    sections = [build_section(mt) for mt in section_types]

    title_style = TextStyle(font=DEFAULT_BOLD_FONT, size=26, color=BLACK)
    style1 = TextStyle(font=DEFAULT_BOLD_FONT, size=20, color=BLACK)
    style2 = TextStyle(font=DEFAULT_FONT, size=20, color=(50, 50, 50))
    style3 = TextStyle(font=DEFAULT_BOLD_FONT, size=20, color=(200, 50, 50))
    sub_header_style = TextStyle(font=DEFAULT_BOLD_FONT, size=22, color=(35, 35, 35, 255))

    gh, vsep, hsep = 40, 6, 6
    CHUNK_SIZE = 40
    gw_seq, gw_req, gw_acc_req, gw_exp, gw_acc_exp = 84, 96, 128, 72, 116

    def draw_section_table(section: dict, target_col_count: int | None = None):
        def bg_fn(i: int, w: Widget):
            row_seq = w.userdata.get("row_seq")
            if row_seq == section["reached_seq"] and section["reached_seq"] > 0:
                return FillBg((255, 244, 196, 210))
            return FillBg((255, 255, 255, 200)) if i % 2 == 0 else FillBg((255, 255, 255, 100))

        rows = section["display_rows"]
        if target_col_count and target_col_count > 1:
            chunk_size = max(1, math.ceil(len(rows) / target_col_count))
        else:
            chunk_size = CHUNK_SIZE
        chunks = [rows[i:i + chunk_size] for i in range(0, len(rows), chunk_size)] or [[]]
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(8).set_padding(8).set_bg(roundrect_bg(fill=(255, 255, 255, 120))):
            TextBox("EX任务" if section["is_ex"] else "普通任务", sub_header_style)
            with HSplit().set_content_align('lb').set_item_align('lb').set_sep(8):
                TextBox("当前进度:", style1)
                TextBox(str(section["current_total"]), style3)
                if section["is_ex"] and section["current_round_no"] is not None:
                    TextBox(f"当前回目 EX {section['current_round_no']}", style2)
                elif section["reached_seq"] > 0:
                    TextBox(f"已达档位 #{section['reached_seq']}", style2)

            _draw_single_progress(
                "",
                section["current_total"],
                section["upper"],
                section["ratio"],
                bar_width=560,
                bar_color=(255, 145, 84, 255) if section["is_ex"] else (84, 170, 255, 255),
                title_align='l',
                title_badge=None,
                next_need=section.get("next_need"),
                next_exp=section.get("next_exp"),
            )

            with HSplit().set_content_align('lt').set_item_align('lt').set_sep(12):
                for chunk in chunks:
                    with HSplit().set_content_align('lt').set_item_align('lt').set_sep(hsep):
                        with VSplit().set_content_align('c').set_item_align('c').set_sep(vsep).set_item_bg(bg_fn):
                            TextBox("档位", style1).set_size((gw_seq, gh)).set_content_align('c')
                            for row in chunk:
                                w = TextBox(f"#{row['seq']}", style2).set_size((gw_seq, gh)).set_content_align('c')
                                w.userdata["row_seq"] = row["seq"]

                        with VSplit().set_content_align('c').set_item_align('c').set_sep(vsep).set_item_bg(bg_fn):
                            TextBox("需求", style1).set_size((gw_req, gh)).set_content_align('c')
                            for row in chunk:
                                w = TextBox(str(row["requirement"]), style2).set_size((gw_req, gh)).set_content_align('c')
                                w.userdata["row_seq"] = row["seq"]

                        with VSplit().set_content_align('c').set_item_align('c').set_sep(vsep).set_item_bg(bg_fn):
                            TextBox("累计需求", style1).set_size((gw_acc_req, gh)).set_content_align('c')
                            for row in chunk:
                                w = TextBox(str(row["acc_requirement"]), style2).set_size((gw_acc_req, gh)).set_content_align('c')
                                w.userdata["row_seq"] = row["seq"]

                        with VSplit().set_content_align('c').set_item_align('c').set_sep(vsep).set_item_bg(bg_fn):
                            TextBox("EXP", style1).set_size((gw_exp, gh)).set_content_align('c')
                            for row in chunk:
                                w = TextBox(str(row["exp"]), style2).set_size((gw_exp, gh)).set_content_align('c')
                                w.userdata["row_seq"] = row["seq"]

                        with VSplit().set_content_align('c').set_item_align('c').set_sep(vsep).set_item_bg(bg_fn):
                            TextBox("累计EXP", style1).set_size((gw_acc_exp, gh)).set_content_align('c')
                            for row in chunk:
                                w = TextBox(str(row["acc_exp"]), style2).set_size((gw_acc_exp, gh)).set_content_align('c')
                                w.userdata["row_seq"] = row["seq"]

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(8).set_item_bg(roundrect_bg()):
            await get_detailed_profile_card(ctx, profile, err_msg)

            with VSplit().set_content_align('lt').set_item_align('lt').set_sep(8).set_padding(8):
                with HSplit().set_content_align('lb').set_item_align('c').set_sep(8):
                    ImageBox(get_chara_icon_by_chara_id(cid), size=(48, 48))
                    title = sections[0]["title"]
                    if len(sections) == 2:
                        title = CHAR_MISSION_SHORT_NAMES.get(mission_type, mission_type)
                    TextBox(f"{chara_name} {title} 任务详览", title_style)
                TextBox("普通任务高亮栏为已达成的最近档位，EX任务高亮栏为当前进行中的档位", style2)

            normal_section = find_by_predicate(sections, lambda x: not x["is_ex"])
            normal_col_count = None
            if normal_section:
                normal_col_count = max(1, math.ceil(len(normal_section["display_rows"]) / CHUNK_SIZE))

            for section in sections:
                section_col_count = None
                if section["is_ex"] and normal_col_count:
                    section_col_count = normal_col_count
                draw_section_table(section, section_col_count)

    add_watermark(canvas)
    return await canvas.get_img()


@dataclass
class AreaItemFilter:
    unit: str = None        # 某个团的世界里面的所有道具
    cid: int = None         # 某个角色的所有道具
    attr: str = None        # 某个属性的所有道具
    tree: bool = None       # 所有树
    flower: bool = None     # 所有花

FLOWER_AREA_ID = 13
TREE_AREA_ID = 11
UNIT_SEKAI_AREA_IDS = {
    "light_sound": 5,
    "idol": 7,
    "street": 8,
    "theme_park": 9,
    "school_refusal": 10,
}


# ======================= 处理逻辑 ======================= #

def get_education_progress_color(progress: float) -> tuple:
    """按当前奖励或普通任务上限的完成比例返回进度条颜色。"""
    if progress >= 1:
        return (100, 255, 100, 255)
    if progress > 0.8:
        return (255, 255, 100, 255)
    if progress > 0.6:
        return (255, 200, 100, 255)
    if progress > 0.4:
        return (255, 150, 100, 255)
    if progress > 0.2:
        return (255, 100, 100, 255)
    return (255, 50, 50, 255)


async def get_user_challenge_live_info(ctx: SekaiHandlerContext, profile: dict) -> Dict[int, Tuple[int, int, int, int]]:
    """统计各角色挑战 Live 的最高阶段、最高分及未领取的水晶与心愿结晶数量。"""
    challenge_info = {}
    challenge_results = profile['userChallengeLiveSoloResults']
    challenge_stages = profile['userChallengeLiveSoloStages']
    challenge_rewards = profile['userChallengeLiveSoloHighScoreRewards']
    all_rewards, rboxes_map = await asyncio.gather(
        ctx.md.challenge_live_high_score_rewards.get(),
        ctx.md.resource_boxes.get(),
    )
    challenge_rboxes = rboxes_map.get('challenge_live_high_score', {})
    rewards_by_cid: Dict[int, List[dict]] = {}
    for reward in all_rewards:
        rewards_by_cid.setdefault(reward['characterId'], []).append(reward)

    for cid in range(1, 27):
        stages = find_by(challenge_stages, 'characterId', cid, mode='all')
        rank = max([stage['rank'] for stage in stages]) if stages else 0
        result = find_by(challenge_results, 'characterId', cid)
        score = result['highScore'] if result else 0
        remain_jewel, remain_fragment = 0, 0
        completed_reward_ids = {
            item['challengeLiveHighScoreRewardId']
            for item in find_by(challenge_rewards, 'characterId', cid, mode='all')
        }
        for reward in rewards_by_cid.get(cid, ()):
            if reward['id'] in completed_reward_ids:
                continue
            box = challenge_rboxes.get(int(reward['resourceBoxId']))
            if not box or box.get('resourceBoxType') != 'expand':
                continue
            for detail in box.get('details', ()):
                res_type = detail.get('resourceType')
                qty = detail.get('resourceQuantity', 0)
                if res_type == 'jewel':
                    remain_jewel += qty
                elif res_type == 'material' and detail.get('resourceId') == 15:
                    remain_fragment += qty
        challenge_info[cid] = (rank, score, remain_jewel, remain_fragment)
    return challenge_info

# 合成挑战live详情图片
async def compose_challenge_live_detail_image(ctx: SekaiHandlerContext, qid: int) -> Image.Image:
    profile, err_msg = await get_detailed_profile(
        ctx, qid, 
        filter=get_detailed_profile_card_filter('userChallengeLiveSoloResults','userChallengeLiveSoloStages','userChallengeLiveSoloHighScoreRewards'), 
        raise_exc=True)
    
    challenge_info = await get_user_challenge_live_info(ctx, profile)

    header_h, row_h = 56, 48
    header_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(25, 25, 25, 255))
    text_style = TextStyle(font=DEFAULT_FONT, size=20, color=(50, 50, 50, 255))
    w1, w2, w3, w4, w5, w6 = 80, 80, 150, 300, 80, 80

    max_score = max([item['highScore'] for item in await ctx.md.challenge_live_high_score_rewards.get()])

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16):
            await get_detailed_profile_card(ctx, profile, err_msg)
            with VSplit().set_content_align('c').set_item_align('c').set_sep(8).set_padding(16).set_bg(roundrect_bg()):
                # 标题
                with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_h(header_h).set_padding(4).set_bg(roundrect_bg()):
                    TextBox("角色", header_style).set_w(w1).set_content_align('c')
                    TextBox("等级", header_style).set_w(w2).set_content_align('c')
                    TextBox("分数", header_style).set_w(w3).set_content_align('c')
                    TextBox(f"进度(上限{max_score//10000}w)", header_style).set_w(w4).set_content_align('c')
                    with Frame().set_w(w5).set_content_align('c'):
                        ImageBox(ctx.static_imgs.get("jewel.png"), size=(None, 40))
                    with Frame().set_w(w6).set_content_align('c'):
                        ImageBox(ctx.static_imgs.get("shard.png"), size=(None, 40))

                # 项目
                for cid in range(1, 27):
                    bg_color = (255, 255, 255, 150) if cid % 2 == 0 else (255, 255, 255, 100)
                    rank = str(challenge_info[cid][0]) if challenge_info[cid][0] else "-"
                    score = str(challenge_info[cid][1]) if challenge_info[cid][1] else "-"
                    jewel = str(challenge_info[cid][2])
                    fragment = str(challenge_info[cid][3])
                    with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_h(row_h).set_padding(4).set_bg(roundrect_bg(fill=bg_color)):
                        with Frame().set_w(w1).set_content_align('c'):
                            ImageBox(get_chara_icon_by_chara_id(cid), size=(None, 40))
                        TextBox(rank, text_style).set_w(w2).set_content_align('c')
                        TextBox(score, text_style.replace(font=DEFAULT_BOLD_FONT)).set_w(w3).set_content_align('c')

                        with Frame().set_w(w4).set_content_align('lt'):
                            x = challenge_info[cid][1]
                            progress = max(min(x / max_score, 1), 0)
                            total_w, total_h, border = w4, 14, 2
                            progress_w = int((total_w - border * 2) * progress)
                            progress_h = total_h - border * 2
                            # 奖励最高分档已由本区服奖励表确定，扩档后完成色自动跟随。
                            color = get_education_progress_color(progress)
                            if progress > 0:
                                Spacer(w=total_w, h=total_h).set_bg(RoundRectBg(fill=(100, 100, 100, 255), radius=total_h//2))
                                Spacer(w=progress_w, h=progress_h).set_bg(RoundRectBg(fill=color, radius=(total_h-border)//2)).set_offset((border, border))

                                def draw_line(line_x: int):
                                    p = line_x / max_score
                                    if p <= 0 or p >= 1: return
                                    lx = int((total_w - border * 2) * p)
                                    color = (100, 100, 100, 255) if line_x < x else (150, 150, 150, 255)
                                    Spacer(w=1, h=total_h//2-1).set_bg(FillBg(color)).set_offset((border + lx - 1, total_h//2))
                                for line_x in range(0, max_score, 50_0000):
                                    draw_line(line_x)
                            else:
                                Spacer(w=total_w, h=total_h).set_bg(RoundRectBg(fill=(100, 100, 100, 100), radius=total_h//2))

                        TextBox(jewel, text_style).set_w(w5).set_content_align('c')
                        TextBox(fragment, text_style).set_w(w6).set_content_align('c')

    add_watermark(canvas)
    return await canvas.get_img()

# 获取玩家加成信息
async def get_user_power_bonus(ctx: SekaiHandlerContext, profile: dict) -> dict:
    # ================================ 全部区域道具效果 ================================ #
    area_items = collect_user_area_item_effects(profile['userAreas'], await ctx.md.area_item_levels.get())
    multi_unit_bonus = 0.0
    global_area_bonus = 0.0

    # 角色加成 = 区域道具 + 角色等级 + 烤森家具
    chara_bonus = { i : {
        'area_item': 0,
        'rank': 0,
        'fixture': 0,
    } for i in range(1, 27) }
    for item in area_items:
        target, value = get_area_item_target(item)
        if target == 'chara':
            chara_bonus[value]['area_item'] += item['power1BonusRate']
        elif target == 'all':
            # 全角色效果在图中单列，避免把它显示成每个角色的专属道具加成。
            global_area_bonus += item['power1BonusRate']
        elif target == 'multi_unit':
            multi_unit_bonus += item['power1BonusRate']
    for chara in profile['userCharacters']:
        rank = find_by(await ctx.md.character_ranks.find_by('characterId', chara['characterId'], mode='all'), 'characterRank', chara['characterRank'])
        chara_bonus[chara['characterId']]['rank'] += rank['power1BonusRate']
    for fb in profile.get('userMysekaiFixtureGameCharacterPerformanceBonuses', []):
        chara_bonus[fb['gameCharacterId']]['fixture'] += fb['totalBonusRate'] * 0.1
    
    # ================================ 组合与大门加成 ================================ #
    unit_bonus = { unit : {
        'area_item': 0,
        'gate': 0,
    } for unit in UNITS }
    for item in area_items:
        target, value = get_area_item_target(item)
        if target == 'unit' and value in unit_bonus:
            unit_bonus[value]['area_item'] += item['power1BonusRate']
    if profile.get('userMysekaiGates'):
        gate_specs = build_mysekai_gate_specs(
            await ctx.md.mysekai_gates.get(), await ctx.md.mysekai_gate_levels.get(),
        )
        for unit, rate in get_mysekai_gate_bonus_rates(profile['userMysekaiGates'], gate_specs).items():
            unit_bonus[unit]['gate'] = rate

    # 属性加成 = 区域道具
    attr_bouns = { attr : {
        'area_item': 0,
    } for attr in CARD_ATTRS }
    for item in area_items:
        target, value = get_area_item_target(item)
        if target == 'attr':
            attr_bouns[value]['area_item'] += item['power1BonusRate']

    for _, bonus in chara_bonus.items():
        bonus['total'] = sum(bonus.values())
    for _, bonus in unit_bonus.items():
        bonus['total'] = sum(bonus.values())
    for _, bonus in attr_bouns.items():
        bonus['total'] = sum(bonus.values())
    
    return {
        "chara": chara_bonus,
        "unit": unit_bonus,
        "attr": attr_bouns,
        "multi_unit_bonus": multi_unit_bonus,
        "global_area_bonus": global_area_bonus,
    }

# ================================ 加成信息的当前区服上限 ================================ #
async def get_power_bonus_display_limits(ctx: SekaiHandlerContext, profile: dict) -> dict:
    """按本区服MasterData计算图面强调上限，不改写玩家数据或组卡计算规则。"""
    # ================================ 区域道具与角色等级上限 ================================ #
    max_levels = {}
    for row in await ctx.md.area_item_levels.get():
        item_id = row['areaItemId']
        max_levels[item_id] = max(max_levels.get(item_id, 0), row['level'])
    max_ranks = {}
    for row in await ctx.md.character_ranks.get():
        cid = row['characterId']
        if cid not in max_ranks or row['power1BonusRate'] > max_ranks[cid]['power1BonusRate']:
            max_ranks[cid] = row
    max_profile = {
        'userAreas': [{'areaItems': [{'areaItemId': item_id, 'level': level} for item_id, level in max_levels.items()]}],
        'userCharacters': list(max_ranks.values()),
    }
    # ================================ 可选MySekai加成上限 ================================ #
    # 尚未开放MySekai或未提供该部分抓包的区服，不为文字染色额外要求这些表。
    if profile.get('userMysekaiGates'):
        gate_specs = build_mysekai_gate_specs(
            await ctx.md.mysekai_gates.get(), await ctx.md.mysekai_gate_levels.get(),
        )
        max_profile['userMysekaiGates'] = [
            {'mysekaiGateId': gate_id, 'mysekaiGateLevel': gate['max_level']}
            for gate_id, gate in gate_specs.items() if gate['max_level']
        ]
    if profile.get('userMysekaiFixtureGameCharacterPerformanceBonuses'):
        limit = (await ctx.md.get('mysekaiFixtureGameCharacterPerformanceBonusLimit'))['bonusRateLimit']
        max_profile['userMysekaiFixtureGameCharacterPerformanceBonuses'] = [
            {'gameCharacterId': cid, 'totalBonusRate': limit} for cid in range(1, 27)
        ]
    return await get_user_power_bonus(ctx, max_profile)


# 合成加成详情图片
async def compose_power_bonus_detail_image(ctx: SekaiHandlerContext, qid: int) -> Image.Image:
    profile, err_msg = await get_detailed_profile(
        ctx, 
        qid, 
        filter=get_detailed_profile_card_filter('userAreas','userCharacters','userMysekaiFixtureGameCharacterPerformanceBonuses','userMysekaiGates'), 
        raise_exc=True)
 
    bonus = await get_user_power_bonus(ctx, profile)
    chara_bonus = bonus['chara']
    unit_bonus = bonus['unit']
    attr_bonus = bonus['attr']
    limits = await get_power_bonus_display_limits(ctx, profile)

    header_h, row_h = 56, 48
    header_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(25, 25, 25, 255))
    text_style = TextStyle(font=DEFAULT_FONT, size=16, color=(100, 100, 100, 255))

    # ================================ 已满分项强调与大树图标 ================================ #
    def completed_style(style, value, maximum):
        # 百分比存在浮点累加误差；上限为零的未开放分项不标记为已满。
        return style.replace(color=(50, 150, 50)) if maximum > 0 and value >= maximum - 0.0001 else style

    def draw_bonus_parts(values, maxima, category):
        """分项仍放在原来一行，只对已满的名称染色、数值加粗染色。"""
        parts = [('角色道具', 'area_item'), ('角色等级', 'rank'), ('烤森玩偶', 'fixture')] if category == 'chara' else [('团体道具', 'area_item'), ('烤森门', 'gate')]
        with HSplit().set_sep(0).set_content_align('l').set_item_align('l'):
            for index, (label, key) in enumerate(parts):
                if index:
                    TextBox(' + ', text_style)
                full = maxima[key] > 0 and values[key] >= maxima[key] - 0.0001
                style = completed_style(text_style, values[key], maxima[key])
                TextBox(label, style)
                TextBox(f'{values[key]:.1f}%', style.replace(font=DEFAULT_BOLD_FONT if full else DEFAULT_FONT))

    tree_icon, tree_name = None, None
    if bonus['global_area_bonus'] or bonus['multi_unit_bonus']:
        tree_id = next((row['areaItemId'] for row in await ctx.md.area_item_levels.get() if get_area_item_target(row)[0] == 'multi_unit'), None)
        tree = await ctx.md.area_items.find_by_id(tree_id) if tree_id is not None else None
        tree_name = tree['name'] if tree else '想いの大樹'
        tree_icon = await get_area_item_icon(ctx, tree['assetbundleName']) if tree else UNKNOWN_IMG
        if tree_icon.mode == 'RGBA' and tree_icon.getbbox():
            tree_icon = tree_icon.crop(tree_icon.getbbox())

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16):
            await get_detailed_profile_card(ctx, profile, err_msg)
            with VSplit().set_content_align('lt').set_item_align('lt').set_sep(8).set_item_bg(roundrect_bg()).set_bg(roundrect_bg()).set_padding(16):
                # 角色加成
                cid_parts = [range(1, 5), range(5, 9), range(9, 13), range(13, 17), range(17, 21), range(21, 27)]
                for cids in cid_parts:
                    with Grid(col_count=2).set_content_align('l').set_item_align('l').set_sep(20, 4).set_padding(16):
                        for cid in cids:
                            with Frame().set_w(569).set_content_align('l'):
                                with HSplit().set_content_align('l').set_item_align('l').set_sep(4):
                                    ImageBox(get_chara_icon_by_chara_id(cid), size=(None, 40))
                                    TextBox(f"{chara_bonus[cid]['total']:.1f}%", header_style).set_w(100).set_content_align('r').set_overflow('clip')
                                    draw_bonus_parts(chara_bonus[cid], limits['chara'][cid], 'chara')
                        
                # 组合加成
                with Grid(col_count=3).set_content_align('l').set_item_align('l').set_sep(20, 4).set_padding(16):
                    for unit in UNITS:
                        with HSplit().set_content_align('l').set_item_align('l').set_sep(4):
                            ImageBox(get_unit_icon(unit), size=(None, 40))
                            TextBox(f"{unit_bonus[unit]['total']:.1f}%", header_style).set_w(100).set_content_align('r').set_overflow('clip')
                            draw_bonus_parts(unit_bonus[unit], limits['unit'][unit], 'unit')

                # 属性加成
                with Grid(col_count=5).set_content_align('l').set_item_align('l').set_sep(20, 4).set_padding(16):
                    for attr in CARD_ATTRS:
                        with HSplit().set_content_align('l').set_item_align('l').set_sep(4):
                            ImageBox(get_attr_icon(attr), size=(None, 40))
                            TextBox(f"{attr_bonus[attr]['total']:.1f}%", completed_style(header_style, attr_bonus[attr]['total'], limits['attr'][attr]['total'])).set_w(100).set_content_align('r').set_overflow('clip')

                # 条件加成不能并入所有角色的固定合计，实际取舍交给原生内核按队伍计算。
                if tree_icon is not None:
                    with HSplit().set_padding(16).set_sep(28).set_item_align('c').set_content_align('l'):
                        ImageBox(tree_icon, size=(48, 48), image_size_mode='fit')
                        TextBox(tree_name, header_style)
                        tree_style = TextStyle(font=DEFAULT_BOLD_FONT, size=22, color=(70, 70, 70))
                        TextBox(f"全角色加成 +{bonus['global_area_bonus']:.1f}%", completed_style(tree_style, bonus['global_area_bonus'], limits['global_area_bonus']))
                        TextBox(f"混团额外 +{bonus['multi_unit_bonus']:.1f}%", completed_style(tree_style, bonus['multi_unit_bonus'], limits['multi_unit_bonus']))

    add_watermark(canvas)
    return await canvas.get_img()

# ================================ 区域道具图标路径兼容 ================================ #
async def get_area_item_icon(ctx: SekaiHandlerContext, asset_name: str) -> Image.Image:
    """优先复用本地图标，兼容官方缩略图和旧版独立资源包的图片路径。"""
    paths = [
        f"thumbnail/areaitem/{asset_name}.png",
        f"areaitem/{asset_name}/{asset_name}.png",
    ]
    # 新树仅提供thumbnail资源；旧道具已有独立包缓存时也不必额外联网取图。
    local_paths = [path for path in paths if ctx.rip.get_local_asset_cache_path(path)]
    for path in local_paths + [path for path in paths if path not in local_paths]:
        icon = await ctx.rip.img(path, default=None)
        if icon is not None:
            return icon
    return UNKNOWN_IMG


@resource_prepare_scope()
async def compose_area_item_upgrade_materials_image(ctx: SekaiHandlerContext, qid: int, filter: AreaItemFilter) -> Image.Image:
    """绘制筛选道具的升级需求，qid 为空时展示从零开始的累计材料。"""
    profile = None
    if qid:
        profile, pmsg = await get_detailed_profile(
            ctx, 
            qid, 
            filter=get_detailed_profile_card_filter('userMaterials','userGamedata','userAreas',),
            raise_exc=True, 
            ignore_hide=True)
        
    COIN_ID = -1
    user_materials: dict[int, int] = {}
    user_area_item_lvs: dict[int, int] = {}
    
    if profile:
        # 获取玩家材料（金币当作id=-1的材料）
        assert_and_reply('userMaterials' in profile, "你的Suite数据来源没有提供userMaterials数据（可能需要重传）")
        user_materials = {}
        user_materials[COIN_ID] = profile['userGamedata'].get('coin', 0)
        for item in profile.get('userMaterials', []):
            user_materials[item['materialId']] = item['quantity']
        # 获取玩家区域道具等级
        user_area_item_lvs = {}
        for area in profile.get('userAreas', []):
            for area_item in area.get('areaItems', []):
                user_area_item_lvs[area_item['areaItemId']] = area_item['level']

    # 筛选vs额外判断
    filter_piapro = False
    if filter.unit == 'piapro':
        filter.unit = None
        filter_piapro = True

    # 获取区域道具信息，同时筛选需要展示的区域道具id
    item_ids: set[int] = set()
    area_item_icons: dict[int, Image.Image] = {}
    area_item_target_icons: dict[int, Image.Image] = {}
    area_item_level_bonuses: dict[int, dict[int, float]] = {}
    area_item_multi_bonuses: dict[int, dict[int, float]] = {}
    area_item_target_labels: dict[int, str] = {}
    area_item_max_levels: dict[int, int] = {}
    for item in await ctx.md.area_items.get():
        item_id, area_id, asset_name = item['id'], item['areaId'], item['assetbundleName']

        is_vs_item = False

        for item_lv in await ctx.md.area_item_levels.find_by('areaItemId', item_id, mode='all'):
            target, value = get_area_item_target(item_lv)
            bonuses = area_item_multi_bonuses if target == 'multi_unit' else area_item_level_bonuses
            level_bonuses = bonuses.setdefault(item_id, {})
            level_bonuses[item_lv['level']] = level_bonuses.get(item_lv['level'], 0) + item_lv['power1BonusRate']
            area_item_max_levels[item_id] = max(area_item_max_levels.get(item_id, 0), item_lv['level'])

            if item_id not in area_item_target_icons:
                if target == 'unit':
                    area_item_target_icons[item_id] = get_unit_icon(value)
                    if value == 'piapro':
                        if filter_piapro:
                            item_ids.add(item_id)
                        is_vs_item = True
                elif target == 'chara':
                    area_item_target_icons[item_id] = get_chara_icon_by_chara_id(value)
                    if filter.cid and value == filter.cid:
                        item_ids.add(item_id)
                    if value in UNIT_CID_MAP['piapro']:
                        is_vs_item = True
                elif target == 'attr':
                    area_item_target_icons[item_id] = get_attr_icon(value)
                    if filter.attr and value == filter.attr:
                        item_ids.add(item_id)
                elif target == 'all':
                    area_item_target_labels[item_id] = '全角色'

        if filter.flower and area_id == FLOWER_AREA_ID:
            item_ids.add(item_id)
        # 新树位于独立世界，不能只按旧学校区域筛选；通过多组合效果识别。
        if filter.tree and (area_id == TREE_AREA_ID or item_id in area_item_multi_bonuses):
            item_ids.add(item_id)
        if filter.unit and area_id == UNIT_SEKAI_AREA_IDS[filter.unit] and not is_vs_item:
            item_ids.add(item_id)

    item_ids = sorted(item_ids)
    # 未选中的道具不下载图标，防止一次普通查询也触发新道具素材请求。
    icon_requests = {
        item['assetbundleName']: lambda name=item['assetbundleName']: get_area_item_icon(ctx, name)
        for item in await ctx.md.area_items.get() if item['id'] in item_ids
    }

    # 统计展示的最低等级
    user_area_item_lower_lv = None
    for item_id in item_ids:
        lv = user_area_item_lvs.get(item_id, 0)
        if user_area_item_lower_lv is None or lv < user_area_item_lower_lv:
            user_area_item_lower_lv = lv
    if user_area_item_lower_lv is None:
        user_area_item_lower_lv = 0

    # 获取区域道具等级对应的shopItem的resboxId ids[item_id][level] = resbox_id
    area_item_lv_shop_item_resbox_ids: dict[int, dict[int, int]] = {}
    for box_id, box in (await ctx.md.resource_boxes.get())['shop_item'].items():
        if details := box.get('details'):
            detail = details[0]
            res_type = detail.get('resourceType')
            res_id = detail.get('resourceId')
            res_lv = detail.get('resourceLevel')
            if res_type == 'area_item' and res_id in item_ids:
                area_item_lv_shop_item_resbox_ids.setdefault(res_id, {})[res_lv] = box_id
                
    # 获取区域道具升级材料列表 m[item_id][level][material_id] = quantity
    area_item_lv_materials: dict[int, dict[int, dict[int, int]]] = {}
    for item_id in item_ids:
        for lv, resbox_id in area_item_lv_shop_item_resbox_ids.get(item_id, {}).items():
            # 兼容上游 masterdata 先更新了 areaItemLevels / resourceBoxes，
            # 但 shopItems 还没补齐的情况；缺失时先跳过该等级，避免 /区域道具 整体崩溃。
            # 等资源补齐后记得改回去：
            # 1. 删除下面这个 if not shop_item: continue 的临时兜底
            # 2. 将下一行恢复成直接遍历
            #    for cost in (await ctx.md.shop_items.find_by('resourceBoxId', resbox_id)).get('costs', [])
            if not (shop_item := await ctx.md.shop_items.find_by('resourceBoxId', resbox_id)):
                continue
            for cost in shop_item.get('costs', []):
                cost = cost['cost']
                res_id = cost['resourceId']
                if cost['resourceType'] == 'coin':
                    res_id = COIN_ID
                quantity = cost['quantity']
                area_item_lv_materials.setdefault(item_id, {}).setdefault(lv, {})[res_id] = quantity

    # 计算从玩家当前等级到目标等级所需材料（没有提供profile则从0累计）
    area_item_lv_sum_materials: dict[int, dict[int, dict[int, dict]]] = {}
    for item_id, lv_materials in area_item_lv_materials.items():
        user_lv = user_area_item_lvs.get(item_id, 0)
        sum_materials: dict[int, int] = {}
        # 枚举等级和材料
        for lv in range(user_lv + 1, area_item_max_levels[item_id] + 1):
            # 上面的 shopItems 兜底会让缺失等级不生成材料表，这里同步跳过，避免缺键再次报错。
            if not (materials := lv_materials.get(lv)):
                continue
            for mid, quantity in materials.items():
                sum_materials[mid] = sum_materials.get(mid, 0) + quantity
                area_item_lv_sum_materials.setdefault(item_id, {}).setdefault(lv, {})[mid] = sum_materials[mid]

    material_ids = {mid for item_id, levels in area_item_lv_sum_materials.items()
                    for level, materials in levels.items() for mid in materials}
    requests = {('item', name): factory for name, factory in icon_requests.items()}
    requests.update({('material', mid): lambda mid=mid: get_res_icon(
        ctx, 'coin' if mid == COIN_ID else 'material', mid) for mid in material_ids})
    prepared = await prepare_assets(requests)
    area_item_icons = {item['id']: prepared['item', item['assetbundleName']]
                       for item in await ctx.md.area_items.get() if item['id'] in item_ids}

    def get_quant_text(q: int) -> str:
        if q >= 10000000:
            return f"{q//10000000}kw"
        elif q >= 10000:
            x, y = q//10000, (q%10000)//1000
            if x < 10 and y > 0:
                return f"{x}w{y}"
            return f"{x}w"
        elif q >= 1000:
            x, y = q//1000, (q%1000)//100
            if x < 10 and y > 0:
                return f"{x}k{y}"
            return f"{x}k"
        else:
            return str(q)
    
    # 绘图
    gray_color, red_color, green_color = (50, 50, 50), (200, 0, 0), (0, 200, 0)
    ok_color = green_color if profile else gray_color
    no_color = red_color if profile else gray_color
    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16):
            if profile:
                await get_detailed_profile_card(ctx, profile, pmsg)

            with HSplit().set_content_align('lt').set_item_align('lt').set_sep(16).set_bg(roundrect_bg()).set_padding(8):
                for item_id, lv_materials in area_item_lv_materials.items():
                    lv_sum_materials = area_item_lv_sum_materials.get(item_id, {})
                    current_lv = user_area_item_lvs.get(item_id, 0)
                    # 每个道具的列
                    with VSplit().set_content_align('l').set_item_align('l').set_sep(8).set_item_bg(roundrect_bg()).set_padding(8):
                        # 列头
                        with HSplit().set_content_align('c').set_item_align('c').set_omit_parent_bg(True):
                            if item_id in area_item_target_labels:
                                TextBox(area_item_target_labels[item_id], TextStyle(font=DEFAULT_BOLD_FONT, size=20, color=gray_color))
                            else:
                                ImageBox(area_item_target_icons.get(item_id, UNKNOWN_IMG), size=(None, 64))
                            ImageBox(area_item_icons.get(item_id, UNKNOWN_IMG), size=(128, 64), image_size_mode='fit') \
                                .set_content_align('c')
                            if current_lv:
                                TextBox(f"Lv.{current_lv}", TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=gray_color))

                        lv_can_upgrade = True
                        for lv in range(user_area_item_lower_lv + 1, area_item_max_levels[item_id] + 1):
                            # 统计道具是否足够
                            if lv > current_lv:
                                # 与上面的缺等级兜底保持一致：没有累计材料就不渲染该等级，避免查询直接失败。
                                if not (lv_sum := lv_sum_materials.get(lv)):
                                    continue
                                material_is_enough: dict[int, bool] = {}
                                for mid, quantity in lv_sum.items():
                                    material_is_enough[mid] = user_materials.get(mid, 0) >= quantity
                                lv_can_upgrade = lv_can_upgrade and all(material_is_enough.values())

                            # 列项
                            with HSplit().set_content_align('l').set_item_align('l').set_sep(8).set_padding(8):
                                bonus_text = f"+{area_item_level_bonuses[item_id][lv]:.1f}%"
                                with VSplit().set_content_align('c').set_item_align('c').set_sep(4):
                                    color = ok_color if lv_can_upgrade else no_color
                                    if lv <= current_lv:
                                        color = gray_color
                                    TextBox(f"{lv}", TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=color))
                                    TextBox(bonus_text, TextStyle(font=DEFAULT_BOLD_FONT, size=16, color=gray_color)).set_w(64)
                                    if lv in area_item_multi_bonuses.get(item_id, {}):
                                        TextBox(f"混团+{area_item_multi_bonuses[item_id][lv]:.1f}%", TextStyle(font=DEFAULT_BOLD_FONT, size=16, color=gray_color))

                                if lv <= current_lv:
                                    with VSplit().set_content_align('c').set_item_align('c').set_sep(4):
                                        Spacer(w=64, h=64)
                                        TextBox(" ", TextStyle(font=DEFAULT_BOLD_FONT, size=15, color=gray_color))
                                else:
                                    for mid, quantity in lv_materials[lv].items():
                                        with VSplit().set_content_align('c').set_item_align('c').set_sep(4):
                                            material_icon = prepared['material', mid]
                                            quantity_text = get_quant_text(quantity)
                                            have_text = get_quant_text(user_materials.get(mid, 0))
                                            sum_text = get_quant_text(lv_sum_materials[lv][mid])
                                            with Frame():
                                                sz = 64
                                                ImageBox(material_icon, size=(sz, sz))
                                                TextBox(f"x{quantity_text}", TextStyle(font=DEFAULT_BOLD_FONT, size=16, color=(50, 50, 50))) \
                                                    .set_offset((sz, sz)).set_offset_anchor('rb')
                                            color = ok_color if material_is_enough.get(mid) else no_color
                                            text = f"{have_text}/{sum_text}" if profile else f"{sum_text}"
                                            TextBox(text, TextStyle(font=DEFAULT_BOLD_FONT, size=15, color=color))

    add_watermark(canvas)

    # 缓存full查询
    cache_key = None
    if profile is None:
        # 同一筛选下的新等级和新增效果必须产生新图，不能复用更新前的静态查询缓存。
        content = (area_item_level_bonuses, area_item_multi_bonuses, area_item_lv_materials)
        revision = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:16]
        cache_key = f"{ctx.region}_area_item_{filter.unit}_{filter.cid}_{filter.attr}_{filter.flower}_{filter.tree}_{revision}"
    return await canvas.get_img(scale=0.75, cache_key=cache_key)

# 合成羁绊等级图片
async def compose_bonds_image(ctx: SekaiHandlerContext, qid: int, cid: int | None) -> Image.Image:
    profile, err_msg = await get_detailed_profile(
        ctx, 
        qid, 
        filter=get_detailed_profile_card_filter('userBonds', 'userCharacters'),
        raise_exc=True)
    
    user_bonds = profile.get('userBonds')
    assert_and_reply(user_bonds, "你的Suite数据来源没有提供userBonds数据")

    def extract_cid_from_bgid(bgid: int) -> tuple[int, int]:
        return bgid // 100 % 100, bgid % 100

    # 收集羁绊等级需要的经验信息
    bond_level_total_exps: dict[int, int] = {}
    max_level = 0
    for item in await ctx.md.levels.find_by('levelType', 'bonds', mode='all'):
        lv, exp = item['level'], item['totalExp']
        bond_level_total_exps[lv] = exp
        max_level = max(max_level, lv)
    
    # 收集所有的羁绊角色
    bonds: dict[tuple[int, int], dict] = {}
    for item in await ctx.md.bonds.get():
        c1, c2 = extract_cid_from_bgid(item['groupId'])
        bonds[(c1, c2)] = {}
    
    # 收集用户的羁绊等级
    for item in user_bonds:
        c1, c2 = extract_cid_from_bgid(item['bondsGroupId'])
        bonds[(c1, c2)] = item

    # 收集用户的角色等级
    character_ranks = {}
    for item in profile.get('userCharacters', []):
        character_ranks[item['characterId']] = item['characterRank']

    if cid is not None:
        # 只保留与cid相关的羁绊，并且调整cid在前
        for c1, c2 in list(bonds.keys()):
            if c1 != cid and c2 != cid:
                bonds.pop((c1, c2))
            elif c1 != cid:
                bonds[(cid, c1)] = bonds.pop((c1, c2))
        bond_keys = [(cid, i) for i in range(1, 27) if i != cid]
    else:
        # 保留羁绊等级前topk的角色，并调整角色等级高的在前
        TOPK = 25
        bond_keys = sorted(bonds.keys(), key=lambda k: bonds[k]['rank'] if bonds[k] else 0, reverse=True)[:TOPK]
        bond_keys = [(x, y) if character_ranks.get(x, 0) >= character_ranks.get(y, 0) else (y, x) for x, y in bond_keys]
        bonds = { k: bonds.get(k, bonds.get((k[1], k[0]), 0)) for k in bond_keys }
        
    header_h, row_h = 56, 48
    header_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(25, 25, 25, 255))
    text_style = TextStyle(font=DEFAULT_FONT, size=20, color=(50, 50, 50, 255))
    w1, w2, w3, w4, w5 = 100, 120, 100, 350, 150

    # 绘图
    async def get_chara_color(c: int):
        return color_code_to_rgb((await ctx.md.game_character_units.find_by_id(c))['colorCode'])

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16):
            await get_detailed_profile_card(ctx, profile, err_msg)
            with VSplit().set_content_align('l').set_item_align('l').set_sep(8).set_padding(16).set_bg(roundrect_bg()):
                # 标题
                with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_h(header_h).set_padding(4).set_bg(roundrect_bg()):
                    TextBox("角色", header_style).set_w(w1).set_content_align('c')
                    TextBox("角色等级", header_style).set_w(w2).set_content_align('c')
                    TextBox("羁绊等级", header_style).set_w(w3).set_content_align('c')
                    TextBox(f"进度(上限{max_level}级)", header_style).set_w(w4).set_content_align('c')
                    TextBox("升级经验", header_style).set_w(w5).set_content_align('c')

                # 项目
                index = 0
                for key in bond_keys:
                    c1, c2 = key
                    bg_color = (255, 255, 255, 150) if index % 2 == 0 else (255, 255, 255, 100)
                    index += 1

                    has_bond = key in bonds
                    
                    level = 0
                    if has_bond and bonds[key]:
                        level = bonds[key]['rank']

                    level_text, need_exp_text = "-", "-"
                    if has_bond:
                        if level:
                            level_text = str(level)
                        if level == max_level:
                            need_exp_text = "MAX"
                        elif level > 0:
                            exp = bonds[key]['exp'] if bonds[key] else 0
                            level_exp = bond_level_total_exps[level + 1] - bond_level_total_exps[level]
                            need_exp_text = str(level_exp - exp)

                    color1 = await get_chara_color(c1)
                    color2 = await get_chara_color(c2)

                    crank1 = character_ranks.get(c1, 0)
                    crank2 = character_ranks.get(c2, 0)
                    chara_rank_text = f"{crank1} & {crank2}"

                    level_color = (50, 50, 50, 255)
                    if min(crank1, crank2) <= level and level < max_level:
                        level_color = (150, 0, 0, 255)

                    with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_h(row_h).set_padding(4).set_bg(roundrect_bg(fill=bg_color)):
                        with Frame().set_w(w1).set_content_align('c'):
                            ImageBox(get_chara_icon_by_chara_id(c1),   size=(None, 40)).set_offset((-13, 0))
                            ImageBox(get_chara_icon_by_chara_id(c2),    size=(None, 40)).set_offset((13, 0))

                        TextBox(chara_rank_text, text_style.replace(font=DEFAULT_BOLD_FONT, color=level_color)).set_w(w2).set_content_align('c')
                        TextBox(level_text, text_style.replace(font=DEFAULT_BOLD_FONT, color=level_color)).set_w(w3).set_content_align('c')

                        with Frame().set_w(w4).set_content_align('lt'):
                            x = level
                            progress = max(min(x / max_level, 1), 0)
                            total_w, total_h, border = w4, 14, 2
                            progress_w = int((total_w - border * 2) * progress)
                            progress_h = total_h - border * 2
                            color = LinearGradient(c1=color1, c2=color2, p1=(0, 0.5), p2=(1, 0.5))
                            if has_bond and progress > 0:
                                Spacer(w=total_w, h=total_h).set_bg(RoundRectBg(fill=(100, 100, 100, 255), radius=total_h//2))
                                Spacer(w=progress_w, h=progress_h).set_bg(RoundRectBg(fill=color, radius=(total_h-border)//2)).set_offset((border, border))

                                def draw_line(line_x: int):
                                    p = line_x / max_level
                                    if p <= 0 or p >= 1: return
                                    lx = int((total_w - border * 2) * p)
                                    color = (100, 100, 100, 255) if line_x < x else (150, 150, 150, 255)
                                    Spacer(w=1, h=total_h//2-1).set_bg(FillBg(color)).set_offset((border + lx - 1, total_h//2))
                                for line_x in range(0, max_level, 10):
                                    draw_line(line_x)
                            else:
                                Spacer(w=total_w, h=total_h).set_bg(RoundRectBg(fill=(100, 100, 100, 100), radius=total_h//2))

                        TextBox(need_exp_text, text_style).set_w(w5).set_content_align('c')

    add_watermark(canvas)
    return await canvas.get_img()

# 合成队长次数图片
async def compose_leader_count_image(ctx: SekaiHandlerContext, qid: int) -> Image.Image:
    profile, err_msg = await get_detailed_profile(
        ctx, 
        qid, 
        filter=get_detailed_profile_card_filter('userCharacterMissionV2s', 'userCharacterMissionV2Statuses'),
        raise_exc=True)

    ucms = profile.get('userCharacterMissionV2s')
    ucm_ss = profile.get('userCharacterMissionV2Statuses')
    assert_and_reply(ucms, "你的Suite数据来源没有提供userCharacterMissionV2s数据")
    assert_and_reply(ucm_ss, "你的Suite数据来源没有提供userCharacterMissionV2Statuses数据")

    # 获取游玩次数上限和ex每次次数
    max_playcount = 0
    ex_seq_pc_list: list[tuple[int, int]] = []
    for item in await ctx.md.character_mission_v2_parameter_groups.find_by('id', 1, mode='all'):
        max_playcount = max(max_playcount, item['requirement'])
    for item in await ctx.md.character_mission_v2_parameter_groups.find_by('id', 101, mode='all'):
        ex_seq_pc_list.append((item['seq'], item['requirement']))
    ex_seq_pc_list.append((100000, 0))
    ex_seq_pc_list.sort()
    
    # 收集用户游玩次数
    playcounts: dict[int, int] = {}
    playcounts_ex: dict[int, int] = {}
    ex_level: dict[int, int] = {}
    for item in find_by(ucms, 'characterMissionType', 'play_live', mode='all'):
        playcounts[item['characterId']] = item['progress']
    for item in find_by(ucms, 'characterMissionType', 'play_live_ex', mode='all'):
        playcounts_ex[item['characterId']] = item['progress']
        ex_level[item['characterId']] = 0
    for item in find_by(ucm_ss, 'parameterGroupId', 101, mode='all'):
        cid, seq = item['characterId'], item['seq']
        ex_level[cid] = max(ex_level.get(cid, 0), seq)
        for i in range(len(ex_seq_pc_list)):
            if ex_seq_pc_list[i+1][0] > seq:
                playcounts_ex[cid] += ex_seq_pc_list[i][1]
                break
        
    header_h, row_h = 56, 48
    header_style = TextStyle(font=DEFAULT_BOLD_FONT, size=24, color=(25, 25, 25, 255))
    text_style = TextStyle(font=DEFAULT_FONT, size=20, color=(50, 50, 50, 255))
    w1, w2, w3, w4, w5 = 80, 100, 100, 100, 350

    # 绘图
    async def get_chara_color(c: int):
        return color_code_to_rgb((await ctx.md.game_character_units.find_by_id(c))['colorCode'])

    with Canvas(bg=SEKAI_BLUE_BG).set_padding(BG_PADDING) as canvas:
        with VSplit().set_content_align('lt').set_item_align('lt').set_sep(16):
            await get_detailed_profile_card(ctx, profile, err_msg)
            with VSplit().set_content_align('l').set_item_align('l').set_sep(8).set_padding(16).set_bg(roundrect_bg()):

                # 标题
                with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_h(header_h).set_padding(4).set_bg(roundrect_bg()):
                    TextBox("角色", header_style).set_w(w1).set_content_align('c')
                    TextBox("队长次数", header_style).set_w(w2).set_content_align('c')
                    TextBox("EX等级", header_style).set_w(w3).set_content_align('c')
                    TextBox("EX次数", header_style).set_w(w4).set_content_align('c')
                    TextBox(f"进度(上限{max_playcount})", header_style).set_w(w5).set_content_align('c')

                # 项目
                index = 0
                for cid in range(1, 27):
                    bg_color = (255, 255, 255, 150) if index % 2 == 0 else (255, 255, 255, 100)
                    index += 1

                    pc = 0 if cid not in playcounts else playcounts[cid]
                    pc_text = "-" if cid not in playcounts else str(playcounts[cid])
                    pc_ex_text = "-" if cid not in playcounts_ex else str(playcounts_ex[cid])
                    ex_level_text = "-" if cid not in ex_level else f"x{ex_level[cid]}"

                    with HSplit().set_content_align('c').set_item_align('c').set_sep(8).set_h(row_h).set_padding(4).set_bg(roundrect_bg(fill=bg_color)):
                        with Frame().set_w(w1).set_content_align('c'):
                            ImageBox(get_chara_icon_by_chara_id(cid), size=(None, 40))

                        TextBox(pc_text, text_style.replace(font=DEFAULT_BOLD_FONT)).set_w(w2).set_content_align('c')
                        TextBox(ex_level_text, text_style.replace(font=DEFAULT_BOLD_FONT)).set_w(w3).set_content_align('c')
                        TextBox(pc_ex_text, text_style.replace(font=DEFAULT_BOLD_FONT)).set_w(w4).set_content_align('c')

                        with Frame().set_w(w5).set_content_align('lt'):
                            x = pc
                            progress = max(min(x / max_playcount, 1), 0)
                            total_w, total_h, border = w5, 14, 2
                            progress_w = int((total_w - border * 2) * progress)
                            progress_h = total_h - border * 2
                            # 完成色跟随普通任务的实际上限，后续扩档时无需调整固定次数。
                            color = get_education_progress_color(progress)
                            if progress > 0:
                                Spacer(w=total_w, h=total_h).set_bg(RoundRectBg(fill=(100, 100, 100, 255), radius=total_h//2))
                                Spacer(w=progress_w, h=progress_h).set_bg(RoundRectBg(fill=color, radius=(total_h-border)//2)).set_offset((border, border))

                                def draw_line(line_x: int):
                                    p = line_x / max_playcount
                                    if p <= 0 or p >= 1: return
                                    lx = int((total_w - border * 2) * p)
                                    color = (100, 100, 100, 255) if line_x < x else (150, 150, 150, 255)
                                    Spacer(w=1, h=total_h//2-1).set_bg(FillBg(color)).set_offset((border + lx - 1, total_h//2))
                                for line_x in range(0, max_playcount, 10000):
                                    draw_line(line_x)
                            else:
                                Spacer(w=total_w, h=total_h).set_bg(RoundRectBg(fill=(100, 100, 100, 100), radius=total_h//2))

    add_watermark(canvas)
    return await canvas.get_img()



# ======================= 指令处理 ======================= #

# 挑战信息
pjsk_challenge_info = SekaiCmdHandler([
    "/pjsk challenge info", "/pjsk_challenge_info",
    "/挑战信息", "/挑战详情", "/挑战进度", "/挑战一览", "/每日挑战", 
])
pjsk_challenge_info.check_cdrate(cd).check_wblist(gbl)
@pjsk_challenge_info.handle()
async def _(ctx: SekaiHandlerContext):
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_challenge_live_detail_image(ctx, ctx.user_id),
        low_quality=True, quality=85, subsampling=2,
    ))


# 加成信息
pjsk_power_bonus_info = SekaiCmdHandler([
    "/pjsk power bonus info", "/pjsk_power_bonus_info",
    "/加成信息", "/加成详情", "/加成进度", "/加成一览", "/角色加成",
])
pjsk_power_bonus_info.check_cdrate(cd).check_wblist(gbl)
@pjsk_power_bonus_info.handle()
async def _(ctx: SekaiHandlerContext):
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_power_bonus_detail_image(ctx, ctx.user_id),
        low_quality=True, quality=85, subsampling=2,
    ))


# 查询区域道具升级材料
pjsk_area_item = SekaiCmdHandler([
    "/pjsk area item", "/area item",
    "/区域道具", "/区域道具升级", "/区域道具升级材料",
])
pjsk_area_item.check_cdrate(cd).check_wblist(gbl)
@pjsk_area_item.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()

    HELP_TEXT = f"""
可用参数: 团名/角色名/属性/树/花
加上"all"可以查询所有级别材料，不加则查询你的账号的升级情况，示例：
"{ctx.original_trigger_cmd} 树" 所有树
"{ctx.original_trigger_cmd} miku" miku的道具
"{ctx.original_trigger_cmd} 25h" 25的SEKAI里的所有区域道具
"{ctx.original_trigger_cmd} miku all" miku的道具所有等级
""".strip()

    qid = ctx.user_id
    for keyword in ('all', 'full'):
        if keyword in args:
            qid = None
            args = args.replace(keyword, '').strip()
            break

    tree = False
    for keyword in ('树',):
        if keyword in args:
            tree = True
            args = args.replace(keyword, '').strip()
            break
    flower = False
    for keyword in ('花',):
        if keyword in args:
            flower = True
            args = args.replace(keyword, '').strip()
            break
    unit, args = extract_unit(args)
    attr, args = extract_card_attr(args)
    cid = get_cid_by_nickname(args)

    assert_and_reply(unit or attr or cid or tree or flower, HELP_TEXT)

    filter = AreaItemFilter(
        unit=unit,
        attr=attr,
        cid=cid,
        tree=tree,
        flower=flower,
    )
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_area_item_upgrade_materials_image(ctx, qid, filter),
        low_quality=True, quality=85, subsampling=2,
    ))


# 查询羁绊等级
pjsk_bonds = SekaiCmdHandler([
    "/pjsk bonds", "/pjsk bond",
    "/羁绊", "/羁绊等级", "/角色羁绊", "/羁绊信息", 
    "/牵绊等级", "/牵绊", "/角色牵绊", "/牵绊信息",
])
pjsk_bonds.check_cdrate(cd).check_wblist(gbl)
@pjsk_bonds.handle()
async def _(ctx: SekaiHandlerContext):
    args = ctx.get_args().strip()

    if args:
        cid = get_cid_by_nickname(args)
        assert_and_reply(cid is not None, f"请指定其中一个角色名称")
    else:
        cid = None

    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_bonds_image(ctx, ctx.user_id, cid),
        low_quality=True, quality=85, subsampling=2,
    ))


# 查询队长次数
pjsk_leader_count = SekaiCmdHandler([
    "/pjsk leader count",
    "/队长次数", "/角色次数", "/队长游玩次数", "/角色游玩次数",
])
pjsk_leader_count.check_cdrate(cd).check_wblist(gbl)
@pjsk_leader_count.handle()
async def _(ctx: SekaiHandlerContext):
    return await ctx.asend_reply_msg(await get_image_cq(
        await compose_leader_count_image(ctx, ctx.user_id),
        low_quality=True, quality=85, subsampling=2,
    ))

