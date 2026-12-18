import argparse
import contextlib
import copy
import io
import unittest
from pathlib import Path
from unittest.mock import patch

import stripe_catalog as catalog


MANIFEST = Path(__file__).with_name("personal-catalog.json")
ACCOUNT = "acct_example"


class FakeStripe:
    def __init__(self):
        self.products = {}
        self.prices = {}
        self.writes = []

    def request(self, method, path, fields=None, *, missing=False):
        if method == "GET":
            if path == "account":
                return {"id": ACCOUNT}
            if path == "prices":
                if "product" in fields:
                    return {"data": [price for price in self.prices.values()
                                     if price.get("product") == fields["product"] and price["active"] is True]}
                active = fields["active"] == "true"
                return {"data": [price for price in self.prices.values()
                                 if price.get("lookup_key") == fields["lookup_keys[]"] and price["active"] is active]}
            collection, identifier = path.split("/")
            return getattr(self, collection).get(identifier)
        self.writes.append((path, copy.deepcopy(fields)))
        if path == "products":
            self.products[fields["id"]] = dict(id=fields["id"], name=fields["name"], description=fields["description"],
                                               active=True, livemode=True, metadata={"hfl_catalog": catalog.NAMESPACE})
        elif path == "prices":
            self.assert_product_exists(fields["product"])
            identifier = f"price_{len(self.prices) + 1}"
            self.prices[identifier] = dict(id=identifier, product=fields["product"], lookup_key=fields["lookup_key"],
                                           active=True, livemode=True, unit_amount=fields["unit_amount"],
                                           currency="usd", tax_behavior="inclusive", billing_scheme="per_unit",
                                           recurring={"interval": fields["recurring[interval]"], "interval_count": 1,
                                                      "usage_type": "licensed"}, metadata={"hfl_catalog": catalog.NAMESPACE})
        else:
            collection, identifier = path.split("/")
            getattr(self, collection)[identifier].update({key: False if key == "active" else value
                                                         for key, value in fields.items()})

    def assert_product_exists(self, identifier):
        if identifier not in self.products:
            raise AssertionError("Create products before prices.")


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeStripe()
        self.manifest = catalog.load_manifest(MANIFEST)
        self.options = argparse.Namespace(mode="live", account=ACCOUNT, command="apply", manifest=MANIFEST,
                                          allow_live_write=True, allow_archive=False, approve="")

    def plan(self):
        return catalog.build_plan(self.api, self.manifest, ACCOUNT, True)

    def run_cli(self):
        with patch.object(catalog, "Stripe", return_value=self.api), patch.object(catalog, "load_manifest", return_value=self.manifest):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                catalog.run(self.options)

    def approved_apply(self):
        self.options.approve = catalog.digest(self.plan())
        self.run_cli()

    def test_initial_apply_can_be_repeated(self):
        self.assertEqual(len(self.plan()["actions"]), 8)
        self.assertEqual(self.api.writes, [])
        self.approved_apply()
        self.run_cli()
        self.assertEqual(len(self.api.writes), 8)
        self.assertEqual(len(set(self.plan()["product_bindings"].values())), 4)
        self.assertEqual(len(set(self.plan()["price_bindings"].values())), 4)

    def test_live_write_and_approval_are_both_required(self):
        with self.assertRaisesRegex(catalog.CatalogError, "not approved"):
            self.run_cli()
        self.options.allow_live_write = False
        with self.assertRaisesRegex(catalog.CatalogError, "requires --allow-live-write"):
            self.approved_apply()
        self.assertEqual(self.api.writes, [])

    def test_wrong_account_and_mode_fail_closed(self):
        with self.assertRaisesRegex(catalog.CatalogError, "expected account"):
            catalog.build_plan(self.api, self.manifest, "acct_wrong", True)
        with self.assertRaisesRegex(catalog.CatalogError, "test Stripe key"):
            catalog.Stripe("sk_live_example", "test")
        self.assertEqual(self.api.writes, [])

    def test_verify_does_not_write_when_changes_are_pending(self):
        self.options.command = "verify"
        with self.assertRaisesRegex(catalog.CatalogError, "not in the desired state"):
            self.run_cli()
        self.assertEqual(self.api.writes, [])

    def test_display_change_does_not_replace_prices(self):
        self.approved_apply()
        bindings = self.plan()["price_bindings"]
        self.manifest["products"]["plus_monthly"]["name"] = "Updated Plus Monthly"
        self.assertEqual([action[0] for action in self.plan()["actions"]], ["update_product"])
        self.approved_apply()
        self.assertEqual(bindings, self.plan()["price_bindings"])

    def test_partial_write_requires_fresh_approval_and_can_resume(self):
        self.options.approve = catalog.digest(self.plan())
        original = self.api.request

        def fail_price(method, path, fields=None, **options):
            if method == "POST" and path == "prices":
                raise catalog.CatalogError("Simulated Stripe failure")
            return original(method, path, fields, **options)

        with patch.object(self.api, "request", side_effect=fail_price):
            with self.assertRaisesRegex(catalog.CatalogError, "Simulated Stripe failure"):
                self.run_cli()
        self.assertEqual(len(self.api.products), 1)
        with self.assertRaisesRegex(catalog.CatalogError, "plan changed"):
            self.run_cli()
        self.approved_apply()
        self.assertEqual(len(self.api.writes), 8)

    def test_approval_includes_the_previous_product_display(self):
        self.approved_apply()
        self.manifest["products"]["plus_monthly"]["name"] = "Updated Plus Monthly"
        self.options.approve = catalog.digest(self.plan())
        self.api.products[f"{catalog.NAMESPACE}_plus_monthly"]["name"] = "Changed elsewhere"
        with self.assertRaisesRegex(catalog.CatalogError, "plan changed"):
            self.run_cli()

    def test_repricing_requires_revision_and_does_not_archive_old_price(self):
        self.approved_apply()
        old = self.plan()["price_bindings"]["HFL_STRIPE_PRICE_PLUS_MONTHLY"]
        price = self.manifest["products"]["plus_monthly"]
        price["amount"] += 100
        with self.assertRaisesRegex(catalog.CatalogError, "use a new revision"):
            self.plan()
        price["revision"] += 1
        self.assertEqual([action[0] for action in self.plan()["actions"]], ["create_price"])
        self.manifest["archive_prices"] = [old]
        with self.assertRaisesRegex(catalog.CatalogError, "archive-only plan"):
            self.plan()
        self.manifest["archive_prices"] = []
        self.approved_apply()
        self.assertTrue(self.api.prices[old]["active"])
        self.manifest["archive_prices"] = [old]
        with self.assertRaisesRegex(catalog.CatalogError, "requires --allow-archive"):
            self.approved_apply()
        self.options.allow_archive = True
        self.approved_apply()
        self.assertFalse(self.api.prices[old]["active"])
        self.assertEqual(self.plan()["actions"], [])

    def test_desired_and_unowned_prices_cannot_be_archived(self):
        self.approved_apply()
        current = self.plan()["price_bindings"]["HFL_STRIPE_PRICE_PLUS_MONTHLY"]
        self.manifest["archive_prices"] = [current]
        with self.assertRaisesRegex(catalog.CatalogError, "Cannot archive desired"):
            self.plan()
        self.api.prices["price_other"] = {"id": "price_other", "livemode": True}
        self.manifest["archive_prices"] = ["price_other"]
        with self.assertRaisesRegex(catalog.CatalogError, "not managed"):
            self.plan()

    def test_managed_legacy_two_product_catalog_stops_without_writes(self):
        self.api.products[f"{catalog.LEGACY_NAMESPACE}_plus"] = {
            "id": f"{catalog.LEGACY_NAMESPACE}_plus", "active": True, "livemode": True,
            "metadata": {"hfl_catalog": catalog.LEGACY_NAMESPACE},
        }
        with self.assertRaisesRegex(catalog.CatalogError, "legacy two-product catalog"):
            self.plan()
        self.assertEqual(self.api.writes, [])

    def test_runtime_verification_reports_four_manual_product_and_price_ids(self):
        self.approved_apply()
        price_bindings = self.plan()["price_bindings"]
        runtime = {name: price_bindings[name] for name in price_bindings}
        with patch.dict("os.environ", runtime):
            verified = catalog.verify_runtime(self.api, self.manifest, ACCOUNT, True)
        self.assertEqual(set(verified["product_bindings"]), {
            "HFL_STRIPE_PRODUCT_PLUS_MONTHLY", "HFL_STRIPE_PRODUCT_PLUS_YEARLY",
            "HFL_STRIPE_PRODUCT_PRO_MONTHLY", "HFL_STRIPE_PRODUCT_PRO_YEARLY",
        })
        self.assertEqual(verified["price_bindings"], price_bindings)

    def test_runtime_verification_rejects_additional_active_product_prices(self):
        self.approved_apply()
        price_bindings = self.plan()["price_bindings"]
        first_price = self.api.prices[price_bindings["HFL_STRIPE_PRICE_PLUS_MONTHLY"]]
        self.api.prices["price_extra"] = {**first_price, "id": "price_extra", "unit_amount": 1}
        with patch.dict("os.environ", price_bindings):
            with self.assertRaisesRegex(catalog.CatalogError, "exactly one active Price"):
                catalog.verify_runtime(self.api, self.manifest, ACCOUNT, True)


if __name__ == "__main__":
    unittest.main()
