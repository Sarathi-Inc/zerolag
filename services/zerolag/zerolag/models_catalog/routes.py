from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from zerolag.accounts.deps import current_user
from zerolag.accounts.models import User
from zerolag.models_catalog.routing import effective_route


def _price(value: Decimal) -> str:
    """Two decimal places, or more when the price needs them."""
    exponent = value.as_tuple().exponent
    return f"{value:.2f}" if isinstance(exponent, int) and exponent >= -2 else str(value)


router = APIRouter(prefix="/api/models")


@router.get("")
async def list_models(
    request: Request, _user: Annotated[User, Depends(current_user)]
) -> list[dict[str, Any]]:
    catalog = request.app.state.catalog
    keys = request.app.state.provider_keys
    return [
        {
            "id": m.id,
            "label": m.label,
            "provider": m.provider,
            "tier": m.tier,
            "enabled": m.enabled,
            "available": m.enabled and effective_route(catalog, m, keys) is not None,
            "supports_tools": m.supports_tools,
            "supports_vision": m.supports_vision,
            "context": m.context,
            "input_per_mtok": _price(m.input_per_mtok),
            "output_per_mtok": _price(m.output_per_mtok),
        }
        for m in catalog.models
    ]
