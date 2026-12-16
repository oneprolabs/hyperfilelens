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


NAMESPACE = "hfl_personal_v1"
PLANS = ("plus", "pro")
INTERVALS = {"monthly": "month", "yearly": "year"}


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
    if not exact_fields(value, ("schema", "plans", "archive_prices")) or type(value["schema"]) is not int or value["schema"] != 1:
        raise CatalogError("Expected catalog schema 1.")
    if not exact_fields(value["plans"], PLANS):
        raise CatalogError("The Personal catalog must define Plus and Pro.")
    for plan in value["plans"].values():
        if not exact_fields(plan, ("name", "description", "prices")):
            raise CatalogError("Expected name, description and prices for each plan.")
        for field, limit in (("name", 120), ("description", 500)):
            if not isinstance(plan[field], str) or not plan[field].strip() or len(plan[field]) > limit:
                raise CatalogError(f"Invalid product {field}.")
        if not exact_fields(plan["prices"], INTERVALS):
            raise CatalogError("Expected monthly and yearly prices.")
        for price in plan["prices"].values():
            if (not exact_fields(price, ("amount", "revision"))
                    or any(type(price[field]) is not int for field in price)
                    or not 50 <= price["amount"] <= 99_999_999 or not 1 <= price["revision"] <= 9999):
                raise CatalogError("Expected integer USD cents and a positive price revision.")
    archive = value["archive_prices"]
    if (not isinstance(archive, list) or not all(isinstance(price, str) and re.fullmatch(r"price_[a-zA-Z0-9]+", price) for price in archive)
            or len(archive) != len(set(archive))):
        raise CatalogError("archive_prices must contain distinct Stripe Price IDs.")
    return value


def check_owned(obj, live):
    if obj.get("livemode") is not live or (obj.get("metadata") or {}).get("hfl_catalog") != NAMESPACE:
        raise CatalogError(f"Object {obj.get('id')} has the wrong mode or is not managed by this catalog.")


def build_plan(api, manifest, account, live):
    if api.request("GET", "account").get("id") != account:
        raise CatalogError("The Stripe key does not belong to the expected account.")
    actions, prices, before = [], {}, {}
    product_ids = {f"{NAMESPACE}_{name}" for name in PLANS}
    metadata = {"metadata[hfl_catalog]": NAMESPACE}
    for name in PLANS:
        spec = manifest["plans"][name]
        identifier = f"{NAMESPACE}_{name}"
        product = api.request("GET", f"products/{identifier}", missing=True)
        display = {"name": spec["name"], "description": spec["description"]}
        if product is None:
            actions.append(["create_product", "products", {"id": identifier, **display, **metadata}])
        else:
            check_owned(product, live)
            if product.get("active") is not True:
                raise CatalogError(f"Product {identifier} is inactive; review it in Stripe before proceeding.")
            changes = {key: value for key, value in display.items() if product.get(key) != value}
            if changes:
                before[identifier] = {key: product.get(key) for key in changes}
                actions.append(["update_product", f"products/{identifier}", changes])
        for cycle, interval in INTERVALS.items():
            price_spec = spec["prices"][cycle]
            amount = price_spec["amount"]
            lookup = f"{identifier}_{cycle}_{price_spec['revision']}"
            matches = []
            for active in ("true", "false"):
                page = api.request("GET", "prices", {"lookup_keys[]": lookup, "active": active, "limit": 2})
                if page.get("has_more"):
                    raise CatalogError(f"Unexpected pagination for lookup key {lookup}.")
                matches.extend(page["data"])
            if len(matches) > 1:
                raise CatalogError(f"Multiple prices use {lookup}.")
            binding = "HFL_STRIPE_PRICE_" + name.upper() + "_" + cycle.upper()
            if not matches:
                fields = {"product": identifier, "lookup_key": lookup, "currency": "usd",
                          "unit_amount": amount, "tax_behavior": "inclusive", "recurring[interval]": interval,
                          **metadata}
                actions.append(["create_price", "prices", fields])
                prices[binding] = None
                continue
            price = matches[0]
            check_owned(price, live)
            recurring = price.get("recurring") or {}
            if (price.get("active") is not True or price.get("product") != identifier
                    or price.get("lookup_key") != lookup or price.get("unit_amount") != amount
                    or price.get("currency") != "usd" or price.get("tax_behavior") != "inclusive"
                    or price.get("billing_scheme") != "per_unit" or price.get("custom_unit_amount") is not None
                    or recurring.get("interval") != interval or recurring.get("interval_count") != 1
                    or recurring.get("usage_type") != "licensed"):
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
            "actions": actions, "price_bindings": prices, "before": before}


def run(options):
    manifest = load_manifest(options.manifest)
    if not re.fullmatch(r"acct_[a-zA-Z0-9]+", options.account):
        raise CatalogError("Specify the expected Stripe account ID.")
    live = options.mode == "live"
    api = Stripe(os.getenv("HFL_STRIPE_CATALOG_KEY", ""), options.mode)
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
