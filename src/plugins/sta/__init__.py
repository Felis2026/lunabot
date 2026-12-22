from ..utils import *
from .draw import draw_sta, reset_jieba, draw_date_count_plot, draw_word_count_plot, draw_sta_sum
from ..record.sql import (
    query_msg_by_range,
    query_msg_by_range_filtered,
    query_msg_daily_counts,
)


config = Config("sta")
logger = get_logger("Sta")
file_db = get_file_db("data/sta/db.json", logger)
gbl = get_group_black_list(file_db, logger, "sta")
cd = ColdDown(file_db, logger)

notify_gwl = get_group_white_list(file_db, logger, "sta_notify", is_service=False)


STATICSTIC_TIME = config.get('statistic_time')

NAME_LEN_LIMIT_CFG = config.item('name_len_limit')
PLOT_TOPK1_CFG = config.item('pie_topk')
PLOT_TOPK2_CFG = config.item('plot_topk')
PLOT_INTERVAL_CFG = config.item('plot_interval')
STA_WORD_TOPK_CFG = config.item('sta_word_topk')


# 获取某天统计图数据
async def get_day_statistic(group_id, date=None):
    if date is None: date = datetime.now().strftime("%Y-%m-%d")
    start_time = datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d 00:00:00")
    end_time   = datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d 23:59:59")
    recs = await query_msg_by_range(group_id, 
                     datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S"), 
                     datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S"))
    logger.info(f'获取{date}的统计图: 共获取到{len(recs)}条消息')
    if len(recs) == 0: return f"{date} 的消息记录为空"
    # 统计发言数并保留每人最近一次发言记录的历史昵称作为退群兜底。
    user_count = Counter()
    fallback_names: dict[int, str] = {}
    for rec in recs:
        uid = rec['user_id']
        user_count.inc(uid)
        if rec.get('nickname'):
            fallback_names[int(uid)] = rec['nickname']
    sorted_user_count = sorted(user_count.items(), key=lambda x: x[1], reverse=True)
    topk_user = [user for user, _ in sorted_user_count]
    name_map = await get_group_member_names(group_id, topk_user, fallback_names=fallback_names)
    name_limit = NAME_LEN_LIMIT_CFG.get()
    topk_name = [truncate(name_map.get(int(user), str(user)), name_limit) for user in topk_user]
    # 发送图片
    return await get_image_cq(
        await draw_sta(group_id, recs, PLOT_INTERVAL_CFG.get(), PLOT_TOPK1_CFG.get(), PLOT_TOPK2_CFG.get(), topk_user, topk_name, date),
    )

# 获取长时间统计数据
async def get_long_statistic(group_id, start_date: datetime, end_date: datetime):
    start_time = start_date.strftime("%Y-%m-%d 00:00:00")
    end_time   = end_date.strftime("%Y-%m-%d 23:59:59")
    start_time = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
    end_time   = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")
    recs = await query_msg_by_range(group_id, start_time, end_time)
    logger.info(f'绘制从{start_date}到{end_date}的长时间统计图: 共获取到{len(recs)}条消息')

    if len(recs) == 0: return f"从{start_date}到{end_date}的消息记录为空"

    # 统计发言数并保留历史昵称作为已退群成员兜底。
    user_count = Counter()
    fallback_names: dict[int, str] = {}
    for rec in recs:
        uid = rec['user_id']
        user_count.inc(uid)
        if rec.get('nickname'):
            fallback_names[int(uid)] = rec['nickname']
    sorted_user_count = sorted(user_count.items(), key=lambda x: x[1], reverse=True)
    topk_user = [user for user, _ in sorted_user_count]
    name_map = await get_group_member_names(group_id, topk_user, fallback_names=fallback_names)
    name_limit = NAME_LEN_LIMIT_CFG.get()
    topk_name = [truncate(name_map.get(int(user), str(user)), name_limit) for user in topk_user]
    # 画图
    date = f"{start_date.strftime('%Y-%m-%d')}~{end_date.strftime('%Y-%m-%d')}"
    return await get_image_cq(
        await draw_sta_sum(group_id, recs, PLOT_INTERVAL_CFG.get(), PLOT_TOPK1_CFG.get(), PLOT_TOPK2_CFG.get(), topk_user, topk_name, date),
    )

# 获取总消息量关于时间的统计图数据
async def get_date_count_statistic(group_id, days, user_id=None):
    days = max(1, int(days))
    today = datetime.now().date()
    day_list = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    start_dt = datetime.combine(day_list[0], datetime.min.time())
    end_dt = datetime.combine(day_list[-1], datetime.max.time().replace(microsecond=0))

    daily_map = await query_msg_daily_counts(
        group_id,
        start_dt,
        end_dt,
        user_id=int(user_id) if user_id is not None else None,
    )
    dates = [datetime.combine(day, datetime.min.time()) for day in day_list]
    counts: list[int] = []
    user_counts: list[int] | None = None if user_id is None else []
    for day in day_list:
        total_cnt, member_cnt = daily_map.get(day.strftime("%Y-%m-%d"), (0, 0))
        counts.append(total_cnt)
        if user_counts is not None:
            user_counts.append(member_cnt)

    with TempFilePath(".png") as save_path:
        await asyncio.to_thread(draw_date_count_plot, dates, counts, save_path, user_counts)
        return await get_image_cq(save_path)

# 获取某个词的统计图
async def get_word_statistic(group_id, days, word):
    days = max(1, int(days))
    words = [w for w in (word.split('，') if '，' in word else word.split(',')) if w]
    assert_and_reply(words, "请输入有效的查询词")

    today = datetime.now().date()
    day_list = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    dates = [datetime.combine(day, datetime.min.time()) for day in day_list]
    day_to_idx = {day: idx for idx, day in enumerate(day_list)}
    start_dt = datetime.combine(day_list[0], datetime.min.time())
    end_dt = datetime.combine(day_list[-1], datetime.max.time().replace(microsecond=0))

    user_counts = Counter()
    user_date_counts = [Counter() for _ in range(days)]
    fallback_names: dict[int, str] = {}

    msgs = await query_msg_by_range_filtered(group_id, start_dt, end_dt, words)
    for msg in msgs:
        text = extract_text(msg['msg'])
        if any(w in text for w in words):
            idx = day_to_idx.get(msg['time'].date())
            if idx is None:
                continue
            uid_str = str(msg['user_id'])
            user_counts.inc(uid_str)
            user_date_counts[idx].inc(uid_str)
            if msg.get('nickname'):
                fallback_names[int(msg['user_id'])] = msg['nickname']

    sorted_user_counts = sorted(user_counts.items(), key=lambda x: x[1], reverse=True)
    topk_user = [str(user) for user, _ in sorted_user_counts[:STA_WORD_TOPK_CFG.get()]]
    name_map = await get_group_member_names(group_id, topk_user, fallback_names=fallback_names)
    topk_name = [name_map.get(int(user), str(user)) for user in topk_user]

    with TempFilePath(".png") as save_path:
        await asyncio.to_thread(draw_word_count_plot, dates, topk_user, topk_name, user_counts, user_date_counts, word, save_path)
        return await get_image_cq(save_path)

# ------------------------------------------------ 聊天逻辑 ------------------------------------------------


# 发送每日统计图
sta = CmdHandler(["/sta day",], logger)
sta.check_cdrate(cd).check_wblist(gbl).check_group()
@sta.handle()
async def _(ctx: HandlerContext):
    raw_date = ctx.get_args().strip()
    if not raw_date:
        date = None
    else:
        try:
            if raw_date.count('-') == 2:
                datetime.strptime(raw_date, "%Y-%m-%d")
                date = raw_date
            else:
                delta_day = int(raw_date)
                date = (datetime.now() + timedelta(days=delta_day)).strftime("%Y-%m-%d")
        except Exception:
            logger.info('日期格式错误, 使用当前日期')
            date = None
    res = await get_day_statistic(ctx.group_id, date)
    return await ctx.asend_reply_msg(res)


# 发送长时间统计图
sta_sum = CmdHandler(["/sta_sum", "/sta_summary"], logger)
sta_sum.check_cdrate(cd).check_wblist(gbl).check_group()
@sta_sum.handle()
async def _(ctx: HandlerContext):
    args = ctx.get_args().strip().split()
    end_date, start_date = None, None

    try:
        if len(args) == 1:
            args = args[0].strip().replace('/', '-')
            if args.count('-') == 0:
                days = int(args)
                end_date = datetime.now()
                start_date = (end_date - timedelta(days=days))
            else:
                start_date = datetime.strptime(args, "%Y-%m-%d")
                end_date = datetime.now()
        elif len(args) == 2:
            st = args[0].strip().replace('/', '-')
            ed = args[1].strip().replace('/', '-')
            start_date = datetime.strptime(st, "%Y-%m-%d")
            end_date = datetime.strptime(ed, "%Y-%m-%d")
        else:
            raise ValueError
    except:
        assert_and_reply(False, f"""
使用方式: 
/sta_sum [起始日期] [结束日期]
/sta_sum [起始日期]
/sta_sum [天数]
""".strip())

    res = await get_long_statistic(ctx.group_id, start_date, end_date)
    return await ctx.asend_reply_msg(res)


# 发送总消息量关于时间的统计图
sta_time = CmdHandler(["/sta_time"], logger)
sta_time.check_cdrate(cd).check_wblist(gbl).check_group()
@sta_time.handle()
async def _(ctx: HandlerContext):
    cqs = extract_cq_code(ctx.get_msg())
    user_id = None
    if 'at' in cqs and len(cqs['at']) > 0:
        user_id = cqs['at'][0]['qq']
    try:
        days = int(ctx.get_args().strip().split()[0])
    except:
        logger.info(f'日期格式错误, 使用默认30天')
        days = 30
    res = await get_date_count_statistic(ctx.group_id, days, user_id)
    return await ctx.asend_reply_msg(res)


# 发送某个词的统计图
sta_word = CmdHandler(["/sta_word"], logger)
sta_word.check_cdrate(cd).check_wblist(gbl).check_group()
@sta_word.handle()
async def _(ctx: HandlerContext):
    args = ctx.get_args().strip().split()
    assert_and_reply(args, "请输入需要查询的词")
    word = args[0]
    try:
        days = int(args[1])
    except:
        logger.info(f'日期格式错误, 使用默认30天')
        days = 30
    res = await get_word_statistic(ctx.group_id, days, word)
    return await ctx.asend_reply_msg(res)


# 添加用户词汇
msgadd = CmdHandler(["/sta_add"], logger)
msgadd.check_superuser().check_wblist(gbl)
@msgadd.handle()
async def _(ctx: HandlerContext):
    words = ctx.get_args().strip().split()
    assert_and_reply(words, "请输入需要添加的词")
    userwords = file_db.get("userwords", [])
    stopwords = file_db.get("stopwords", [])
    for word in words:
        if word in stopwords: stopwords.remove(word)
        if word not in userwords: userwords.append(word)
    file_db.set("userwords", userwords)
    file_db.set("stopwords", stopwords)
    reset_jieba()
    return await ctx.asend_reply_msg(f"成功添加{len(words)}条用户词汇")
   

# 添加停用词汇
msgban = CmdHandler(["/sta_ban"], logger)
msgban.check_superuser().check_wblist(gbl)
@msgban.handle()
async def _(ctx: HandlerContext):
    words = ctx.get_args().strip().split()
    if len(words) == 0:
        return await msgban.finish("输入为空")
    userwords = file_db.get("userwords", [])
    stopwords = file_db.get("stopwords", [])
    for word in words:
        if word in userwords: userwords.remove(word)
        if word not in stopwords: stopwords.append(word)
    file_db.set("userwords", userwords)
    file_db.set("stopwords", stopwords)
    reset_jieba()
    return await ctx.asend_reply_msg(f"成功添加{len(words)}条停用词汇")
 

# ------------------------------------------------ 定时任务 ------------------------------------------------


# 定时统计消息
@scheduler.scheduled_job("cron", hour=STATICSTIC_TIME[0], minute=STATICSTIC_TIME[1], second=STATICSTIC_TIME[2])
async def cron_statistic():
    for group_id in notify_gwl.get():
        if group_id in gbl.get(): continue
        
        cancel_date = file_db.get("cancel_date", {})
        if group_id in cancel_date and cancel_date[group_id] == datetime.now().strftime("%Y-%m-%d"):
            logger.info(f'{group_id} 今天取消了统计图发送', flush=True)
            continue

        logger.info(f'尝试发送 {group_id} 统计图', flush=True)
        try:
            res = await get_day_statistic(group_id)
            await send_group_msg_by_bot(group_id, res)
        except Exception as e:
            logger.print_exc(f'发送 {group_id} 统计图失败')


# 取消今天的统计自动发送
cancel_today = CmdHandler("/sta_cancel_today", logger)
cancel_today.check_superuser().check_group().check_wblist(gbl).check_wblist(notify_gwl)
@cancel_today.handle()
async def _(ctx: HandlerContext):
    group_id = ctx.group_id
    cancel_date = file_db.get("cancel_date", {})
    if group_id in cancel_date and cancel_date[group_id] == datetime.now().strftime("%Y-%m-%d"):
        cancel_date.pop(group_id)
        file_db.set("cancel_date", cancel_date)
        return await ctx.asend_reply_msg(f'恢复今天的统计自动发送')
    else:
        cancel_date[group_id] = datetime.now().strftime("%Y-%m-%d")
        file_db.set("cancel_date", cancel_date)
        return await ctx.asend_reply_msg(f'取消今天的统计自动发送')
