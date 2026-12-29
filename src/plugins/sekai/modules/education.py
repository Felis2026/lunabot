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
    format_suite_missing_fields_error,
    CHAR_MISSION_SHORT_NAMES,
    CHAR_MISSION_UNIT_WORDS,
)

# ================================ 养成图面布局与配色常量 ================================ #

_EDU_PANEL_W = 1120
_EDU_INNER_W = 1076
_EDU_CARD_BG = (255, 255, 255, 140)
_EDU_CARD_BG_ALT = (255, 255, 255, 108)
_EDU_CARD_BG_GREEN = (218, 248, 232, 176)
_EDU_ROW_BG_GREEN = (212, 246, 228, 232)
_EDU_ROW_BG_BLUE = (214, 236, 255, 236)
_EDU_ROW_BG_VIOLET = (236, 224, 254, 236)

_EDU_INK_1 = (20, 22, 28, 255)
_EDU_INK_2 = (44, 50, 62, 255)
_EDU_INK_3 = (72, 80, 96, 255)
_EDU_INK_4 = (108, 116, 132, 255)
_EDU_TRACK_BG = (76, 90, 112, 74)

_EDU_TAG_OK_BG = (212, 246, 228, 238)
_EDU_TAG_BLUE_BG = (214, 236, 255, 242)
_EDU_TAG_VIOLET_BG = (236, 224, 254, 238)
_EDU_TAG_MUTED_BG = (232, 236, 242, 230)

_EDU_COL_BLUE = (22, 90, 204, 255)
_EDU_COL_BLUE_BAR = (54, 138, 234, 255)
_EDU_COL_JADE = (14, 134, 76, 255)
_EDU_COL_JADE_BAR = (36, 178, 112, 255)
_EDU_COL_AMBER = (172, 98, 6, 255)
_EDU_COL_AMBER_BAR = (238, 174, 42, 255)
_EDU_COL_ORANGE_BAR = (242, 138, 54, 255)
_EDU_COL_ROSE_BAR = (232, 86, 102, 255)
_EDU_COL_VIOLET = (114, 48, 194, 255)
_EDU_COL_VIOLET_BAR = (146, 94, 224, 255)

_EDU_ATTR_BAR_COLORS = {
    "cool": (54, 138, 234, 255),
    "happy": (244, 152, 46, 255),
    "mysterious": (146, 94, 224, 255),
    "cute": (236, 104, 154, 255),
    "pure": (48, 184, 114, 255),
}

_EDU_UNIT_DISPLAY_SPECS = (
    ("Leo/need", "light_sound", range(1, 5)),
    ("MORE MORE JUMP!", "idol", range(5, 9)),
    ("Vivid BAD SQUAD", "street", range(9, 13)),
    ("Wonderlands×Showtime", "theme_park", range(13, 17)),
    ("25点，Nightcord见。", "school_refusal", range(17, 21)),
    ("虚拟歌手", "piapro", range(21, 27)),
)


def _edu_tx(size: int = 15, bold: bool = False, color=_EDU_INK_1) -> TextStyle:
    return TextStyle(font=DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size=size, color=color)


def _edu_otext(text: str, size: int = 15, bold: bool = False, color=_EDU_INK_1) -> TextBox:
    return TextBox(text, _edu_tx(size, bold, color), overflow="clip", optical_center=True).set_padding(0).set_omit_parent_bg(True)


def _edu_cell(
    text: str,
    width: int,
    height: int,
    size: int = 13,
    bold: bool = False,
    align: str = "c",
    color=_EDU_INK_1,
) -> TextBox:
    return (
        TextBox(text, _edu_tx(size, bold, color), overflow="clip", optical_center=False)
        .set_padding(0)
        .set_text_offset((0, -1))
        .set_size((width, height))
        .set_content_align(align)
        .set_omit_parent_bg(True)
    )


def _edu_soft_tag(label: str, fg: tuple, bg_rgba: tuple, font_size: int = 12, pad=(8, 2)):
    return _edu_otext(label, font_size, True, fg).set_padding(pad).set_bg(RoundRectBg(bg_rgba, 6))


def _edu_section_header(title: str, right_text: str = "", width: int = _EDU_INNER_W):
    row_h = 28
    with Frame().set_size((width, row_h)).set_content_align("l"):
        with HSplit().set_h(row_h).set_sep(10).set_item_align("c").set_content_align("l"):
            _edu_otext(title, 20, True, _EDU_INK_1)
        if right_text:
            with HSplit().set_size((width, row_h)).set_item_align("c").set_content_align("r"):
                _edu_otext(right_text, 13, False, _EDU_INK_2)


def _edu_lr_row(width: int, left_fn, right_fn, row_h: int = 24):
    with Frame().set_size((width, row_h)).set_content_align("l"):
        with HSplit().set_h(row_h).set_sep(8).set_item_align("c").set_content_align("l"):
            left_fn()
        with HSplit().set_size((width, row_h)).set_sep(8).set_item_align("c").set_content_align("r"):
            right_fn()


def _edu_progress_ramp_color(ratio: float) -> tuple[int, int, int, int]:
    if ratio >= 0.75:
        return _EDU_COL_JADE_BAR
    if ratio >= 0.50:
        return _EDU_COL_AMBER_BAR
    if ratio >= 0.25:
        return _EDU_COL_ORANGE_BAR
    return _EDU_COL_ROSE_BAR


def _render_edu_graphics_batch(
    bar_specs: list[tuple[str, float, int, int, tuple[int, int, int, int], int]],
    swatch_specs: list[tuple[str, tuple[int, int, int, int], int]] = (),
) -> tuple[dict[str, Image.Image], dict[str, Image.Image]]:
    """在工作线程中批量生成 2x 抗锯齿刻度条与圆角图例色块。"""
    bars: dict[str, Image.Image] = {}
    s = 2
    for key, ratio, width, height, fill_rgba, ticks in bar_specs:
        w, h = width * s, height * s
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        r = h // 2
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=_EDU_TRACK_BG)
        clamped = max(0.0, min(1.0, float(ratio)))
        if clamped > 0:
            fw = max(h, int(round(w * clamped)))
            draw.rounded_rectangle((0, 0, min(fw, w) - 1, h - 1), radius=r, fill=fill_rgba)
        for idx in range(1, ticks):
            tx_pos = int(round(w * idx / ticks))
            tcol = (255, 255, 255, 165) if (idx / ticks) <= clamped else (255, 255, 255, 92)
            draw.rectangle((tx_pos, 2 * s, tx_pos + s - 1, h - 2 * s - 1), fill=tcol)
        bars[key] = im.resize((width, height), Image.Resampling.LANCZOS)

    swatches: dict[str, Image.Image] = {}
    ss = 3
    for key, color, sz in swatch_specs:
        im = Image.new("RGBA", (sz * ss, sz * ss), (0, 0, 0, 0))
        ImageDraw.Draw(im).rounded_rectangle((0, 0, sz * ss - 1, sz * ss - 1), radius=3 * ss, fill=color)
        swatches[key] = im.resize((sz, sz), Image.Resampling.LANCZOS)

    return bars, swatches


def _split_balanced_columns(items: list, col_cnt: int) -> list[list]:
    """将条目尽量均分到 col_cnt 列，列间行数差不超过 1。"""
    q, rem = divmod(len(items), col_cnt)
    out: list[list] = []
    pos = 0
    for idx in range(col_cnt):
        size = q + (1 if idx < rem else 0)
        out.append(items[pos:pos + size])
        pos += size
    return out


def _fmt_pct_limit(val: float) -> str:
    """格式化上限百分比，整数时省略小数位。"""
    return f"{int(round(val))}%" if abs(val - round(val)) < 1e-4 else f"{val:.1f}%"


