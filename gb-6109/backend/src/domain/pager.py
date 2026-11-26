from dataclasses import dataclass
from threading import RLock
from types import MappingProxyType
from typing import Mapping

from .recipe_query import RecipeQuery, RecipeQueryService, RootSnapshot


@dataclass(frozen=True)
class Revision:
    number: int
    pointers: Mapping[str, int]


class PageBudgetExceeded(ValueError):
    pass


# Convenience re-exports for callers that discover query support beside the
# physical shadow pager.
SnapshotQueryService = RecipeQueryService
RecipeQueryManager = RecipeQueryService


class ShadowPager:
    """Keep active pages immutable until the new root is durably published."""

    def __init__(self, recipes, budget, pinned):
        self.budget = budget
        pointers = {recipe.code: page_id for page_id, recipe in enumerate(recipes, 1)}
        self.pages = {pointers[recipe.code]: recipe for recipe in recipes}
        self.root = Revision(0, MappingProxyType(pointers))
        self.backup = self.root if pinned else None
        self.used = set(self.pages)
        self._lock = RLock()
        # Immutable MVCC-style copies of root values.  These are query snapshots,
        # not entries in the physical page pool counted by ``budget``.
        self.revisions = {0: self.root}
        self.archives = {
            0: MappingProxyType({recipe.code: recipe for recipe in recipes}),
        }
        self.query_service = RecipeQueryService(self)

    def begin_query(self, *args, **kwargs):
        return self.query_service.start(*args, **kwargs)

    query_recipes = begin_query

    def next_recipe_page(self, *args, **kwargs):
        return self.query_service.next_page(*args, **kwargs)

    @property
    def protected(self):
        referenced = set(self.root.pointers.values())
        if self.backup:
            referenced.update(self.backup.pointers.values())
        return referenced

    def snapshot_root(self, root_number=None):
        """Return an immutable recipe-value snapshot for a published root."""
        with self._lock:
            revision = self.root if root_number is None else self.revisions[root_number]
            return RootSnapshot(revision.number, tuple(self.archives[revision.number].values()))

    def reclaim(self):
        with self._lock:
            returned = sorted(self.pages.keys() - self.protected)
            for page_id in returned:
                del self.pages[page_id]
            return returned

    def release(self):
        with self._lock:
            self.backup = None
            return self.reclaim()

    def replace(self, recipes, phase):
        with self._lock:
            current = self.root.pointers
            changed = [
                recipe for recipe in recipes
                if recipe.code not in current or self.pages[current[recipe.code]] != recipe
            ]
            if not changed:
                return [], [], [], "配方内容未变"
            free = [page_id for page_id in range(1, self.budget + 1) if page_id not in self.pages]
            if len(free) < len(changed):
                raise PageBudgetExceeded(f"需 {len(changed)} 页，只有 {len(free)} 个未引用页")
            pending = dict(zip(free, changed))
            proposed = current | {recipe.code: page_id for page_id, recipe in pending.items()}
            if phase == "volatile":
                return list(pending), [], [], "已断电，未刷盘的影子页丢弃"
            recycled = sorted(pending.keys() & self.used)
            self.pages.update(pending)
            self.used.update(pending)
            if phase == "flushed":
                return list(pending), recycled, self.reclaim(), "已断电，旧根有效，回收孤儿页"
            self.root = Revision(self.root.number + 1, MappingProxyType(proposed))
            self.revisions[self.root.number] = self.root
            self.archives[self.root.number] = MappingProxyType({
                code: self.pages[page_id] for code, page_id in proposed.items()
            })
            released = self.reclaim()
            return list(pending), recycled, released, "原子发布新根"

    def to_state(self):
        with self._lock:
            return {
                "budget": self.budget,
                "root_number": self.root.number,
                "pointers": dict(self.root.pointers),
                "pages": {str(page_id): {
                    "recipe": recipe.code,
                    "fine_bp": recipe.fine,
                    "coarse_bp": recipe.coarse,
                } for page_id, recipe in self.pages.items()},
                "used": sorted(self.used),
                "backup_number": self.backup.number if self.backup is not None else None,
                "backup_pointers": dict(self.backup.pointers) if self.backup is not None else None,
                "revisions": {
                    str(number): dict(revision.pointers)
                    for number, revision in self.revisions.items()
                },
                "archives": {
                    str(number): {code: {
                        "recipe": recipe.code,
                        "fine_bp": recipe.fine,
                        "coarse_bp": recipe.coarse,
                    } for code, recipe in archive.items()}
                    for number, archive in self.archives.items()
                },
            }

    @classmethod
    def from_state(cls, state):
        from .recipe import Recipe

        pages = {int(page_id): Recipe(row["recipe"], int(row["fine_bp"]), int(row["coarse_bp"]))
                 for page_id, row in state["pages"].items()}
        pointers = {str(code): int(page_id) for code, page_id in state["pointers"].items()}
        root_number = int(state["root_number"])
        pager = cls([], int(state["budget"]), False)
        pager.pages = pages
        pager.root = Revision(root_number, MappingProxyType(pointers))
        pager.used = set(int(page_id) for page_id in state.get("used", pages.keys()))
        backup_number = state.get("backup_number")
        if backup_number is None:
            pager.backup = None
        else:
            backup_pointers = MappingProxyType({
                str(code): int(page_id)
                for code, page_id in (state.get("backup_pointers") or {}).items()
            })
            pager.backup = Revision(int(backup_number), backup_pointers)
        pager.archives = {}
        for number, archive in state.get("archives", {}).items():
            pager.archives[int(number)] = MappingProxyType({
                code: Recipe(row["recipe"], int(row["fine_bp"]), int(row["coarse_bp"]))
                for code, row in archive.items()
            })
        persisted_revisions = state.get("revisions") or {}
        if persisted_revisions:
            pager.revisions = {
                int(number): Revision(int(number), MappingProxyType({
                    str(code): int(page_id) for code, page_id in pointers.items()
                }))
                for number, pointers in persisted_revisions.items()
            }
        else:
            pager.revisions = {root_number: pager.root}
        if root_number not in pager.revisions:
            pager.revisions[root_number] = pager.root
        if root_number not in pager.archives:
            pager.archives[root_number] = MappingProxyType({
                code: pages[page_id] for code, page_id in pointers.items()
            })
        return pager
