from functools import lru_cache
from PIL import ImageDraw

from ..utils import *
from .common import *
from .handler import SekaiHandlerContext


# 通过角色ID获取角色头像
def get_chara_icon_by_chara_id(cid: int, size: int = None, raise_exc=True, default=None, unit=None):
    """
    通过角色ID获取角色头像
    """
    nickname = get_character_first_nickname(cid)
    if not nickname:
        if raise_exc: raise Exception(f"要获取的icon的角色ID={cid}错误")
        else: return default
    path = f"chara_icon/{nickname}"
    if unit is not None and unit != "piapro" and nickname == "miku":
        path += f"_{unit}"
    path += ".png"
    img = SekaiHandlerContext.from_region('jp').static_imgs.get(path)
    if size is not None:
        img = img.resize((size, size))
    return img
    
# 通过角色昵称获取角色头像
def get_chara_icon_by_nickname(nickname: str, size: int = None, raise_exc=True, default=None, unit=None):
    """
    通过角色昵称获取角色头像
    """
    cid = get_cid_by_nickname(nickname)
    if not cid:
        if raise_exc: raise Exception(f"要获取的icon的角色昵称错误")
        else: return default
    return get_chara_icon_by_chara_id(cid, size, raise_exc, default, unit)

# 获取团logo
def get_unit_logo(unit: str, size: int = None):
    img = SekaiHandlerContext.from_region('jp').static_imgs.get(f"logo_{unit}.png")
    if size is not None:
        img = img.resize((size, size))
    return img

# 获取团图标
def get_unit_icon(unit: str, size: int = None):
    img = SekaiHandlerContext.from_region('jp').static_imgs.get(f"icon_{unit}.png")
    if size is not None:
        img = img.resize((size, size))
    return img


# ================================ 大门图标兼容 ================================ #

async def get_mysekai_gate_icon(ctx: SekaiHandlerContext, gate: dict) -> Image.Image:
    """保留已有静态门图标；新门从本区服定义的缩略图读取，缺素材不阻断整张图。"""
    try:
        return ctx.static_imgs.get(f"mysekai/gate_icon/gate_{gate.get('id', 0)}.png", allow_error=False)
    except FileNotFoundError:
        asset_name = gate.get('assetbundleName')
        if asset_name:
            try:
                return await ctx.rip.img(f"mysekai/thumbnail/gate_large/{asset_name}.png")
            except Exception:
                logger.warning(f"大门 {gate.get('id')} 的缩略图暂不可用，使用占位图")
        return UNKNOWN_IMG

# 获取属性图标
def get_attr_icon(attr: str, size: int = None):
    img = SekaiHandlerContext.from_region('jp').static_imgs.get(f"card/attr_icon_{attr}.png")
    if size is not None:
        img = img.resize((size, size))
    return img


SEKAI_BLUE_BG = RandomTriangleBg("sekai.bg_preset.blue")
SEKAI_RED_BG = RandomTriangleBg("sekai.bg_preset.red")
SEKAI_BLUE_BG_DAY   = RandomTriangleBg("sekai.bg_preset.blue", dt = datetime.strptime("10:00", "%H:%M"))
SEKAI_BLUE_BG_NIGHT = RandomTriangleBg("sekai.bg_preset.blue", dt = datetime.strptime("22:00", "%H:%M"))

BG_PADDING = 20
WIDGET_BG_COLOR_CFG = config.item("draw.widget_bg_color")
WIDGET_BG_RADIUS_CFG = config.item("draw.widget_bg_radius")
BLURGLASS_CFG = config.item("draw.blurglass")

# ================================ 自适应缺图占位 ================================ #