# ================================ CR 任务全档位详览 ================================ #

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
    "area_item_level_up_character": ["单人道具升级", "单人家具升级次数", "单人家具", "单人道具"],
    "area_item_level_up_unit": ["团体道具升级", "团体道具", "团家具升级次数", "团家具"],
    "area_item_level_up_reality_world": ["属性花树升级", "属性花树", "属性道具（树&花）升级次数", "树花", "属性家具", "属性道具", "植物"],
    "area_item_level_up_all_character": ["心愿树升级", "心愿树", "想いの大樹", "大树", "大树升级"],
    "collect_member": ["卡面", "图鉴", "成员"],
    "skill_level_up_rare": ["★4与生日卡技能升级", "技能等级升级次数（★4&生日卡）", "4星技能升级", "四星技能升级", "4星技能", "四星技能", "四星slv", "4星slv"],
    "skill_level_up_standard": ["★1~★3技能升级", "技能等级升级次数（★1~★3）", "低星技能升级", "低星技能", "低星slv"],
    "master_rank_up_rare": ["★4与生日卡专精突破", "专精等级升级次数（★4&生日卡）", "4星专精突破", "四星专精突破", "4星专精", "四星专精", "四星突破", "4星突破", "4星mr", "四星mr"],
    "master_rank_up_standard": ["★1~★3专精突破", "专精等级升级次数（★1~★3）", "低星专精突破", "低星专精", "低星突破", "低星mr"],
    "collect_character_archive_voice": ["台词", "语音"],
    "collect_mysekai_fixture": ["mysekai家具", "mysekai家具数量", "ms家具", "烤森家具"],
    "collect_mysekai_canvas": ["mysekai画布", "mysekai画布数量", "ms画布", "烤森画布"],
    "read_mysekai_fixture_unique_character_talk": ["mysekai对话", "ms对话", "烤森对话"],
}
for mission_type, short_name in CHAR_MISSION_SHORT_NAMES.items():
    # EX 子任务统一映射回对应基础任务，确保 all 视图总是同时展示普通档位与 EX 回目表。
    target_type = mission_type[:-3] if mission_type.endswith("_ex") else mission_type
    normalized = short_name.lower().replace(" ", "").replace("（", "(").replace("）", ")")
    CHARACTER_RANK_MISSION_TYPE_ALIASES.setdefault(target_type, []).append(normalized)
    CHARACTER_RANK_MISSION_TYPE_ALIASES[target_type].append(mission_type.lower())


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
            return True, re.sub(re.escape(keyword), "", args, count=1, flags=re.IGNORECASE).strip()
    return False, args.strip()


def extract_character_rank_mission_type(args: str) -> tuple[Optional[str], str]:
    normalized = _normalize_cr_mission_query(args)
    pairs: list[tuple[str, str]] = []
    for mission_type, aliases in CHARACTER_RANK_MISSION_TYPE_ALIASES.items():
        for alias in aliases:
            pairs.append((mission_type, _normalize_cr_mission_query(alias)))
    pairs.sort(key=lambda x: len(x[1]), reverse=True)
    for mission_type, alias in pairs:
        if alias and alias in normalized:
            return mission_type, ""
    return None, args.strip()


def _build_cr_all_section_data(
    master_missions: list[dict],
    parameter_groups: list[dict],
    profile: dict,
    cid: int,
    target_mission_type: str,
) -> dict:
    """整理单个任务类型的全档位进度与累计 EXP 数据（兼容 EX 无限回目及第 31 回目水晶奖励）。"""
    mission = find_by_predicate(
        [m for m in master_missions if int(m.get("characterId", 0)) == cid],
        lambda x: x.get("characterMissionType") == target_mission_type,
    )
    disp_name = CHAR_MISSION_SHORT_NAMES.get(target_mission_type, target_mission_type)
    assert_and_reply(mission is not None, f"当前区服暂无该角色任务类型: {disp_name}")

    mission_id = int(mission["id"])
    pgid = int(mission["parameterGroupId"])
    group_rows = sorted(
        [item for item in parameter_groups if int(item.get("id", 0)) == pgid],
        key=lambda x: int(x["seq"]),
    )
    assert_and_reply(group_rows, f"找不到任务参数组: {pgid}")

    user_v2s = [item for item in (profile.get("userCharacterMissionV2s") or []) if item.get("characterId") == cid]
    user_statuses = [item for item in (profile.get("userCharacterMissionV2Statuses") or []) if item.get("characterId") == cid]

    def ex_rule(round_no: int) -> tuple[int, int, int]:
        req = exp = qty = 0
        for row in group_rows:
            if int(row["seq"]) > round_no:
                break
            req = int(row["requirement"])
            exp = int(row.get("exp", 0))
            qty = int(row.get("quantity", 0))
        return req, exp, qty

    progress_raw = 0
    for item in user_v2s:
        if item.get("characterMissionType") == target_mission_type and item.get("progress") is not None:
            progress_raw = max(progress_raw, int(item["progress"]))

    is_ex = target_mission_type.endswith("_ex")
    current_total = progress_raw
    if is_ex:
        completed_seqs = [
            int(item["seq"])
            for item in user_statuses
            if (int(item.get("parameterGroupId", 0)) == pgid or int(item.get("missionId", 0)) == mission_id)
            and item.get("seq") is not None
        ]
        received_seq = max(completed_seqs) if completed_seqs else 0
        cleared_total = sum(ex_rule(i)[0] for i in range(1, received_seq + 1))
        if progress_raw < cleared_total or progress_raw == 0:
            current_total = cleared_total + progress_raw
    elif current_total == 0:
        status_prog = 0
        status_seq = 0
        for item in user_statuses:
            if int(item.get("missionId", 0)) != mission_id:
                continue
            if item.get("progress") is not None:
                status_prog = max(status_prog, int(item["progress"]))
            if item.get("seq") is not None:
                status_seq = max(status_seq, int(item["seq"]))
        if status_prog > 0:
            current_total = status_prog
        elif status_seq > 0:
            for row in group_rows:
                if int(row["seq"]) > status_seq:
                    break
                current_total = int(row["requirement"])

    rows: list[dict] = []
    reached_seq = 0
    next_seq = None
    next_need = None
    next_exp = None
    next_qty = 0
    cur_round = None
    in_round = None
    round_need = None
    acc_exp = 0
    earned_exp = 0

    if is_ex:
        rem = max(0, int(current_total))
        rno = 1
        while True:
            r_req, _, _ = ex_rule(rno)
            if r_req <= 0 or rem < r_req:
                cur_round, in_round, round_need = rno, rem, r_req
                break
            rem -= r_req
            rno += 1
        reached_seq = cur_round - 1
        next_seq = cur_round
        r_req, r_exp, r_qty = ex_rule(cur_round)
        next_need = current_total + max(0, r_req - in_round)
        next_exp = r_exp
        next_qty = r_qty

        max_round = max(
            cur_round,
            max(
                (
                    int(item.get("seq", 0))
                    for item in user_statuses
                    if int(item.get("parameterGroupId", 0)) == pgid or int(item.get("missionId", 0)) == mission_id
                ),
                default=0,
            ),
            max((int(r["seq"]) for r in group_rows), default=0),
        )
        acc_req = 0
        for r in range(1, max_round + 1):
            req, exp, qty = ex_rule(r)
            acc_req += req
            acc_exp += exp
            if r < cur_round:
                earned_exp += exp
            rows.append({
                "seq": r,
                "requirement": req,
                "acc_requirement": acc_req,
                "exp": exp,
                "quantity": qty,
                "acc_exp": acc_exp,
            })
        exp_round_end = max((r["seq"] for r in rows if r["exp"] > 0), default=0)
        exp_limit = sum(ex_rule(i)[0] for i in range(1, exp_round_end + 1)) if exp_round_end > 0 else 0
        upper = exp_limit
        ratio = min(current_total / max(exp_limit, 1), 1.0)
    else:
        for row in group_rows:
            seq = int(row["seq"])
            req = int(row["requirement"])
            exp = int(row.get("exp", 0))
            qty = int(row.get("quantity", 0))
            acc_exp += exp
            if current_total >= req:
                reached_seq = seq
                earned_exp += exp
            elif next_seq is None:
                next_seq = seq
                next_need = req
                next_exp = exp
            rows.append({
                "seq": seq,
                "requirement": req,
                "acc_requirement": req,
                "exp": exp,
                "quantity": qty,
                "acc_exp": acc_exp,
            })
        upper = max((int(r["requirement"]) for r in group_rows), default=0)
        ratio = min(current_total / max(upper, 1), 1.0)

    return {
        "mission_type": target_mission_type,
        "title": disp_name,
        "unit_word": CHAR_MISSION_UNIT_WORDS.get(target_mission_type, "次"),
        "is_ex": is_ex,
        "current_total": current_total,
        "upper": upper,
        "ratio": ratio,
        "reached_seq": reached_seq,
        "next_seq": next_seq,
        "next_need": next_need,
        "next_exp": next_exp,
        "next_qty": next_qty,
        "cur_round": cur_round,
        "in_round": in_round,
        "round_need": round_need,
        "exp_round_end": max((r["seq"] for r in rows if r["exp"] > 0), default=0) if is_ex else 0,
        "earned_exp": earned_exp,
        "total_exp": acc_exp,
        "rows": rows,
    }


