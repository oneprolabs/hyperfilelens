# Stripe Live launch runbook for Personal SaaS

This runbook applies to `app.hyperfilelens.com`, not self-hosted Community installations or organization subscriptions. Keep TEST on its Stripe sandbox. Do not publish environment-specific credentials, account details, or test data.

## 1. Launch gates

**A verified catalog is not approval to accept payments.** Use matching OSS and EE builds with Live support. `PROD_PERSONAL_BILLING_LIVE_RENEWAL` controls Live yearly scheduling, schedule cancellation, automatic renewal changes, and payment method setup. `PROD_PERSONAL_BILLING_NEW_PURCHASES` defaults to off and does not affect TEST sandbox payments. Keep it off while preparing the launch.

The website, console, and EE backend still maintain their own price amounts, and the backend uses the current four Price IDs to recognize subscriptions. Do not make a **different amount** sellable until the application recognizes historical prices, pending orders retain their original prices, existing schedules retain their confirmed prices, and website and console amounts agree. The CLI can stage a new price in Stripe; it cannot make the existing application accept it. This restriction does not block an initial launch at the current amounts.

If PROD has ever used a sandbox, inventory orders, entitlements, unfinished payments and schedules, and Stripe customer and subscription references before switching. Each billing account currently stores one set of Stripe references. Do not overwrite the keys or copy sandbox customers, subscriptions, or payment methods into Live. Approve how to isolate old records and which users must repurchase or retain entitlements before switching. Stop the launch if this has not been resolved.

## 2. Prepare the Stripe catalog in batches

The manifest is `personal-catalog.json`. The initial amounts are Plus $5.81 monthly / $63.91 yearly and Pro $24.99 monthly / $274.89 yearly. Amounts are in US cents and include tax. Each plan and interval has its own `revision`. The CLI matches deterministic product IDs and Price lookup keys; it does not adopt manually created objects. If Live already has a catalog, reconcile it before creating a second set of sellable products.

From the repository root on an approved operations machine, inject `HFL_STRIPE_CATALOG_KEY` through the secrets manager. Use a read-only key for preview and a catalog-scoped key for writes. Keep the catalog key separate from the application and Webhook keys. Never put keys in manifests, command arguments, screenshots, or logs. For a rehearsal use a sandbox account, `--mode test`, and omit `--allow-live-write`. Use the following only for an approved Live release:

```bash
catalog=(python3 tools/billing/stripe_catalog.py)
target=(--manifest tools/billing/personal-catalog.json --mode live --account "$EXPECTED_STRIPE_ACCOUNT")
"${catalog[@]}" plan "${target[@]}" > stripe-plan.json
```

Review the account, mode, actions, previous values, bindings, amounts, and intervals. The approver passes the reviewed `approval_sha256` to the operator as `APPROVED_STRIPE_PLAN`. Do not pipe a freshly generated hash directly into `apply`.

```bash
"${catalog[@]}" apply "${target[@]}" --approve "$APPROVED_STRIPE_PLAN" --allow-live-write
"${catalog[@]}" verify "${target[@]}" > stripe-verified.json
jq -r '.price_bindings | to_entries[] | "\(.key)=\(.value)"' stripe-verified.json
```

Use the exported Price IDs as one versioned runtime configuration update. Keep a record of the previous bindings and their meanings; do not replace the entire `.env` file with this output. Verify the release candidate before opening sales. The CLI does not deploy anything, update the website or Portal, or enable payments.

Serialize catalog writes per Stripe account and avoid concurrent Dashboard edits. After an error, run `plan` again and review the remaining changes before applying them. Record the manifest version, account, approval hash, Price IDs, and verification output without secrets. Routine application upgrades must not run `apply` automatically.

## 3. Publish, reprice, or retire a plan

