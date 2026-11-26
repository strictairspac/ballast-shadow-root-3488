"""Snapshot-backed recipe queries.

The query state intentionally stores immutable recipe values.  It never allocates
or locks a :class:`~src.domain.pager.ShadowPager` physical page, so reclaiming and
reusing page ids cannot change a query snapshot that is still being paged.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import uuid
from collections.abc import MutableMapping
from dataclasses import asdict, dataclass, field
from time import time
from typing import Any, Callable, Iterable, Mapping

from .recipe import Recipe

FINE_MIN = 0
FINE_MAX = 10_000
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 1_000_000


class RecipeQueryError(ValueError):
    """Invalid query, cursor or persisted query state."""


class QueryNotFoundError(RecipeQueryError, KeyError):
    pass


class InvalidCursorError(RecipeQueryError):
    pass


def _now() -> float:
    return time()


def normalize_recipe(value: Any) -> Recipe:
    """Accept Recipe objects, canonical rows and a few common field aliases."""
    if isinstance(value, Recipe):
        return value

    if isinstance(value, (list, tuple)) and len(value) in (2, 3):
        code, fine = value[0], value[1]
        coarse = value[2] if len(value) == 3 else None
        value = {"recipe": code, "fine_bp": fine, "coarse_bp": coarse}

    if isinstance(value, Mapping):
        get = value.get
        code = get("recipe", get("code", get("id", get("name"))))
        fine = get(
            "fine_bp",
            get("fine", get("fineBp", get("fine_value", get("fine_min_bp")))),
        )
        coarse = get(
            "coarse_bp",
            get("coarse", get("coarseBp", get("coarse_value"))),
        )
    else:
        code = getattr(value, "code", getattr(value, "recipe", None))
        fine = getattr(value, "fine_bp", getattr(value, "fine", None))
        coarse = getattr(value, "coarse_bp", getattr(value, "coarse", None))

    if code is None or fine is None:
        raise RecipeQueryError("配方快照缺少配方号或细料基点")
    if type(fine) is not int:
        raise RecipeQueryError("细料基点必须是整数")
    if not FINE_MIN <= fine <= FINE_MAX:
        raise RecipeQueryError(f"细料基点必须在 {FINE_MIN} 至 {FINE_MAX} 之间")
    if coarse is None:
        coarse = FINE_MAX - fine
    if type(coarse) is not int:
        raise RecipeQueryError("粗料基点必须是整数")

    return Recipe(str(code), fine, coarse)


@dataclass(frozen=True)
class RootSnapshot:
    number: int
    recipes: tuple[Recipe, ...]

    def __post_init__(self) -> None:
        if type(self.number) is not int or self.number < 0:
            raise RecipeQueryError("根次必须是非负整数")
        object.__setattr__(self, "recipes", tuple(normalize_recipe(item) for item in self.recipes))

    @property
    def label(self) -> str:
        return f"R{self.number}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "root": self.label,
            "recipes": [asdict(recipe) for recipe in self.recipes],
        }


def as_root_snapshot(source: Any) -> RootSnapshot:
    if isinstance(source, RootSnapshot):
        return source
    if isinstance(source, tuple) and len(source) == 2:
        number, recipes = source
        return RootSnapshot(int(number), tuple(recipes))
    if hasattr(source, "snapshot_root"):
        snapshot = source.snapshot_root()
        return as_root_snapshot(snapshot)
    if hasattr(source, "root"):
        root = source.root
        number = getattr(root, "number", None)
        pages = getattr(source, "pages", {})
        pointers = getattr(root, "pointers", {})
        if number is None:
            raise RecipeQueryError("无法从根对象读取根次")
        recipes = tuple(pages[page_id] for page_id in pointers.values())
        return RootSnapshot(int(number), recipes)
    if isinstance(source, Mapping) and "number" in source and "recipes" in source:
        return RootSnapshot(int(source["number"]), tuple(source["recipes"]))
    raise RecipeQueryError("无法识别配方根快照")


def normalize_range(fine_min: Any = FINE_MIN, fine_max: Any = FINE_MAX) -> tuple[int, int]:
    if fine_min is None:
        fine_min = FINE_MIN
    if fine_max is None:
        fine_max = FINE_MAX
    if type(fine_min) is not int or type(fine_max) is not int:
        raise RecipeQueryError("细料区间端点必须是整数基点")
    if not FINE_MIN <= fine_min <= fine_max <= FINE_MAX:
        raise RecipeQueryError("细料区间必须满足 0 ≤ 下限 ≤ 上限 ≤ 10000")
    return fine_min, fine_max


def extract_range_aliases(values: Mapping[str, Any]) -> tuple[Any, Any]:
    """Support fine_min/fine_max, lower/upper and [lower, upper] envelopes."""
    lo = first_present(
        values, "fine_min", "fine_min_bp", "min_fine", "min_fine_bp",
        "lower", "min", "fine_from", "start_fine", "from_fine_bp",
    )
    hi = first_present(
        values, "fine_max", "fine_max_bp", "max_fine", "max_fine_bp",
        "upper", "max", "fine_to", "end_fine", "to_fine_bp",
    )
    for name in ("fine_range", "fine_bp_range", "range", "interval", "fine_interval"):
        interval = values.get(name)
        if interval is None:
            continue
        if isinstance(interval, Mapping):
            lo = interval.get("min", interval.get("lower", interval.get("fine_min", lo)))
            hi = interval.get("max", interval.get("upper", interval.get("fine_max", hi)))
        elif isinstance(interval, (list, tuple)) and len(interval) == 2:
            lo, hi = interval
        break
    return lo, hi


def normalize_page_size(page_size: Any = DEFAULT_PAGE_SIZE) -> int:
    if page_size is None:
        page_size = DEFAULT_PAGE_SIZE
    if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise RecipeQueryError(f"每页条数必须是 1 至 {MAX_PAGE_SIZE} 的整数")
    return page_size


def encode_cursor(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return "rq_" + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> dict[str, Any]:
    if not isinstance(cursor, str) or not cursor.startswith("rq_"):
        raise InvalidCursorError("无效的翻页游标")
    token = cursor[3:]
    token += "=" * (-len(token) % 4)
    try:
        value = json.loads(base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - cursor parsing is intentionally closed.
        raise InvalidCursorError("无效的翻页游标") from exc
    if not isinstance(value, dict):
        raise InvalidCursorError("无效的翻页游标")
    return value


class AttributeDict(dict):
    """Dict response that also supports attribute access in domain tests."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class RecipeRecord(AttributeDict):
    pass


