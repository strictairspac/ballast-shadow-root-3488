import tempfile
import unittest
from pathlib import Path

from src.domain.pager import ShadowPager
from src.domain.recipe import Recipe
from src.domain.recipe_query import JsonQueryStore, RecipeCatalog, RecipeQueryService


def recipe(code, fine):
    return Recipe(code, fine, 10000 - fine)


class RecipeQueryGuaranteesTest(unittest.TestCase):
    def setUp(self):
        values = [3000] * 8 + [2500] * 5 + [2800] * 12
        self.recipes = [recipe(f"R{i:03d}", fine) for i, fine in enumerate(values, 1)]
        self.pager = ShadowPager(self.recipes, 64, True)

    def collect(self, service, query_id):
        items = []
        page = service.next_page(query_id)
        while True:
            items.extend(page["items"])
            if not page["has_more"]:
                return items
            page = service.next_page(query_id)

    def test_fine_range_and_tie_order_are_complete_and_unique(self):
        service = RecipeQueryService(self.pager)
        first = service.start(fine_min=2800, fine_max=3000, page_size=3)
        items = [*first["items"], *self.collect(service, first["query_id"])]
        expected = sorted(
            ((r.fine, r.code) for r in self.recipes if 2800 <= r.fine <= 3000)
        )
        actual = [(item["fine_bp"], item["code"]) for item in items]
        self.assertEqual(expected, actual)
        self.assertEqual(len(actual), len(set(actual)))
        self.assertTrue(all(item["root"] == "R0" for item in items))

    def test_old_query_keeps_root_while_new_query_reads_published_root(self):
        service = RecipeQueryService(self.pager)
        old = service.start(page_size=2)
        query_id = old["query_id"]

        self.pager.replace([recipe("R001", 9999), recipe("R009", 1111)], "published")

        second = service.next_page(query_id)
        self.assertEqual("R0", second["root"])
        self.assertEqual(2500, second["items"][0]["fine_bp"])

        fresh = service.start(page_size=100)
        changed = next(item for item in fresh["items"] if item["code"] == "R001")
        self.assertEqual("R1", fresh["root"])
        self.assertEqual(9999, changed["fine_bp"])

    def test_query_does_not_use_physical_page_pool(self):
        before = len(self.pager.pages)
        service = RecipeQueryService(self.pager)
        service.start(page_size=4)
        service.start(fine_min=2700, fine_max=2900, page_size=2)
        self.assertEqual(before, len(self.pager.pages))
        self.assertEqual(64, self.pager.budget)

    def test_durable_query_survives_restart_and_page_recycling(self):
        path = Path(tempfile.mkdtemp()) / "queries.json"
        service = RecipeQueryService(self.pager, JsonQueryStore(path))
        first = service.start(page_size=3)
        query_id = first["query_id"]

        self.pager.replace([recipe("R002", 3200)], "published")
        self.pager.release()
        for index in range(12):
            self.pager.replace([recipe(f"N{index:02d}", 5000 + index)], "published")

        restarted = RecipeQueryService(store=JsonQueryStore(path))
        remaining = self.collect(restarted, query_id)
        all_items = [*first["items"], *remaining]
        self.assertEqual(25, len(all_items))
        self.assertEqual(25, len({item["code"] for item in all_items}))
        self.assertTrue(all(item["root"] == "R0" for item in all_items))

    def test_state_checkpoint_restore(self):
        service = RecipeQueryService(RecipeCatalog(self.recipes))
        first = service.start(page_size=2)
        restored = RecipeQueryService.from_state(service.checkpoint())
        second = restored.next_page(first["query_id"])
        self.assertEqual(2, second["page_number"])
        self.assertEqual("R0", second["source_root"])

    def test_external_mapping_store_survives_service_recreation(self):
        external = {}
        first_service = RecipeQueryService(RecipeCatalog(self.recipes), external)
        first = first_service.start(page_size=4)
        second_service = RecipeQueryService(RecipeCatalog(()), external)
        second = second_service.next_page(first["query_id"])
        self.assertEqual(2, second["page_number"])
        self.assertTrue(second["items"])


if __name__ == "__main__":
    unittest.main()
