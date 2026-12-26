"""Plugin entry point."""
from .provider import KlavaWebRouterProvider


def register(ctx) -> None:
    ctx.register_web_search_provider(KlavaWebRouterProvider())
