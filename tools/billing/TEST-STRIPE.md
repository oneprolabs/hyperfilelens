# HyperFileLens TEST Stripe Sandbox Configuration

This procedure applies only to the TEST environment. TEST uses Stripe Sandbox objects and credentials from `/etc/hyperfilelens/stripe-test/stripe-test.env`; PROD continues to use its separate Live file at `/etc/hyperfilelens/stripe-live/stripe-live.env`. Never copy a key, webhook signing secret, Price ID, or Portal configuration between modes.

## Deployment and host file

Pushing a release tag starts TEST and PROD deployment independently. The TEST deployment creates `/etc/hyperfilelens/stripe-test/stripe-test.env.example` and, if absent, a root-owned mode `0600` `stripe-test.env` with blank Sandbox settings, `HFL_PERSONAL_BILLING_ENABLED=0`, and `HFL_PERSONAL_BILLING_NEW_PURCHASES=0`. It does not overwrite an existing file; when upgrading a legacy file without `HFL_PERSONAL_BILLING_ENABLED`, it adds only that switch using the previously installed setting (or `0` if none exists). The API receives only a read-only mount of this directory at `/run/hfl-stripe` and reads `stripe-test.env` on demand, so replacing the file atomically does not require an API restart or another deployment.

The TEST operator fills these settings using Sandbox values only:

```text
HFL_STRIPE_ACCOUNT_ID=acct_...
HFL_STRIPE_PORTAL_CONFIGURATION=bpc_...
HFL_STRIPE_PRICE_PLUS_MONTHLY=price_...
HFL_STRIPE_PRICE_PLUS_YEARLY=price_...
HFL_STRIPE_PRICE_PRO_MONTHLY=price_...
HFL_STRIPE_PRICE_PRO_YEARLY=price_...
HFL_STRIPE_SECRET_KEY=sk_test_...
HFL_STRIPE_WEBHOOK_SECRET=whsec_...
HFL_PERSONAL_BILLING_ENABLED=0
HFL_PERSONAL_BILLING_NEW_PURCHASES=0
```

An `rk_test_...` restricted key is also accepted if it has the exact permissions needed by the candidate build. The file and its parent directory must remain root-owned; the file must be mode `0600`, and the directory must not be group/other writable. Keep the populated file out of Git, GitHub Actions, application `.env`, logs, screenshots, and ordinary backups. Keep encrypted, access-controlled recovery material.

## Sandbox acceptance

After entering the Stripe values, atomically set `HFL_PERSONAL_BILLING_ENABLED=1` and keep `HFL_PERSONAL_BILLING_NEW_PURCHASES=0`. Validate the TEST build with `python manage.py check_personal_billing` from its Django application directory. Confirm that all four prices and the Portal belong to Sandbox mode, then verify signed Sandbox Webhook delivery and the purchase/order/invoice/entitlement reconciliation paths. After Sandbox acceptance, an operator may atomically set `HFL_PERSONAL_BILLING_NEW_PURCHASES=1` to enable TEST purchases without restarting or redeploying. Returning it to `0` closes new TEST purchases; setting `HFL_PERSONAL_BILLING_ENABLED=0` disables Personal Billing itself. These settings never control PROD.

The blank or invalid file fails closed. TEST may use `sk_test_...` or `rk_test_...`; Live keys are rejected. PROD may use only the separately mounted Live file and must never fall back to TEST settings.
