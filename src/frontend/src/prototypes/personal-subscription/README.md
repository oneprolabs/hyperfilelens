# Personal Subscription Preview

Run `npm run subscription:dev` and `npm run subscription:website` from `src/frontend` in separate terminals. Open `http://localhost:5187/` to enter through the full website preview on port 5188. To review the console directly, use **Open Subscription Demo** in the website pricing section or open `http://localhost:5187/personal-subscription.html`. Use `npm run subscription:build` to build the standalone entry, which links to the published website instead.

The Website preview adds a **Pricing** anchor and Personal Edition pricing cards before Open Source. Use **Preview sign-in state** above the cards to try the same plan as a visitor, a signed-in Free user, or a signed-in Plus monthly subscriber. This selector and the cards are not included in the normal Website preview or production builds.

- Visitors can sign in without filling in any fields. After sign-in, the same landing rules apply as for users who were already signed in. No credentials are stored or sent, and no emails are sent.
- Choosing the current plan opens Current Subscription (the billing cycle must also match for paid plans). All other selections open Plans & Pricing with the chosen plan and cycle highlighted, without creating a new order. Only an explicit action there starts checkout or opens change confirmation. From checkout, **Change Plan** returns to comparison with the same selection. Browsing does not invalidate a pending order; choosing a replacement checkout or confirming a scheduled change does.
- Opening a plan from the Website starts a fresh sample account. Its orders and subscription changes survive a reload in that tab, but do not affect the standalone demo accounts. No payment is submitted until the user takes the payment action in checkout, and all payments are simulated.

The preview follows the local configuration prototype's layout and uses the four tiers in `public/assets/personal-edition-subscription-plans.html`, with fixed, tax-inclusive USD pricing. Free users start on the subscription overview with their current allowances and can open **Compare Plans**, which defaults to yearly. Existing subscribers see their current billing cycle selected when changing plans. Both intervals are always available in the plan picker. The default preview has no backend, real payment, or production route.

### Stripe-hosted full-page checkout preview

On the standard `5187` preview, review a purchase, renewal, or upgrade order and choose **Continue to Payment**. The standalone Stripe-style payment page uses fixed sample payment details and the existing simulated payment outcomes. Upgrade payment shows the one-time prorated invoice for the existing subscription, not a new subscription. Returning without paying keeps the order open. The page approximates Stripe’s layout without sending information to Stripe.

### Stripe-hosted checkout (local sandbox)

From `src/frontend`, set `HFL_STRIPE_PREVIEW_SECRET_KEY` and `HFL_STRIPE_PREVIEW_PUBLISHABLE_KEY` in your local shell or `.env.local` to test keys from the same Stripe sandbox. Never use live keys or share the secret in chat. Optionally set `HFL_STRIPE_PREVIEW_INCLUSIVE_TAX_RATE` to the ID of an inclusive test tax rate to compare the tax breakdown.

Run `npm run subscription:stripe` and open `http://127.0.0.1:5189/`. As a Free user, open **Compare Plans** and select a paid plan. With test keys configured, **Continue to Payment** opens the actual Stripe-hosted test page. Without them, it opens the simulated payment page and never contacts Stripe. The Stripe sandbox's branding, payment methods, and client/device eligibility determine what appears. Use only Stripe test card values. Wallets won't appear unless Stripe and the browser make them available.

The sandbox covers first purchase, monthly/yearly, and manual/automatic renewal. Going back without paying keeps the local order open; only a Stripe-confirmed payment updates local demo entitlements. Stripe test subscriptions can be cleaned up in the sandbox Dashboard. Upgrade, renewals after purchase, activation failures, and recovery remain local simulations; this is not a production integration or a static portal deployment.

### Billing scenarios

Under Configuration, the Subscription group links to Current Subscription, Plans & Pricing, Subscription History, and Orders & Payments. Resource Usage stays under Account. The preview shows confirmed demo payments separately from unpaid orders; subscription history is derived from activated orders and any current scheduled change, not a separate audit log.

The public pricing catalog lists Free, Plus, and Pro. Max remains in the internal catalog for historical orders and existing subscriptions, but is not offered to new buyers. Download allowances are listed without assuming a reset or overage policy.

Use **Billing Scenarios** in the top bar (the flask icon on narrow screens) to load sample states, set the outcome of the next payment, or advance renewal or the Token reset. Demo changes are saved only in the browser. Choose **Free · no paid plan** to reset them. The other cards on Resource Usage show sample data and do not affect subscription entitlements.

