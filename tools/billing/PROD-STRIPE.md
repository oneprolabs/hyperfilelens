# Stripe Live launch runbook for Personal SaaS

This runbook applies to `app.hyperfilelens.com`, not self-hosted Community installations or organization subscriptions. Keep TEST on its Stripe sandbox. Do not publish environment-specific credentials, account details, or test data.

## 1. Launch gates

**A verified catalog is not approval to accept payments.** Use matching OSS and EE builds with Live support. `PROD_PERSONAL_BILLING_LIVE_RENEWAL` controls Live yearly scheduling, schedule cancellation, automatic renewal changes, and payment method setup. In PROD host-config mode, `HFL_PERSONAL_BILLING_NEW_PURCHASES` in `/etc/hyperfilelens/stripe-live/stripe-live.env` defaults to `0`; it does not affect TEST Sandbox purchases, which use the separately mounted `/etc/hyperfilelens/stripe-test/stripe-test.env` file. Keep the PROD value at `0` while preparing the launch.

The website, console, and EE backend still maintain their own price amounts, and the backend uses the current four Price IDs to recognize subscriptions. Do not make a **different amount** sellable until the application recognizes historical prices, pending orders retain their original prices, existing schedules retain their confirmed prices, and website and console amounts agree. The CLI can stage a new price in Stripe; it cannot make the existing application accept it. This restriction does not block an initial launch at the current amounts.

If PROD has ever used a sandbox, inventory orders, entitlements, unfinished payments and schedules, and Stripe customer and subscription references before switching. Each billing account currently stores one set of Stripe references. Do not overwrite the keys or copy sandbox customers, subscriptions, or payment methods into Live. Approve how to isolate old records and which users must repurchase or retain entitlements before switching. Stop the launch if this has not been resolved.

## 2. Prepare the Stripe catalog in batches

The manifest is `personal-catalog.json`: Plus $5.99 monthly / $59.90 yearly and Pro $24.99 monthly / $249.90 yearly. Amounts are in US cents, USD, and include tax. Each interval has its own `revision`. The configured Stripe catalog consists of four separate Products, each with one recurring Price; the application still exposes only Plus and Pro. `verify` reads the four runtime Price IDs and checks amount, currency, inclusive tax, interval, mode, account, and distinct Product ownership without writing. Do not run `plan` or `apply` against manually created Live products; the CLI deliberately refuses to adopt or replace them.

From the repository root on an approved operations machine, inject `HFL_STRIPE_CATALOG_KEY` through the secrets manager. For a rehearsal use a sandbox account and `--mode test`. Keep the catalog key separate from the application and Webhook keys. Never put keys in manifests, command arguments, screenshots, or logs. The current Live products were created manually, so the Live procedure below is read-only verification; do not run `plan` or `apply` against them. Read the four Price IDs from the host-managed Live configuration without printing or logging its contents.

```bash
catalog=(python3 tools/billing/stripe_catalog.py)
read_live_config() {
  sudo awk -F= -v key="$1" '$1 == key { sub(/^[^=]*=/, ""); print; found=1; exit } END { if (!found) exit 1 }' \
    /etc/hyperfilelens/stripe-live/stripe-live.env
}
expected_account="$(read_live_config HFL_STRIPE_ACCOUNT_ID)"
target=(--manifest tools/billing/personal-catalog.json --mode live --account "$expected_account")
export HFL_STRIPE_PRICE_PLUS_MONTHLY="$(read_live_config HFL_STRIPE_PRICE_PLUS_MONTHLY)"
export HFL_STRIPE_PRICE_PLUS_YEARLY="$(read_live_config HFL_STRIPE_PRICE_PLUS_YEARLY)"
export HFL_STRIPE_PRICE_PRO_MONTHLY="$(read_live_config HFL_STRIPE_PRICE_PRO_MONTHLY)"
export HFL_STRIPE_PRICE_PRO_YEARLY="$(read_live_config HFL_STRIPE_PRICE_PRO_YEARLY)"
# Inject only the separate read-only catalog key through the approved secrets manager.
"${catalog[@]}" verify "${target[@]}" > stripe-verified.json
jq -r '.price_bindings | to_entries[] | "\(.key)=\(.value)"' stripe-verified.json
```

Use the verified IDs as one host-configuration update. Keep a record of the previous bindings and their meanings; do not replace the entire application `.env` file with CLI output. Keep the generated verification JSON in a restricted operations location because it contains account and Price IDs. Verify the release candidate before opening sales. The CLI does not deploy anything, update the website or Portal, or enable payments. The CLI-managed `plan` → approval → `apply` workflow is only for a separately approved catalog that the CLI itself owns; it is not an adoption or migration path for these manually created Live products.

Serialize catalog writes per Stripe account and avoid concurrent Dashboard edits. After an error, run `plan` again and review the remaining changes before applying them. Record the manifest version, account, approval hash, Price IDs, and verification output without secrets. Routine application upgrades must not run `apply` automatically.

