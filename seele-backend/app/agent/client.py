"""
LLM API 客户端封装
"""

from openai import AsyncOpenAI

from app.config import get_settings


def resolve_provider(model: str) -> tuple[str, str]:
    """根据模型名解析 API Key 与 Base URL"""
    settings = get_settings()

    if model.startswith(('kimi-', 'moonshot-')):
        api_key = settings.moonshot_api_key
        base_url = (
            'https://api.kimi.com/coding/v1'
            if api_key and api_key.startswith('sk-kimi-')
            else 'https://api.moonshot.cn/v1'
        )
    elif model.startswith('deepseek-'):
        api_key = settings.deepseek_api_key
        base_url = settings.deepseek_base_url
    elif model in settings.llm_extra_models_list:
        api_key = settings.llm_extra_api_key
        base_url = settings.llm_extra_base_url
    else:
        # 默认使用 Moonshot
        api_key = settings.moonshot_api_key
        base_url = 'https://api.moonshot.cn/v1'

    return api_key, base_url


def get_available_models() -> list[dict]:
    """返回可用模型列表（仅包含已配置 API Key 的提供方）"""
    settings = get_settings()
    models: list[dict] = []

    if settings.moonshot_api_key:
        models.append({
            'id': settings.moonshot_model,
            'name': _pretty_model_name(settings.moonshot_model),
            'provider': 'moonshot',
            'fast': False,
        })

    if settings.deepseek_api_key:
        models.append({
            'id': settings.deepseek_model,
            'name': _pretty_model_name(settings.deepseek_model),
            'provider': 'deepseek',
            'fast': False,
        })
        if settings.deepseek_flash_model and settings.deepseek_flash_model != settings.deepseek_model:
            models.append({
                'id': settings.deepseek_flash_model,
                'name': f'{_pretty_model_name(settings.deepseek_flash_model)}（快速）',
                'provider': 'deepseek',
                'fast': True,
            })

    for model_id in settings.llm_extra_models_list:
        if model_id not in {m['id'] for m in models}:
            models.append({
                'id': model_id,
                'name': f'自定义 · {model_id}',
                'provider': 'custom',
                'fast': False,
            })

    return models


def _pretty_model_name(model_id: str) -> str:
    """把模型 ID 转成简短易读的展示名"""
    names = {
        'kimi-k2.7': 'Kimi K2.7',
        'deepseek-v4-pro': 'DeepSeek V4 Pro',
        'deepseek-v4-flash': 'DeepSeek V4 Flash',
    }
    return names.get(model_id, model_id)


def is_model_available(model: str) -> bool:
    """判断模型是否已配置且可用"""
    return any(m['id'] == model for m in get_available_models())


def get_planner_model(model: str | None) -> str:
    """返回工具决策阶段使用的模型。

    选择 DeepSeek 主模型时，决策阶段改用 flash 快速模型，降低首跳延迟；
    其余场景（Kimi / 自定义 / 已选 flash）沿用用户选择的模型，保证行为一致。
    """
    settings = get_settings()
    chosen = model or settings.llm_model or settings.moonshot_model

    if (
        settings.deepseek_api_key
        and chosen == settings.deepseek_model
        and settings.deepseek_flash_model
        and settings.deepseek_flash_model != chosen
    ):
        return settings.deepseek_flash_model
    return chosen


class LlmClient:
    """统一 LLM 异步客户端，支持 Kimi / DeepSeek / 自定义 OpenAI 兼容接口"""

    def __init__(self, model: str | None = None, timeout: float = 60.0, max_retries: int = 0):
        settings = get_settings()
        self.model = model or settings.llm_model or settings.moonshot_model
        api_key, base_url = resolve_provider(self.model)

        self.api_key = api_key or 'dummy'
        self.client = AsyncOpenAI(
            api_key=self.api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            default_headers={'User-Agent': 'claude-code/1.0 (Coding Agent)'},
        )

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 1.0,
        stream: bool = False,
    ):
        """调用聊天补全接口"""
        kwargs = {
            'model': self.model,
            'messages': messages,
            'temperature': temperature,
            'stream': stream,
        }
        if tools:
            kwargs['tools'] = tools
            kwargs['tool_choice'] = 'auto'
        return await self.client.chat.completions.create(**kwargs)


class MoonshotClient(LlmClient):
    """兼容旧调用方式的 Moonshot 客户端（保留别名）"""

    def __init__(self, model: str | None = None, timeout: float = 60.0, max_retries: int = 2):
        super().__init__(model=model, timeout=timeout, max_retries=max_retries)