- **Payment Page Temporarily Unavailable** opens a pending order in Review Order. Choose **Continue to Payment**, then **Try Again** to simulate a persistent failure before redirect. The same order remains unpaid and Billing Support remains available. This scene makes no Stripe request.
- **Manage Renewal Method → Change** opens a hosted card setup preview, not a payment page. Return without saving, or set **Next Renewal Method Verification** to failed or pending before opening it. A successful update changes only the next renewal card (`4242` → `8888`); prior paid orders keep their original method. A pending update retains the old card until **Refresh Status** simulates confirmation. No Stripe requests or charges are made. For production, verify that the saved method belongs to the right Stripe customer, apply it to the intended subscription, and confirm the effective renewal method before showing success.
- **Payment Confirmation Delayed · Webhook Not Received** opens Review Order. Choose **Continue to Payment**, then submit payment on the simulated hosted page. The same order moves to **Confirming Your Payment**. Refresh its status or reload the page to verify that it remains unconfirmed without a second payment action. From the top bar, choose **Simulate Background Reconciliation** in Billing Scenarios to confirm payment and open the plan; check the same order and its active subscription. This is a local simulation, not a webhook or Stripe query.

For production payment acceptance, verify the backend separately from the prototype:

| Backend scenario | Expected user-visible result |
| --- | --- |
| The webhook is delayed or delivery is retried | The same order stays in **Confirming Your Payment** until the result is verified; no retry count or second payment action appears. |
| No webhook arrives, but reconciliation verifies payment | The same order becomes paid and the plan opens; a browser return is not required. If payment still cannot be verified, the order stays unconfirmed. |
| A late or duplicate webhook arrives, or reconciliation overlaps with it | There is one activation for the same payment. The order, billing period, and Token quota are not reapplied. The model test checks the equivalent repeated transition locally; production must exercise actual webhook delivery and concurrent processing. |

- Yearly renewal scenarios show automatic renewal before and during the 30-day reminder period, and manual renewal with 30 or 7 days left. Manual renewal is available after expiry, not before. Before expiry, the user can manage automatic renewal instead.
- **Recovery Window** scenarios cover entry into restore-only mode, 7 days left, 1 day left, expiry, pending activation, and eligibility to switch to Free. The 30-day window is a preview value, not a production policy. At 7 and 1 days, one shared console banner links to the restore workflow. At other stages, check Subscription, Resource Usage, or Data Protection. Open **Preview Recovery Email** in Billing Scenarios to inspect the message for the active stage. No mail is sent, backups restored, or data deleted by the preview.
- **Restore Backups** opens Step 3 of the existing Data Protection Backup Wizard from the email preview, in-app notification, Overview, and account pages. The standalone preview uses the product page and its original controls with local sample data. Select a sample backup source to open the restore workflow; the preview cannot submit a real backup or restore. The 30-day period is the window to start a restore, not a deletion deadline.
- **Contact Billing Support** lets you copy the recipient address, subject, and body template separately. The default `billing@example.invalid` is a demo address that cannot receive mail. Set `VITE_BILLING_SUPPORT_EMAIL` before starting or building the preview to display an approved address instead.
- **Checkout** shows a pretax subtotal, sample tax, and the tax-inclusive amount due in the order summary. The demo tax split does not change the amount due and does not calculate real taxes.
- **Scheduled downgrade · renewal paused** shows a downgrade blocked by storage usage at renewal. The scheduled plan remains visible and no new charge or fallback order is created.
- **Paid · activation issue** lets you check the order and recover access without another payment.
- With **Paid** selected as the next payment result, checkout shows **Confirming Your Payment** briefly, then updates automatically. **Refresh Status** can advance it sooner. The pending order persists across page reloads. The **Processing** result still lets you step through activation separately.
- **Demo Account** switches between **Personal Account** and **Organization Member**. Use **Free · No Paid Plan** and **Active Monthly Plan** to replace the personal account’s demo state. The website’s logged-in Free and subscribed entry flows still start with separate fixtures.
- The AI usage scenarios show syncing, partial and unavailable totals without treating missing usage as zero.
- **Monthly free AI quota used up** shows the next calendar-month reset. Paid quotas reset on the subscription's monthly schedule; neither carries over. **Storage and AI quota nearly used up** shows warnings at 90% or above before either limit is reached.
- Use **Storage and AI Quota Nearly Used Up** to see the plan links next to the backup and AI Token warnings. The AI link requires a higher Token allowance and enough storage for existing backups. **Free Backup Storage Full** and AI quota exhaustion scenarios also offer plan links when a higher allowance is available. These links open plan comparison without starting an order.
- The preview shows Apple Pay and Google Pay by default. In Billing Scenarios, **Express checkout availability** can show either wallet alone or hide the entire section when neither is available. These buttons simulate wallets with recurring payment support; no payment data is collected. The checkout links open the existing OnePro EULA and privacy policy; confirm the applicable documents before enabling real subscriptions.

The order drawer does not show placeholder payment references, invoices, or refund records. Keep the order number available for support. A production integration can show a copyable customer-facing payment reference when available, invoice actions only when supported for the order, and refund status, amount, and timing only for orders with a refund. A receipt and an invoice are separate, and showing a refund record does not imply self-service refunds.