## 3. Publish, reprice, or retire a plan

| Operation | Procedure |
| --- | --- |
| Initial listing | The current production catalog is four Products and four prices, one interval price per Product. Verify existing runtime bindings read-only. Do not create a parallel catalog. Any tier beyond Plus and Pro also requires application support for entitlements, presentation, order validation, and upgrades. |
| Change the name or description | Edit `name` or `description` in the manifest. The CLI updates Stripe product copy without creating a new Price. Website and application copy ship separately. |
| Change an amount | Increment the interval's `revision` and update `amount`. This stages a new Price without moving subscriptions or schedules or archiving the old Price. After adding historical-price support, align the website, console, backend, and Portal before selling the new price. Existing subscriptions keep their price by default. |
| Stop sales | First prevent new purchases, upgrades, and scheduling in the application, then remove the affected entry points from the website, console, and Portal. Review open Checkout sessions and existing schedules. There is no per-plan runtime switch; do not archive a Price that the application still uses. |
| Archive a retired Price | In a separate change, add reviewed old IDs to `archive_prices`, then run `plan`, `apply --allow-archive`, and `verify`. Live also requires `--allow-live-write`. The CLI rejects the current desired prices and objects it does not manage. Confirm the application and Portal will not use that price in new operations and existing renewals, schedules, and Webhooks will still recognize it. |
| Delete, migrate, or refund | Handle these through separate approval and reconciliation. The CLI does not hard-delete products, prices, customers, or orders. Prefer archiving accidental objects and confirm Stripe's restrictions before deleting an unused object. Do not bundle subscription migration, cancellation, or refunds into catalog publication. |

## 4. Configure and preflight Live

1. Confirm ownership of the Live account, settlement, payment methods, tax registrations, and Stripe Tax. Checkout uses automatic tax and collects a billing address. Verify the four USD, tax-inclusive recurring prices and compare the final invoice with the amounts shown in the app.
2. Create a dedicated Live Customer Portal and record its `bpc_...` ID. Check the upgrade target price, confirmation and proration, when cancellations take effect, and the allowed actions. An active configuration does not prove the Portal policy is correct. Do not enable unsupported plan changes.
3. Register the persistent HTTPS Webhook at `/api/v1/subscription/personal/stripe-webhook/` on `app.hyperfilelens.com`. Match event formats to the deployed EE build (current Stripe requests use `2024-06-20`). The handler accepts `checkout.session.completed`, `checkout.session.expired`, `invoice.paid`, `invoice.payment_failed`, `customer.subscription.updated`, `customer.subscription.deleted`, `subscription_schedule.updated`, `subscription_schedule.released`, and `subscription_schedule.canceled`. Use the signing secret for this endpoint, not the TEST or Stripe CLI forwarding secret. Do not reuse the temporary TEST relay.
4. Pushing a matching OSS/EE release tag deploys the assembled candidate to TEST and PROD independently. PROD does not wait for TEST. PROD reuses the repository-level `PROD_SSH_PRIVATE_KEY` and existing connection settings; no GitHub Environment or additional variables are required. Treat pushing the release tag as a production deployment. TEST uses only `/etc/hyperfilelens/stripe-test/stripe-test.env` for Sandbox configuration. Never store Stripe Live values in GitHub.
5. The TEST job creates a private blank Sandbox file if one does not already exist; it does not overwrite operator configuration. The TEST operator fills and verifies that file per `TEST-STRIPE.md`. TEST purchases stay closed in the file until Sandbox acceptance. PROD and TEST files are mounted independently, and neither environment falls back to the other mode.
6. The PROD job enables host-managed Stripe configuration but does not enable billing. If missing, deployment creates `/etc/hyperfilelens/stripe-live/stripe-live.env.example` and an active `stripe-live.env`, both root-owned mode `0600`, in a dedicated root-owned directory. The new active file starts with `HFL_PERSONAL_BILLING_ENABLED=0` and `HFL_PERSONAL_BILLING_NEW_PURCHASES=0`; incomplete configuration fails closed. Deployment does not overwrite an existing file; when upgrading a legacy file without `HFL_PERSONAL_BILLING_ENABLED`, it adds only that switch using the previously installed setting (or `0` if none exists). There is no workflow input or GitHub variable for either host-managed switch.
7. A production operator fills `/etc/hyperfilelens/stripe-live/stripe-live.env` with all eight real Stripe values (account ID, Portal ID, four Price IDs, Live restricted key, and Live Webhook signing secret), initially keeping both billing switches at `0`. The active file must be root-owned mode `0600`; `/etc/hyperfilelens/stripe-live` must be root-owned and not group/other writable. The API mounts only this dedicated directory read-only and reads the configuration on demand. Replace the file atomically within that directory; the next billing or Webhook request sees the new complete configuration without restarting the API or rerunning deployment. Until the file is complete and valid, billing fails closed. Keep encrypted, access-controlled recovery material and test restoration. Never send the populated file to GitHub, Actions, the application `.env`, logs, screenshots, or ordinary backups. Existing backups that contain older Stripe keys remain sensitive.
8. After filling the file, atomically set `HFL_PERSONAL_BILLING_ENABLED=1` while keeping `HFL_PERSONAL_BILLING_NEW_PURCHASES=0`, then run `python manage.py check_personal_billing --live` in the running API container's Django application directory. It checks account identity, price bindings, and basic Portal status; it does not verify payments, entitlements, Portal policy, or Webhook delivery. Verify a valid Live Webhook signature delivery, invalid-signature rejection, Portal policy, and the order/invoice/entitlement reconciliation matrix while purchases remain closed. For all self-service features, verify `PROD_PERSONAL_BILLING_SCHEDULE_YEARLY=1` and `PROD_PERSONAL_BILLING_LIVE_RENEWAL=1`.
9. Opening new purchases requires separate approval. On the production host, atomically set `HFL_PERSONAL_BILLING_NEW_PURCHASES=1` in `/etc/hyperfilelens/stripe-live/stripe-live.env`. No GitHub variable change or API restart/redeployment is required; the next billing request reads the complete host file. To close new purchases, atomically set it back to `0`; the next request observes the closed state. Setting `HFL_PERSONAL_BILLING_ENABLED=0` disables Personal Billing itself and is not the routine stop-sales switch because it also stops Webhook processing. Missing, malformed, insecure, or partially written configuration fails closed. The new-purchase flag blocks new orders, Checkout launches, upgrades, and new schedules; already-open Stripe Checkout or Portal sessions are not automatically revoked. Any real charge requires prior approval.