@lru_cache(maxsize=16)
def _render_missing_image(width: int, height: int, radius: int) -> Image.Image:
    """按槽位尺寸绘制缺图外框和居中图案，返回共享缓存图片。"""
    scale = 2
    image = Image.new('RGBA', (width * scale, height * scale))
    drawing = ImageDraw.Draw(image)
    drawing.rounded_rectangle(
        (scale, scale, (width - 1) * scale, (height - 1) * scale),
        radius=radius * scale, fill=(255, 255, 255, 24),
        outline=(125, 125, 125, 64), width=scale,
    )
    # PNG的浅色底透明度为24，提取图案后由当前槽位绘制完整底色。
    source = UNKNOWN_IMG.convert('RGBA')
    alpha = source.getchannel('A')
    bounds = alpha.point(lambda value: 255 if value > 32 else 0).getbbox()
    glyph_alpha = alpha.crop(bounds).point(
        lambda value: max(0, round((value - 24) * 255 / 231)))
    glyph = Image.new('RGBA', glyph_alpha.size, (125, 125, 125, 0))
    glyph.putalpha(glyph_alpha)
    edge = min(128, round(min(width, height) * .3125)) * scale
    ratio = min(edge / glyph.width, edge / glyph.height)
    glyph = glyph.resize(
        (round(glyph.width * ratio), round(glyph.height * ratio)),
        Image.Resampling.LANCZOS)
    image.alpha_composite(
        glyph, ((image.width - glyph.width) // 2, (image.height - glyph.height) // 2))
    # 两倍抗锯齿仅用于占位资源，页面画布保持原尺寸。
    return image.resize((width, height), Image.Resampling.LANCZOS)


def missing_image_for_slot(width: int, height: int) -> Image.Image:
    """按槽位大小取得占位图副本，后续合成可独立修改返回值。"""
    return _render_missing_image(width, height, WIDGET_BG_RADIUS_CFG.get()).copy()


# 统一的半透明白色圆角矩形背景
def roundrect_bg(
    fill: Color | ConfigItem=WIDGET_BG_COLOR_CFG, 
    radius: int | ConfigItem=WIDGET_BG_RADIUS_CFG, 
    alpha: int=None,
    blurglass: bool=None, 
    blurglass_kwargs: dict={}
):
    """
    统一的半透明白色圆角矩形背景
    """
    if blurglass is None:
        blurglass = BLURGLASS_CFG.get()
    fill = get_cfg_or_value(fill)
    radius = get_cfg_or_value(radius)
    if alpha is not None:
        fill = (*fill[:3], alpha)
    return RoundRectBg(fill, radius, blurglass=blurglass, blurglass_kwargs=blurglass_kwargs)


COMMON_BG_NAMES = [
    "bg/title_background.png",
    "bg/bg_area_1.png",
    "bg/bg_area_2.png",
    "bg/bg_area_3.png",
    "bg/bg_area_4.png",
    "bg/bg_area_11.png",
    "bg/bg_area_12.png",
    "bg/bg_area_13.png",
]
GROUP_BG_NAMES = {
    UNIT_LN:   ["bg/bg_area_5.png",  "bg/bg_area_17.png", "bg/bg_light_sound.png"],
    UNIT_MMJ:  ["bg/bg_area_7.png",  "bg/bg_area_18.png", "bg/bg_idol.png"],
    UNIT_VBS:  ["bg/bg_area_8.png",  "bg/bg_area_19.png", "bg/bg_street.png"],
    UNIT_WS:   ["bg/bg_area_9.png",  "bg/bg_area_20.png", "bg/bg_theme_park.png"],
    UNIT_25:   ["bg/bg_area_10.png", "bg/bg_area_21.png", "bg/bg_school_refusal.png"],
    UNIT_VS:   ["bg/bg_virtual_singer.png"]
}

# 随机选择团队背景
def random_unit_bg(unit: str = None):
    """
    随机选择团队背景
    unit为None时随机选择一个通用背景
    """
    ctx = SekaiHandlerContext.from_region('jp')
    if unit is None:
        bg_name = random.choice(COMMON_BG_NAMES)
        img = ctx.static_imgs.get(bg_name)
    else:
        bg_name = random.choice(GROUP_BG_NAMES.get(unit, COMMON_BG_NAMES))
        img = ctx.static_imgs.get(bg_name)
    return ImageBg(img)


DEFAULT_WATERMARK_CFG = config.item("draw.default_watermark")
REDESIGNED_WATERMARK_CFG = config.item("draw.redesigned_watermark")


def get_redesigned_watermark() -> str:
    """读取重构界面通用水印，未配置时回退默认水印。"""
    return config.get("draw.redesigned_watermark", "") or DEFAULT_WATERMARK_CFG.get()


# ================================ 窄图水印适配 ================================ #
# 水印会和原画布一起参与 Frame 尺寸计算。窄图若继续使用长单行水印，会被水印
# 反向撑宽，因此优先按语义拆成两行；极窄时再缩小字号，但宽图仍保持原有样式。
def _get_watermark_text_width(text: str, size: int) -> int:
    """计算水印文本框宽度，包含 TextBox 默认的左右内边距。"""
    font = get_font(DEFAULT_FONT, size)
    text_width = max((get_text_width(font, line) for line in text.splitlines()), default=0)
    return text_width + 4


def _split_watermark_text(text: str) -> str:
    """优先在设计者与生成者署名之间换行，无法识别时保持单行。"""
    marker = ", generated by "
    if marker not in text:
        return text
    designer, generator = text.split(marker, 1)
    return f"{designer},\ngenerated by {generator}"


def _resolve_watermark_layout(text: str, content_width: int, size: int) -> tuple[str, int, int]:
    """根据原图内容宽度返回水印文本、字号和行数。"""
    original_line_count = max(1, len(text.splitlines()))
    if _get_watermark_text_width(text, size) <= content_width:
        return text, size, original_line_count

    multiline_text = _split_watermark_text(text)
    line_count = max(1, len(multiline_text.splitlines()))
    if multiline_text != text and _get_watermark_text_width(multiline_text, size) <= content_width:
        return multiline_text, size, line_count

    compact_size = min(size, 10)
    return multiline_text, compact_size, line_count


# 在画布上添加水印
def add_watermark(canvas: Canvas, text: str | ConfigItem=DEFAULT_WATERMARK_CFG, size=12):
    """
    在画布上添加水印
    """
    text = get_cfg_or_value(text)
    content_width, content_height = canvas._get_content_size()
    text, size, line_count = _resolve_watermark_layout(text, content_width, size)

    frame_watermark = Frame().set_content_align('rb').set_padding(0)
    frame_canvas = Frame().set_content_align(canvas.get_content_align()).set_padding(0).set_size((canvas.w, canvas.h))
    s1 = TextStyle(font=DEFAULT_FONT, size=size, color=(255, 255, 255, 256))
    s2 = TextStyle(font=DEFAULT_FONT, size=size, color=(75, 75, 75, 256))
    offset1 = (int(16 - BG_PADDING * 0.5), 16)
    offset2 = (offset1[0] + 1, offset1[1] + 1)
    text1 = TextBox(text, style=s1, line_count=line_count, line_sep=1, wrap=False).set_content_align('rb').set_omit_parent_bg(True).set_offset(offset1)
    text2 = TextBox(text, style=s2, line_count=line_count, line_sep=1, wrap=False).set_content_align('rb').set_omit_parent_bg(True).set_offset(offset2)

    # 单行水印原本恰好利用 20px 底部 padding。多行后若仍沿用固定 16px 偏移，
    # 新增行高会向上侵入内容区；这里只补足多出的高度，保证单行布局完全不变。
    watermark_lines = text.splitlines() or [""]
    single_line_probe = TextBox(
        watermark_lines[-1],
        style=s1,
        line_count=1,
        line_sep=1,
        wrap=False,
    )
    footer_extra_height = max(
        0,
        text1._get_self_size()[1] - single_line_probe._get_self_size()[1],
    )

    items = canvas.items
    canvas.set_items([])
    canvas.set_padding(BG_PADDING)
    for item in items:
        frame_canvas.add_item(item)

    # Frame 采用右下对齐且按子项最大尺寸布局。透明占位扩展底部后，原内容会被
    # 一并下移，因此需要用反向 offset 将内容固定在原坐标，仅让水印使用新增区域。
    footer_spacer = Spacer(
        w=content_width,
        h=content_height + footer_extra_height,
    )
    frame_canvas.set_offset((0, -footer_extra_height))
    frame_watermark.add_item(footer_spacer)
    frame_watermark.add_item(frame_canvas)
    frame_watermark.add_item(text2)
    frame_watermark.add_item(text1)
    canvas.add_item(frame_watermark).set_size(None)


DIFF_COLORS = {
    "easy": (102, 221, 17, 255),
    "normal": (51,187, 238, 255),
    "hard": (255, 170, 0, 255),
    "expert": (238, 68, 102, 255),
    "master": (187, 51, 238, 255),
    "append": LinearGradient((182, 144, 247, 255), (243, 132, 220, 255), (0, 0), (1, 1)),
}
PLAY_RESULT_COLORS = {
    'not_clear': (69, 67, 104, 255),
    'clear': (255, 226, 118, 255),
    'fc': (253, 167, 249, 255),
    'ap': (63, 230, 228, 255),
}




# ================================ Unity 富文本渲染 ================================ #

_UNITY_NAMED_COLORS = {
    "red": (232, 68, 68, 255),
    "blue": (56, 128, 232, 255),
    "green": (46, 174, 102, 255),
    "yellow": (218, 168, 24, 255),
    "orange": (238, 128, 36, 255),
    "purple": (148, 86, 218, 255),
    "pink": (236, 102, 164, 255),
    "cyan": (34, 178, 198, 255),
    "aqua": (34, 178, 198, 255),
    "magenta": (218, 64, 186, 255),
    "white": (255, 255, 255, 255),
    "black": (24, 28, 38, 255),
    "grey": (118, 126, 142, 255),
    "gray": (118, 126, 142, 255),
    "gold": (214, 152, 24, 255),
    "lightblue": (88, 164, 242, 255),
    "lime": (106, 196, 56, 255),
}

_UNITY_TAG_RE = re.compile(r"<(/?)([^<>]+?)>")


@dataclass
class UnityRichRun:
    text: str
    color: Optional[Tuple[int, int, int, int]]
    size: int
    bold: bool
    italic: bool
    underline: bool
    strike: bool


def _parse_unity_color(s: str) -> Optional[Tuple[int, int, int, int]]:
    s = s.strip().lower()
    if s in _UNITY_NAMED_COLORS:
        return _UNITY_NAMED_COLORS[s]
    if s.startswith("#"):
        h = s[1:]
        if len(h) == 3 and all(c in "0123456789abcdef" for c in h):
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 255)
        if len(h) == 4 and all(c in "0123456789abcdef" for c in h):
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), int(h[3] * 2, 16))
        if len(h) == 6 and all(c in "0123456789abcdef" for c in h):
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
        if len(h) == 8 and all(c in "0123456789abcdef" for c in h):
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16))
    return None


