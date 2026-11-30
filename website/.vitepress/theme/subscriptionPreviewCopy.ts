export const subscriptionPreviewEnabled = import.meta.env.DEV && import.meta.env.VITE_HFL_SUBSCRIPTION_PREVIEW === '1'

export const subscriptionPreviewCopy = {
  en: {
    openDemo: 'Open Subscription Demo',
    demoSession: 'Preview sign-in state', guest: 'Signed out', signedInFree: 'Signed in · Free', signedInPaid: 'Signed in · Plus Monthly',
    nav: 'Pricing', title: 'Personal Edition plans', intro: 'Compare backup storage and AI Token allowances for Personal Edition.',
    cycle: 'Billing cycle', monthly: 'Monthly', yearly: 'Yearly', discount: 'Save 1 Month’s Fees',
    perMonth: '/ month', billedYearly: '{price} billed yearly', billedMonthly: 'Billed monthly', noPayment: 'No payment required', save: 'Save {price} vs. 12 monthly payments',
    storage: 'backup storage capacity', tokens: 'AI Tokens per month', gateway: 'public gateway quota',
    hosts: 'host limit', download: 'download allowance',
    free: 'Free', plus: 'Plus', pro: 'Pro', max: 'Max', recommended: 'Recommended',
    start: 'Start with Free', choose: 'Choose {plan}', viewCurrentPlan: 'View Current Plan', note: 'Prices are in USD and include applicable taxes. AI Token allowances reset monthly and do not roll over. Backup storage capacity applies to platform-managed repositories and does not reset monthly.',
  },
  zh: {
    openDemo: '打开订阅演示',
    demoSession: '登录状态演示', guest: '未登录', signedInFree: '已登录 · 免费版', signedInPaid: '已登录 · 进阶版月付',
    nav: '套餐与定价', title: '个人版套餐', intro: '比较个人版各套餐的备份存储容量和 AI Token 配额。',
    cycle: '计费周期', monthly: '月付', yearly: '年付', discount: '省 1 个月费用',
    perMonth: '/ 月', billedYearly: '每年支付 {price}', billedMonthly: '按月付款', noPayment: '无需付款', save: '比月付 12 个月省 {price}',
    storage: '备份存储容量', tokens: '每月 AI Token 配额', gateway: '公共网关容量',
    hosts: '台主机上限', download: '下载流量额度',
    free: '免费版', plus: '进阶版', pro: '专业版', max: '旗舰版', recommended: '推荐',
    start: '开始使用免费版', choose: '选择{plan}', viewCurrentPlan: '查看当前套餐', note: '美元计价，含适用税费。AI Token 配额每月重置，未用完不结转。备份存储容量用于平台托管的备份仓库，不按月重置。',
  },
  es: {
    openDemo: 'Abrir la demo de suscripción',
    demoSession: 'Estado de inicio de sesión', guest: 'Sin iniciar sesión', signedInFree: 'Sesión iniciada · Gratuito', signedInPaid: 'Sesión iniciada · Plus mensual',
    nav: 'Precios', title: 'Planes de la edición personal', intro: 'Compara el almacenamiento de copias y las cuotas de tokens de IA.',
    cycle: 'Ciclo de facturación', monthly: 'Mensual', yearly: 'Anual', discount: 'Ahorra 1 mes',
    perMonth: '/ mes', billedYearly: '{price} al año', billedMonthly: 'Facturación mensual', noPayment: 'Sin pago', save: 'Ahorra {price} frente a 12 pagos mensuales',
    storage: 'de capacidad de almacenamiento de copias', tokens: 'tokens de IA al mes', gateway: 'de cuota de la puerta de enlace pública',
    hosts: 'como límite de equipos', download: 'de cuota de descarga',
    free: 'Gratuito', plus: 'Plus', pro: 'Pro', max: 'Max', recommended: 'Recomendado',
    start: 'Empezar gratis', choose: 'Elegir {plan}', viewCurrentPlan: 'Ver plan actual', note: 'Precios en USD con los impuestos aplicables incluidos. La cuota de IA se restablece cada mes y no se acumula. La capacidad de almacenamiento de copias se aplica a los repositorios gestionados por la plataforma y no se restablece cada mes.',
  },
} as const
