from time import time
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError

from src.domain.fixtures import BASE
from src.domain.pager import PageBudgetExceeded, ShadowPager
from src.domain.recipe import recipe_set
from src.domain.recipe_query import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    RecipeQueryService,
    RecipeQueryState,
    RecipeQueryError,
    QueryNotFoundError,
    extract_range_aliases,
)
from src.domain.scenario import CONFIG, PHASES
from src.models.cases import cases
from src.models.recipe_lab import recipe_query_sessions, recipe_root_events, recipe_streams
from src.models.runs import runs

DEFAULT_STREAM = "default"


def now() -> int:
    return int(time())


def resolve_stream_key(db, data: dict[str, Any] | None = None) -> str:
    data = data or {}
    case_id = data.get("case_id")
    run_id = data.get("run_id")
    if run_id is not None and case_id is None:
        row = db.execute(select(runs.c.case_id).where(runs.c.id == int(run_id))).first()
        if row is None:
            raise HTTPException(404, "执行批次不存在")
        case_id = row[0]
    if case_id is not None:
        return f"case:{int(case_id)}"
    key = data.get("stream") or data.get("stream_key")
    return str(key or DEFAULT_STREAM)


def _initial_recipes(db, stream_key: str, data: dict[str, Any]):
    if stream_key.startswith("case:"):
        case_id = int(stream_key.split(":", 1)[1])
        row = db.execute(select(cases.c.payload).where(cases.c.id == case_id)).first()
        if row is None:
            raise HTTPException(404, "资料不存在")
        payload = row[0] or {}
        try:
            initial = recipe_set(payload.get("initial"), "initial")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        keep = payload.get("keep_baseline")
        if not isinstance(keep, bool):
            keep = True
        budget = data.get("budget") or CONFIG["default_parameter"]
        return initial, bool(keep), int(budget)

    budget = int(data.get("budget") or CONFIG["default_parameter"])
    return recipe_set(BASE, "initial"), bool(data.get("keep_baseline", True)), budget


def ensure_stream(db, stream_key: str, data: dict[str, Any] | None = None, *, actor: str = "system"):
    data = data or {}
    row = db.execute(select(recipe_streams).where(recipe_streams.c.stream_key == stream_key)).mappings().first()
    if row is not None:
        return dict(row)

    initial, keep, budget = _initial_recipes(db, stream_key, data)
    if not 1 <= budget <= CONFIG["max_parameter"]:
        raise HTTPException(422, f"物理页预算必须是 1 至 {CONFIG['max_parameter']}")
    if budget < len(initial):
        raise HTTPException(422, "物理页预算放不下初始配方根")
    pager = ShadowPager(initial, budget, keep)
    values = {
        "stream_key": stream_key,
        "current_number": 0,
        "pager_state": pager.to_state(),
        "budget": budget,
        "keep_baseline": keep,
        "created_by": actor,
        "created_at": now(),
        "updated_at": now(),
    }
    try:
        with db.begin_nested():
            db.execute(insert(recipe_streams).values(**values))
    except IntegrityError:
        # A concurrent first request can win the stream insertion race.
        pass
    return dict(db.execute(
        select(recipe_streams).where(recipe_streams.c.stream_key == stream_key)
    ).mappings().first())


def _pager(row) -> ShadowPager:
    return ShadowPager.from_state(row["pager_state"])


def root_view(db, data: dict[str, Any] | None = None):
    data = data or {}
    stream_key = resolve_stream_key(db, data)
    row = ensure_stream(db, stream_key, data)
    pager = _pager(row)
    snapshot = pager.snapshot_root()
    return {
        "stream": stream_key,
        "root_number": snapshot.number,
        "root_id": snapshot.number,
        "root": snapshot.label,
        "source_root": snapshot.label,
        "budget": pager.budget,
        "physical_pages_used": len(pager.pages),
        "free_pages": pager.budget - len(pager.pages),
        "protected_pages": sorted(pager.protected),
        "backup_root_number": pager.backup.number if pager.backup else None,
        "query_uses_page_pool": False,
        "recipes": [{
            "recipe": recipe.code,
            "code": recipe.code,
            "fine_bp": recipe.fine,
            "coarse_bp": recipe.coarse,
            "root_number": snapshot.number,
            "root": snapshot.label,
            "source_root": snapshot.label,
        } for recipe in snapshot.recipes],
    }