async def compose_character_rank_mission_all_image(
    ctx: SekaiHandlerContext,
    qid: int,
    cid: int,
    mission_type: str,
    *,
    profile_override: dict | None = None,
    bg: Any = None,
) -> Image.Image:
    """绘制单任务全档位详览图，按档位数量自动分列并对齐列底。"""
    async def load_md_fallback(name: str):
        try:
            return await ctx.md.get(name)
        except Exception as exc:
            local_path = pjoin(MASTER_DB_CACHE_DIR, ctx.region, f"{name}.json")
            if os.path.exists(local_path):
                logger.warning(f"获取 MasterData [{ctx.region}.{name}] 失败，回退到本地文件: {get_exc_desc(exc)}")
                return await run_local_io(load_json, local_path)
            raise exc

    async def load_all_md():
        return await asyncio.gather(
            load_md_fallback("characterMissionV2s"),
            load_md_fallback("characterMissionV2ParameterGroups"),
            load_md_fallback("gameCharacters"),
        )

    if profile_override is not None:
        profile, err_msg = profile_override, ""
        master_missions, parameter_groups, game_characters = await load_all_md()
    else:
        profile_task = asyncio.create_task(
            get_detailed_profile(
                ctx,
                qid,
                filter=get_detailed_profile_card_filter("userCharacterMissionV2s", "userCharacterMissionV2Statuses", "userCharacters"),
                raise_exc=True,
            )
        )
        md_task = asyncio.create_task(load_all_md())
        try:
            profile, err_msg = await profile_task
        except Exception:
            md_task.cancel()
            await asyncio.gather(md_task, return_exceptions=True)
            raise
        master_missions, parameter_groups, game_characters = await md_task

    chara = next((c for c in game_characters if int(c.get("id", 0)) == cid), None)
    chara_name = (
        f"{chara.get('firstName', '')}{chara.get('givenName', '')}"
        if chara else (get_character_first_nickname(cid) or str(cid))
    )
    short_nick = get_character_first_nickname(cid) or chara_name

    if mission_type == "play_live_ex":
        mission_type = "play_live"
    elif mission_type == "waiting_room_ex":
        mission_type = "waiting_room"

    char_mission_types = {
        m.get("characterMissionType")
        for m in master_missions
        if int(m.get("characterId", 0)) == cid
    }
    section_types = [mission_type]
    if mission_type == "play_live" and "play_live_ex" in char_mission_types:
        section_types.append("play_live_ex")
    elif mission_type == "waiting_room" and "waiting_room_ex" in char_mission_types:
        section_types.append("waiting_room_ex")
    sections = [
        _build_cr_all_section_data(master_missions, parameter_groups, profile, cid, mt)
        for mt in section_types
    ]
    primary = sections[0]
    has_ex = len(sections) > 1
    base_title = CHAR_MISSION_SHORT_NAMES.get(mission_type, mission_type)
    uw = primary["unit_word"]
    alt_example = "服装" if mission_type == "read_area_talk" else "区域对话"

    bar_specs = [
        ("primary", primary["ratio"], _EDU_INNER_W, 10, _edu_progress_ramp_color(primary["ratio"]), 10),
    ]
    if has_ex:
        ex_sec = sections[1]
        ex_round_ratio = ex_sec["in_round"] / max(ex_sec["round_need"], 1)
        bar_specs.append(("ex", ex_round_ratio, _EDU_INNER_W, 9, _EDU_COL_VIOLET_BAR, 5))
    swatch_specs = [
        ("reached", _EDU_COL_JADE_BAR, 10),
        ("next", _EDU_COL_BLUE, 10),
    ]
    bars, swatches = await run_in_pool_until_complete(_render_edu_graphics_batch, bar_specs, swatch_specs)
    chara_icon = get_chara_icon_by_chara_id(cid)

    def draw_normal_table(sec: dict):
        rows = sec["rows"]
        col_cnt = 3 if len(rows) > 40 else 2
        gap = 14
        block_w = (_EDU_INNER_W - gap * (col_cnt - 1)) // col_cnt
        inner_bw = block_w - 20
        row_inner_w = inner_bw - 16
        if col_cnt == 3:
            cws = (54, 90, 82, row_inner_w - 54 - 90 - 82)
        else:
            cws = (76, 146, 130, row_inner_w - 76 - 146 - 130)

        chunks = _split_balanced_columns(rows, col_cnt)
        max_rows = max((len(c) for c in chunks), default=0)
        row_h = 26

        with VSplit().set_w(_EDU_PANEL_W).set_padding((22, 16)).set_sep(10).set_bg(roundrect_bg()).set_item_align("l"):
            def left_hdr():
                _edu_otext("普通任务档位表" if has_ex else "全档位明细表", 19, True, _EDU_INK_1)
                _edu_otext(f"共 {len(rows)} 档", 13, False, _EDU_INK_3)

            def right_hdr():
                with HSplit().set_sep(12).set_item_align("c"):
                    with HSplit().set_sep(5).set_item_align("c"):
                        ImageBox(swatches["reached"], size=(10, 10))
                        _edu_otext("最近已达", 12, False, _EDU_INK_2)
                    with HSplit().set_sep(5).set_item_align("c"):
                        ImageBox(swatches["next"], size=(10, 10))
                        _edu_otext("下一目标", 12, False, _EDU_INK_2)

            _edu_lr_row(_EDU_INNER_W, left_hdr, right_hdr, row_h=26)

            with HSplit().set_w(_EDU_INNER_W).set_sep(gap).set_item_align("t").set_content_align("l"):
                for chunk in chunks:
                    with VSplit().set_w(block_w).set_padding((10, 8)).set_sep(3).set_bg(RoundRectBg(_EDU_CARD_BG, 10)).set_item_align("l"):
                        with HSplit().set_size((inner_bw, 24)).set_padding((8, 0)).set_sep(0).set_item_align("c"):
                            _edu_cell("档位", cws[0], 24, 12, True, "c", _EDU_INK_3)
                            _edu_cell("达成需求", cws[1], 24, 12, True, "r", _EDU_INK_3)
                            _edu_cell("奖励EXP", cws[2], 24, 12, True, "c", _EDU_INK_3)
                            _edu_cell("累计EXP", cws[3], 24, 12, True, "r", _EDU_INK_3)
                        for idx, row in enumerate(chunk):
                            seq = row["seq"]
                            is_reached_latest = (seq == sec["reached_seq"] and sec["reached_seq"] > 0)
                            is_next = (seq == sec["next_seq"])
                            is_past = (seq < sec["reached_seq"])

                            row_box = HSplit().set_size((inner_bw, row_h)).set_padding((8, 0)).set_sep(0).set_item_align("c")
                            if is_reached_latest:
                                row_box.set_bg(RoundRectBg(_EDU_ROW_BG_GREEN, 6))
                                c_seq = c_req = c_exp = c_acc = _EDU_COL_JADE
                                bold = True
                            elif is_next:
                                row_box.set_bg(RoundRectBg(_EDU_ROW_BG_BLUE, 6))
                                c_seq = c_req = c_exp = c_acc = _EDU_COL_BLUE
                                bold = True
                            elif is_past:
                                if idx % 2 == 1:
                                    row_box.set_bg(RoundRectBg(_EDU_CARD_BG_ALT, 5))
                                c_seq = c_req = c_exp = c_acc = _EDU_INK_4
                                bold = False
                            else:
                                if idx % 2 == 1:
                                    row_box.set_bg(RoundRectBg(_EDU_CARD_BG_ALT, 5))
                                c_seq, c_req = _EDU_INK_2, _EDU_INK_1
                                c_exp = _EDU_COL_JADE if row["exp"] >= 2 else _EDU_INK_2
                                c_acc = _EDU_INK_2
                                bold = False

                            with row_box:
                                _edu_cell(f"#{seq}", cws[0], row_h, 13, bold, "c", c_seq)
                                _edu_cell(f"{row['requirement']:,}", cws[1], row_h, 13, bold, "r", c_req)
                                _edu_cell(f"+{row['exp']}", cws[2], row_h, 13, bold or (not is_past and row["exp"] >= 2), "c", c_exp)
                                _edu_cell(f"{row['acc_exp']:,}", cws[3], row_h, 13, bold, "r", c_acc)
                        for _ in range(max_rows - len(chunk)):
                            Spacer(w=inner_bw, h=row_h)

    def draw_ex_section(sec: dict):
        rows = sec["rows"]
        col_cnt = 2
        gap = 14
        block_w = (_EDU_INNER_W - gap) // 2
        inner_bw = block_w - 24
        row_inner_w = inner_bw - 16
        cws = (68, 98, 110, 122, row_inner_w - 68 - 98 - 110 - 122)
        chunks = _split_balanced_columns(rows, col_cnt)
        max_rows = max((len(c) for c in chunks), default=0)
        row_h = 28

        jewel_row = next((r for r in rows if r["exp"] == 0 and r["quantity"] > 0), None)
        jewel_note = (
            f"第 {jewel_row['seq']} 回目起每轮奖励 {jewel_row['quantity']} 水晶，不再计入角色经验"
            if jewel_row else ""
        )

        with VSplit().set_w(_EDU_PANEL_W).set_padding((22, 16)).set_sep(10).set_bg(roundrect_bg()).set_item_align("l"):
            def left_hdr():
                _edu_otext("EX 无限回目表", 19, True, _EDU_INK_1)
                _edu_soft_tag(f"第 {sec['cur_round']} 回目进行中", _EDU_COL_VIOLET, _EDU_TAG_VIOLET_BG, 12, (8, 2))

            def right_hdr():
                rem = max(0, sec["round_need"] - sec["in_round"])
                rew_s = f"+{sec['next_exp']} EXP" if sec["next_exp"] else f"+{sec['next_qty']} 水晶"
                _edu_otext(
                    f"本轮 {sec['in_round']:,} / {sec['round_need']:,} {sec['unit_word']}   还差 {rem:,} {sec['unit_word']}（{rew_s}）",
                    13, False, _EDU_INK_2,
                )

            _edu_lr_row(_EDU_INNER_W, left_hdr, right_hdr, row_h=26)
            ImageBox(bars["ex"], size=(_EDU_INNER_W, 9))
            _edu_lr_row(
                _EDU_INNER_W,
                lambda: _edu_otext(
                    (
                        f"EX 累计进度 {sec['current_total']:,} / {sec['upper']:,} {sec['unit_word']}"
                        f"（前 {sec['exp_round_end']} 回目共 {sec['total_exp']} EXP）"
                        if sec["exp_round_end"] > 0
                        else f"EX 累计进度 {sec['current_total']:,} {sec['unit_word']}"
                    ),
                    12, False, _EDU_INK_2,
                ),
                lambda: _edu_otext(jewel_note, 12, False, _EDU_INK_3) if jewel_note else Spacer(w=1, h=1),
                row_h=18,
            )

            with HSplit().set_w(_EDU_INNER_W).set_sep(gap).set_item_align("t").set_content_align("l"):
                for chunk in chunks:
                    with VSplit().set_w(block_w).set_padding((12, 8)).set_sep(3).set_bg(RoundRectBg(_EDU_CARD_BG, 10)).set_item_align("l"):
                        with HSplit().set_size((inner_bw, 24)).set_padding((8, 0)).set_sep(0).set_item_align("c"):
                            _edu_cell("回目", cws[0], 24, 12, True, "c", _EDU_INK_3)
                            _edu_cell("本轮需求", cws[1], 24, 12, True, "r", _EDU_INK_3)
                            _edu_cell("累计需求", cws[2], 24, 12, True, "r", _EDU_INK_3)
                            _edu_cell("本轮奖励", cws[3], 24, 12, True, "c", _EDU_INK_3)
                            _edu_cell("累计EXP", cws[4], 24, 12, True, "r", _EDU_INK_3)
                        for idx, row in enumerate(chunk):
                            seq = row["seq"]
                            is_cur = (seq == sec["cur_round"])
                            is_past = (seq < sec["cur_round"])
                            is_jewel_tier = (row["exp"] == 0 and row["quantity"] > 0)
                            is_last_repeat = is_jewel_tier and (seq == rows[-1]["seq"])
                            seq_txt = f"#{seq}+" if is_last_repeat else f"#{seq}"
                            rew_txt = f"+{row['quantity']} 水晶" if is_jewel_tier else f"+{row['exp']} EXP"

                            row_box = HSplit().set_size((inner_bw, row_h)).set_padding((8, 0)).set_sep(0).set_item_align("c")
                            if is_cur:
                                row_box.set_bg(RoundRectBg(_EDU_ROW_BG_VIOLET, 6))
                                c_s = c_r = c_a = c_w = c_e = _EDU_COL_VIOLET
                                bold = True
                            elif is_past:
                                if idx % 2 == 1:
                                    row_box.set_bg(RoundRectBg(_EDU_CARD_BG_ALT, 5))
                                c_s = c_r = c_a = c_w = c_e = _EDU_INK_4
                                bold = False
                            else:
                                if idx % 2 == 1:
                                    row_box.set_bg(RoundRectBg(_EDU_CARD_BG_ALT, 5))
                                c_s, c_r, c_a = _EDU_INK_2, _EDU_INK_1, _EDU_INK_2
                                c_w = _EDU_COL_AMBER if is_jewel_tier else _EDU_INK_2
                                c_e = _EDU_INK_2
                                bold = is_jewel_tier

                            with row_box:
                                _edu_cell(seq_txt, cws[0], row_h, 13, bold, "c", c_s)
                                _edu_cell(f"{row['requirement']:,}", cws[1], row_h, 13, bold, "r", c_r)
                                _edu_cell(f"{row['acc_requirement']:,}", cws[2], row_h, 13, bold, "r", c_a)
                                _edu_cell(rew_txt, cws[3], row_h, 13, bold, "c", c_w)
                                _edu_cell(f"{row['acc_exp']:,}", cws[4], row_h, 13, bold, "r", c_e)
                        for _ in range(max_rows - len(chunk)):
                            Spacer(w=inner_bw, h=row_h)

    canvas_bg = bg if bg is not None else SEKAI_BLUE_BG
    with Canvas(bg=canvas_bg).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(_EDU_PANEL_W).set_sep(14).set_content_align("lt").set_item_align("lt"):
            await get_detailed_profile_card(ctx, profile, err_msg)

            with VSplit().set_w(_EDU_PANEL_W).set_padding((22, 16)).set_sep(10).set_bg(roundrect_bg()).set_item_align("l"):
                def top_left():
                    ImageBox(chara_icon, size=(38, 38), use_alphablend=True)
                    _edu_otext(f"{chara_name}  {base_title} 全档位", 20, True, _EDU_INK_1)
                    if primary["reached_seq"] > 0:
                        _edu_soft_tag(f"已达 #{primary['reached_seq']} / {len(primary['rows'])}", _EDU_COL_JADE, _EDU_TAG_OK_BG, 13, (9, 3))
                    else:
                        _edu_soft_tag(f"0 / {len(primary['rows'])} 档", _EDU_COL_VIOLET, _EDU_TAG_VIOLET_BG, 13, (9, 3))

                def top_right():
                    _edu_otext(f"当前进度 {primary['current_total']:,} {uw}", 14, True, _EDU_INK_2)
                    if primary["next_need"] is not None:
                        gap = max(0, primary["next_need"] - primary["current_total"])
                        _edu_soft_tag(
                            f"距 #{primary['next_seq']} 还差 {gap:,} {uw}（+{primary['next_exp'] or 0} EXP）",
                            _EDU_COL_BLUE, _EDU_TAG_BLUE_BG, 13, (10, 3),
                        )
                    else:
                        _edu_soft_tag("已达全部档位上限", _EDU_COL_JADE, _EDU_TAG_OK_BG, 13, (10, 3))

                _edu_lr_row(_EDU_INNER_W, top_left, top_right, row_h=40)
                ImageBox(bars["primary"], size=(_EDU_INNER_W, 10))
                _edu_lr_row(
                    _EDU_INNER_W,
                    lambda: _edu_otext(
                        f"{primary['current_total']:,} / {primary['upper']:,} {uw} ({primary['ratio']*100:.1f}%)",
                        13, False, _EDU_INK_2,
                    ),
                    lambda: _edu_otext(
                        f"累计已获 {primary['earned_exp']:,} / {primary['total_exp']:,} EXP",
                        13, False, _EDU_INK_2,
                    ),
                    row_h=18,
                )

            draw_normal_table(primary)
            if has_ex:
                draw_ex_section(sections[1])

            with Frame().set_w(_EDU_PANEL_W).set_padding((22, 12)).set_bg(roundrect_bg()):
                with HSplit().set_size((_EDU_INNER_W, 20)).set_item_align("c").set_content_align("l"):
                    _edu_otext(
                        f"发送“/cr任务 {short_nick}”返回任务总览，发送“/cr任务 {short_nick} all {alt_example}”切换其他任务详览",
                        13, False, _EDU_INK_1,
                    )

    add_watermark(canvas, get_redesigned_watermark())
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
    """计算玩家角色、组合、属性及心愿树常驻综合力加成，一次性取表避免循环内 await。"""
    has_gates = bool(profile.get('userMysekaiGates'))
    if has_gates:
        area_item_levels, character_ranks, mysekai_gates, mysekai_gate_levels = await asyncio.gather(
            ctx.md.area_item_levels.get(),
            ctx.md.character_ranks.get(),
            ctx.md.mysekai_gates.get(),
            ctx.md.mysekai_gate_levels.get(),
        )
    else:
        area_item_levels, character_ranks = await asyncio.gather(
            ctx.md.area_item_levels.get(),
            ctx.md.character_ranks.get(),
        )
        mysekai_gates = mysekai_gate_levels = None

    area_items = collect_user_area_item_effects(profile.get('userAreas') or [], area_item_levels)
    rank_bonus_map = {
        (int(row['characterId']), int(row['characterRank'])): row['power1BonusRate']
        for row in character_ranks
    }
    multi_unit_bonus = 0.0
    global_area_bonus = 0.0

    # 角色加成 = 区域道具 + 角色等级 + 烤森玩偶
    chara_bonus = {
        i: {
            'area_item': 0.0,
            'rank': 0.0,
            'fixture': 0.0,
        }
        for i in range(1, 27)
    }
    for item in area_items:
        target, value = get_area_item_target(item)
        if target == 'chara' and value in chara_bonus:
            chara_bonus[value]['area_item'] += item['power1BonusRate']
        elif target == 'all':
            # 全角色效果在图中单列，避免把它显示成每个角色的专属道具加成。
            global_area_bonus += item['power1BonusRate']
        elif target == 'multi_unit':
            multi_unit_bonus += item['power1BonusRate']
    for chara in (profile.get('userCharacters') or []):
        cid = int(chara['characterId'])
        crank = int(chara['characterRank'])
        if cid in chara_bonus:
            chara_bonus[cid]['rank'] += rank_bonus_map.get((cid, crank), 0.0)
    for fb in profile.get('userMysekaiFixtureGameCharacterPerformanceBonuses', []):
        cid = int(fb['gameCharacterId'])
        if cid in chara_bonus:
            chara_bonus[cid]['fixture'] += fb['totalBonusRate'] * 0.1

    # 组合与大门加成
    unit_bonus = {
        unit: {
            'area_item': 0.0,
            'gate': 0.0,
        }
        for unit in UNITS
    }
    for item in area_items:
        target, value = get_area_item_target(item)
        if target == 'unit' and value in unit_bonus:
            unit_bonus[value]['area_item'] += item['power1BonusRate']
    if has_gates:
        gate_specs = build_mysekai_gate_specs(mysekai_gates, mysekai_gate_levels)
        for unit, rate in get_mysekai_gate_bonus_rates(profile['userMysekaiGates'], gate_specs).items():
            unit_bonus[unit]['gate'] = rate

    # 属性加成 = 区域道具
    attr_bonus = {
        attr: {
            'area_item': 0.0,
        }
        for attr in CARD_ATTRS
    }
    for item in area_items:
        target, value = get_area_item_target(item)
        if target == 'attr' and value in attr_bonus:
            attr_bonus[value]['area_item'] += item['power1BonusRate']

    for bonus_row in chara_bonus.values():
        bonus_row['total'] = sum(bonus_row.values())
    for bonus_row in unit_bonus.values():
        bonus_row['total'] = sum(bonus_row.values())
    for bonus_row in attr_bonus.values():
        bonus_row['total'] = sum(bonus_row.values())

    return {
        "chara": chara_bonus,
        "unit": unit_bonus,
        "attr": attr_bonus,
        "multi_unit_bonus": multi_unit_bonus,
        "global_area_bonus": global_area_bonus,
    }


