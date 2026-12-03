export const subscriptionPreviewEnabled = import.meta.env.DEV && import.meta.env.VITE_HFL_SUBSCRIPTION_PREVIEW === '1'

export const subscriptionPreviewCopy = {
  en: {
    signInToStart: 'Sign In to Get Started', chooseInProduct: 'After signing in, you can view and choose plans in the product.',
    nav: 'Pricing', title: 'Personal Edition plans', intro: 'Compare backup storage, public gateway capacity, and AI Token allowances for Personal Edition.',
    cycle: 'Billing cycle', monthly: 'Monthly', yearly: 'Yearly', discount: 'Save 1 Month’s Fees',
    perMonth: '/ month', billedYearly: '{price} billed yearly', billedMonthly: 'Billed monthly', noPayment: 'No payment required', save: 'Save {price} vs. 12 monthly payments',
    storage: 'backup storage capacity', tokens: 'AI Tokens', gateway: 'public gateway capacity',
    free: 'Free', plus: 'Plus', pro: 'Pro', max: 'Max', recommended: 'Recommended',
    enterprisePrompt: 'Need a private deployment for your organization?', enterpriseAction: 'Ask About Enterprise',
    start: 'Start with Free', choose: 'Choose {plan}', viewCurrentPlan: 'View Current Plan', note: 'Prices are in USD and include applicable taxes. AI Token usage is cumulative and does not reset on renewal. Backup storage capacity applies to platform-managed repositories.',
  },
  zh: {
    signInToStart: '登录后使用', chooseInProduct: '登录后，可在产品内查看和选择套餐。',
    nav: '套餐与定价', title: '个人版套餐', intro: '比较个人版各套餐的备份存储、公共网关容量和 AI Token 配额。',
    cycle: '计费周期', monthly: '月付', yearly: '年付', discount: '省 1 个月费用',
    perMonth: '/ 月', billedYearly: '每年支付 {price}', billedMonthly: '按月付款', noPayment: '无需付款', save: '比月付 12 个月省 {price}',
    storage: '备份存储容量', tokens: 'AI Token 配额', gateway: '公共网关容量',
    free: '免费版', plus: '进阶版', pro: '专业版', max: '旗舰版', recommended: '推荐',
    enterprisePrompt: '需要企业私有化部署？', enterpriseAction: '咨询企业方案',
    start: '开始使用免费版', choose: '选择{plan}', viewCurrentPlan: '查看当前套餐', note: '美元计价，含适用税费。AI Token 用量累计统计，续费不清零。备份存储容量用于平台托管的备份仓库。',
  },
  es: {
    signInToStart: 'Iniciar sesión para empezar', chooseInProduct: 'Después de iniciar sesión, podrás consultar y elegir un plan desde el producto.',
    nav: 'Precios', title: 'Planes de la edición personal', intro: 'Compara el almacenamiento de copias de seguridad, la capacidad de la puerta de enlace pública y la cuota de tokens de IA.',
    cycle: 'Ciclo de facturación', monthly: 'Mensual', yearly: 'Anual', discount: 'Ahorra 1 mes',
    perMonth: '/ mes', billedYearly: '{price} al año', billedMonthly: 'Facturación mensual', noPayment: 'Sin pago', save: 'Ahorra {price} frente a 12 pagos mensuales',
    storage: 'de capacidad de almacenamiento de copias', tokens: 'tokens de IA', gateway: 'de capacidad de la puerta de enlace pública',
    free: 'Gratuito', plus: 'Plus', pro: 'Pro', max: 'Max', recommended: 'Recomendado',
    enterprisePrompt: '¿Tu organización necesita un despliegue privado?', enterpriseAction: 'Consultar opciones empresariales',
    start: 'Empezar gratis', choose: 'Elegir {plan}', viewCurrentPlan: 'Ver plan actual', note: 'Precios en USD con los impuestos aplicables incluidos. El uso de tokens de IA se acumula y no se reinicia al renovar. El almacenamiento de copias se aplica a los repositorios gestionados por la plataforma.',
  },
} as const
