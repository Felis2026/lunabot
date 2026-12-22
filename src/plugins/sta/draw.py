"""群聊消息统计、词云与活跃趋势的绘图模块。"""

from datetime import datetime, timedelta
import io
import math
from pathlib import Path
import threading
from typing import Optional

import jieba
import jieba.posseg as pseg
import matplotlib
from matplotlib.backends.backend_agg import FigureCanvasAgg
import matplotlib.dates as mdates
from matplotlib.figure import Figure
from PIL import Image, ImageDraw
import wordcloud

from ..utils import *

config = Config("sta")
logger = get_logger("Sta")
file_db = get_file_db("data/sta/db.json", logger)

FONT_NAME = global_config.get("font.name")
FONT_PATH = global_config.get("font.path")

matplotlib.rcParams["font.family"] = [FONT_NAME]
matplotlib.rcParams["axes.unicode_minus"] = False

STA_BG_PRESET = "sekai.bg_preset.blue"
STA_BG_PADDING = 20
STA_PANEL_WIDTH = 840
STA_GLASS_OUTER = (255, 255, 255, 100)
STA_GLASS_CARD = (255, 255, 255, 130)
STA_GLASS_RADIUS = 10
STA_CHIP_BG = (255, 255, 255, 155)
STA_TAG_CHIP_BG = (255, 255, 255, 190)
STA_WORD_CHIP_BG = (222, 239, 255, 210)
STA_WORD_CHIP_INK = (20, 96, 176, 255)
STA_INK_PRIMARY = (22, 22, 22, 255)
STA_INK_BODY = (48, 48, 48, 255)
STA_INK_MUTED = (96, 100, 108, 255)
STA_DIVIDER_COLOR = (0, 0, 0, 22)

# 兼顾色相区分度与明暗柔和度，末项固定用于“其他”合并扇区。
STA_PIE_PALETTE = (
    (78, 148, 224, 255),
    (114, 179, 240, 255),
    (82, 184, 178, 255),
    (124, 134, 224, 255),
    (235, 168, 92, 255),
    (146, 198, 136, 255),
    (228, 132, 156, 255),
    (165, 142, 218, 255),
    (168, 178, 192, 255),
)
STA_WC_PALETTE = (
    (28, 78, 168),
    (38, 108, 196),
    (56, 134, 206),
    (76, 120, 170),
    (92, 112, 144),
)

last_userwords = []
jieba_inited = False
_jieba_lock = threading.Lock()
STA_AVATAR_DOWNLOAD_TIMEOUT_SECONDS = 8.0


def _sta_text_style(size: int, bold: bool = False, color=STA_INK_PRIMARY) -> TextStyle:
    return TextStyle(DEFAULT_BOLD_FONT if bold else DEFAULT_FONT, size, color)


def _style_bar_axes(ax, ylabel: str = "消息数") -> None:
    """统一柱状图坐标轴样式，隐藏上右边框并添加柔和横向网格。"""
    ax.grid(axis="y", linestyle="--", linewidth=0.6, color="#64748B", alpha=0.25)
    ax.set_axisbelow(True)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color("#64748B")
        ax.spines[spine].set_alpha(0.35)
        ax.spines[spine].set_linewidth(0.8)
    ax.tick_params(axis="both", labelsize=9, colors="#334155", length=3)
    if ylabel:
        ax.set_ylabel(ylabel, fontsize=9.5, color="#334155")


# ================================ 发言分布环形图 ================================ #

def _compute_pie_slices(recs, topk_user: list[int], topk_name: list[str]):
    """汇总前排成员与合并后的其他成员发言占比，不修改调用方列表。"""
    users = list(topk_user)
    names = list(topk_name)
    topk_set = set(users)
    user_count = Counter()
    other_count = 0
    other_users = set()

    for rec in recs:
        uid = rec["user_id"]
        if uid in topk_set:
            user_count.inc(uid)
        else:
            other_count += 1
            other_users.add(int(uid))

    counts = [user_count.get(u) for u in users]
    total = sum(counts) + other_count
    if total <= 0:
        return [], [], [], [], 0

    rate_threshold = 0.03
    while counts and counts[-1] / total < rate_threshold:
        cnt = counts.pop()
        uid = int(users.pop())
        names.pop()
        if cnt > 0:
            other_count += cnt
            other_users.add(uid)

    if other_count > 0:
        counts.append(other_count)
        users.append("其他")
        names.append(f"其他({len(other_users)})")

    rates = [c / total for c in counts]
    return users, names, counts, rates, total


