from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from app.core.config import Settings, get_settings


def create_redis_client(cfg: Settings | None = None) -> Redis:
    target = cfg or get_settings()
    return Redis(
        host=target.redis_host,
        port=target.redis_port,
        db=target.redis_db,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
        retry=Retry(NoBackoff(), 0),
    )


settings = get_settings()
redis_client = create_redis_client(settings)


async def get_redis() -> Redis:
    return redis_client
