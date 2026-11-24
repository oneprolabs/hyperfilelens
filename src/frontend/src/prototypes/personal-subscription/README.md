# Personal Subscription Preview

Run `npm run subscription:dev` from `src/frontend`, then open `http://localhost:5187/`. Use `npm run subscription:build` to build the standalone entry.

The preview follows the local configuration prototype's layout and uses the four tiers and monthly prices in `public/assets/personal-edition-subscription-plans.html`. The yearly demo charges ten monthly payments for a year; this discount is not a published offer. There is no backend, real payment, or production route.

Use **Billing Scenarios** in the top bar (the flask icon on narrow screens) to load sample states, set the outcome of the next payment, or advance renewal or the Token reset. Demo changes are saved only in the browser. Choose **Free · no paid plan** to reset them. The other cards on Resource Usage show sample data and do not affect subscription entitlements.

- **Yearly billing scenarios** includes a first purchase from Free, active yearly subscriptions, late prorated upgrades, and manual renewal reminders. The plan picker switches between monthly and yearly and compares the yearly total with 12 monthly payments. Choose **Free · no paid plan** to return to monthly-only plan selection.
- **Scheduled downgrade · renewal paused** shows a downgrade blocked by storage usage at renewal. The scheduled plan remains visible and no new charge or fallback order is created.
- **Paid · activation issue** lets you check the order and recover access without another payment.
- With **Paid** selected as the next payment result, checkout stays on **Confirming your payment** until you choose **Refresh Status**. The pending order persists across page reloads. The **Processing** result still lets you step through activation separately.
- **Demo account** switches between two independent personal accounts and a non-personal member. Scenario resets affect only the selected personal account.
- The AI usage scenarios show syncing, partial and unavailable totals without treating missing usage as zero.
- **Monthly free AI quota used up** shows the next calendar-month reset. Paid quotas reset on the subscription's monthly schedule; neither carries over. **Storage and AI quota nearly used up** shows warnings at 90% or above before either limit is reached.
- The preview shows Apple Pay and Google Pay by default. In Billing Scenarios, **Express checkout availability** can show either wallet alone or hide the entire section when neither is available. These buttons simulate wallets with recurring payment support; no payment data is collected. The checkout links open the existing OnePro EULA and privacy policy; confirm the applicable documents before enabling real subscriptions.

The order drawer does not show placeholder payment references, invoices, or refund records. Keep the order number available for support. A production integration can show a copyable customer-facing payment reference when available, invoice actions only when supported for the order, and refund status, amount, and timing only for orders with a refund. A receipt and an invoice are separate, and showing a refund record does not imply self-service refunds.