def _render_donut_ring(pie_users, pie_rates, radius: int, inner_r: int, supersample: int = 3):
    """生成抗锯齿环形图与各扇区中点角度，按顺时针自顶部排布。"""
    diameter = radius * 2
    scaled = diameter * supersample
    ring = Image.new("RGBA", (scaled, scaled), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ring)

    cur_angle = -90.0
    mid_angles = []
    for i, rate in enumerate(pie_rates):
        span = rate * 360.0
        color = STA_PIE_PALETTE[-1] if pie_users[i] == "其他" else STA_PIE_PALETTE[i % (len(STA_PIE_PALETTE) - 1)]
        draw.pieslice(
            (0, 0, scaled - 1, scaled - 1),
            start=cur_angle,
            end=cur_angle + span,
            fill=color,
            outline=(255, 255, 255, 220),
            width=2 * supersample,
        )
        mid_angles.append(cur_angle + span / 2.0)
        cur_angle += span

    center = radius * supersample
    inner_scaled = inner_r * supersample
    draw.ellipse(
        (center - inner_scaled, center - inner_scaled, center + inner_scaled, center + inner_scaled),
        fill=(255, 255, 255, 195),
    )
    try:
        return ring.resize((diameter, diameter), Image.Resampling.LANCZOS), mid_angles
    finally:
        ring.close()


def _layout_pie_labels(mid_angles: list[float], cx: int, cy: int, radius: int, pie_h: int):
    """按左右半区分配外圈标签位置并执行纵向防重叠偏移，避免小扇区紧挨碰撞。"""
    side_items = {"l": [], "r": []}
    for i, mid in enumerate(mid_angles):
        rad = math.radians(mid)
        anchor = "l" if math.cos(rad) >= 0 else "r"
        lx = int(cx + (radius + 26) * math.cos(rad))
        ly = int(cy + (radius + 24) * math.sin(rad))
        side_items[anchor].append([i, lx, ly])

    min_gap = 40
    min_y, max_y = 22, pie_h - 22
    placed = []
    for anchor, items in side_items.items():
        items.sort(key=lambda it: it[2])
        for k in range(1, len(items)):
            if items[k][2] - items[k - 1][2] < min_gap:
                items[k][2] = items[k - 1][2] + min_gap
        if items and items[-1][2] > max_y:
            overflow = items[-1][2] - max_y
            for it in items:
                it[2] -= overflow
        for k in range(len(items) - 2, -1, -1):
            if items[k + 1][2] - items[k][2] < min_gap:
                items[k][2] = items[k + 1][2] - min_gap
        if items and items[0][2] < min_y:
            shift = min_y - items[0][2]
            for it in items:
                it[2] += shift
        for idx, lx, ly in items:
            # 贴近 12 点或 6 点方向时横向再推开一点，避免胶囊压在圆环上沿。
            lx = max(lx, cx + 26) if anchor == "l" else min(lx, cx - 26)
            placed.append((idx, anchor, lx, int(ly)))
    return placed


async def _fetch_pie_avatars(
    gid,
    pie_users,
    *,
    timeout: Optional[float] = None,
) -> dict[int, Optional[Image.Image]]:
    """并发下载环形图所需头像，单个请求超时或失败时返回 None 回退为色点标记。"""
    bot = await aget_group_bot(gid, raise_exc=False)
    if bot is None:
        return {}
    target_uids = [uid for uid in pie_users if uid != "其他"]
    if not target_uids:
        return {}
    effective_timeout = STA_AVATAR_DOWNLOAD_TIMEOUT_SECONDS if timeout is None else timeout

    async def fetch_one(uid) -> tuple[int, Optional[Image.Image]]:
        try:
            img = await asyncio.wait_for(download_avatar(bot, uid, circle=True), timeout=effective_timeout)
            return uid, img
        except asyncio.TimeoutError:
            logger.warning(f"获取{uid}头像超时({effective_timeout:.1f}s)，回退色点标记")
            return uid, None
        except Exception:
            logger.print_exc(f"获取{uid}头像失败")
            return uid, None

    results = await asyncio.gather(*(fetch_one(uid) for uid in target_uids))
    return dict(results)


