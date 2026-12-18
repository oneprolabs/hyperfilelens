"""Preview, stage and verify the HyperFileLens Personal Stripe catalog."""

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4


NAMESPACE = "hfl_personal_v2"
LEGACY_NAMESPACE = "hfl_personal_v1"
PLANS = ("plus", "pro")
INTERVALS = {"monthly": "month", "yearly": "year"}
PRODUCTS = ("plus_monthly", "plus_yearly", "pro_monthly", "pro_yearly")
PRODUCT_CHOICES = {"plus_monthly": ("plus", "monthly"), "plus_yearly": ("plus", "yearly"),
                   "pro_monthly": ("pro", "monthly"), "pro_yearly": ("pro", "yearly")}


class CatalogError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Stripe:
    def __init__(self, key, mode):
        prefix = "live" if mode == "live" else "test"
        if not re.fullmatch(rf"(?:rk|sk)_{prefix}_[a-zA-Z0-9_]+", key):
            raise CatalogError(f"Load a {prefix} Stripe key into HFL_STRIPE_CATALOG_KEY.")
        self.authorization = "Basic " + base64.b64encode(f"{key}:".encode()).decode()
        self.opener = build_opener(NoRedirect())

    def request(self, method, path, fields=None, *, missing=False):
        fields = fields or {}
        url = "https://api.stripe.com/v1/" + path
        headers = {"Authorization": self.authorization, "Stripe-Version": "2024-06-20"}
        body = None
        if method == "GET" and fields:
            url += "?" + urlencode(fields)
        elif method == "POST":
            operation = digest([path, fields]) if path in ("products", "prices") else uuid4().hex
            headers.update({"Content-Type": "application/x-www-form-urlencoded",
                            "Idempotency-Key": NAMESPACE + "-" + operation})
            body = urlencode(fields).encode()
        try:
            with self.opener.open(Request(url, data=body, headers=headers, method=method), timeout=15) as response:
                return json.load(response)
        except HTTPError as error:
            if missing and error.code == 404:
                return None
            raise CatalogError(f"Stripe {method} {path} returned HTTP {error.code}.") from None
        except (URLError, TimeoutError, ValueError):
            raise CatalogError(f"Stripe {method} {path} did not return a usable response.") from None


def exact_fields(value, expected):
    return isinstance(value, dict) and value.keys() == set(expected)


