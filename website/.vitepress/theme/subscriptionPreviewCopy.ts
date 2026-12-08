import zh from '../../zh/subscription-pricing.json'

export const subscriptionPreviewEnabled = import.meta.env.DEV && import.meta.env.VITE_HFL_SUBSCRIPTION_PREVIEW === '1'

export const subscriptionPreviewCopy = {
  en: {
    signInToStart: 'Sign In to Get Started', chooseInProduct: 'After signing in, you can view and choose plans in the product.',
    nav: 'Pricing', title: 'Personal Edition plans', intro: 'Compare backup storage, public gateway capacity, and AI Token allowances for Personal Edition.',
    cycle: 'Billing cycle', monthly: 'Monthly', yearly: 'Yearly', discount: 'Save 1 Month’s Fees',
    perMonth: '/ month', billedYearly: '{price} billed yearly', billedMonthly: 'Billed monthly', noPayment: 'No payment required', save: 'Save {price} vs. 12 monthly payments',
    storage: 'backup storage capacity', tokens: 'AI Tokens per month', gateway: 'public gateway capacity',
    free: 'Free', plus: 'Plus', pro: 'Pro', max: 'Max', recommended: 'Recommended',
    enterprisePrompt: 'Need a private deployment for your organization?', enterpriseAction: 'Ask About Enterprise',
    start: 'Start with Free', choose: 'Choose {plan}', viewCurrentPlan: 'View Current Plan', note: 'Prices are in USD and include applicable taxes. AI Token quotas reset on the first of each month at 00:00 UTC, even on yearly plans. Unused tokens don’t roll over. Backup storage capacity applies to platform-managed repositories.',
  },
  zh,
  es: {
    signInToStart: 'Iniciar sesión para empezar', chooseInProduct: 'Después de iniciar sesión, podrás consultar y elegir un plan desde el producto.',
    nav: 'Precios', title: 'Planes de la edición personal', intro: 'Compara el almacenamiento de copias de seguridad, la capacidad de la puerta de enlace pública y la cuota de tokens de IA.',
    cycle: 'Ciclo de facturación', monthly: 'Mensual', yearly: 'Anual', discount: 'Ahorra 1 mes',
    perMonth: '/ mes', billedYearly: '{price} al año', billedMonthly: 'Facturación mensual', noPayment: 'Sin pago', save: 'Ahorra {price} frente a 12 pagos mensuales',
    storage: 'de capacidad de almacenamiento de copias', tokens: 'tokens de IA al mes', gateway: 'de capacidad de la puerta de enlace pública',
    free: 'Gratuito', plus: 'Plus', pro: 'Pro', max: 'Max', recommended: 'Recomendado',
    enterprisePrompt: '¿Tu organización necesita un despliegue privado?', enterpriseAction: 'Consultar opciones empresariales',
    start: 'Empezar gratis', choose: 'Elegir {plan}', viewCurrentPlan: 'Ver plan actual', note: 'Precios en USD con los impuestos aplicables incluidos. La cuota de tokens de IA se restablece el primer día de cada mes a las 00:00 UTC, también en los planes anuales. Los tokens no utilizados no se acumulan. El almacenamiento de copias se aplica a los repositorios gestionados por la plataforma.',
  },
} as const