| Operation | Procedure |
| --- | --- |
| Initial listing | Use `plan`, `apply`, and `verify` to prepare two products and four prices. Activate the bindings only after the launch gates pass. Any tier beyond Plus and Pro also requires application support for entitlements, presentation, order validation, and upgrades. |
| Change the name or description | Edit `name` or `description` in the manifest. The CLI updates Stripe product copy without creating a new Price. Website and application copy ship separately. |
| Change an amount | Increment the interval's `revision` and update `amount`. This stages a new Price without moving subscriptions or schedules or archiving the old Price. After adding historical-price support, align the website, console, backend, and Portal before selling the new price. Existing subscriptions keep their price by default. |
| Stop sales | First prevent new purchases, upgrades, and scheduling in the application, then remove the affected entry points from the website, console, and Portal. Review open Checkout sessions and existing schedules. There is no per-plan runtime switch; do not archive a Price that the application still uses. |
| Archive a retired Price | In a separate change, add reviewed old IDs to `archive_prices`, then run `plan`, `apply --allow-archive`, and `verify`. Live also requires `--allow-live-write`. The CLI rejects the current desired prices and objects it does not manage. Confirm the application and Portal will not use that price in new operations and existing renewals, schedules, and Webhooks will still recognize it. |
| Delete, migrate, or refund | Handle these through separate approval and reconciliation. The CLI does not hard-delete products, prices, customers, or orders. Prefer archiving accidental objects and confirm Stripe's restrictions before deleting an unused object. Do not bundle subscription migration, cancellation, or refunds into catalog publication. |

## 4. Configure and preflight Live

1. Confirm ownership of the Live account, settlement, payment methods, tax registrations, and Stripe Tax. Checkout uses automatic tax and collects a billing address. Verify the four USD, tax-inclusive recurring prices and compare the final invoice with the amounts shown in the app.
2. Create a dedicated Live Customer Portal and record its `bpc_...` ID. Check the upgrade target price, confirmation and proration, when cancellations take effect, and the allowed actions. An active configuration does not prove the Portal policy is correct. Do not enable unsupported plan changes.
3. Register the persistent HTTPS Webhook at `/api/v1/subscription/personal/stripe-webhook/` on `app.hyperfilelens.com`. Match event formats to the deployed EE build (current Stripe requests use `2024-06-20`). The handler accepts `checkout.session.completed`, `checkout.session.expired`, `invoice.paid`, `invoice.payment_failed`, `customer.subscription.updated`, `customer.subscription.deleted`, `subscription_schedule.updated`, `subscription_schedule.released`, and `subscription_schedule.canceled`. Use the signing secret for this endpoint, not the TEST or Stripe CLI forwarding secret. Do not reuse the temporary TEST relay.
4. After approving any PROD sandbox data isolation, set the production configuration as a group. GitHub Actions Secrets: `PROD_STRIPE_SECRET_KEY` and `PROD_STRIPE_WEBHOOK_SECRET`. Variables: `PROD_STRIPE_ACCOUNT_ID`, `PROD_STRIPE_PORTAL_CONFIGURATION`, and the four `PROD_STRIPE_PRICE_*` values (replace the `HFL_` prefix in the CLI output with `PROD_`). Leaving the entire group blank preserves installed settings; incomplete configuration, a test key, or duplicate Price IDs fails deployment. Set `PROD_PERSONAL_BILLING_ORIGIN=https://app.hyperfilelens.com` and `PROD_PERSONAL_BILLING_ENABLED=1`, check that the installation is not in `ORDER_ONLY` mode, and leave `PROD_PERSONAL_BILLING_NEW_PURCHASES=0` until approved.
5. Run the SaaS workflow manually using a matching OSS/EE release tag with `upgrade_test=false` and `upgrade_prod=true`. In the installation directory, select the candidate Compose service (`api-blue` or `api-green`) and run `python manage.py check_personal_billing --live` from the Django application directory. The command checks account identity, price bindings, and basic Portal status; it does not verify payments, entitlements, Portal policy, or Webhook delivery.
6. For a launch with all self-service features, ensure `PROD_PERSONAL_BILLING_SCHEDULE_YEARLY=1` and `PROD_PERSONAL_BILLING_LIVE_RENEWAL=1`. Approve opening new purchases separately, then set `PROD_PERSONAL_BILLING_NEW_PURCHASES=1` and deploy the configuration only to PROD. Any real charge requires prior approval. When new purchases are off, the public site cannot initiate Live purchases.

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
- To halt new sales, set `PROD_PERSONAL_BILLING_NEW_PURCHASES=0` and redeploy only PROD. This blocks new orders, Checkout launches, upgrades, and new schedules while preserving existing order reconciliation, Webhooks, and renewals. Open Stripe Checkout or Portal sessions are not revoked automatically; handle them separately if needed. Do not turn off `HFL_PERSONAL_BILLING_ENABLED` as a routine safeguard because it also stops Webhook processing. Do not switch back to test keys to handle Live transactions or assume a code rollback undoes Stripe operations.

Before launch, verify the target account against Stripe's documentation for products and prices, Customer Portal, Webhooks, API keys, and going live.
