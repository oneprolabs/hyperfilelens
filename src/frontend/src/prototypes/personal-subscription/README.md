# Personal Subscription Preview

Run `npm run subscription:dev` from `src/frontend`, then open `http://localhost:5187/`. Use `npm run subscription:build` to build the standalone entry.

Run `npm run subscription:website` from `src/frontend` in a second terminal to preview the existing Website on port 5188. The top-left logo opens the English or Simplified Chinese home page in the same tab. Use the browser Back button to return to the subscription preview. The standalone build links to the published Website instead.

The Website preview adds a **Pricing** anchor and Personal Edition pricing cards before Open Source. Use **Preview sign-in state** above the cards to try the same plan as a visitor, a signed-in Free user, or a signed-in Plus monthly subscriber. This selector and the cards are not included in the normal Website preview or production builds.

- Visitors can sign in without filling in any fields. Paid selections carry the plan and cycle to checkout for review. **Change Plan** returns to comparison with the same plan and cycle selected. Browsing does not invalidate the pending order; choosing a replacement checkout or confirming a scheduled change does. No credentials are stored or sent, and no emails are sent.
- When visitors choose Free and sign in, or signed-in Free users choose Free, they land on the console Overview. It reuses the product dashboard with empty sample resources and does not call the dashboard API. Configuration still opens Subscription. Paid selections for Free users go to checkout. Paid users go to their current subscription for Free or a selection that matches their current plan and cycle. A same-cycle upgrade shows prorated checkout; a lower paid tier or a cycle change asks for confirmation before scheduling the change for the next cycle.
- Opening a plan from the Website starts a fresh sample account. Its orders and subscription changes survive a reload in that tab, but do not affect the standalone demo accounts. No payment is submitted until the user takes the payment action in checkout, and all payments are simulated.

The preview follows the local configuration prototype's layout and uses the four tiers and monthly prices in `public/assets/personal-edition-subscription-plans.html`. Free users start on the subscription overview with their current allowances and can open **Compare Plans**, which defaults to yearly. Existing subscribers see their current billing cycle selected when changing plans. Both intervals are always available in the plan picker. There is no backend, real payment, or production route.

Use **Billing Scenarios** in the top bar (the flask icon on narrow screens) to load sample states, set the outcome of the next payment, or advance renewal or the Token reset. Demo changes are saved only in the browser. Choose **Free · no paid plan** to reset them. The other cards on Resource Usage show sample data and do not affect subscription entitlements.

- Yearly renewal scenarios show automatic renewal before and during the 30-day reminder window, and manual renewal with 30 or 7 days left. A manual renewal reminder places **Renew Plan** next to the expiration notice instead of in the card footer.
- Use the monthly and yearly **Manual Renewal · Not Near Expiry** scenarios to check early renewal. The next term starts when the current term ends, without resetting current usage or enabling automatic renewal.
- **Scheduled downgrade · renewal paused** shows a downgrade blocked by storage usage at renewal. The scheduled plan remains visible and no new charge or fallback order is created.
- **Paid · activation issue** lets you check the order and recover access without another payment.
- With **Paid** selected as the next payment result, checkout stays on **Confirming your payment** until you choose **Refresh Status**. The pending order persists across page reloads. The **Processing** result still lets you step through activation separately.
- **Demo account** switches between two independent personal accounts and a non-personal member. Scenario resets affect only the selected personal account.
- The AI usage scenarios show syncing, partial and unavailable totals without treating missing usage as zero.
- **Monthly free AI quota used up** shows the next calendar-month reset. Paid quotas reset on the subscription's monthly schedule; neither carries over. **Storage and AI quota nearly used up** shows warnings at 90% or above before either limit is reached.
- Use **Free Backup Storage Full** or an AI quota exhaustion scenario to check the plan link next to the quota notice. The link opens plan comparison without starting an order and only appears if a higher allowance is available.
- The preview shows Apple Pay and Google Pay by default. In Billing Scenarios, **Express checkout availability** can show either wallet alone or hide the entire section when neither is available. These buttons simulate wallets with recurring payment support; no payment data is collected. The checkout links open the existing OnePro EULA and privacy policy; confirm the applicable documents before enabling real subscriptions.

The order drawer does not show placeholder payment references, invoices, or refund records. Keep the order number available for support. A production integration can show a copyable customer-facing payment reference when available, invoice actions only when supported for the order, and refund status, amount, and timing only for orders with a refund. A receipt and an invoice are separate, and showing a refund record does not imply self-service refunds.
