from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response

RESERVED_PREFIXES: tuple[str, ...] = ("/api/",)


def not_reserved(request: Request) -> None:
    """Keep paths the API owns from falling back to the SPA entry HTML."""
    if request.url.path.startswith(RESERVED_PREFIXES):
        raise HTTPException(status_code=404)


def revalidate(request: Request, response: Response) -> None:
    """Have browsers check for a new build on every load; only Vite's hashed files under /assets/ never change."""
    # A navigation gets the entry HTML under /assets/ too.
    navigation = "text/html" in request.headers.get("accept", "")
    if navigation or not request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"


def add_frontend(app: FastAPI, directory: Path) -> None:
    router = APIRouter(dependencies=[Depends(not_reserved), Depends(revalidate)])
    router.frontend("/", directory=directory)
    app.include_router(router)