def _build_pie_frame(
    pie_users,
    pie_names,
    pie_counts,
    pie_rates,
    total_msgs: int,
    ring_img: Image.Image,
    mid_angles: list[float],
    avatars: dict[int, Optional[Image.Image]],
    *,
    width: int = STA_PANEL_WIDTH - 40,
    height: int = 388,
) -> Frame:
    """在当前布局容器内构建环形发言分布 Frame，供单日与长周期统计复用。"""
    cx, cy = width // 2, height // 2 + 6
    radius, inner_r = 140, 58
    placed_labels = _layout_pie_labels(mid_angles, cx, cy, radius, height)
    tag_chip_bg = RoundRectBg(STA_TAG_CHIP_BG, 8)

    with Frame().set_size((width, height)) as frame:
        ImageBox(ring_img, use_alphablend=True).set_offset((cx, cy)).set_offset_anchor("c")
        with VSplit().set_sep(2).set_item_align("c").set_offset((cx, cy)).set_offset_anchor("c"):
            TextBox(f"{total_msgs}", _sta_text_style(22, bold=True))
            TextBox("总消息", _sta_text_style(12, color=STA_INK_MUTED))

        for i, mid in enumerate(mid_angles):
            if pie_rates[i] < 0.055:
                continue
            rad = math.radians(mid)
            px = int(cx + (inner_r + radius) * 0.52 * math.cos(rad))
            py = int(cy + (inner_r + radius) * 0.52 * math.sin(rad))
            TextBox(
                f"{int(pie_rates[i] * 100 + 0.5)}%",
                _sta_text_style(13, bold=True, color=(255, 255, 255, 255)),
            ).set_offset((px, py)).set_offset_anchor("c")

        for i, anchor, lx, ly in placed_labels:
            uid = pie_users[i]
            col = STA_PIE_PALETTE[-1] if uid == "其他" else STA_PIE_PALETTE[i % (len(STA_PIE_PALETTE) - 1)]
            av = avatars.get(uid) if uid != "其他" else None
            with HSplit().set_padding((8, 4)).set_sep(6).set_item_align("c").set_bg(tag_chip_bg).set_offset((lx, ly)).set_offset_anchor(anchor):
                if av is not None:
                    ImageBox(av, size=(26, 26), use_alphablend=True)
                else:
                    Spacer(10, 10).set_bg(RoundRectBg(col, 5))
                TextBox(truncate(pie_names[i], 10), _sta_text_style(14, bold=True), optical_center=True)
                TextBox(f"{pie_counts[i]}", _sta_text_style(13, color=STA_INK_MUTED), optical_center=True)

    return frame


async def get_pie_frame(gid, date_str, recs, topk_user: list[int], topk_name: list[str],
                        *, width: int = STA_PANEL_WIDTH - 40, height: int = 388) -> Frame:
    """构建环形发言分布控件，保留原有异步接口以便在布局上下文内调用。"""
    logger.info("开始绘制发言分布环形图")
    pie_users, pie_names, pie_counts, pie_rates, total_msgs = _compute_pie_slices(recs, topk_user, topk_name)
    ring_img, mid_angles = _render_donut_ring(pie_users, pie_rates, 140, 58)
    avatars = await _fetch_pie_avatars(gid, pie_users)
    return _build_pie_frame(
        pie_users, pie_names, pie_counts, pie_rates, total_msgs,
        ring_img, mid_angles, avatars, width=width, height=height,
    )


# ================================ 词云与词典 ================================ #

def _apply_jieba_dict_locked(userwords: list[str], stopwords: list[str]) -> None:
    """在持有 _jieba_lock 的前提下完成词典初始化与用户词加载。"""
    global last_userwords, jieba_inited
    jieba.initialize()
    for word in last_userwords:
        jieba.del_word(word)
    jieba.load_userdict(io.StringIO("\n".join(f"{word} n" for word in userwords)))
    last_userwords = list(userwords)
    jieba_inited = True
    logger.info(f"jieba已重置 用户词数:{len(userwords)} 停用词数:{len(stopwords)}")


def _read_normalized_word_lists() -> tuple[list[str], list[str]]:
    """在主协程读取并归一化词表写回 file_db，供后台线程只读使用。"""
    raw_userwords = file_db.get("userwords", [])
    raw_stopwords = file_db.get("stopwords", [])
    stopwords = list(set(word.strip() for word in raw_stopwords if word.strip() != ""))
    stop_set = set(stopwords)
    userwords = list(set(word.strip() for word in raw_userwords if word.strip() not in stop_set and word.strip() != ""))
    if userwords != raw_userwords:
        file_db.set("userwords", userwords)
    if stopwords != raw_stopwords:
        file_db.set("stopwords", stopwords)
    return userwords, stopwords


def reset_jieba():
    """根据数据库中的自定义词和停用词重新初始化结巴分词词典。"""
    userwords, stopwords = _read_normalized_word_lists()
    with _jieba_lock:
        _apply_jieba_dict_locked(userwords, stopwords)


def init_jieba():
    if not jieba_inited:
        reset_jieba()


def _snapshot_word_filters() -> tuple[frozenset[str], frozenset[str]]:
    """在主协程读取只读词表快照，把耗时的 jieba 词典首次加载留给后台线程。"""
    userwords, stopwords = _read_normalized_word_lists()
    return frozenset(userwords), frozenset(stopwords)


def _format_word_contrib(
    word: str,
    top_users: list[tuple],
    total_word_count: int,
    uid_to_name: dict,
    max_row_width: int = STA_PANEL_WIDTH - 40,
) -> str:
    """按可用行宽排布热词贡献成员，优先完整展示常见长度昵称，仅超宽时逐步收紧截断。"""
    word_font = get_font(DEFAULT_BOLD_FONT, 14)
    contrib_font = get_font(DEFAULT_FONT, 15)
    chip_w = get_text_width(word_font, word) + 26
    avail_w = max(240, max_row_width - chip_w - 16)

    named_items = []
    for uid, count in top_users:
        member_name = uid_to_name.get(uid, "")
        if member_name:
            named_items.append((member_name, int(count / total_word_count * 100)))
    if not named_items:
        return ""

    # 优先允许最多 6 个汉字完整显示，仅在整行宽度不足时逐级收缩或减少末尾项。
    for limit in (12, 10, 8):
        text = "　".join(f"{truncate(name, limit)} {pct}%" for name, pct in named_items)
        if get_text_width(contrib_font, text) <= avail_w:
            return text
    kept = list(named_items)
    while len(kept) > 1:
        kept.pop()
        text = "　".join(f"{truncate(name, 10)} {pct}%" for name, pct in kept)
        if get_text_width(contrib_font, text) <= avail_w:
            return text
    return f"{truncate(kept[0][0], 10)} {kept[0][1]}%"