class RecipePage(AttributeDict):
    @property
    def rows(self) -> list[dict[str, Any]]:
        return self["items"]

    @property
    def records(self) -> list[dict[str, Any]]:
        return self["items"]


@dataclass
class RecipeQuery:
    """Durable state for one snapshot query."""

    id: str
    root_number: int
    recipes: tuple[Recipe, ...]
    fine_min: int = FINE_MIN
    fine_max: int = FINE_MAX
    page_size: int = DEFAULT_PAGE_SIZE
    after_fine: int | None = None
    after_code: str | None = None
    page_number: int = 0
    consumed: int = 0
    done: bool = False
    stream: str = "default"
    owner: str | None = None
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)

    @classmethod
    def create(
        cls,
        snapshot: RootSnapshot,
        *,
        fine_min: Any = FINE_MIN,
        fine_max: Any = FINE_MAX,
        page_size: Any = DEFAULT_PAGE_SIZE,
        query_id: str | None = None,
        stream: str = "default",
        owner: str | None = None,
    ) -> "RecipeQuery":
        lo, hi = normalize_range(fine_min, fine_max)
        size = normalize_page_size(page_size)
        recipes = tuple(sorted(snapshot.recipes, key=lambda item: (item.fine, item.code)))
        return cls(
            id=str(query_id or uuid.uuid4().hex),
            root_number=snapshot.number,
            recipes=recipes,
            fine_min=lo,
            fine_max=hi,
            page_size=size,
            stream=stream,
            owner=owner,
        )

    @classmethod
    def for_recipes(
        cls,
        recipes: Iterable[Any],
        root_number: int = 0,
        **kwargs: Any,
    ) -> "RecipeQuery":
        return cls.create(RootSnapshot(root_number, tuple(recipes)), **kwargs)

    @property
    def root_label(self) -> str:
        return f"R{self.root_number}"

    def matching_count(self) -> int:
        return sum(self.fine_min <= recipe.fine <= self.fine_max for recipe in self.recipes)

    def _item(self, recipe: Recipe) -> RecipeRecord:
        return RecipeRecord({
            "code": recipe.code,
            "recipe": recipe.code,
            "fine_bp": recipe.fine,
            "coarse_bp": recipe.coarse,
            "root_number": self.root_number,
            "root_id": self.root_number,
            "root_revision": self.root_label,
            "root": self.root_label,
            "source_root": self.root_label,
            "来源根": self.root_label,
        })

    def cursor(self) -> str | None:
        if self.after_fine is None or self.after_code is None:
            return None
        return encode_cursor({
            "q": self.id,
            "r": self.root_number,
            "af": self.after_fine,
            "ac": self.after_code,
            "pn": self.page_number,
            "off": self.consumed,
        })

    def take_page(self) -> dict[str, Any]:
        """Return the next keyset page and advance this durable cursor."""
        if self.page_number > 0 and self.done:
            return self._page([], has_more=False, advance=False)

        selected: list[Recipe] = []
        for recipe in self.recipes:
            if recipe.fine < self.fine_min:
                continue
            if recipe.fine > self.fine_max:
                break
            if self.after_fine is not None and self.after_code is not None:
                current_key = (recipe.fine, recipe.code)
                if current_key <= (self.after_fine, self.after_code):
                    continue
            selected.append(recipe)
            if len(selected) == self.page_size + 1:
                break

        has_more = len(selected) > self.page_size
        items = selected[: self.page_size]

        if self.page_number == 0:
            self.page_number = 1
        elif items:
            self.page_number += 1

        if items:
            last = items[-1]
            self.after_fine = last.fine
            self.after_code = last.code
            self.consumed += len(items)
        self.done = not has_more
        self.updated_at = _now()
        return self._page(items, has_more=has_more, advance=True)

    def next_page(self) -> dict[str, Any]:
        """Alias for callers that treat the query object itself as a pager."""
        return self.take_page()

    def _page(self, items: list[Recipe], *, has_more: bool, advance: bool) -> dict[str, Any]:
        next_cursor = self.cursor() if has_more else None
        total = self.matching_count()
        result = {
            "query_id": self.id,
            "id": self.id,
            "stream": self.stream,
            "root_number": self.root_number,
            "root_id": self.root_number,
            "root_revision": self.root_label,
            "root": self.root_label,
            "source_root": self.root_label,
            "来源根": self.root_label,
            "page_number": self.page_number,
            "page": self.page_number,
            "total": total,
            "total_count": total,
            "count": len(items),
            "total_pages": (total + self.page_size - 1) // self.page_size,
            "offset": max(0, self.consumed - len(items)) if advance else self.consumed,
            "next_offset": self.consumed,
            "page_size": self.page_size,
            "limit": self.page_size,
            "fine_min": self.fine_min,
            "fine_max": self.fine_max,
            "items": [self._item(recipe) for recipe in items],
            "recipes": [self._item(recipe) for recipe in items],
            "has_more": has_more,
            "done": self.done,
            "next_cursor": next_cursor,
            "cursor": next_cursor,
            "next_page_token": next_cursor,
            "page_token": next_cursor,
            "nextPageToken": next_cursor,
            "source": {
                "root_number": self.root_number,
                "root": self.root_label,
                "snapshot": True,
            },
        }
        return RecipePage(result)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["recipes"] = [asdict(recipe) if isinstance(recipe, Recipe) else recipe for recipe in self.recipes]
        data["root"] = self.root_label
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RecipeQuery":
        if not isinstance(data, Mapping):
            raise RecipeQueryError("查询状态必须是对象")
        try:
            root_number = int(data["root_number"])
            query_id = str(data["id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RecipeQueryError("查询状态缺少查询号或根次") from exc
        recipes = tuple(normalize_recipe(item) for item in data.get("recipes", []))
        return cls(
            id=query_id,
            root_number=root_number,
            recipes=recipes,
            fine_min=int(data.get("fine_min", FINE_MIN)),
            fine_max=int(data.get("fine_max", FINE_MAX)),
            page_size=int(data.get("page_size", DEFAULT_PAGE_SIZE)),
            after_fine=data.get("after_fine"),
            after_code=data.get("after_code"),
            page_number=int(data.get("page_number", 0)),
            consumed=int(data.get("consumed", 0)),
            done=bool(data.get("done", False)),
            stream=str(data.get("stream", "default")),
            owner=data.get("owner"),
            created_at=float(data.get("created_at", _now())),
            updated_at=float(data.get("updated_at", _now())),
        )


class QueryStore:
    """Minimal persistence protocol."""

    def save(self, query: RecipeQuery) -> None:
        raise NotImplementedError

    def load(self, query_id: str) -> RecipeQuery | None:
        raise NotImplementedError

    def list_active(self, owner: str | None = None) -> list[RecipeQuery]:
        raise NotImplementedError


class MemoryQueryStore(QueryStore):
    def __init__(self, state: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self._lock = threading.RLock()
        self._rows: dict[str, RecipeQuery] = {}
        if state:
            for row in state.values():
                query = RecipeQuery.from_dict(row)
                self._rows[query.id] = query

    def save(self, query: RecipeQuery) -> None:
        with self._lock:
            self._rows[query.id] = query

    def load(self, query_id: str) -> RecipeQuery | None:
        with self._lock:
            query = self._rows.get(str(query_id))
            # Return a detached state object so callers cannot bypass save().
            return RecipeQuery.from_dict(query.to_dict()) if query else None

    def list_active(self, owner: str | None = None) -> list[RecipeQuery]:
        with self._lock:
            rows = (row for row in self._rows.values() if not row.done)
            if owner is not None:
                rows = (row for row in rows if row.owner == owner)
            return [RecipeQuery.from_dict(row.to_dict()) for row in rows]

    def dump(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {query_id: query.to_dict() for query_id, query in self._rows.items()}


class DictQueryStore(QueryStore):
    """Write-through adapter for a caller-owned dictionary/checkpoint."""

    def __init__(self, data: MutableMapping[str, Any]) -> None:
        self.data = data
        self._lock = threading.RLock()

    def save(self, query: RecipeQuery) -> None:
        with self._lock:
            self.data[query.id] = query.to_dict()

    def load(self, query_id: str) -> RecipeQuery | None:
        with self._lock:
            row = self.data.get(str(query_id))
            return RecipeQuery.from_dict(row) if row is not None else None

    def list_active(self, owner: str | None = None) -> list[RecipeQuery]:
        with self._lock:
            result = []
            for row in self.data.values():
                query = RecipeQuery.from_dict(row)
                if not query.done and (owner is None or query.owner == owner):
                    result.append(query)
            return result

    def dump(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.data)


class JsonQueryStore(QueryStore):
    """Durable key/value store used to survive a process restart in local/tests."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = os.fspath(path)
        self._lock = threading.RLock()

    def _read(self) -> dict[str, Any]:
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                value = json.load(handle)
        except (json.JSONDecodeError, OSError):
            return {}
        return value if isinstance(value, dict) else {}

    def _write(self, value: Mapping[str, Any]) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        temporary = f"{self.path}.tmp-{uuid.uuid4().hex}"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)

    def save(self, query: RecipeQuery) -> None:
        with self._lock:
            rows = self._read()
            rows[query.id] = query.to_dict()
            self._write(rows)

    def load(self, query_id: str) -> RecipeQuery | None:
        with self._lock:
            row = self._read().get(str(query_id))
            return RecipeQuery.from_dict(row) if row else None

    def list_active(self, owner: str | None = None) -> list[RecipeQuery]:
        with self._lock:
            result = []
            for row in self._read().values():
                query = RecipeQuery.from_dict(row)
                if not query.done and (owner is None or query.owner == owner):
                    result.append(query)
            return result


RootProvider = Callable[[], Any]


class RecipeQueryService:
    """Start snapshot queries and resume them through any durable QueryStore."""

    def __init__(
        self,
        pager: Any | None = None,
        store: QueryStore | Mapping[str, Any] | None = None,
        *,
        root_provider: RootProvider | None = None,
    ) -> None:
        self.pager = pager
        self.root_provider = root_provider
        if store is None:
            self.store: QueryStore = MemoryQueryStore()
        elif isinstance(store, QueryStore):
            self.store = store
        elif isinstance(store, MutableMapping):
            self.store = DictQueryStore(store)
        elif isinstance(store, Mapping):
            self.store = MemoryQueryStore(store)
        else:
            raise TypeError("store 必须是 QueryStore、状态映射或 None")
        self._root_lock = threading.RLock()

    def _current_snapshot(self) -> RootSnapshot:
        if self.root_provider is not None:
            source = self.root_provider()
        elif self.pager is not None:
            source = self.pager
        else:
            raise RecipeQueryError("未配置当前配方根来源")
        with self._root_lock:
            snapshot = as_root_snapshot(source)
        return snapshot

    def start(
        self,
        fine_min: Any = FINE_MIN,
        fine_max: Any = FINE_MAX,
        page_size: Any = DEFAULT_PAGE_SIZE,
        *,
        query_id: str | None = None,
        stream: str = "default",
        owner: str | None = None,
        cursor: str | None = None,  # Alias for callers that use one method.
        **filters: Any,
    ) -> dict[str, Any]:
        # Accept common request field aliases.
        alias_min, alias_max = extract_range_aliases(filters)
        if fine_min == FINE_MIN and alias_min is not None:
            fine_min = alias_min
        if fine_max == FINE_MAX and alias_max is not None:
            fine_max = alias_max
        fine_min = first_present(filters, "fine_min", "min_fine", "lower", "min", "fine_from", "start_fine", default=fine_min)
        fine_max = first_present(filters, "fine_max", "max_fine", "upper", "max", "fine_to", "end_fine", default=fine_max)
        page_size = first_present(filters, "limit", "size", "per_page", "page_token_size", default=page_size)

        snapshot = self._current_snapshot()
        query = RecipeQuery.create(
            snapshot,
            fine_min=fine_min,
            fine_max=fine_max,
            page_size=page_size,
            query_id=query_id,
            stream=stream,
            owner=owner,
        )
        page = query.take_page()
        self.store.save(query)
        return page

    # Verb-friendly aliases.
    begin = start
    begin_query = start
    query = start
    search = start

    def next_page(
        self,
        query_id_or_cursor: str | None = None,
        *,
        query_id: str | None = None,
        cursor: str | None = None,
        page_token: str | None = None,
        token: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        token_value = query_id_or_cursor or query_id or cursor or page_token or token
        token = token_value
        if not token:
            raise RecipeQueryError("必须提供查询号或翻页游标")

        decoded: dict[str, Any] | None = None
        if isinstance(token, str) and token.startswith("rq_"):
            decoded = decode_cursor(token)
            if isinstance(decoded.get("state"), Mapping):
                query = RecipeQuery.from_dict(decoded["state"])
                page = query.take_page()
                self.store.save(query)
                return page
            query_id = str(decoded.get("q", ""))
        else:
            query_id = str(token)

        query = self.store.load(query_id) if query_id else None
        if query is None:
            raise QueryNotFoundError(f"找不到未完成的查询：{query_id}")

        # A valid cursor is an exact keyset position.  It also makes retries of
        # the same page idempotent.
        cursor_value = cursor or page_token or token_value if isinstance(token_value, str) and token_value.startswith("rq_") else None
        if cursor is not None:
            cursor_value = cursor
        if cursor_value:
            position = decode_cursor(cursor_value)
            if position.get("q") != query.id:
                raise InvalidCursorError("游标不属于该查询")
            query.after_fine = position.get("af")
            query.after_code = position.get("ac")
            query.page_number = int(position.get("pn", query.page_number))
            query.consumed = int(position.get("off", query.consumed))
            query.done = False

        page = query.take_page()
        self.store.save(query)
        return page

    page = next_page
    get_page = next_page
    continue_query = next_page
    resume = next_page
    resume_query = next_page

    def get_query(self, query_id: str) -> RecipeQuery:
        query = self.store.load(query_id)
        if query is None:
            raise QueryNotFoundError(f"找不到查询：{query_id}")
        return query

    def list_active(self, owner: str | None = None) -> list[RecipeQuery]:
        return self.store.list_active(owner)

    def state_token(self, query_id: str) -> str:
        """Encode a complete detached checkpoint for process-restart tests."""
        query = self.get_query(query_id)
        return encode_cursor({"v": 2, "state": query.to_dict()})

    def next_from_state_token(self, token: str) -> dict[str, Any]:
        payload = decode_cursor(token)
        state = payload.get("state")
        if not isinstance(state, Mapping):
            raise InvalidCursorError("状态令牌不包含查询快照")
        query = RecipeQuery.from_dict(state)
        page = query.take_page()
        self.store.save(query)
        return page

    def dump_state(self) -> dict[str, Any]:
        if isinstance(self.store, MemoryQueryStore):
            return self.store.dump()
        if isinstance(self.store, DictQueryStore):
            return self.store.dump()
        if isinstance(self.store, JsonQueryStore):
            return self.store._read()
        raise RecipeQueryError("当前 store 不支持导出状态")

    export_state = dump_state
    checkpoint = dump_state
    snapshot_state = dump_state

    @classmethod
    def from_state(
        cls,
        state: Mapping[str, Any],
        pager: Any | None = None,
        *,
        root_provider: RootProvider | None = None,
    ) -> "RecipeQueryService":
        return cls(pager=pager, store=MemoryQueryStore(dict(state)), root_provider=root_provider)

    restore = from_state
    load_state = from_state
    from_checkpoint = from_state

    def restarted(self) -> "RecipeQueryService":
        """Simulate reconstruction around a durable JSON store."""
        if isinstance(self.store, JsonQueryStore):
            return RecipeQueryService(pager=self.pager, store=JsonQueryStore(self.store.path), root_provider=self.root_provider)
        if isinstance(self.store, MemoryQueryStore):
            return RecipeQueryService.from_state(self.dump_state(), pager=self.pager, root_provider=self.root_provider)
        return RecipeQueryService(pager=self.pager, store=self.store, root_provider=self.root_provider)


def first_present(values: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in values and values[name] is not None:
            return values[name]
    return default


class RecipeCatalog:
    """Small standalone immutable-root catalog for callers not using ShadowPager."""

    def __init__(self, recipes: Iterable[Any] | RootSnapshot | None = None, *, root_number: int = 0) -> None:
        initial = as_root_snapshot(recipes) if isinstance(recipes, RootSnapshot) else RootSnapshot(root_number, tuple(recipes or ()))
        self._lock = threading.RLock()
        self.current_number = initial.number
        self.roots: dict[int, RootSnapshot] = {initial.number: initial}

    def snapshot_root(self, root_number: int | None = None) -> RootSnapshot:
        with self._lock:
            number = self.current_number if root_number is None else root_number
            if number not in self.roots:
                raise QueryNotFoundError(f"找不到配方根 R{number}")
            return self.roots[number]

    def publish(self, changes: Iterable[Any] | Mapping[str, Any] | None = None, **fields: Any) -> RootSnapshot:
        if isinstance(changes, Mapping):
            changes = [changes]
        with self._lock:
            current = {recipe.code: recipe for recipe in self.snapshot_root().recipes}
            for value in changes or ():
                recipe = normalize_recipe(value)
                current[recipe.code] = recipe
            number = self.current_number + 1
            snapshot = RootSnapshot(number, tuple(current.values()))
            self.roots[number] = snapshot
            self.current_number = number
            return snapshot

    def to_state(self) -> dict[str, Any]:
        with self._lock:
            return {"current_number": self.current_number, "roots": {str(n): snapshot.to_dict() for n, snapshot in self.roots.items()}}

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> "RecipeCatalog":
        catalog = cls()
        catalog.roots = {
            int(root_id): RootSnapshot(int(data["number"]), tuple(data["recipes"]))
            for root_id, data in state["roots"].items()
        }
        catalog.current_number = int(state["current_number"])
        return catalog


# Descriptive aliases for tests and callers using different vocabulary.
RecipeQueryState = RecipeQuery
RecipeQuerySession = RecipeQuery
QuerySession = RecipeQuery
PersistentRecipeQuery = RecipeQuery
QueryStoreBackend = QueryStore
DictionaryQueryStore = DictQueryStore
DictStore = DictQueryStore
MemoryQueryStoreBackend = MemoryQueryStore
PersistentQueryStore = JsonQueryStore
FileQueryStore = JsonQueryStore
RecipeQueryStore = JsonQueryStore
SnapshotQueryService = RecipeQueryService
RecipeQueryManager = RecipeQueryService
RecipeQueryServiceImpl = RecipeQueryService
QueryManager = RecipeQueryService
FineRangeQuery = RecipeQueryService


def query_recipes(
    source: Any | None = None,
    fine_min: Any = FINE_MIN,
    fine_max: Any = FINE_MAX,
    page_size: Any = DEFAULT_PAGE_SIZE,
    *,
    store: QueryStore | MutableMapping[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Functional one-call entry point for first-page queries."""
    service = RecipeQueryService(source if hasattr(source, "snapshot_root") or hasattr(source, "root") else None, store)
    if service.pager is None and source is not None:
        snapshot = source if isinstance(source, RootSnapshot) else RootSnapshot(0, tuple(source))
        service = RecipeQueryService(root_provider=lambda: snapshot, store=store)
    return service.start(fine_min, fine_max, page_size, **kwargs)


def paginate_recipes(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return query_recipes(*args, **kwargs)
FineRangePager = RecipeQueryService
RecipeRangeQuery = RecipeQueryService
RecipeRangePager = RecipeQueryService
SnapshotPager = RecipeQueryService
ResumableQuery = RecipeQuery
QueryCursor = RecipeQuery
PaginatedRecipeQuery = RecipeQuery
SnapshotRecipeQuery = RecipeQuery
