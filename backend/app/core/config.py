"""应用配置：全部通过环境变量 / .env 注入，禁止硬编码密钥。

所有业务阈值（载重缓冲、时间窗缓冲、异常判定阈值、最大步数）都集中在这里，
便于配置化展示与评测复现。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]  # backend/
REPO_DIR = BASE_DIR.parent

#: 默认的大模型接入地址（阿里云百炼 / 通义千问，OpenAI 兼容模式）
DEFAULT_LLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


class Settings(BaseSettings):
    """应用配置。

    环境变量名与字段同名（大小写不敏感），例如 ``HARNESS_ENABLED``、
    ``DEEPSEEK_API_KEY``、``MAX_AGENT_STEPS``。
    """

    model_config = SettingsConfigDict(
        env_file=(REPO_DIR / ".env", BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---------- 基础 ----------
    app_name: str = "电商订单履约多智能体调度与异常闭环处置系统"
    app_env: str = Field(default="dev", alias="APP_ENV")
    debug: bool = False
    api_prefix: str = "/api/v1"
    cors_origins: str = "*"
    host: str = "127.0.0.1"
    port: int = 8000

    # ---------- Harness 编排 ----------
    # 关闭后退化为单 Agent 直出链路（对照实验基线）
    harness_enabled: bool = True
    # 单次运行的最大 Agent 切换步数，超限记为失败并进入报告
    max_agent_steps: int = 30
    # 人工驳回后 Resolver 允许重新决策的最大轮数
    human_max_rounds: int = 2
    # 可插拔 VRP 求解器名称（greedy_2opt / 后续可换 ortools）
    solver_name: str = "greedy_2opt"

    # ---------- 路径 ----------
    data_dir: str = str(REPO_DIR / "data")
    reports_dir: str = str(REPO_DIR / "reports")
    web_dir: str = str(REPO_DIR / "web")
    sqlite_path: str = str(REPO_DIR / "data" / "ecom_fulfillment.db")
    database_url: str = ""  # 留空则使用本地 SQLite

    # ---------- 大模型（OpenAI 兼容协议，标准库 urllib 直连）----------
    # 统一的 LLM_* 配置项；兼容旧的 DEEPSEEK_* 命名（后者作为回退）。
    # 已验证可用的接入方：
    #   阿里云百炼 / 通义千问：
    #     LLM_API_KEY=sk-...
    #     LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
    #     LLM_MODEL=qwen-plus
    #   DeepSeek：
    #     LLM_BASE_URL=https://api.deepseek.com
    #     LLM_MODEL=deepseek-chat
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = "qwen-plus"
    llm_temperature: float = 0.2
    llm_max_tokens: int = 2048
    llm_timeout: float = 60.0
    llm_max_retries: int = 2
    # 无 Key 时的演示降级开关；置 true 可强制走确定性模板（用于可复现的对照实验）。
    # 默认 False：配了 Key 就走真实模型，没配 Key 才退回演示模式，
    # 避免"配了 Key 却仍在演示模式"这种看起来像没接模型的假象。
    llm_mock_enabled: bool = False
    # 旧命名，保留兼容（LLM_* 为空时回退到这两个）
    deepseek_api_key: str = ""
    deepseek_base_url: str = ""

    # ---------- 业务阈值 ----------
    # 配送员出班时刻（小时），所有路线以此为起点推算 ETA
    shift_start_hour: float = 8.0
    # 载重校验缓冲（kg）：实际揽收不得超过 容量 - 缓冲
    capacity_buffer_kg: float = 0.0
    # 承诺时效缓冲（分钟）：允许超出时效窗的宽限
    time_window_buffer_min: float = 15.0
    # 单个收货点的签收服务时长（分钟）
    service_time_min: float = 10.0
    # 配送超时判定阈值（分钟）
    delay_threshold_min: float = 20.0
    # 揽收超载判定比例（揽收 / 容量 > 1 即超载）
    overload_ratio: float = 1.0
    # 出库产能见顶判定比例（揽收 / 容量 >= 比例即视为产能吃紧）
    surge_ratio: float = 0.9
    # 履约成本参数：里程单价（元/km）、人力单价（元/小时）、异常罚金（元/次）
    cost_per_km: float = 2.4
    cost_per_hour: float = 45.0
    anomaly_penalty: float = 120.0

    # ---------- 历史案例库（pgvector，可选）----------
    # 留空则退回本地 JSON + 哈希向量检索（零依赖，演示与评测均可跑）
    case_pgvector_url: str = ""
    case_embedding_dim: int = 512
    case_top_k: int = 3

    # ---------- 评测 ----------
    eval_seed: int = 42
    eval_scenarios_file: str = "scenarios.json"

    @property
    def resolved_llm_api_key(self) -> str:
        """返回实际生效的大模型 API Key。

        优先使用统一的 ``LLM_API_KEY``，为空时回退到旧命名 ``DEEPSEEK_API_KEY``。

        :return: API Key 字符串，未配置时为空串
        """
        return self.llm_api_key.strip() or self.deepseek_api_key.strip()

    @property
    def resolved_llm_base_url(self) -> str:
        """返回实际生效的大模型 Base URL（OpenAI 兼容协议根地址）。

        优先使用 ``LLM_BASE_URL``，为空时回退到 ``DEEPSEEK_BASE_URL``，
        两者都为空时使用阿里云百炼的默认地址。

        :return: Base URL（不含结尾斜杠）
        """
        raw = self.llm_base_url.strip() or self.deepseek_base_url.strip()
        return raw.rstrip("/") or DEFAULT_LLM_BASE_URL

    @property
    def sqlalchemy_url(self) -> str:
        """返回 SQLAlchemy 连接串。

        :return: 未显式配置时使用本地 SQLite 文件
        """
        if self.database_url:
            return self.database_url
        return f"sqlite:///{self.sqlite_path}"

    @property
    def cors_origin_list(self) -> list[str]:
        """解析跨域白名单。

        :return: 允许的来源列表
        """
        raw = self.cors_origins.strip()
        if raw == "*":
            return ["*"]
        return [o.strip() for o in raw.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    """获取进程内配置单例。

    :return: 配置对象
    """
    return Settings()


settings = get_settings()