def _filter_kwargs(data: dict[str, Any]) -> dict[str, Any]:
    def first(*names):
        for name in names:
            if data.get(name) is not None:
                return data[name]
        return None

    page_size = first("page_size", "limit", "size", "per_page")
    if page_size is None:
        page_size = DEFAULT_PAGE_SIZE
    try:
        page_size = int(page_size)
        if not 1 <= page_size <= MAX_PAGE_SIZE:
            raise RecipeQueryError
    except (TypeError, ValueError, RecipeQueryError) as exc:
        raise HTTPException(422, f"每页条数必须是 1 至 {MAX_PAGE_SIZE} 的整数") from exc

    lo, hi = extract_range_aliases(data)
    lo = 0 if lo is None else lo
    hi = 10000 if hi is None else hi
    try:
        lo = 0 if lo is None else int(lo)
        hi = 10000 if hi is None else int(hi)
        if not 0 <= lo <= hi <= 10000:
            raise RecipeQueryError
    except (TypeError, ValueError, RecipeQueryError) as exc:
        raise HTTPException(422, "细料区间必须满足 0 ≤ 下限 ≤ 上限 ≤ 10000") from exc
    return {"fine_min": lo, "fine_max": hi, "page_size": page_size}


def start_query(db, data: dict[str, Any], actor: str):
    stream_key = resolve_stream_key(db, data)
    stream = ensure_stream(db, stream_key, data, actor=actor)
    pager = _pager(stream)
    filters = _filter_kwargs(data)
    query_id = data.get("query_id") or data.get("id")

    service = RecipeQueryService(pager)
    try:
        page = service.start(query_id=query_id, owner=actor, stream=stream_key, **filters)
    except RecipeQueryError as exc:
        raise HTTPException(422, str(exc)) from exc

    state = service.get_query(page["query_id"])
    timestamp = now()
    db.execute(insert(recipe_query_sessions).values(
        query_id=state.id,
        stream_key=stream_key,
        root_number=state.root_number,
        fine_min=state.fine_min,
        fine_max=state.fine_max,
        page_size=state.page_size,
        status="completed" if state.done else "active",
        state=state.to_dict(),
        owner=actor,
        created_at=timestamp,
        updated_at=timestamp,
    ))
    return page


def _locked_query(db, query_id: str):
    row = db.execute(
        select(recipe_query_sessions)
        .where(recipe_query_sessions.c.query_id == str(query_id))
        .with_for_update()
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "查询不存在或已随临时存储清除")
    return dict(row)


def next_page(db, query_id: str, cursor: str | None = None):
    row = _locked_query(db, query_id)
    try:
        state = RecipeQueryState.from_dict(row["state"])
        service = RecipeQueryService(store={state.id: state.to_dict()})
        page = service.next_page(state.id, cursor=cursor)
        updated = service.get_query(state.id)
    except QueryNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RecipeQueryError as exc:
        raise HTTPException(422, str(exc)) from exc

    db.execute(update(recipe_query_sessions).where(
        recipe_query_sessions.c.query_id == state.id
    ).values(
        state=updated.to_dict(),
        status="completed" if updated.done else "active",
        updated_at=now(),
    ))
    return page


def get_query(db, query_id: str):
    row = db.execute(select(recipe_query_sessions).where(
        recipe_query_sessions.c.query_id == str(query_id)
    )).mappings().first()
    if row is None:
        raise HTTPException(404, "查询不存在")
    state = RecipeQueryState.from_dict(row["state"])
    return {
        "query_id": state.id,
        "stream": state.stream,
        "root_number": state.root_number,
        "root": state.root_label,
        "source_root": state.root_label,
        "fine_min": state.fine_min,
        "fine_max": state.fine_max,
        "page_size": state.page_size,
        "page_number": state.page_number,
        "consumed": state.consumed,
        "done": state.done,
        "status": "completed" if state.done else "active",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "resume": f"/recipe-queries/{state.id}/next",
    }


