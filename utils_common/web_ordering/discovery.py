"""Published search-discovery content for the website (pages, terms, areas, restaurant profiles, dish classes).

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . discovery_public (fn, ordelo_datamodels/ordering/search_discovery.sql): reads discovery_doc, discovery_term, discovery_area, discovery_item, ordelo_config
(end of database objects)

published() -> discovery_public(p_town, p_rest_refs, p_paths_only). Called by POST /web/discovery in
watomation/routers/web_hooks.py. Reference: docs/search-discovery.md.
"""

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from .common import RESTAURANTS, WebError, query


class DiscoveryRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    town: str | None = Field(default=None, max_length=40)
    rest_ref: str | None = Field(default=None, min_length=4, max_length=4)
    paths_only: bool = False


async def published(town: str | None = None, rest_ref: str | None = None, paths_only: bool = False) -> dict:
    """Return discovery_public() unchanged: {result: off} or {result: ok, pages, ...}.

    town and rest_ref are checked against RESTAURANTS; a town limits restaurants and dishes to its restaurants.
    """
    towns = {entry["town"] for entry in RESTAURANTS.values()}
    if town is not None and town not in towns:
        raise WebError("unknown_town", 400)
    ref = rest_ref.upper() if rest_ref else None
    if ref is not None and ref not in RESTAURANTS:
        raise WebError("unknown_restaurant", 400)
    if ref is not None:
        refs = [ref]
    elif town is not None:
        refs = sorted(r for r, entry in RESTAURANTS.items() if entry["town"] == town)
    else:
        refs = None
    try:
        rows = await query("SELECT public.discovery_public(%s, %s, %s) AS payload", (town, refs, paths_only))
        return rows[0]["payload"]
    except Exception as exc:  # the payload is public, but keep the log line free of it
        logger.error("Discovery read failed: {}", type(exc).__name__)
        raise WebError("discovery_unavailable", 503) from exc