def _build_wordcloud_data(
    recs,
    users,
    names,
    *,
    userwords: Optional[frozenset[str]] = None,
    stopwords: Optional[frozenset[str]] = None,
) -> Tuple[Image.Image, list[tuple[str, str]]]:
    """生成 2 倍分辨率全横向词云及前三热词的成员贡献行列表。"""
    logger.info("开始绘制词云图")
    if userwords is None or stopwords is None:
        userwords, stopwords = _snapshot_word_filters()

    all_words: dict[str, int] = {}
    word_user_count: dict[str, dict] = {}
    # 持锁完成首次词典加载与切词，避免在事件循环阻塞加载也防止并发重置词典竞态。
    with _jieba_lock:
        if not jieba_inited:
            _apply_jieba_dict_locked(list(userwords), list(stopwords))
        for rec in recs:
            msg = extract_text(rec["msg"])
            nouns = []
            for word, flag in pseg.cut(msg):
                if word in userwords or (flag.startswith("n") and word not in stopwords and len(word) > 1):
                    nouns.append(word)
            for noun in nouns:
                all_words[noun] = all_words.get(noun, 0) + 1
                user_map = word_user_count.setdefault(noun, {})
                uid = rec["user_id"]
                user_map[uid] = user_map.get(uid, 0) + 1

    word_topk = 3
    word_user_topk = 4
    topk_words = [w for w, _ in sorted(all_words.items(), key=lambda x: x[1], reverse=True)[:word_topk]]
    uid_to_name = dict(zip(users, names))

    rank_rows: list[tuple[str, str]] = []
    for word in topk_words:
        top_u = sorted(word_user_count[word].items(), key=lambda x: x[1], reverse=True)[:word_user_topk]
        contrib = _format_word_contrib(word, top_u, all_words[word], uid_to_name)
        if contrib:
            rank_rows.append((word, contrib))

    freq_source = all_words if all_words else {"暂无热词": 1}

    def sekai_word_color(word, font_size, position, orientation, random_state=None, **kwargs):
        idx = 0 if font_size >= 62 else (1 if font_size >= 44 else (2 if font_size >= 30 else (3 if font_size >= 22 else 4)))
        r, g, b = STA_WC_PALETTE[idx]
        return f"rgb({r}, {g}, {b})"

    wc = wordcloud.WordCloud(
        font_path=FONT_PATH,
        background_color=None,
        width=800,
        height=280,
        max_words=90,
        max_font_size=84,
        min_font_size=16,
        prefer_horizontal=1.0,
        random_state=42,
        color_func=sekai_word_color,
        mode="RGBA",
    )
    wc.generate_from_frequencies(freq_source)
    return wc.to_image(), rank_rows


def draw_wordcloud(gid, date_str, recs, users, names) -> Tuple[Image.Image, str]:
    """保留兼容签名，返回词云图像与格式化热词贡献文本。"""
    img, rank_rows = _build_wordcloud_data(recs, users, names)
    text = "\n".join(f"[{word}]  {contrib}" for word, contrib in rank_rows)
    return img, text


# ================================ 活跃柱状图 ================================ #

