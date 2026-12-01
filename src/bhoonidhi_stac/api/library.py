"""The library's pages under ``/library``: an index, one page per topic and
one fact sheet per sensor, each as JSON with the page as Markdown and every
source it cites."""

from __future__ import annotations

from functools import cache
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from stac_fastapi.pgstac.core import CoreCrudClient
from stac_fastapi.types.requests import get_base_url

from bhoonidhi_stac import library
from bhoonidhi_stac.collections import load_manifest

# The pages change only with a new release of the server.
_CACHE = {"Cache-Control": "public, max-age=3600"}

TITLE = "Remote sensing library: sensor fact sheets and guides, with their sources"

router = APIRouter(prefix="/library", tags=["Library"])


@cache
def _manifest() -> dict[str, dict[str, Any]]:
    return {e["collection_id"]: e for e in load_manifest()}


def _links(request: Request, path: str) -> list[dict[str, str]]:
    base = get_base_url(request).rstrip("/")
    return [
        {"rel": "self", "type": "application/json", "href": f"{base}/{path}"},
        {"rel": "root", "type": "application/json", "href": f"{base}/"},
    ]


@router.get("", summary="Every page of the library")
def library_index(request: Request) -> JSONResponse:
    body = library.index()
    base = get_base_url(request).rstrip("/")
    for page in body["pages"]:
        page["href"] = f"{base}/{page['href']}"
    body = {"title": TITLE, **body, "links": _links(request, "library")}
    return JSONResponse(body, headers=_CACHE)


@router.get("/sensors/{sensor_id}", summary="A sensor's fact sheet")
def library_sensor(sensor_id: str, request: Request) -> JSONResponse:
    if sensor_id not in library.sensors():
        raise HTTPException(
            status_code=404, detail=f"No sensor fact sheet {sensor_id!r}"
        )
    body = {
        **library.sensor_page(sensor_id, _manifest()),
        "links": _links(request, f"library/sensors/{sensor_id}"),
    }
    return JSONResponse(body, headers=_CACHE)


@router.get("/{page_id}", summary="A page on a concept, a use or the tools")
def library_topic(page_id: str, request: Request) -> JSONResponse:
    if page_id not in library.topics():
        raise HTTPException(status_code=404, detail=f"No library page {page_id!r}")
    body = {
        **library.topic_page(page_id, _manifest()),
        "links": _links(request, f"library/{page_id}"),
    }
    return JSONResponse(body, headers=_CACHE)


class LibraryClient(CoreCrudClient):
    """The stock client, with the library linked from the landing page."""

    async def landing_page(self, **kwargs: Any) -> Any:
        page = await super().landing_page(**kwargs)
        base = get_base_url(kwargs["request"]).rstrip("/")
        page["links"].append(
            {
                "rel": "describedby",
                "type": "application/json",
                "title": TITLE,
                "href": f"{base}/library",
            }
        )
        return page