# ================================ 加成信息的当前区服上限 ================================ #
_DOLL_CAP_OPTIONAL_MD_TABLES = (
    "mysekaiFixtureGameCharacterGroups",
    "mysekaiFixtureGameCharacterGroupPerformanceBonuses",
    "mysekaiFixtures",
    "mysekaiBlueprints",
    "liveMissions",
    "liveMissionPeriods",
    "resourceBoxes",
    "materialExchangeSummaries",
)

# 按区服缓存玩偶解锁日程，保留当前表对象引用以对象身份 (is) 校验，避免热更新后地址复用。
_EDU_DOLL_SCHEDULE_CACHE: dict[str, tuple[tuple[object, ...], tuple[int, tuple[tuple[int, int, int], ...]]]] = {}


def _build_mysekai_doll_unlock_schedule(
    fg,
    fgpb,
    fixtures,
    blueprints,
    live_missions,
    live_mission_periods,
    resource_boxes,
    material_exchange_summaries,
    cap_limit: int,
) -> tuple[int, tuple[tuple[int, int, int], ...]] | None:
    """整理各角色玩偶加成的开放时间表：(系统封顶值, ((开放时间戳ms, 角色ID, 0.1%倍率), ...))。

    聚合常驻素描、月卡演出任务与白金券兑换三条开放路径，自动剔除未到时间或仅预载未排期的玩偶。
    任一依赖表类型不符合预期或无有效条目时返回 None，由调用方回退至系统封顶值。
    """
    if not (
        isinstance(fg, list)
        and isinstance(fgpb, list)
        and isinstance(fixtures, list)
        and isinstance(blueprints, list)
        and isinstance(live_missions, list)
        and isinstance(live_mission_periods, list)
        and isinstance(material_exchange_summaries, list)
        and isinstance(resource_boxes, (list, dict))
    ):
        return None

    bp_by_fid: dict[int, dict] = {}
    bp_id_to_fid: dict[int, int] = {}
    for bp in blueprints:
        if bp.get("mysekaiCraftType") == "mysekai_fixture" and bp.get("craftTargetId") is not None:
            fid = int(bp["craftTargetId"])
            bp_by_fid[fid] = bp
            if bp.get("id") is not None:
                bp_id_to_fid[int(bp["id"])] = fid

    grp_to_cids: dict[int, list[int]] = {}
    for row in fg:
        if row.get("groupId") is not None and row.get("gameCharacterId") is not None:
            grp_to_cids.setdefault(int(row["groupId"]), []).append(int(row["gameCharacterId"]))
    fgpb_by_id = {int(r["id"]): r for r in fgpb if r.get("id") is not None}

    linked: dict[int, int] = {}
    for f in fixtures:
        bid = f.get("mysekaiFixtureGameCharacterGroupPerformanceBonusId")
        if bid is not None and f.get("id") is not None:
            linked[int(f["id"])] = int(bid)
    if not linked:
        return None

    # 兼容 MasterDataManager 按 {purpose: {id: box}} 映射后的 dict 以及原始 list。
    def _iter_boxes(purpose_name: str):
        if isinstance(resource_boxes, dict):
            sub = resource_boxes.get(purpose_name)
            return sub.values() if isinstance(sub, dict) else ()
        return (rb for rb in resource_boxes if rb.get("resourceBoxPurpose") == purpose_name)

    rb_to_fids: dict[tuple[str, int], list[int]] = {}
    for purpose in ("mission_reward", "material_exchange"):
        for rb in _iter_boxes(purpose):
            rb_id = rb.get("id")
            if rb_id is None:
                continue
            fids: list[int] = []
            for det in (rb.get("details") or ()):
                rt = det.get("resourceType")
                rid = det.get("resourceId")
                if rid is None:
                    continue
                rid_i = int(rid)
                fid = bp_id_to_fid.get(rid_i) if rt == "mysekai_blueprint" else (rid_i if rt == "mysekai_fixture" else None)
                if fid in linked:
                    fids.append(fid)
            if fids:
                rb_to_fids[(purpose, int(rb_id))] = fids

    fid_earliest_ms: dict[int, int] = {}
    for fid in linked:
        bp = bp_by_fid.get(fid)
        if bp and bp.get("isEnableSketch"):
            fid_earliest_ms[fid] = 0

    period_start = {
        int(p["id"]): int(p["startAt"])
        for p in live_mission_periods
        if p.get("id") is not None and p.get("startAt") is not None
    }
    for lm in live_missions:
        pid = lm.get("liveMissionPeriodId")
        if pid is None or int(pid) not in period_start:
            continue
        st = period_start[int(pid)]
        for rew in (lm.get("rewards") or ()):
            rb_id = rew.get("resourceBoxId")
            if rb_id is None:
                continue
            for fid in rb_to_fids.get(("mission_reward", int(rb_id)), ()):
                if fid not in fid_earliest_ms or st < fid_earliest_ms[fid]:
                    fid_earliest_ms[fid] = st

    for mes in material_exchange_summaries:
        st = int(mes.get("startAt") or 0)
        for mx in (mes.get("materialExchanges") or ()):
            rb_id = mx.get("resourceBoxId")
            if rb_id is None:
                continue
            for fid in rb_to_fids.get(("material_exchange", int(rb_id)), ()):
                if fid not in fid_earliest_ms or st < fid_earliest_ms[fid]:
                    fid_earliest_ms[fid] = st

    entries: list[tuple[int, int, int]] = []
    for fid, start_ms in fid_earliest_ms.items():
        bonus_row = fgpb_by_id.get(linked[fid])
        if not bonus_row:
            continue
        rate = int(bonus_row.get("bonusRate") or 0)
        if rate <= 0:
            continue
        for cid in grp_to_cids.get(int(bonus_row.get("mysekaiFixtureGameCharacterGroupId", 0)), ()):
            entries.append((start_ms, cid, rate))
    if not entries:
        return None
    return int(cap_limit), tuple(entries)


