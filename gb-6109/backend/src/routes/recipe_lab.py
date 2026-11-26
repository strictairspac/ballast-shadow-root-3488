from typing import Any

from fastapi import APIRouter, Body, Depends, Request

from src.config.resources import engine
from src.controllers.access import identity, operator
from src.services import recipe_lab

router = APIRouter(tags=["Visible Recipe Root"])


def _query_data(request: Request, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = dict(request.query_params)
    if body:
        data.update(body)
    return data


@router.get("/recipe-root", dependencies=[Depends(identity)])
@router.get("/recipe-roots/current", dependencies=[Depends(identity)])
@router.get("/visible-root", dependencies=[Depends(identity)])
@router.get("/recipe-roots/visible", dependencies=[Depends(identity)])
def current_root(request: Request):
    data = dict(request.query_params)
    with engine.begin() as db:
        return recipe_lab.root_view(db, data)


@router.get("/recipes")
def query_recipes_get(request: Request, user=Depends(identity)):
    data = dict(request.query_params)
    query_id = data.get("query_id") or data.get("id")
    cursor = (
        data.get("cursor")
        or data.get("page_token")
        or data.get("next_page_token")
        or data.get("after")
        or data.get("after_cursor")
    )
    with engine.begin() as db:
        if query_id:
            return recipe_lab.next_page(db, str(query_id), cursor)
        # GET is convenient for first query; it creates a durable continuation.
        return recipe_lab.start_query(db, data, user["username"])


@router.post("/recipe-queries", status_code=201)
@router.post("/recipes/query", status_code=201)
@router.post("/recipe/query", status_code=201)
@router.post("/fine-range-queries", status_code=201)
def start_recipe_query(data: dict[str, Any] = Body(default_factory=dict), user=Depends(identity)):
    with engine.begin() as db:
        return recipe_lab.start_query(db, data, user["username"])


@router.get("/recipe-queries")
def list_recipe_queries(request: Request, user=Depends(identity)):
    params = dict(request.query_params)
    active = params.get("active", "true").lower() not in {"0", "false", "all"}
    mine = params.get("mine", "false").lower() in {"1", "true", "yes"}
    owner = user["username"] if mine else params.get("owner")
    with engine.connect() as db:
        return recipe_lab.list_queries(db, owner=owner, active_only=active)


@router.get("/recipe-queries/{query_id}", dependencies=[Depends(identity)])
def recipe_query_detail(query_id: str):
    with engine.connect() as db:
        return recipe_lab.get_query(db, query_id)


def _next_response(query_id: str, cursor: str | None = None, body: dict[str, Any] | None = None):
    body_cursor = None
    if isinstance(body, dict):
        body_cursor = (
            body.get("cursor")
            or body.get("next_cursor")
            or body.get("page_token")
            or body.get("next_page_token")
            or body.get("after")
            or body.get("after_cursor")
            or body.get("token")
        )
    selected_cursor = cursor or body_cursor
    with engine.begin() as db:
        return recipe_lab.next_page(db, query_id, selected_cursor)


@router.get("/recipe-queries/{query_id}/next")
def next_recipe_query_get(query_id: str, cursor: str | None = None, user=Depends(identity)):
    return _next_response(query_id, cursor)


@router.post("/recipe-queries/{query_id}/next")
def next_recipe_query_post(
    query_id: str,
    cursor: str | None = None,
    body: dict[str, Any] | None = Body(default=None),
    user=Depends(identity),
):
    return _next_response(query_id, cursor, body)


@router.get("/recipe-queries/{query_id}/resume")
@router.post("/recipe-queries/{query_id}/resume")
def resume_recipe_query(
    query_id: str,
    cursor: str | None = None,
    body: dict[str, Any] | None = Body(default=None),
    user=Depends(identity),
):
    return _next_response(query_id, cursor, body)


@router.get("/recipe-queries/{query_id}/pages")
@router.post("/recipe-queries/{query_id}/pages")
def recipe_query_pages(
    query_id: str,
    cursor: str | None = None,
    body: dict[str, Any] | None = Body(default=None),
    user=Depends(identity),
):
    return _next_response(query_id, cursor, body)


@router.post("/recipe-root/events")
@router.post("/recipe-roots/current/events")
@router.post("/visible-root/events")
@router.post("/recipe-root/revisions")
def publish_recipe_event(data: dict[str, Any] = Body(default_factory=dict), user=Depends(operator)):
    with engine.begin() as db:
        return recipe_lab.apply_event(db, data, user["username"])


@router.get("/cases/{case_id}/recipe-root", dependencies=[Depends(identity)])
def case_recipe_root(case_id: int, request: Request):
    data = {**dict(request.query_params), "case_id": case_id}
    with engine.begin() as db:
        return recipe_lab.root_view(db, data)


@router.get("/cases/{case_id}/recipes")
def case_recipes_get(case_id: int, request: Request, user=Depends(identity)):
    data = {**dict(request.query_params), "case_id": case_id}
    query_id = data.get("query_id") or data.get("id")
    cursor = data.get("cursor") or data.get("page_token")
    with engine.begin() as db:
        if query_id:
            return recipe_lab.next_page(db, str(query_id), cursor)
        return recipe_lab.start_query(db, data, user["username"])


@router.post("/cases/{case_id}/recipe-queries", status_code=201)
def case_recipe_query(case_id: int, data: dict[str, Any] = Body(default_factory=dict), user=Depends(identity)):
    with engine.begin() as db:
        return recipe_lab.start_query(db, {**data, "case_id": case_id}, user["username"])


@router.post("/runs/{run_id}/recipe-queries", status_code=201)
def run_recipe_query(run_id: int, data: dict[str, Any] = Body(default_factory=dict), user=Depends(identity)):
    with engine.begin() as db:
        return recipe_lab.start_query(db, {**data, "run_id": run_id}, user["username"])


@router.post("/cases/{case_id}/recipe-root/events")
def case_publish_recipe_event(
    case_id: int,
    data: dict[str, Any] = Body(default_factory=dict),
    user=Depends(operator),
):
    with engine.begin() as db:
        return recipe_lab.apply_event(db, {**data, "case_id": case_id}, user["username"])
