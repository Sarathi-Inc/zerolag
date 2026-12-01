from pydantic_settings import BaseSettings, SettingsConfigDict


class KnowledgeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ZEROLAG_KNOWLEDGE_", extra="ignore")

    database_url: str = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag"
    gateway_url: str = "http://localhost:8000/gateway"
    gateway_token: str = ""
    embed_model: str = ""
    rerank_model: str = ""
    context_tokens: int = 3000