def list_queries(db, *, owner: str | None = None, active_only: bool = True, limit: int = 50):
    statement = select(recipe_query_sessions).order_by(recipe_query_sessions.c.updated_at.desc()).limit(limit)
    rows = db.execute(statement).mappings().all()
    result = []
    for row in rows:
        item = get_query(db, row["query_id"])
        if active_only and item["done"]:
            continue
        if owner is not None and row["owner"] != owner:
            continue
        result.append(item)
    return result


def apply_event(db, data: dict[str, Any], actor: str):
    stream_key = resolve_stream_key(db, data)
    stream = ensure_stream(db, stream_key, data, actor=actor)
    locked = db.execute(
        select(recipe_streams).where(recipe_streams.c.stream_key == stream_key).with_for_update()
    ).mappings().first()
    pager = _pager(locked)

    op = data.get("op") or data.get("action") or "revise"
    denied = False
    if op in {"release_baseline", "release", "unpin_baseline"}:
        released = pager.release()
        event = {
            "op": "release_baseline",
            "phase": "unpin",
            "assigned": [],
            "recycled": [],
            "released": released,
            "label": "释放基准快照",
        }
    elif op in {"revise", "replace", "publish", "change"}:
        phase = data.get("phase") or ("published" if op in {"publish", "replace"} else "published")
        if phase not in PHASES:
            raise HTTPException(422, "phase 必须是 volatile、flushed 或 published")
        changes_data = data.get("changes")
        if changes_data is None:
            changes_data = data.get("recipes")
        if not isinstance(changes_data, list) or not 1 <= len(changes_data) <= 128:
            raise HTTPException(422, "changes 须为 1 至 128 条配方")
        try:
            changes = recipe_set(changes_data, "changes") if len(changes_data) <= 32 else [
                # Larger query fixtures remain possible; preserve the same row
                # validation without the scenario's 32-row replay limit.
                *_lenient_recipes(changes_data)
            ]
            assigned, recycled, released, label = pager.replace(changes, phase)
            event = {
                "op": "revise", "phase": phase, "assigned": assigned,
                "recycled": recycled, "released": released, "label": label,
            }
        except PageBudgetExceeded as exc:
            denied = True
            event = {
                "op": "revise", "phase": phase, "assigned": [], "recycled": [],
                "released": [], "label": str(exc), "budget_exceeded": True,
            }
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    else:
        raise HTTPException(422, "不支持的发布操作")

    next_number = db.scalar(
        select(func.coalesce(func.max(recipe_root_events.c.step_number), 0) + 1)
        .where(recipe_root_events.c.stream_key == stream_key)
    )
    timestamp = now()
    db.execute(insert(recipe_root_events).values(
        stream_key=stream_key,
        step_number=int(next_number),
        op=event["op"],
        phase=event.get("phase"),
        root_number=pager.root.number,
        result=event,
        actor=actor,
        created_at=timestamp,
    ))
    db.execute(update(recipe_streams).where(
        recipe_streams.c.stream_key == stream_key
    ).values(
        current_number=pager.root.number,
        pager_state=pager.to_state(),
        updated_at=timestamp,
    ))

    snapshot = pager.snapshot_root()
    return {
        **event,
        "denied": denied,
        "stream": stream_key,
        "step_number": int(next_number),
        "root_number": snapshot.number,
        "root": snapshot.label,
        "source_root": snapshot.label,
        "physical_pages_used": len(pager.pages),
        "free_pages": pager.budget - len(pager.pages),
        "recipes": [{
            "recipe": recipe.code,
            "fine_bp": recipe.fine,
            "coarse_bp": recipe.coarse,
            "root_number": snapshot.number,
            "root": snapshot.label,
        } for recipe in snapshot.recipes],
    }


def _lenient_recipes(rows):
    from src.domain.recipe_query import normalize_recipe
    return [normalize_recipe(row) for row in rows]