## 5. Acceptance before opening sales

Exercise the same candidate build in TEST. For each case, retain redacted evidence from Stripe, the application order, the entitlement, and the Webhook outcome. Do not use Stripe test cards in Live. Check environment isolation before opening sales. Any approved real-charge trial must use controlled personal accounts and reconcile the results. If public sales must stay closed during that trial, arrange a restricted validation path first; the current new-purchase flag applies to all users.

| Scenario | Expected result |
| --- | --- |
| First purchase and return | The monthly or yearly amount is correct, and the order, paid invoice, and entitlement agree. Abandoning, expiration, and retries do not grant duplicate entitlements or create duplicate orders. |
| Immediate upgrade | Verify monthly Plus to monthly Pro, correct proration, no upgrade before payment, and no loss of the original plan on failure. |
| Schedule and cancel a yearly switch | Eligible users can schedule; the switch takes effect at the expected boundary; canceling preserves the current interval. Repricing does not rewrite an existing schedule. |
| Automatic renewal | Verify enabling, disabling, and disabling with a schedule. Disabling does not revoke the current paid term early. |
| Change the renewal card | Verify with and without a schedule. Confirm the card on the current subscription and any future phase. Abandoning setup does not change the card. |
| Renewal and payment recovery | A paid renewal updates the entitlement. Failure, retry, recovery, and lapse follow the product policy and reconcile to invoices and orders. |
| Webhook and isolation | Verify valid and invalid signatures, retries, duplicates, delayed delivery, and out-of-order delivery. No duplicate accounting, stale state overwrite, or sandbox objects in Live. |
| Repricing and retirement | When supported, new purchases use the new price, older subscriptions still renew and reconcile, and retired prices cannot be used for new purchases. Organization workspaces must not expose Personal billing actions. |

## 6. Operate and roll back

- Monitor non-2xx Webhook deliveries, orders awaiting activation, paid orders without entitlements, reconciliation differences, and failed renewals. Compare Stripe invoices, subscriptions, and events with application orders and entitlements before replaying specific events. Do not grant entitlements or insert orders directly in the database.
- Refunds and disputes require separate approval and reconciliation. The current Webhook event list does not include refunds or disputes. Do not assume a refund in Stripe automatically revokes the application's entitlement; record and apply the approved policy.
- To halt new sales, set `HFL_PERSONAL_BILLING_NEW_PURCHASES=0` in `/etc/hyperfilelens/stripe-live/stripe-live.env` using an atomic replacement. No redeployment or restart is needed. This blocks new orders, Checkout launches, upgrades, and new schedules while preserving existing order reconciliation, Webhooks, and renewals. Open Stripe Checkout or Portal sessions are not revoked automatically; handle them separately if needed. Do not turn off `HFL_PERSONAL_BILLING_ENABLED` as a routine safeguard because it also stops Webhook processing. Do not switch back to test keys to handle Live transactions or assume a code rollback undoes Stripe operations.

Before launch, verify the target account against Stripe's documentation for products and prices, Customer Portal, Webhooks, API keys, and going live.
