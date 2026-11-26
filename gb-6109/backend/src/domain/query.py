"""Public query API re-export.

The implementation lives in :mod:`src.domain.recipe_query`; this module gives
callers a short, stable import path for snapshot pagination and recovery.
"""

from .recipe_query import *  # noqa: F401,F403
from .replay import PublishReplay, RecipeReplay, ReplaySession, RootSession, VisibleRoot
from .recipe_query import (  # noqa: F401
    AttributeDict,
    DictQueryStore,
    FileQueryStore,
    FineRangeQuery,
    InvalidCursorError,
    JsonQueryStore,
    MemoryQueryStore,
    PersistentQueryStore,
    PersistentRecipeQuery,
    QueryManager,
    QueryNotFoundError,
    QuerySession,
    QueryStore,
    RecipeCatalog,
    RecipePage,
    RecipeQuery,
    RecipeQueryError,
    RecipeQueryManager,
    RecipeQueryService,
    RecipeQueryState,
    RecipeQueryStore,
    RecipeRecord,
    RootSnapshot,
    SnapshotQueryService,
    decode_cursor,
    encode_cursor,
    normalize_page_size,
    normalize_range,
    normalize_recipe,
)

RecipeRangeQuery = RecipeQueryService
RangeQueryService = RecipeQueryService
SnapshotPager = RecipeQueryService
RecipeSnapshotQuery = RecipeQuery

__all__ = [name for name in globals() if not name.startswith("_")]