def _get_cached_doll_unlock_schedule(
    region: str,
    tables: tuple[object, ...],
    cap_limit: int,
) -> tuple[int, tuple[tuple[int, int, int], ...]] | None:
    """按底层 MasterData 表对象身份缓存玩偶解锁日程，表热更新后自动重建。"""
    cached = _EDU_DOLL_SCHEDULE_CACHE.get(region)
    if (
        cached is not None
        and cached[1][0] == int(cap_limit)
        and len(cached[0]) == len(tables)
        and all(old is new for old, new in zip(cached[0], tables))
    ):
        return cached[1]
    built = _build_mysekai_doll_unlock_schedule(*tables, cap_limit)
    if built is not None:
        _EDU_DOLL_SCHEDULE_CACHE[region] = (tables, built)
    return built


def _query_dynamic_doll_caps(
    schedule: tuple[int, tuple[tuple[int, int, int], ...]],
    now_ms: int,
) -> dict[int, int]:
    """按指定时间戳汇总 26 名角色当前已开放的玩偶加成上限（0.1% 整数单位，封顶至系统上限）。"""
    cap_limit, entries = schedule
    caps = {cid: 0 for cid in range(1, 27)}
    for start_ms, cid, rate in entries:
        if start_ms <= now_ms and cid in caps:
            caps[cid] = min(cap_limit, caps[cid] + rate)
    return caps