def draw_plot(gid, date_str, ax, recs, interval, topk_user, topk_name):
    """在指定坐标轴绘制全天分时段消息与图片消息柱状图。"""
    logger.info("开始绘制分时段活跃图")
    n_bins = max(1, int(24 * 60 / interval))
    all_bins = [0] * n_bins
    img_bins = [0] * n_bins

    for rec in recs:
        t = rec["time"]
        idx = int((t.hour * 60 + t.minute) / interval)
        if 0 <= idx < n_bins:
            all_bins[idx] += 1
            if has_image(rec["msg"]):
                img_bins[idx] += 1

    xs = [datetime.strptime("00:00", "%H:%M") + timedelta(minutes=interval * i) for i in range(n_bins)]
    bar_w = timedelta(minutes=interval * 0.82)
    ax.bar(xs, all_bins, width=bar_w, align="edge", color="#6BA8E5", alpha=0.88, label="全部消息", edgecolor="none")
    ax.bar(xs, img_bins, width=bar_w, align="edge", color="#2659A8", alpha=0.85, label="图片消息", edgecolor="none")

    ax.xaxis.set_major_locator(mdates.HourLocator(interval=2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H"))
    ax.set_xlim(xs[0], xs[-1] + timedelta(minutes=interval))
    ax.set_ylim(0, max(1, max(all_bins)) * 1.18)
    _style_bar_axes(ax, ylabel="消息数")
    ax.legend(frameon=False, fontsize=9.5, loc="upper left", ncol=2)


def draw_long_sta_date_count_plot(gid, date_str, ax, topk_user, topk_name, recs):
    """在指定坐标轴绘制长周期统计的每日消息总量柱状图。"""
    logger.info("开始绘制长周期每日活跃图")
    if not recs:
        return
    start_day = min(rec["time"].date() for rec in recs)
    end_day = max(rec["time"].date() for rec in recs)
    day_count = (end_day - start_day).days + 1
    dates = [datetime.combine(start_day + timedelta(days=i), datetime.min.time()) for i in range(day_count)]

    counts = [0] * day_count
    img_counts = [0] * day_count
    for rec in recs:
        index = (rec["time"].date() - start_day).days
        if 0 <= index < day_count:
            counts[index] += 1
            if has_image(rec["msg"]):
                img_counts[index] += 1

    ax.bar(dates, counts, label="每日消息", color="#6BA8E5", alpha=0.88, width=0.78, edgecolor="none")
    ax.bar(dates, img_counts, label="图片消息", color="#2659A8", alpha=0.85, width=0.78, edgecolor="none")
    ax.xaxis.set_major_locator(mdates.AutoDateLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    ax.set_ylim(0, max(1, max(counts)) * 1.18)
    _style_bar_axes(ax, ylabel="消息数")
    ax.legend(frameon=False, fontsize=9.5, loc="upper left", ncol=2)


def _render_transparent_plot(plot_fn, figsize: tuple[float, float]) -> Image.Image:
    """使用独立 Figure 与 Agg 画布渲染透明图表，脱离全局 pyplot 状态以支持线程并发。"""
    fig = Figure(figsize=figsize, dpi=160)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    try:
        fig.patch.set_alpha(0.0)
        ax.patch.set_alpha(0.0)
        plot_fn(ax)
        fig.tight_layout(pad=0.6)
        return plt_fig_to_image(fig, transparent=True)
    finally:
        fig.clear()


# ================================ 毛玻璃卡片组装 ================================ #

def _add_card_header(inner_w: int, title: str, right_hint: str) -> None:
    with Frame().set_size((inner_w, 26)).set_content_align("l"):
        TextBox(title, _sta_text_style(18, bold=True))
        if right_hint:
            with Frame().set_size((inner_w, 26)).set_content_align("r"):
                TextBox(right_hint, _sta_text_style(14, color=STA_INK_MUTED))


def _add_wordcloud_card(panel_w: int, inner_w: int, card_bg, wc_img: Image.Image,
                        rank_rows: list[tuple[str, str]], title: str = "今日热词",
                        *, card_h: Optional[int] = None) -> None:
    word_chip_bg = RoundRectBg(STA_WORD_CHIP_BG, 6)
    divider_bg = FillBg(STA_DIVIDER_COLOR)
    card = VSplit().set_w(panel_w).set_padding((20, 16)).set_sep(12).set_item_align("l").set_bg(card_bg)
    if card_h is not None:
        card.set_h(card_h)
    with card:
        _add_card_header(inner_w, title, "高频词云与贡献占比")
        ImageBox(wc_img, size=(inner_w, 280), image_size_mode="fit", use_alphablend=True)
        if rank_rows:
            Spacer(w=inner_w, h=1).set_bg(divider_bg)
            with VSplit().set_w(inner_w).set_sep(8).set_item_align("l"):
                for word, contrib in rank_rows:
                    with HSplit().set_sep(10).set_item_align("c").set_content_align("l"):
                        pill_badge(
                            word,
                            size=14,
                            bold=True,
                            color=STA_WORD_CHIP_INK,
                            bg=word_chip_bg,
                            padding=(10, 3),
                        )
                        TextBox(contrib, _sta_text_style(15, color=STA_INK_BODY), optical_center=True)


async def draw_sta(gid, recs, interval, topk1, topk2, user, name, date_str,
                   *, dt: Optional[datetime] = None):
    """绘制每日群聊统计毛玻璃长图。"""
    logger.info("开始绘制每日群聊统计图")
    panel_w = STA_PANEL_WIDTH
    outer_w = panel_w + 16 * 2
    inner_w = panel_w - 40
    active_members = len({rec["user_id"] for rec in recs})

    pie_users, pie_names, pie_counts, pie_rates, total_msgs = _compute_pie_slices(recs, user[:topk1], name[:topk1])
    userwords, stopwords = _snapshot_word_filters()

    # 头像下载与后台 CPU 图表/词云渲染并行执行，不阻塞事件循环。
    avatar_task = asyncio.create_task(_fetch_pie_avatars(gid, pie_users))

    def build_cpu_assets():
        plot_img = _render_transparent_plot(
            lambda ax: draw_plot(gid, date_str, ax, recs, interval, user[:topk2], name[:topk2]),
            figsize=(8.0, 3.1),
        )
        try:
            wc_image, rows = _build_wordcloud_data(recs, user, name, userwords=userwords, stopwords=stopwords)
        except Exception:
            plot_img.close()
            raise
        try:
            donut_img, angles = _render_donut_ring(pie_users, pie_rates, 140, 58)
        except Exception:
            plot_img.close()
            wc_image.close()
            raise
        return plot_img, wc_image, rows, donut_img, angles

    plot_image = wc_img = ring_img = None
    avatars: dict[int, Optional[Image.Image]] = {}
    try:
        (plot_image, wc_img, rank_rows, ring_img, mid_angles), avatars = await asyncio.gather(
            asyncio.to_thread(build_cpu_assets),
            avatar_task,
        )

        glass_outer = RoundRectBg(STA_GLASS_OUTER, STA_GLASS_RADIUS, blurglass=True)
        glass_card = RoundRectBg(STA_GLASS_CARD, STA_GLASS_RADIUS, blurglass=True)
        chip_bg = RoundRectBg(STA_CHIP_BG, 8)

        with Canvas(bg=get_daylight_bg(STA_BG_PRESET, dt=dt)).set_padding(STA_BG_PADDING) as canvas:
            with VSplit().set_w(outer_w).set_padding(16).set_sep(14).set_item_align("l").set_bg(glass_outer):
                # 顶栏毛玻璃面板
                with VSplit().set_w(panel_w).set_padding((20, 14)).set_sep(6).set_item_align("l").set_bg(glass_outer):
                    with Frame().set_size((inner_w, 34)).set_content_align("l"):
                        with HSplit().set_sep(14).set_item_align("b"):
                            TextBox("群聊消息统计", _sta_text_style(24, bold=True))
                            TextBox(date_str, _sta_text_style(16, color=STA_INK_BODY))
                        with Frame().set_size((inner_w, 34)).set_content_align("r"):
                            pill_badge(
                                f"共 {len(recs)} 条消息",
                                size=16,
                                bold=True,
                                color=STA_INK_BODY,
                                bg=chip_bg,
                                padding=(12, 4),
                            )

                # 卡片 1：发言分布
                with VSplit().set_w(panel_w).set_padding((20, 16)).set_sep(8).set_item_align("l").set_bg(glass_card):
                    _add_card_header(inner_w, "发言分布", f"{active_members} 位成员活跃")
                    _build_pie_frame(
                        pie_users, pie_names, pie_counts, pie_rates, total_msgs,
                        ring_img, mid_angles, avatars, width=inner_w,
                    )

                # 卡片 2：今日热词与贡献
                _add_wordcloud_card(panel_w, inner_w, glass_card, wc_img, rank_rows, title="今日热词")

                # 卡片 3：分时段活跃度
                with VSplit().set_w(panel_w).set_padding((20, 16)).set_sep(10).set_item_align("l").set_bg(glass_card):
                    _add_card_header(inner_w, "分时段活跃度", f"每 {interval} 分钟统计")
                    ImageBox(plot_image, size=(inner_w, None), image_size_mode="fit", use_alphablend=True)

        logger.info("每日群聊统计图绘制完成")
        return await canvas.get_img()
    finally:
        if not avatar_task.done():
            avatar_task.cancel()
        elif not avatar_task.cancelled() and avatar_task.exception() is None and not avatars:
            avatars = avatar_task.result()
        for img in (plot_image, wc_img, ring_img):
            if img is not None:
                img.close()
        for av in avatars.values():
            if av is not None:
                av.close()


async def draw_sta_sum(gid, recs, interval, topk1, topk2, user, name, date_str,
                       *, dt: Optional[datetime] = None):
    """绘制长周期 2×2 等高网格群聊统计毛玻璃图。"""
    logger.info("开始绘制长周期群聊统计图")
    col_w = STA_PANEL_WIDTH
    col_sep = 14
    full_w = col_w * 2 + col_sep
    outer_w = full_w + 16 * 2
    col_inner_w = col_w - 40
    header_inner_w = full_w - 40
    active_members = len({rec["user_id"] for rec in recs})

    pie_users, pie_names, pie_counts, pie_rates, total_msgs = _compute_pie_slices(recs, user[:topk1], name[:topk1])
    userwords, stopwords = _snapshot_word_filters()

    avatar_task = asyncio.create_task(_fetch_pie_avatars(gid, pie_users))
    row1_pie_h = 388
    row1_card_h = 32 + 26 + 8 + row1_pie_h
    row1_plot_h = row1_card_h - 32 - 26 - 10

    def build_cpu_assets():
        wc_image, rows = _build_wordcloud_data(recs, user, name, userwords=userwords, stopwords=stopwords)
        # 按两行 2×2 等高卡片排布，确保中间横缝与底部边线左右严格对齐。
        row2_extra_h = (12 + 1 + 12 + len(rows) * 24 + max(0, len(rows) - 1) * 8) if rows else 0
        r2_card_h = 32 + 26 + 12 + 280 + row2_extra_h
        r2_plot_h = r2_card_h - 32 - 26 - 10
        try:
            plot_img = _render_transparent_plot(
                lambda ax: draw_plot(gid, date_str, ax, recs, interval, user[:topk2], name[:topk2]),
                figsize=(8.0, row1_plot_h / 100.0),
            )
        except Exception:
            wc_image.close()
            raise
        try:
            date_img = _render_transparent_plot(
                lambda ax: draw_long_sta_date_count_plot(gid, date_str, ax, user[:topk2], name[:topk2], recs),
                figsize=(8.0, r2_plot_h / 100.0),
            )
        except Exception:
            wc_image.close()
            plot_img.close()
            raise
        try:
            donut_img, angles = _render_donut_ring(pie_users, pie_rates, 140, 58)
        except Exception:
            wc_image.close()
            plot_img.close()
            date_img.close()
            raise
        return wc_image, rows, r2_card_h, r2_plot_h, plot_img, date_img, donut_img, angles

    wc_img = plot_image = date_count_image = ring_img = None
    avatars: dict[int, Optional[Image.Image]] = {}
    try:
        (wc_img, rank_rows, row2_card_h, row2_plot_h, plot_image, date_count_image, ring_img, mid_angles), avatars = await asyncio.gather(
            asyncio.to_thread(build_cpu_assets),
            avatar_task,
        )

        glass_outer = RoundRectBg(STA_GLASS_OUTER, STA_GLASS_RADIUS, blurglass=True)
        glass_card = RoundRectBg(STA_GLASS_CARD, STA_GLASS_RADIUS, blurglass=True)
        chip_bg = RoundRectBg(STA_CHIP_BG, 8)

        with Canvas(bg=get_daylight_bg(STA_BG_PRESET, dt=dt)).set_padding(STA_BG_PADDING) as canvas:
            with VSplit().set_w(outer_w).set_padding(16).set_sep(14).set_item_align("l").set_bg(glass_outer):
                # 顶部通栏毛玻璃面板
                with VSplit().set_w(full_w).set_padding((20, 14)).set_sep(6).set_item_align("l").set_bg(glass_outer):
                    with Frame().set_size((header_inner_w, 34)).set_content_align("l"):
                        with HSplit().set_sep(14).set_item_align("b"):
                            TextBox("群聊消息统计", _sta_text_style(24, bold=True))
                            TextBox(date_str, _sta_text_style(16, color=STA_INK_BODY))
                        with Frame().set_size((header_inner_w, 34)).set_content_align("r"):
                            pill_badge(
                                f"共 {len(recs)} 条消息",
                                size=16,
                                bold=True,
                                color=STA_INK_BODY,
                                bg=chip_bg,
                                padding=(12, 4),
                            )

                # 第一行：发言分布与分时段活跃度等高对齐
                with HSplit().set_w(full_w).set_sep(col_sep).set_item_align("lt"):
                    with VSplit().set_w(col_w).set_h(row1_card_h).set_padding((20, 16)).set_sep(8).set_item_align("l").set_bg(glass_card):
                        _add_card_header(col_inner_w, "发言分布", f"{active_members} 位成员活跃")
                        _build_pie_frame(
                            pie_users, pie_names, pie_counts, pie_rates, total_msgs,
                            ring_img, mid_angles, avatars, width=col_inner_w, height=row1_pie_h,
                        )
                    with VSplit().set_w(col_w).set_h(row1_card_h).set_padding((20, 16)).set_sep(10).set_item_align("l").set_bg(glass_card):
                        _add_card_header(col_inner_w, "分时段活跃度", f"每 {interval} 分钟统计")
                        ImageBox(plot_image, size=(col_inner_w, row1_plot_h), image_size_mode="fit", use_alphablend=True)

                # 第二行：高频热词与每日活跃趋势等高对齐
                with HSplit().set_w(full_w).set_sep(col_sep).set_item_align("lt"):
                    _add_wordcloud_card(
                        col_w, col_inner_w, glass_card, wc_img, rank_rows,
                        title="高频热词", card_h=row2_card_h,
                    )
                    with VSplit().set_w(col_w).set_h(row2_card_h).set_padding((20, 16)).set_sep(10).set_item_align("l").set_bg(glass_card):
                        _add_card_header(col_inner_w, "每日活跃趋势", "按日统计消息总量")
                        ImageBox(date_count_image, size=(col_inner_w, row2_plot_h), image_size_mode="fit", use_alphablend=True)

        logger.info("长周期群聊统计图绘制完成")
        return await canvas.get_img()
    finally:
        if not avatar_task.done():
            avatar_task.cancel()
        elif not avatar_task.cancelled() and avatar_task.exception() is None and not avatars:
            avatars = avatar_task.result()
        for img in (plot_image, date_count_image, wc_img, ring_img):
            if img is not None:
                img.close()
        for av in avatars.values():
            if av is not None:
                av.close()


# ================================ 单项趋势图表 ================================ #

def draw_date_count_plot(dates, counts, path, user_counts=None):
    """绘制群总消息量按日柱状图并保存至指定路径。"""
    logger.info(f"开始绘制群总聊天数趋势图到{path}")
    fig = Figure(figsize=(8.0, 4.0), dpi=160)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    try:
        fig.patch.set_facecolor("#F8FAFC")
        ax.set_facecolor("#F8FAFC")
        ax.bar(dates, counts, label="群消息总数", color="#6BA8E5", alpha=0.88, width=0.78, edgecolor="none")
        if user_counts is not None:
            ax.bar(dates, user_counts, label="指定成员消息", color="#2659A8", alpha=0.88, width=0.78, edgecolor="none")
        ax.xaxis.set_major_locator(mdates.AutoDateLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
        ax.set_xlabel("日期", fontsize=9.5, color="#334155")
        max_val = max(counts) if counts else 1
        ax.set_ylim(0, max(1, max_val) * 1.18)
        _style_bar_axes(ax, ylabel="消息总数")
        ax.legend(frameon=False, fontsize=9.5, loc="upper left", ncol=2)
        fig.tight_layout(pad=0.8)
        fig.savefig(path)
    finally:
        fig.clear()
    logger.info("趋势图绘制完成")


def draw_word_count_plot(dates, topk_user, topk_name, user_counts, user_date_counts, word, path):
    """绘制指定词汇的成员占比饼图与按日堆叠柱状图并保存至指定路径。"""
    logger.info(f"开始绘制词汇统计图到{path}")
    k, n = len(topk_user), len(dates)
    other_users = [user for user in user_counts.keys() if user not in topk_user]
    mpl_colors = [(r / 255, g / 255, b / 255) for r, g, b, _ in STA_PIE_PALETTE]

    fig = Figure(figsize=(8.0, 8.2), dpi=160)
    FigureCanvasAgg(fig)
    ax1, ax2 = fig.subplots(2, 1)
    try:
        fig.patch.set_facecolor("#F8FAFC")
        ax1.set_facecolor("#F8FAFC")
        ax2.set_facecolor("#F8FAFC")

        topk_user_count = [user_counts[user_id] for user_id in topk_user]
        other_total = sum(user_counts[user_id] for user_id in other_users)
        labels = [f"{topk_name[i]} ({topk_user_count[i]})" for i in range(k)]
        pie_colors = [mpl_colors[i % (len(mpl_colors) - 1)] for i in range(k)]
        if other_total > 0:
            topk_user_count.append(other_total)
            labels.append(f"其他 ({other_total})")
            pie_colors.append(mpl_colors[-1])

        if sum(topk_user_count) > 0:
            ax1.pie(
                topk_user_count,
                labels=labels,
                colors=pie_colors,
                autopct="%1.1f%%",
                shadow=False,
                startangle=90,
                wedgeprops={"edgecolor": "#FFFFFF", "linewidth": 1.2},
                textprops={"fontsize": 9.5, "color": "#1E293B"},
            )
            ax1.set_title(f"词汇“{word}”发言占比", fontsize=11.5, fontweight="bold", color="#161616", pad=8)
        else:
            ax1.axis("off")
            ax1.text(0.5, 0.5, f"统计区间内未匹配到“{word}”", ha="center", va="center", fontsize=12, color="#64748B")

        date_topk_count = [[user_date_counts[i][user_id] for i in range(n)] for user_id in topk_user]
        date_other_count = [sum(user_date_counts[i][user_id] for user_id in other_users) for i in range(n)]
        bottom = [0] * n
        for i in range(k):
            ax2.bar(
                dates,
                date_topk_count[i],
                label=topk_name[i],
                bottom=bottom,
                width=0.78,
                color=mpl_colors[i % (len(mpl_colors) - 1)],
                edgecolor="none",
            )
            bottom = [bottom[j] + date_topk_count[i][j] for j in range(n)]
        if other_total > 0:
            ax2.bar(
                dates,
                date_other_count,
                label="其他",
                bottom=bottom,
                width=0.78,
                color=mpl_colors[-1],
                edgecolor="none",
            )
            bottom = [bottom[j] + date_other_count[j] for j in range(n)]

        ax2.xaxis.set_major_locator(mdates.AutoDateLocator())
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
        ax2.set_xlabel("日期", fontsize=9.5, color="#334155")
        max_bar = max(bottom) if bottom else 1
        ax2.set_ylim(0, max(1, max_bar) * 1.18)
        _style_bar_axes(ax2, ylabel="出现次数")
        if k > 0 or other_total > 0:
            ax2.legend(frameon=False, fontsize=8.5, loc="upper left", ncol=min(4, max(1, k + int(other_total > 0))))

        fig.tight_layout(pad=1.0)
        fig.savefig(path)
    finally:
        fig.clear()
    logger.info("词汇统计图绘制完成")
