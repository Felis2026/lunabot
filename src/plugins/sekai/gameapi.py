import os

from ..utils import *
from .common import *
from .handler import *

gameapi_config = Config('sekai.gameapi')

@dataclass
class GameApiConfig:
    api_status_url: Optional[str] = None
    profile_api_url: Optional[str] = None 
    suite_api_url: Optional[str] = None
    suite_status_sources: Optional[list[str]] = None
    mysekai_api_url: Optional[str] = None  
    mysekai_photo_api_url: Optional[str] = None 
    mysekai_upload_time_api_url: Optional[str] = None 
    update_msr_sub_api_url: Optional[str] = None
    ranking_api_url: Optional[str] = None
    send_boost_api_url: Optional[str] = None
    create_account_api_url: Optional[str] = None
    ad_result_update_time_api_url: Optional[str] = None
    ad_result_api_url: Optional[str] = None


def get_gameapi_config(ctx: SekaiHandlerContext) -> GameApiConfig:
    """读取当前区服的 GameApi 配置，忽略配置文件中未声明的多余键。"""
    raw_config = gameapi_config.get(ctx.region, {}) or {}
    allowed_keys = set(GameApiConfig.__annotations__.keys())
    return GameApiConfig(**{k: v for k, v in raw_config.items() if k in allowed_keys})


# 请求游戏API data_type: json/bytes/None
async def request_gameapi(url: str, method: str = 'GET', data_type: str | None = 'json', **kwargs):
    token = config.get('gameapi_token', '')
    # Default to zstd; can be overridden by gameapi_accept_encoding in sekai.yaml
    accept_encoding = config.get('gameapi_accept_encoding', 'zstd', raise_exc=False)
    extra_header_name = os.getenv('SEKAI_EXTRA_HEADER_NAME', '').strip()

    # Always send Authorization; optionally append one extra header from .env
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept-Encoding': accept_encoding,
    }
    if extra_header_name:
        headers[extra_header_name] = token
    
    if 'headers' in kwargs:
        headers.update(kwargs['headers'])
        del kwargs['headers']

    try:
        async with get_client_session().request(method, url, headers=headers, verify_ssl=False, **kwargs) as resp:
            if resp.status != 200:
                raw_detail = ""
                body_text = ""
                try:
                    body_text = await resp.text()
                    # 统一保留原始结构化错误体：
                    # 1. 若上游返回 {"detail": ...}，沿用 detail 字段；
                    # 2. 若上游直接返回 JSON 对象（如 suite-api 的 404 message），保留整个对象；
                    # 3. 非 JSON 时再退回原始文本。
                    parsed_body = loads_json(body_text)
                    if isinstance(parsed_body, dict) and 'detail' in parsed_body:
                        raw_detail = parsed_body['detail']
                    else:
                        raw_detail = parsed_body
                except:
                    raw_detail = body_text
                # 保留原始 detail 供上层业务判断；日志仍使用摘要文本，避免超长错误体刷爆日志。
                log_detail = summarize_http_error_detail(raw_detail, resp.content_type)
                utils_logger.error(f"请求游戏API后端 {url} 失败: {resp.status} {log_detail}")
                raise HttpError(resp.status, raw_detail)
            
            # 记录服务器实际返回的压缩格式（aiohttp会自动解压）
            content_encoding = (resp.headers.get('Content-Encoding') or '').lower()
            if content_encoding == 'zstd':
                utils_logger.info(f" aiohttp 已自动解压了 ZSTD 数据！接口: {url}")
            elif content_encoding:
                utils_logger.info(f" aiohttp 已自动解压了 {content_encoding.upper()} 数据！接口: {url}")
            else:
                utils_logger.info(f" 游戏API未返回压缩编码(Identity) 接口: {url}")
                
            if data_type is None:
                return resp
            
            # 下面的老逻辑完全不用动，因为 aiohttp 已经在 await resp.read/json() 的时候把解压工作做完了！
            elif data_type == 'json':
                if "text/plain" in resp.content_type:
                    return loads_json(await resp.text())
                elif "application/octet-stream" in resp.content_type:
                    import io
                    return loads_json(io.BytesIO(await resp.read()).read())
                else:
                    return await resp.json()
            elif data_type == 'bytes':
                return await resp.read()
            else:
                raise Exception(f"不支持的数据类型: {data_type}")
                
    except aiohttp.ClientConnectionError as e:
        raise Exception(f"连接游戏API后端失败，请稍后再试")