def parse_unity_richtext(
    raw: str,
    base_size: int,
    min_size: int = 14,
    max_size: int = 62,
    default_bold: bool = False,
    tmp_base: float = 34.0,
) -> List[UnityRichRun]:
    """按白名单解析 Unity TMP 富文本标签，无法识别的标签静默清洗。

    仅用于展示层排版，不影响绑定验证读取原始签名文本。
    """
    if not raw:
        return []
    color_stack: List[Optional[Tuple[int, int, int, int]]] = [None]
    size_stack: List[int] = [base_size]
    bold_n = 1 if default_bold else 0
    italic_n = 0
    underline_n = 0
    strike_n = 0
    runs: List[UnityRichRun] = []

    def push_text(seg: str):
        if not seg:
            return
        runs.append(
            UnityRichRun(
                text=seg,
                color=color_stack[-1],
                size=size_stack[-1],
                bold=bold_n > 0,
                italic=italic_n > 0,
                underline=underline_n > 0,
                strike=strike_n > 0,
            )
        )

    pos = 0
    for m in _UNITY_TAG_RE.finditer(raw):
        push_text(raw[pos:m.start()])
        pos = m.end()
        is_close = m.group(1) == "/"
        body = m.group(2).strip()
        low = body.lower()

        if not is_close:
            if low.startswith("#"):
                col = _parse_unity_color(low)
                if col:
                    color_stack.append(col)
                continue
            if low.startswith("color="):
                col = _parse_unity_color(low.split("=", 1)[1].strip().strip('"').strip("'"))
                if col:
                    color_stack.append(col)
                continue
            if low.startswith("size="):
                val = low.split("=", 1)[1].strip().strip('"').strip("'")
                try:
                    if val.endswith("%"):
                        sz = round(base_size * float(val[:-1]) / 100.0)
                    elif val.startswith("+") or val.startswith("-"):
                        sz = round(size_stack[-1] + float(val) * (base_size / tmp_base))
                    else:
                        sz = round(base_size * (float(val) / tmp_base))
                    size_stack.append(max(min_size, min(max_size, sz)))
                except ValueError:
                    pass
                continue
            if low == "b":
                bold_n += 1
            elif low == "i":
                italic_n += 1
            elif low == "u":
                underline_n += 1
            elif low == "s":
                strike_n += 1
            elif low in ("br", "br/"):
                push_text("\n")
        else:
            if low == "color" and len(color_stack) > 1:
                color_stack.pop()
            elif low == "size" and len(size_stack) > 1:
                size_stack.pop()
            elif low == "b":
                bold_n = max(1 if default_bold else 0, bold_n - 1)
            elif low == "i":
                italic_n = max(0, italic_n - 1)
            elif low == "u":
                underline_n = max(0, underline_n - 1)
            elif low == "s":
                strike_n = max(0, strike_n - 1)

    push_text(raw[pos:])
    return runs