def load_manifest(path):
    def unique_object(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise CatalogError("Duplicate manifest key.")
        return result

    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if not exact_fields(value, ("schema", "products", "archive_prices")) or type(value["schema"]) is not int or value["schema"] != 2:
        raise CatalogError("Expected catalog schema 2.")
    if not exact_fields(value["products"], PRODUCTS):
        raise CatalogError("The Personal catalog must define four plan-and-interval products.")
    for key, product in value["products"].items():
        if not exact_fields(product, ("plan", "cycle", "name", "description", "amount", "revision")):
            raise CatalogError("Expected plan, cycle, product display, amount and revision for each product.")
        if (product["plan"], product["cycle"]) != PRODUCT_CHOICES[key]:
            raise CatalogError(f"Product {key} has an inconsistent plan or cycle.")
        for field, limit in (("name", 120), ("description", 500)):
            if not isinstance(product[field], str) or not product[field].strip() or len(product[field]) > limit:
                raise CatalogError(f"Invalid product {field}.")
        if (type(product["amount"]) is not int or type(product["revision"]) is not int
                or not 50 <= product["amount"] <= 99_999_999 or not 1 <= product["revision"] <= 9999):
            raise CatalogError("Expected integer USD cents and a positive price revision.")
    archive = value["archive_prices"]
    if (not isinstance(archive, list) or not all(isinstance(price, str) and re.fullmatch(r"price_[a-zA-Z0-9]+", price) for price in archive)
            or len(archive) != len(set(archive))):
        raise CatalogError("archive_prices must contain distinct Stripe Price IDs.")
    return value


def check_owned(obj, live):
    if obj.get("livemode") is not live or (obj.get("metadata") or {}).get("hfl_catalog") != NAMESPACE:
        raise CatalogError(f"Object {obj.get('id')} has the wrong mode or is not managed by this catalog.")


def price_matches(price, product_id, lookup, spec, live):
    recurring = price.get("recurring") or {}
    return (price.get("livemode") is live and price.get("active") is True
            and price.get("product") == product_id and price.get("lookup_key") == lookup
            and price.get("unit_amount") == spec["amount"] and price.get("currency") == "usd"
            and price.get("tax_behavior") == "inclusive" and price.get("billing_scheme") == "per_unit"
            and price.get("custom_unit_amount") is None
            and recurring.get("interval") == INTERVALS[spec["cycle"]]
            and recurring.get("interval_count") == 1 and recurring.get("usage_type") == "licensed")


def check_legacy_catalog(api, live):
    for plan in PLANS:
        identifier = f"{LEGACY_NAMESPACE}_{plan}"
        product = api.request("GET", f"products/{identifier}", missing=True)
        if product is not None:
            raise CatalogError("Managed legacy two-product catalog detected; reconcile it manually before using schema 2.")


def build_plan(api, manifest, account, live):
    if api.request("GET", "account").get("id") != account:
        raise CatalogError("The Stripe key does not belong to the expected account.")
    check_legacy_catalog(api, live)
    actions, prices, products, before = [], {}, {}, {}
    product_ids = {f"{NAMESPACE}_{key}" for key in PRODUCTS}
    metadata = {"metadata[hfl_catalog]": NAMESPACE}
    for key in PRODUCTS:
        spec = manifest["products"][key]
        plan, cycle = PRODUCT_CHOICES[key]
        identifier = f"{NAMESPACE}_{key}"
        products["HFL_STRIPE_PRODUCT_" + key.upper()] = identifier
        product = api.request("GET", f"products/{identifier}", missing=True)
        display = {"name": spec["name"], "description": spec["description"]}
        if product is None:
            actions.append(["create_product", "products", {"id": identifier, **display, **metadata,
                                                              "metadata[hfl_catalog_product]": key}])
        else:
            check_owned(product, live)
            if product.get("active") is not True:
                raise CatalogError(f"Product {identifier} is inactive; review it in Stripe before proceeding.")
            changes = {key: value for key, value in display.items() if product.get(key) != value}
            if changes:
                before[identifier] = {key: product.get(key) for key in changes}
                actions.append(["update_product", f"products/{identifier}", changes])
        lookup = f"{identifier}_r{spec['revision']}"
        matches = []
        for active in ("true", "false"):
            page = api.request("GET", "prices", {"lookup_keys[]": lookup, "active": active, "limit": 2})
            if page.get("has_more"):
                raise CatalogError(f"Unexpected pagination for lookup key {lookup}.")
            matches.extend(page["data"])
        if len(matches) > 1:
            raise CatalogError(f"Multiple prices use {lookup}.")
        binding = "HFL_STRIPE_PRICE_" + plan.upper() + "_" + cycle.upper()
        if not matches:
            fields = {"product": identifier, "lookup_key": lookup, "currency": "usd",
                      "unit_amount": spec["amount"], "tax_behavior": "inclusive",
                      "recurring[interval]": INTERVALS[cycle], **metadata}
            actions.append(["create_price", "prices", fields])
            prices[binding] = None
            continue
        price = matches[0]
        check_owned(price, live)
        if not price_matches(price, identifier, lookup, spec, live):
            raise CatalogError(f"Price {lookup} differs from the manifest or is inactive; use a new revision.")
        prices[binding] = price["id"]
    archive_actions = []
    for identifier in sorted(manifest["archive_prices"]):
        if identifier in prices.values():
            raise CatalogError(f"Cannot archive desired price {identifier}.")
        price = api.request("GET", f"prices/{identifier}")
        check_owned(price, live)
        if price.get("product") not in product_ids:
            raise CatalogError(f"Price {identifier} is outside the Personal catalog.")
        if price.get("active") is True:
            archive_actions.append(["archive_price", f"prices/{identifier}", {"active": "false"}])
    if archive_actions and actions:
        raise CatalogError("Stage and deploy new prices before preparing a separate archive-only plan.")
    actions.extend(archive_actions)
    return {"account": account, "livemode": live, "manifest_sha256": digest(manifest),
            "actions": actions, "product_bindings": products, "price_bindings": prices, "before": before}


def verify_runtime(api, manifest, account, live):
    if api.request("GET", "account").get("id") != account:
        raise CatalogError("The Stripe key does not belong to the expected account.")
    products, prices, seen_products, seen_prices = {}, {}, set(), set()
    for key in PRODUCTS:
        plan, cycle = PRODUCT_CHOICES[key]
        spec = manifest["products"][key]
        binding = "HFL_STRIPE_PRICE_" + plan.upper() + "_" + cycle.upper()
        price_id = os.getenv(binding, "")
        if not re.fullmatch(r"price_[a-zA-Z0-9]+", price_id):
            raise CatalogError(f"Set {binding} to the configured Stripe Price ID.")
        if price_id in seen_prices:
            raise CatalogError("Each plan and interval must use a distinct Price ID.")
        seen_prices.add(price_id)
        price = api.request("GET", f"prices/{price_id}", missing=True)
        if price is None or price.get("livemode") is not live or not price.get("product"):
            raise CatalogError(f"{binding} is missing, in the wrong mode, or has no Product.")
        product_id = price["product"]
        product = api.request("GET", f"products/{product_id}", missing=True)
        lookup = price.get("lookup_key") or ""
        if (product is None or product.get("livemode") is not live or product.get("active") is not True
                or not price_matches(price, product_id, lookup, spec, live)):
            raise CatalogError(f"{binding} does not match its amount, currency, tax behavior or billing interval.")
        active_prices = api.request("GET", "prices", {"product": product_id, "active": "true", "limit": 100})
        if active_prices.get("has_more") or [item.get("id") for item in active_prices.get("data", [])] != [price_id]:
            raise CatalogError(f"Product {product_id} must have exactly one active Price, {price_id}.")
        if product_id in seen_products:
            raise CatalogError("The four configured prices must belong to four distinct Products.")
        seen_products.add(product_id)
        products["HFL_STRIPE_PRODUCT_" + key.upper()] = {"id": product_id, "name": product.get("name")}
        prices[binding] = price_id
    return {"account": account, "livemode": live, "product_bindings": products, "price_bindings": prices,
            "actions": [], "manifest_sha256": digest(manifest)}


def run(options):
    manifest = load_manifest(options.manifest)
    if not re.fullmatch(r"acct_[a-zA-Z0-9]+", options.account):
        raise CatalogError("Specify the expected Stripe account ID.")
    live = options.mode == "live"
    api = Stripe(os.getenv("HFL_STRIPE_CATALOG_KEY", ""), options.mode)
    runtime_bindings = [os.getenv("HFL_STRIPE_PRICE_" + plan.upper() + "_" + cycle.upper(), "")
                        for plan, cycle in PRODUCT_CHOICES.values()]
    if options.command in ("plan", "apply") and any(runtime_bindings):
        raise CatalogError("Runtime Price IDs are configured; use read-only verify instead of creating catalog objects.")
    if options.command == "verify" and any(runtime_bindings):
        if not all(runtime_bindings):
            raise CatalogError("Set all four runtime Price IDs before verifying the manual catalog.")
        plan = verify_runtime(api, manifest, options.account, live)
        print(json.dumps(plan, indent=2))
        return
    plan = build_plan(api, manifest, options.account, live)
    approval = digest(plan)
    if options.command == "apply" and plan["actions"]:
        if options.approve != approval:
            raise CatalogError("The plan changed or was not approved. Review a fresh plan before applying.")
        if live and not options.allow_live_write:
            raise CatalogError("A Live write requires --allow-live-write.")
        if any(action == "archive_price" for action, _, _ in plan["actions"]) and not options.allow_archive:
            raise CatalogError("Archival requires --allow-archive after checking application and Portal references.")
        for action, path, fields in plan["actions"]:
            api.request("POST", path, fields)
            print(f"Applied {action}: {fields.get('lookup_key') or fields.get('id') or path}", file=sys.stderr)
        plan = build_plan(api, manifest, options.account, live)
        approval = digest(plan)
    print(json.dumps({**plan, "approval_sha256": approval}, indent=2))
    if options.command != "plan" and plan["actions"]:
        raise CatalogError("Stripe catalog is not in the desired state.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "apply", "verify"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--mode", choices=("test", "live"), required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--approve", help="Approval hash from an independently reviewed plan")
    parser.add_argument("--allow-live-write", action="store_true")
    parser.add_argument("--allow-archive", action="store_true")
    try:
        run(parser.parse_args())
    except (CatalogError, OSError, ValueError) as error:
        parser.exit(1, f"Catalog: {error}\n")


if __name__ == "__main__":
    main()