async def get_power_bonus_display_limits(
    ctx: SekaiHandlerContext,
    profile: dict,
    *,
    now_ms: int | None = None,
) -> dict:
    """按本区服 MasterData 实装及当前开放时间计算图面强调上限，玩偶表缺失时回退系统封顶值。"""
    async def _load_optional(loader):
        try:
            return await loader()
        except Exception:
            return None

    fetched = await asyncio.gather(
        ctx.md.area_item_levels.get(),
        ctx.md.character_ranks.get(),
        _load_optional(lambda: ctx.md.mysekai_gates.get()),
        _load_optional(lambda: ctx.md.mysekai_gate_levels.get()),
        _load_optional(lambda: ctx.md.get('mysekaiFixtureGameCharacterPerformanceBonusLimit')),
        *(_load_optional(lambda n=name: ctx.md.get(n)) for name in _DOLL_CAP_OPTIONAL_MD_TABLES),
    )
    area_item_levels, character_ranks, mysekai_gates, mysekai_gate_levels, fixture_limit_obj = fetched[:5]
    doll_tables = tuple(fetched[5:])

    max_levels: dict[int, int] = {}
    for row in area_item_levels:
        item_id = row['areaItemId']
        max_levels[item_id] = max(max_levels.get(item_id, 0), row['level'])
    max_ranks: dict[int, dict] = {}
    for row in character_ranks:
        cid = row['characterId']
        if cid not in max_ranks or row['power1BonusRate'] > max_ranks[cid]['power1BonusRate']:
            max_ranks[cid] = row
    max_profile = {
        'userAreas': [{'areaItems': [{'areaItemId': item_id, 'level': level} for item_id, level in max_levels.items()]}],
        'userCharacters': list(max_ranks.values()),
    }
    if mysekai_gates and mysekai_gate_levels:
        gate_specs = build_mysekai_gate_specs(mysekai_gates, mysekai_gate_levels)
        max_profile['userMysekaiGates'] = [
            {'mysekaiGateId': gate_id, 'mysekaiGateLevel': gate['max_level']}
            for gate_id, gate in gate_specs.items() if gate['max_level']
        ]
    if isinstance(fixture_limit_obj, list):
        fixture_limit_obj = fixture_limit_obj[0] if fixture_limit_obj else None
    if isinstance(fixture_limit_obj, dict) and fixture_limit_obj.get('bonusRateLimit') is not None:
        cap_limit = int(fixture_limit_obj['bonusRateLimit'])
        region_key = getattr(ctx, "region", "default") or "default"
        schedule = (
            _get_cached_doll_unlock_schedule(region_key, doll_tables, cap_limit)
            if all(t is not None for t in doll_tables) else None
        )
        if schedule is not None:
            ref_now_ms = now_ms if now_ms is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
            dyn_caps = _query_dynamic_doll_caps(schedule, ref_now_ms)
            max_profile['userMysekaiFixtureGameCharacterPerformanceBonuses'] = [
                {'gameCharacterId': cid, 'totalBonusRate': dyn_caps[cid]} for cid in range(1, 27)
            ]
        else:
            max_profile['userMysekaiFixtureGameCharacterPerformanceBonuses'] = [
                {'gameCharacterId': cid, 'totalBonusRate': cap_limit} for cid in range(1, 27)
            ]
    return await get_user_power_bonus(ctx, max_profile)


def _resolve_wish_tree_meta(
    area_items: list[dict],
    area_item_levels: list[dict],
    profile: dict,
) -> dict | None:
    """从本区服 MasterData 识别想いの大樹（心愿树）定义与玩家当前等级，未实装时返回 None。"""
    tree_id = next(
        (int(row['areaItemId']) for row in area_item_levels if get_area_item_target(row)[0] == 'multi_unit'),
        None,
    )
    if tree_id is None:
        return None
    tree_item = next((x for x in area_items if int(x['id']) == tree_id), None)
    tree_name = tree_item['name'] if tree_item else '想いの大樹'
    asset_name = tree_item.get('assetbundleName') if tree_item else None
    max_lv = max(
        (int(row['level']) for row in area_item_levels if int(row['areaItemId']) == tree_id),
        default=0,
    )
    cur_lv = 0
    for area in (profile.get('userAreas') or []):
        for item in (area.get('areaItems') or []):
            if int(item.get('areaItemId', 0)) == tree_id:
                cur_lv = max(cur_lv, int(item.get('level', 0)))
    return {
        "id": tree_id,
        "name": tree_name,
        "asset_name": asset_name,
        "level": cur_lv,
        "max_level": max_lv,
    }


