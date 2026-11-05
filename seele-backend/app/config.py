"""
应用配置模块
"""

from pathlib import Path
from typing import Optional
from functools import lru_cache


_version_path = Path(__file__).resolve().parents[2] / 'VERSION'
BASE_VERSION = _version_path.read_text(encoding='utf-8').strip() if _version_path.exists() else '2.3.0'
APP_VERSION = BASE_VERSION

from pydantic import model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """应用配置"""

    # 部署环境: dev | prod
    deploy_env: str = "dev"

    # 数据库配置
    db_host: str = "localhost"
    db_port: int = 3306
    db_user: str = "root"
    db_password: str = ""
    db_name: str = "seele"
    db_ssh_target: Optional[str] = None
    db_ssh_db_host: str = "127.0.0.1"

    # 应用配置
    app_host: str = "0.0.0.0"
    app_port: int = 9000

    # 东方财富API配置
    eastmoney_base_url: str = "https://push2.eastmoney.com"

    # Moonshot AI (Kimi) 配置
    moonshot_api_key: str = ""
    moonshot_model: str = "kimi-k2.7"

    # DeepSeek AI 配置
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-v4-pro"
    deepseek_flash_model: str = "deepseek-v4-flash"
    deepseek_base_url: str = "https://api.deepseek.com/v1"

    # 自定义 OpenAI 兼容接口（可选，用于接入其他模型提供方）
    llm_extra_api_key: str = ""
    llm_extra_base_url: str = ""
    llm_extra_models: str = ""

    # 默认 LLM 模型（为空时按可用 key 自动选择）
    llm_model: Optional[str] = None

    # 认证配置
    secret_key: str = ""
    admin_password: str = "seele"

    # 七牛云 Kodo 配置
    qiniu_access_key: str = ""
    qiniu_secret_key: str = ""
    qiniu_bucket: str = ""
    qiniu_domain: str = ""

    # 聚宽 JQData 配置
    jqdata_username: str = ""
    jqdata_password: str = ""

    # 以下为可覆盖参数，None 表示使用 deploy_env 自动推导
    db_pool_size: Optional[int] = None
    db_max_overflow: Optional[int] = None
    uvicorn_reload: Optional[bool] = None
    uvicorn_workers: Optional[int] = None
    sync_max_workers: Optional[int] = None

    # Baostock 日线同步并发调优（None 表示使用 deploy_env 自动推导）
    baostock_chunk_size: Optional[int] = None
    baostock_chunk_threads: Optional[int] = None
    baostock_per_request_timeout: Optional[float] = None
    baostock_retry_timeout: Optional[float] = None
    baostock_retry_attempts: Optional[int] = None
    baostock_request_delay: Optional[float] = None

    # AkShare 日线同步分片大小（None 表示使用 deploy_env 自动推导）
    akshare_chunk_size: Optional[int] = None

    @model_validator(mode="after")
    def apply_env_defaults(self):
        defaults = {
            "dev": {
                "db_pool_size": 20,
                "db_max_overflow": 10,
                "uvicorn_reload": True,
                "uvicorn_workers": 1,
                "sync_max_workers": 10,
                "baostock_chunk_size": 40,
                "baostock_chunk_threads": 1,
                "baostock_per_request_timeout": 5.0,
                "baostock_retry_timeout": 8.0,
                "baostock_retry_attempts": 1,
                "baostock_request_delay": 0.0,
                "akshare_chunk_size": 200,
            },
            "prod": {
                "db_pool_size": 5,
                "db_max_overflow": 5,
                "uvicorn_reload": False,
                "uvicorn_workers": 1,
                "sync_max_workers": 2,
                "baostock_chunk_size": 40,
                "baostock_chunk_threads": 1,
                "baostock_per_request_timeout": 8.0,
                "baostock_retry_timeout": 12.0,
                "baostock_retry_attempts": 1,
                "baostock_request_delay": 0.0,
                "akshare_chunk_size": 200,
            },
        }

        env_defaults = defaults.get(self.deploy_env, defaults["dev"])
        for key, value in env_defaults.items():
            if getattr(self, key) is None:
                setattr(self, key, value)

        if not self.secret_key:
            import secrets
            self.secret_key = secrets.token_urlsafe(32)

        # 未显式指定 LLM 模型时，按可用 API key 自动选择
        if not self.llm_model:
            if self.deepseek_api_key:
                self.llm_model = self.deepseek_model
            else:
                self.llm_model = self.moonshot_model
        return self

    @property
    def database_url(self) -> str:
        """数据库连接URL"""
        return f"mysql+pymysql://{self.db_user}:{self.db_password}@{self.db_host}:{self.db_port}/{self.db_name}"

    @property
    def llm_extra_models_list(self) -> list[str]:
        """解析逗号分隔的自定义模型 ID 列表"""
        return [m.strip() for m in self.llm_extra_models.split(',') if m.strip()]

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@lru_cache()
def get_settings() -> Settings:
    """获取配置单例"""
    return Settings()
