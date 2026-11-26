"""Interactive publish/replay session with interleavable snapshot queries."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .pager import PageBudgetExceeded, ShadowPager
from .recipe_query import (
    JsonQueryStore,
    QueryStore,
    RecipeQueryService,
    normalize_recipe,
)


class RecipeReplay:
    """One visible root, its physical shadow pager and durable query sessions."""

    def __init__(
        self,
        initial: Iterable[Any] | ShadowPager | None = None,
        budget: int = 5,
        keep_baseline: bool = True,
        *,
        pager: ShadowPager | None = None,
        query_store: QueryStore | Mapping[str, Any] | None = None,
    ) -> None:
        if pager is not None:
            self.pager = pager
        elif isinstance(initial, ShadowPager):
            self.pager = initial
        else:
            recipes = tuple(normalize_recipe(item) for item in (initial or ()))
            self.pager = ShadowPager(recipes, int(budget), bool(keep_baseline))
        self.queries = RecipeQueryService(self.pager, query_store)

    @property
    def root_number(self) -> int:
        return self.pager.root.number

    @property
    def root(self) -> str:
        return f"R{self.root_number}"

    def current_root(self):
        return self.pager.snapshot_root()

    def publish(self, changes: Iterable[Any], phase: str = "published"):
        recipes = [normalize_recipe(item) for item in changes]
        return self.pager.replace(recipes, phase)

    def revise(self, changes: Iterable[Any], phase: str = "published"):
        return self.publish(changes, phase)

    def step(self, event: Mapping[str, Any] | None = None, **kwargs: Any):
        data = dict(event or {})
        data.update(kwargs)
        op = data.get("op", "revise")
        if op == "release_baseline":
            released = self.pager.release()
            return {"op": op, "released": released, "label": "释放基准快照"}
        try:
            assigned, recycled, released, label = self.publish(data.get("changes", []), data.get("phase", "published"))
            return {
                "op": "revise", "phase": data.get("phase", "published"),
                "assigned": assigned, "recycled": recycled,
                "released": released, "label": label,
            }
        except PageBudgetExceeded as exc:
            return {
                "op": "revise", "phase": data.get("phase", "published"),
                "budget_exceeded": True, "label": str(exc),
                "assigned": [], "recycled": [], "released": [],
            }

    def release_baseline(self):
        return self.pager.release()

    def start_query(self, *args: Any, **kwargs: Any):
        return self.queries.start(*args, **kwargs)

    query = start_query

    def next_page(self, *args: Any, **kwargs: Any):
        return self.queries.next_page(*args, **kwargs)

    resume = next_page

    def checkpoint(self) -> dict[str, Any]:
        return {
            "pager": self.pager.to_state(),
            "queries": self.queries.dump_state(),
        }

    export_state = checkpoint

    @classmethod
    def from_checkpoint(
        cls,
        state: Mapping[str, Any],
        *,
        query_store: QueryStore | Mapping[str, Any] | None = None,
    ) -> "RecipeReplay":
        pager = ShadowPager.from_state(state["pager"])
        store = query_store if query_store is not None else dict(state.get("queries", {}))
        return cls(pager=pager, query_store=store)

    restart = from_checkpoint

    @classmethod
    def from_json_file(cls, path: str) -> "RecipeReplay":
        import json

        with open(path, "r", encoding="utf-8") as handle:
            return cls.from_checkpoint(json.load(handle))

    def save_json(self, path: str) -> None:
        import json
        import os
        import uuid

        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        temporary = f"{path}.tmp-{uuid.uuid4().hex}"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(self.checkpoint(), handle, ensure_ascii=False, sort_keys=True)
        os.replace(temporary, path)


PublishReplay = RecipeReplay
ReplaySession = RecipeReplay
VisibleRoot = RecipeReplay
RootSession = RecipeReplay