# 合成加成详情图片
async def compose_power_bonus_detail_image(
    ctx: SekaiHandlerContext,
    qid: int,
    *,
    profile_override: dict | None = None,
    bg: Any = None,
) -> Image.Image:
    """绘制综合力常驻加成详情图，并在已实装心愿树的区服追加底部心愿树面板。"""
    # 将区服上限计算（含动态玩偶表加载）与 Suite 网络拉取并发执行，冷启动开销与网络等待重叠。
    async def load_base_md_and_limits():
        return await asyncio.gather(
            ctx.md.area_items.get(),
            ctx.md.area_item_levels.get(),
            get_power_bonus_display_limits(ctx, {}),
        )

    if profile_override is not None:
        profile, err_msg = profile_override, ""
        area_items_md, area_item_levels_md, limits = await load_base_md_and_limits()
    else:
        bonus_filter = get_detailed_profile_card_filter(
            'userAreas',
            'userCharacters',
            'userMysekaiFixtureGameCharacterPerformanceBonuses',
            'userMysekaiGates',
        )
        profile_task = asyncio.create_task(
            get_detailed_profile(ctx, qid, filter=bonus_filter, raise_exc=True, strict=False)
        )
        md_task = asyncio.create_task(load_base_md_and_limits())
        try:
            profile, err_msg = await profile_task
        except Exception:
            md_task.cancel()
            await asyncio.gather(md_task, return_exceptions=True)
            raise
        area_items_md, area_item_levels_md, limits = await md_task

    required_keys = ('userGamedata', 'userDecks', 'upload_time', 'userCards', 'userAreas', 'userCharacters')
    missing = [key for key in required_keys if profile.get(key) is None]
    if missing:
        raise ReplyException(format_suite_missing_fields_error(ctx, profile, missing))

    bonus = await get_user_power_bonus(ctx, profile)
    chara_bonus = bonus['chara']
    unit_bonus = bonus['unit']
    attr_bonus = bonus['attr']

    tree_meta = _resolve_wish_tree_meta(area_items_md, area_item_levels_md, profile)
    tree_icon = None
    if tree_meta is not None:
        tree_icon = (
            await get_area_item_icon(ctx, tree_meta['asset_name'])
            if tree_meta.get('asset_name') else UNKNOWN_IMG
        )
        if tree_icon.mode == 'RGBA' and tree_icon.getbbox():
            tree_icon = tree_icon.crop(tree_icon.getbbox())

    def _is_max(val: float, maximum: float) -> bool:
        return maximum > 0 and val >= maximum - 0.0001

    all_chara_totals = [chara_bonus[cid]['total'] for cid in range(1, 27)]
    avg_chara = sum(all_chara_totals) / len(all_chara_totals)
    full_chara_cnt = sum(
        1 for cid in range(1, 27)
        if _is_max(chara_bonus[cid]['total'], limits['chara'][cid]['total'])
    )
    avg_unit = sum(unit_bonus[u]['total'] for u in UNITS) / len(UNITS)
    avg_attr = sum(attr_bonus[a]['total'] for a in CARD_ATTRS) / len(CARD_ATTRS)

    # 动态推导说明文字里的当前已开放上限，各角色玩偶上限不同时以区间表达。
    sample_chara_lim = limits['chara'][1]
    chara_limit_parts = [
        f"道具 {_fmt_pct_limit(sample_chara_lim['area_item'])}",
        f"角色等级 {_fmt_pct_limit(sample_chara_lim['rank'])}",
    ]
    doll_min = min(limits['chara'][cid]['fixture'] for cid in range(1, 27))
    doll_max = max(limits['chara'][cid]['fixture'] for cid in range(1, 27))
    if doll_max > 0:
        if abs(doll_max - doll_min) < 1e-4:
            chara_limit_parts.append(f"烤森玩偶 {_fmt_pct_limit(doll_max)}")
        else:
            chara_limit_parts.append(f"烤森玩偶 {_fmt_pct_limit(doll_min)}~{_fmt_pct_limit(doll_max)}")
    chara_limit_text = "上限：" + "   ".join(chara_limit_parts)

    sample_unit_lim = limits['unit'][UNITS[0]]
    if sample_unit_lim['gate'] > 0:
        unit_lim_text = (
            f"团体上限 {_fmt_pct_limit(sample_unit_lim['total'])}"
            f"（道具 {_fmt_pct_limit(sample_unit_lim['area_item'])} + 大门 {_fmt_pct_limit(sample_unit_lim['gate'])}）"
        )
    else:
        unit_lim_text = f"团体上限 {_fmt_pct_limit(sample_unit_lim['total'])}"

    # 从 MasterData 按道具分别取满级再求和，拆分属性花与属性树的单属性上限，兼容未来扩档。
    area_id_by_item = {int(item['id']): int(item['areaId']) for item in area_items_md}
    item_max_rate: dict[tuple[int, str, int], float] = {}
    for row in area_item_levels_md:
        target, attr_val = get_area_item_target(row)
        if target != 'attr' or not attr_val:
            continue
        aid = int(row['areaItemId'])
        area_id = area_id_by_item.get(aid)
        if area_id not in (FLOWER_AREA_ID, TREE_AREA_ID):
            continue
        k = (area_id, attr_val, aid)
        rate = float(row['power1BonusRate'])
        if rate > item_max_rate.get(k, 0.0):
            item_max_rate[k] = rate
    flower_max_by_attr: dict[str, float] = {}
    tree_max_by_attr: dict[str, float] = {}
    for (area_id, attr_val, _), rate in item_max_rate.items():
        if area_id == FLOWER_AREA_ID:
            flower_max_by_attr[attr_val] = flower_max_by_attr.get(attr_val, 0.0) + rate
        elif area_id == TREE_AREA_ID:
            tree_max_by_attr[attr_val] = tree_max_by_attr.get(attr_val, 0.0) + rate
    sample_attr_lim = limits['attr'][CARD_ATTRS[0]]['total']
    sample_flower_lim = flower_max_by_attr.get(CARD_ATTRS[0], 0.0)
    sample_tree_lim = tree_max_by_attr.get(CARD_ATTRS[0], 0.0)
    if sample_flower_lim > 0 and sample_tree_lim > 0:
        attr_lim_text = (
            f"属性上限 {_fmt_pct_limit(sample_attr_lim)}"
            f"（花 {_fmt_pct_limit(sample_flower_lim)} + 树 {_fmt_pct_limit(sample_tree_lim)}）"
        )
    else:
        attr_lim_text = f"属性上限 {_fmt_pct_limit(sample_attr_lim)}"
    unit_attr_limit_text = f"{unit_lim_text}   {attr_lim_text}"

    # 批量在工作线程渲染 5 条属性刻度条及（如有）2 条心愿树刻度条。
    aw = (_EDU_INNER_W - 48) // 5
    attr_bar_w = aw - 24
    bar_specs = []
    for attr in CARD_ATTRS:
        cap = max(limits['attr'][attr]['total'], 0.0001)
        bar_specs.append((f"attr_{attr}", attr_bonus[attr]['total'] / cap, attr_bar_w, 8, _EDU_ATTR_BAR_COLORS[attr], 4))
    if tree_meta is not None:
        g_max = max(limits['global_area_bonus'], 0.0001)
        m_max = max(limits['multi_unit_bonus'], 0.0001)
        bar_specs.append(("tree_global", bonus['global_area_bonus'] / g_max, 370, 9, _EDU_COL_BLUE_BAR, 5))
        bar_specs.append(("tree_multi", bonus['multi_unit_bonus'] / m_max, 370, 9, _EDU_COL_VIOLET_BAR, 5))
    bars, _ = await run_in_pool_until_complete(_render_edu_graphics_batch, bar_specs, ())

    canvas_bg = bg if bg is not None else SEKAI_BLUE_BG
    with Canvas(bg=canvas_bg).set_padding(BG_PADDING) as canvas:
        with VSplit().set_w(_EDU_PANEL_W).set_sep(14).set_content_align("lt").set_item_align("lt"):
            await get_detailed_profile_card(ctx, profile, err_msg)

            # 顶部常驻加成总览（严格 4 瓦片两行大字：实装心愿树时第 4 格替换为想いの大樹）
            with VSplit().set_w(_EDU_PANEL_W).set_padding((22, 15)).set_sep(12).set_bg(roundrect_bg()).set_item_align("l"):
                _edu_section_header("综合力常驻加成总览", "绿色表示该项已达当前已开放上限")
                all_chara_full = (full_chara_cnt == 26)
                all_unit_full = all(_is_max(unit_bonus[u]['total'], limits['unit'][u]['total']) for u in UNITS)
                all_attr_full = all(_is_max(attr_bonus[a]['total'], limits['attr'][a]['total']) for a in CARD_ATTRS)
                # 顶部瓦片仅在整项全部达上限时标绿，与右上角图例语义保持一致。
                chara_tile_col = _EDU_COL_JADE if all_chara_full else _EDU_COL_BLUE
                unit_tile_col = _EDU_COL_JADE if all_unit_full else _EDU_COL_VIOLET
                attr_tile_col = _EDU_COL_JADE if all_attr_full else _EDU_COL_AMBER
                if tree_meta is not None:
                    tree_lv, tree_max_lv = tree_meta['level'], tree_meta['max_level']
                    tree_tile_col = (
                        _EDU_COL_JADE if (tree_max_lv > 0 and tree_lv >= tree_max_lv)
                        else (_EDU_INK_4 if tree_lv == 0 else _EDU_COL_VIOLET)
                    )
                    tiles = (
                        ("角色平均加成", f"{avg_chara:.1f}%", chara_tile_col),
                        ("团体平均加成", f"{avg_unit:.1f}%", unit_tile_col),
                        ("属性平均加成", f"{avg_attr:.1f}%", attr_tile_col),
                        (tree_meta['name'], f"Lv.{tree_lv} / {tree_max_lv}", tree_tile_col),
                    )
                else:
                    full_cnt_col = _EDU_COL_JADE if all_chara_full else (_EDU_INK_4 if full_chara_cnt == 0 else _EDU_INK_1)
                    tiles = (
                        ("角色平均加成", f"{avg_chara:.1f}%", chara_tile_col),
                        ("满加成角色", f"{full_chara_cnt} / 26 人", full_cnt_col),
                        ("团体平均加成", f"{avg_unit:.1f}%", unit_tile_col),
                        ("属性平均加成", f"{avg_attr:.1f}%", attr_tile_col),
                    )
                tw = (_EDU_INNER_W - 36) // 4
                with HSplit().set_w(_EDU_INNER_W).set_sep(12).set_item_align("c").set_content_align("l"):
                    for label, val, col in tiles:
                        with VSplit().set_w(tw).set_padding((12, 12)).set_sep(5).set_content_align("c").set_item_align("c").set_bg(RoundRectBg(_EDU_CARD_BG, 10)):
                            _edu_otext(label, 14, False, _EDU_INK_3)
                            _edu_otext(val, 24, True, col)

            # 角色个人加成（按六大组合分组，组间留白 22px）
            col_w = (_EDU_INNER_W - 14) // 2
            with VSplit().set_w(_EDU_PANEL_W).set_padding((22, 18)).set_sep(16).set_bg(roundrect_bg()).set_item_align("l"):
                _edu_section_header("角色个人加成", chara_limit_text)
                with VSplit().set_w(_EDU_INNER_W).set_sep(22).set_item_align("l"):
                    for uname, ukey, cids in _EDU_UNIT_DISPLAY_SPECS:
                        with VSplit().set_w(_EDU_INNER_W).set_sep(7).set_item_align("l"):
                            with HSplit().set_h(26).set_sep(8).set_item_align("c"):
                                ImageBox(get_unit_icon(ukey), size=(22, 22), use_alphablend=True)
                                _edu_otext(uname, 16, True, _EDU_INK_1)
                            with Grid(col_count=2).set_sep(14, 7):
                                for cid in cids:
                                    cb = chara_bonus[cid]
                                    cl = limits['chara'][cid]
                                    tot_full = _is_max(cb['total'], cl['total'])
                                    ai_full = _is_max(cb['area_item'], cl['area_item'])
                                    cr_full = _is_max(cb['rank'], cl['rank'])
                                    doll_full = _is_max(cb['fixture'], cl['fixture'])
                                    doll_col = _EDU_COL_JADE if doll_full else (_EDU_INK_4 if cb['fixture'] <= 0 else _EDU_INK_2)
                                    with HSplit().set_w(col_w).set_padding((12, 9)).set_sep(0).set_item_align("c").set_bg(
                                        RoundRectBg(_EDU_CARD_BG_GREEN if tot_full else _EDU_CARD_BG, 9)
                                    ):
                                        ImageBox(get_chara_icon_by_chara_id(cid), size=(34, 34))
                                        Spacer(w=10)
                                        _edu_cell(f"{cb['total']:.1f}%", 82, 26, 22, True, "r", _EDU_COL_JADE if tot_full else _EDU_INK_1)
                                        Spacer(w=10)
                                        _edu_cell(f"道具 {cb['area_item']:.1f}%", 132, 24, 16, ai_full, "r", _EDU_COL_JADE if ai_full else _EDU_INK_2)
                                        Spacer(w=10)
                                        _edu_cell(f"CR {cb['rank']:.1f}%", 99, 24, 16, cr_full, "r", _EDU_COL_JADE if cr_full else _EDU_INK_2)
                                        Spacer(w=10)
                                        _edu_cell(f"玩偶 {cb['fixture']:.1f}%", 120, 24, 16, doll_full, "r", doll_col)

            # 团体与属性加成
            with VSplit().set_w(_EDU_PANEL_W).set_padding((22, 16)).set_sep(12).set_bg(roundrect_bg()).set_item_align("l"):
                _edu_section_header("团体与属性加成", unit_attr_limit_text)
                uw = (_EDU_INNER_W - 24) // 3
                with Grid(col_count=3).set_sep(12, 8):
                    for ukey in UNITS:
                        ub = unit_bonus[ukey]
                        ul = limits['unit'][ukey]
                        u_full = _is_max(ub['total'], ul['total'])
                        ua_full = _is_max(ub['area_item'], ul['area_item'])
                        ug_full = _is_max(ub['gate'], ul['gate'])
                        ug_col = _EDU_COL_JADE if ug_full else (_EDU_INK_4 if ub['gate'] <= 0 else _EDU_INK_2)
                        with HSplit().set_w(uw).set_padding((12, 10)).set_sep(0).set_item_align("c").set_bg(
                            RoundRectBg(_EDU_CARD_BG_GREEN if u_full else _EDU_CARD_BG, 9)
                        ):
                            ImageBox(get_unit_icon(ukey), size=(28, 28))
                            Spacer(w=7)
                            _edu_cell(f"{ub['total']:.1f}%", 74, 26, 21, True, "r", _EDU_COL_JADE if u_full else _EDU_INK_1)
                            Spacer(w=6)
                            _edu_cell(f"道具 {ub['area_item']:.1f}%", 112, 24, 16, ua_full, "r", _EDU_COL_JADE if ua_full else _EDU_INK_2)
                            Spacer(w=5)
                            _edu_cell(f"大门 {ub['gate']:.1f}%", 94, 24, 16, ug_full, "r", ug_col)

                with HSplit().set_w(_EDU_INNER_W).set_sep(12).set_item_align("c").set_content_align("c"):
                    for attr in CARD_ATTRS:
                        val = attr_bonus[attr]['total']
                        cap = limits['attr'][attr]['total']
                        a_full = _is_max(val, cap)
                        rem = max(0.0, cap - val)
                        with VSplit().set_w(aw).set_padding((12, 10)).set_sep(7).set_bg(
                            RoundRectBg(_EDU_CARD_BG_GREEN if a_full else _EDU_CARD_BG, 9)
                        ).set_item_align("l"):
                            _edu_lr_row(
                                attr_bar_w,
                                lambda a=attr, v=val, fl=a_full: (
                                    ImageBox(get_attr_icon(a), size=(24, 24)),
                                    _edu_otext(f"{v:.1f}%", 20, True, _EDU_COL_JADE if fl else _EDU_INK_1),
                                ),
                                lambda fl=a_full, r=rem: (
                                    _edu_otext("已满", 14, True, _EDU_COL_JADE)
                                    if fl else _edu_otext(f"差 {r:.1f}%", 14, False, _EDU_INK_3)
                                ),
                                row_h=26,
                            )
                            ImageBox(bars[f"attr_{attr}"], size=(attr_bar_w, 8))

            # 心愿树（想いの大樹）常驻面板：区服 MasterData 已实装时始终展示（含 Lv.0）
            if tree_meta is not None:
                tree_name = tree_meta['name']
                tree_title = tree_name if "心愿" in tree_name else f"{tree_name}（心愿树）"
                tree_lv, tree_max_lv = tree_meta['level'], tree_meta['max_level']
                tree_full = tree_max_lv > 0 and tree_lv >= tree_max_lv
                g_val, g_max = bonus['global_area_bonus'], limits['global_area_bonus']
                m_val, m_max = bonus['multi_unit_bonus'], limits['multi_unit_bonus']
                g_full = _is_max(g_val, g_max)
                m_full = _is_max(m_val, m_max)
                g_rem = max(0.0, g_max - g_val)
                m_rem = max(0.0, m_max - m_val)

                tag_fg = _EDU_COL_JADE if tree_full else (_EDU_COL_VIOLET if tree_lv > 0 else _EDU_INK_3)
                tag_bg = _EDU_TAG_OK_BG if tree_full else (_EDU_TAG_VIOLET_BG if tree_lv > 0 else _EDU_TAG_MUTED_BG)

                with VSplit().set_w(_EDU_PANEL_W).set_padding((22, 16)).set_sep(12).set_bg(roundrect_bg()).set_item_align("l"):
                    _edu_section_header(tree_title, "不计入上方单角色固定合计")
                    with HSplit().set_w(_EDU_INNER_W).set_sep(12).set_item_align("c"):
                        with HSplit().set_size((248, 92)).set_padding((14, 12)).set_sep(12).set_item_align("c").set_content_align("l").set_bg(
                            RoundRectBg(_EDU_CARD_BG_GREEN if tree_full else _EDU_CARD_BG, 10)
                        ):
                            ImageBox(tree_icon, size=(58, 58), image_size_mode="fit")
                            with VSplit().set_sep(5).set_item_align("l"):
                                _edu_otext(tree_name, 18, True, _EDU_INK_1)
                                _edu_soft_tag(f"Lv.{tree_lv} / {tree_max_lv}", tag_fg, tag_bg, 13, (8, 2))
                        with VSplit().set_size((402, 92)).set_padding((16, 12)).set_sep(7).set_bg(
                            RoundRectBg(_EDU_CARD_BG_GREEN if g_full else _EDU_CARD_BG, 10)
                        ).set_item_align("l").set_content_align("c"):
                            _edu_lr_row(
                                370,
                                lambda: _edu_otext("全角色常驻加成", 15, True, _EDU_INK_1),
                                lambda: _edu_otext(
                                    f"+{g_val:.1f}% / {g_max:.1f}%",
                                    20, True, _EDU_COL_JADE if g_full else (_EDU_COL_BLUE if g_val > 0 else _EDU_INK_4),
                                ),
                                row_h=24,
                            )
                            ImageBox(bars["tree_global"], size=(370, 9))
                            _edu_otext(
                                "已达当前等级上限" if g_full else f"全部编组无条件生效，距离满级还差 {g_rem:.1f}%",
                                13, False, _EDU_COL_JADE if g_full else _EDU_INK_3,
                            )
                        with VSplit().set_size((402, 92)).set_padding((16, 12)).set_sep(7).set_bg(
                            RoundRectBg(_EDU_CARD_BG_GREEN if m_full else _EDU_CARD_BG, 10)
                        ).set_item_align("l").set_content_align("c"):
                            _edu_lr_row(
                                370,
                                lambda: _edu_otext("混团额外加成", 15, True, _EDU_INK_1),
                                lambda: _edu_otext(
                                    f"+{m_val:.1f}% / {m_max:.1f}%",
                                    20, True, _EDU_COL_JADE if m_full else (_EDU_COL_VIOLET if m_val > 0 else _EDU_INK_4),
                                ),
                                row_h=24,
                            )
                            ImageBox(bars["tree_multi"], size=(370, 9))
                            _edu_otext(
                                "已达当前等级上限" if m_full else f"编组含 2 个及以上组合时触发，距离满级还差 {m_rem:.1f}%",
                                13, False, _EDU_COL_JADE if m_full else _EDU_INK_3,
                            )

    add_watermark(canvas, get_redesigned_watermark())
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