def _unity_run_font(run: UnityRichRun):
    return get_font(DEFAULT_BOLD_FONT if run.bold else DEFAULT_FONT, run.size)


def _draw_richtext_line_alpha(img: Image.Image, p0: Tuple[int, int], p1: Tuple[int, int], fill: Tuple[int, int, int, int], width: int = 1):
    x0, y0 = min(p0[0], p1[0]), min(p0[1], p1[1])
    x1, y1 = max(p0[0], p1[0]), max(p0[1], p1[1])
    lw, lh = max(1, x1 - x0 + width), max(1, y1 - y0 + width)
    layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    ImageDraw.Draw(layer).line([(p0[0] - x0, p0[1] - y0), (p1[0] - x0, p1[1] - y0)], fill=fill, width=width)
    img.alpha_composite(layer, (x0, y0))


def _render_unity_rich_run(
    img: Image.Image,
    x: int,
    baseline_y: int,
    text: str,
    run: UnityRichRun,
    default_color: Tuple[int, int, int, int],
    on_light_glass: bool,
    force_shadow: Optional[Tuple[int, int, int, int]] = None,
    shadow_offset: Tuple[int, int] = (1, 2),
) -> int:
    font = _unity_run_font(run)
    col = run.color if run.color is not None else default_color
    w = int(round(get_text_width(font, text)))
    if w <= 0:
        return 0
    asc, desc = font.getmetrics()
    lum = 0.299 * col[0] + 0.587 * col[1] + 0.114 * col[2]
    need_light_backing = on_light_glass and lum > 155
    dark_on_dark = (not on_light_glass) and lum < 95
    has_alpha_shadow = force_shadow is not None and len(force_shadow) == 4 and force_shadow[3] < 255
    has_alpha_fill = len(col) == 4 and col[3] < 255

    if run.italic or need_light_backing or dark_on_dark or has_alpha_shadow or has_alpha_fill:
        sh_pad = max(abs(shadow_offset[0]), abs(shadow_offset[1])) if force_shadow is not None else 0
        pad_x = int(round((asc + desc) * 0.28)) + 4 + sh_pad
        pad_y = 4 + sh_pad
        gw, gh = w + pad_x * 2, asc + desc + pad_y * 2
        tmp = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
        tdr = ImageDraw.Draw(tmp)
        tx, ty = pad_x, pad_y + asc
        if dark_on_dark:
            for ox, oy in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                tdr.text((tx + ox, ty + oy), text, font=font, fill=(255, 255, 255, 195), anchor="ls")
        elif force_shadow is not None:
            tdr.text((tx + shadow_offset[0], ty + shadow_offset[1]), text, font=font, fill=force_shadow, anchor="ls")
        elif need_light_backing:
            tdr.text((tx, ty + 1), text, font=font, fill=(32, 38, 58, 150), anchor="ls")
            tdr.text((tx + 1, ty + 1), text, font=font, fill=(32, 38, 58, 95), anchor="ls")
        tdr.text((tx, ty), text, font=font, fill=col, anchor="ls")
        if run.italic:
            shear = 0.20
            tmp = tmp.transform((gw, gh), Image.Transform.AFFINE, (1, shear, -shear * ty, 0, 1, 0), resample=Image.Resampling.BICUBIC)
        img.alpha_composite(tmp, (x - pad_x, baseline_y - asc - pad_y))
    else:
        dr = ImageDraw.Draw(img)
        if force_shadow is not None:
            dr.text((x + shadow_offset[0], baseline_y + shadow_offset[1]), text, font=font, fill=force_shadow, anchor="ls")
        dr.text((x, baseline_y), text, font=font, fill=col, anchor="ls")

    if run.underline:
        _draw_richtext_line_alpha(img, (x, baseline_y + 3), (x + w, baseline_y + 3), col, width=max(1, run.size // 14))
    if run.strike:
        sy = baseline_y - asc // 3
        _draw_richtext_line_alpha(img, (x, sy), (x + w, sy), col, width=max(1, run.size // 14))
    return w


def draw_unity_richtext_single_line_centered(
    img: Image.Image,
    cx: int,
    baseline_y: int,
    raw: str,
    base_size: int,
    max_w: int,
    default_color: Tuple[int, int, int, int],
    default_bold: bool = True,
    on_light_glass: bool = False,
    force_shadow: Optional[Tuple[int, int, int, int]] = (0, 0, 0, 195),
):
    """在指定基线居中绘制单行 Unity 富文本，超宽时等比收缩避免溢出。"""
    runs = parse_unity_richtext(raw, base_size=base_size, min_size=16, max_size=base_size + 4, default_bold=default_bold)
    if not runs:
        return
    total_w = sum(get_text_width(_unity_run_font(r), r.text) for r in runs)
    if total_w > max_w and total_w > 0:
        sc = max_w / total_w
        runs = [UnityRichRun(r.text, r.color, max(14, round(r.size * sc)), r.bold, r.italic, r.underline, r.strike) for r in runs]
        total_w = sum(get_text_width(_unity_run_font(r), r.text) for r in runs)
    cur_x = round(cx - total_w / 2)
    for r in runs:
        cur_x += _render_unity_rich_run(img, cur_x, baseline_y, r.text, r, default_color, on_light_glass, force_shadow=force_shadow)


def draw_unity_richtext_multiline_box(
    img: Image.Image,
    x: int,
    y: int,
    max_w: int,
    max_h: int,
    raw: str,
    base_size: int,
    default_color: Tuple[int, int, int, int],
    on_light_glass: bool = True,
    center_if_single_line: bool = True,
    min_size: int = 14,
    max_size: int = 62,
):
    """在矩形区域内自动换行绘制多行 Unity 富文本，超高时按行截断。"""
    runs = parse_unity_richtext(raw, base_size=base_size, min_size=min_size, max_size=max_size, default_bold=False, tmp_base=34.0)
    if not runs:
        return

    lines: List[List[UnityRichRun]] = [[]]
    cur_w = 0.0
    for run in runs:
        font = _unity_run_font(run)
        parts = run.text.split("\n")
        for p_idx, seg in enumerate(parts):
            if p_idx > 0:
                lines.append([])
                cur_w = 0.0
            buf = ""
            for ch in seg:
                cw = get_text_width(font, ch)
                if cur_w + cw > max_w and (lines[-1] or buf):
                    if buf:
                        lines[-1].append(UnityRichRun(buf, run.color, run.size, run.bold, run.italic, run.underline, run.strike))
                        buf = ""
                    lines.append([])
                    cur_w = 0.0
                buf += ch
                cur_w += cw
            if buf:
                lines[-1].append(UnityRichRun(buf, run.color, run.size, run.bold, run.italic, run.underline, run.strike))

    while lines and not lines[-1]:
        lines.pop()
    if not lines:
        return

    line_metrics = []
    for ln in lines:
        if not ln:
            line_metrics.append((base_size, 4, base_size + 8))
            continue
        max_asc = max(_unity_run_font(r).getmetrics()[0] for r in ln)
        max_desc = max(_unity_run_font(r).getmetrics()[1] for r in ln)
        line_gap = max(6, round(max_asc * 0.24))
        line_metrics.append((max_asc, max_desc, max_asc + max_desc + line_gap))

    kept = []
    acc_h = 0
    for ln, (asc, desc, lh) in zip(lines, line_metrics):
        needed = asc + desc if not kept else lh
        if acc_h + needed > max_h and kept:
            break
        kept.append((ln, asc, desc, lh))
        acc_h += needed

    total_block_h = sum(item[3] for item in kept[:-1]) + (kept[-1][1] + kept[-1][2])
    start_y = y + max(0, (max_h - total_block_h) // 2) if (center_if_single_line and len(kept) == 1) else y

    cur_top = start_y
    dark_glass_shadow = None if on_light_glass else (8, 12, 24, 96)
    for ln, asc, desc, lh in kept:
        baseline_y = cur_top + asc
        cur_x = x
        for r in ln:
            cur_x += _render_unity_rich_run(
                img, cur_x, baseline_y, r.text, r, default_color, on_light_glass, force_shadow=dark_glass_shadow
            )
        cur_top += lh


def render_unity_richtext_single_line_image(
    raw: str,
    base_size: int,
    max_w: int,
    default_color: Tuple[int, int, int, int],
    default_bold: bool = True,
    on_light_glass: bool = True,
    force_shadow: Optional[Tuple[int, int, int, int]] = None,
    scale: float = 1.5,
) -> Tuple[Image.Image, int, int]:
    """将单行 Unity 富文本按高倍率渲染为透明图片，供传统 Canvas 的 ImageBox 复用。"""
    s_base = max(12, round(base_size * scale))
    s_max_w = max(40, round(max_w * scale))
    runs = parse_unity_richtext(
        raw, base_size=s_base, min_size=max(12, round(14 * scale)), max_size=round((base_size + 4) * scale), default_bold=default_bold
    )
    if not runs:
        empty = Image.new("RGBA", (max(1, round(10 * scale)), max(1, round(base_size * 1.25 * scale))), (0, 0, 0, 0))
        return empty, 10, round(base_size * 1.25)

    total_w = sum(get_text_width(_unity_run_font(r), r.text) for r in runs)
    if total_w > s_max_w and total_w > 0:
        sc = s_max_w / total_w
        runs = [UnityRichRun(r.text, r.color, max(12, round(r.size * sc)), r.bold, r.italic, r.underline, r.strike) for r in runs]
        total_w = sum(get_text_width(_unity_run_font(r), r.text) for r in runs)

    max_asc = max(_unity_run_font(r).getmetrics()[0] for r in runs)
    max_desc = max(_unity_run_font(r).getmetrics()[1] for r in runs)
    pad_x = max(4, round(6 * scale))
    pad_y = max(3, round(4 * scale))
    img_w = max(1, int(round(total_w)) + pad_x * 2)
    img_h = max(1, max_asc + max_desc + pad_y * 2)
    out = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))

    cur_x = pad_x
    baseline_y = pad_y + max_asc
    sh_off = (max(1, round(1.5 * scale)), max(1, round(2 * scale)))
    for r in runs:
        cur_x += _render_unity_rich_run(
            out, cur_x, baseline_y, r.text, r, default_color, on_light_glass, force_shadow=force_shadow, shadow_offset=sh_off
        )
    return out, max(1, round(img_w / scale)), max(1, round(img_h / scale))


def render_unity_richtext_multiline_image(
    raw: str,
    box_w: int,
    box_h: int,
    base_size: int,
    default_color: Tuple[int, int, int, int],
    on_light_glass: bool = True,
    scale: float = 1.5,
) -> Tuple[Image.Image, int, int]:
    """将多行 Unity 富文本按高倍率渲染为透明图片，供传统 Canvas 的 ImageBox 复用。"""
    s_w = max(1, round(box_w * scale))
    s_h = max(1, round(box_h * scale))
    out = Image.new("RGBA", (s_w, s_h), (0, 0, 0, 0))
    if raw and raw.strip():
        draw_unity_richtext_multiline_box(
            out,
            0,
            0,
            s_w,
            s_h,
            raw,
            base_size=max(12, round(base_size * scale)),
            default_color=default_color,
            on_light_glass=on_light_glass,
            center_if_single_line=False,
            min_size=max(12, round(13 * scale)),
            max_size=round(48 * scale),
        )
    return out, box_w, box_h
