import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitepress'
import { zhThemeConfig } from './navigation/zh'
import { isPublishedDocRoute, unpublishedManagedStorageSources } from './theme/languages'

const enQuickStart = [
  {
    text: 'Quick start',
    items: [
      { text: 'Install HyperFileLens Community', link: '/docs/getting-started/install' },
    ],
  },
  {
    text: 'First use',
    items: [
      { text: 'Sign in to the console', link: '/docs/getting-started/sign-in' },
      { text: 'Configure external access (when needed)', link: '/docs/getting-started/configure-external-access' },
      { text: 'Add a backup source', link: '/docs/getting-started/add-source' },
      { text: 'Configure the backup source', link: '/docs/getting-started/configure-source' },
      { text: 'Add target storage', link: '/docs/getting-started/add-target' },
      { text: 'Create and run the first backup', link: '/docs/getting-started/first-backup' },
      { text: 'Check tasks and snapshots', link: '/docs/getting-started/verify-backup' },
      { text: 'Restore a test file', link: '/docs/getting-started/first-restore' },
      { text: 'Configure AI models', link: '/docs/getting-started/configure-insights-model' },
      { text: 'Create an Insights session', link: '/docs/getting-started/first-insight' },
    ],
  },
]

const enProduct = [
  {
    text: 'Product guide',
    items: [
      { text: 'Product workflow', link: '/docs/product/' },
    ],
  },
  {
    text: 'Backup and restore',
    items: [
      { text: 'Workflow', link: '/docs/backup-restore/' },
      { text: 'Manage backup sources', link: '/docs/backup-restore/sources' },
      { text: 'Manage target storage', link: '/docs/backup-restore/targets' },
      { text: 'Create and run backups', link: '/docs/backup-restore/create-backup' },
      { text: 'Policies and retention', link: '/docs/backup-restore/policies' },
      { text: 'View tasks and snapshots', link: '/docs/backup-restore/snapshots' },
      { text: 'Restore files and directories', link: '/docs/backup-restore/restore' },
      { text: 'Recover data to a new host after source host failure', link: '/docs/backup-restore/recover-to-new-host' },
    ],
  },
  {
    text: 'Insights',
    items: [
      { text: 'Workflow', link: '/docs/insights/' },
      { text: 'Prepare a snapshot', link: '/docs/insights/prepare' },
      { text: 'Create an Insights session', link: '/docs/insights/copilot' },
      { text: 'Configure AI models', link: '/docs/insights/models' },
      { text: 'Use a Private Data Gateway', link: '/docs/insights/data-gateway' },
      { text: 'Session and data scope', link: '/docs/insights/privacy' },
    ],
  },
]

const enGovernance = [
  {
    text: 'Organization Management',
    items: [
      { text: 'Overview', link: '/docs/governance/' },
      { text: 'Organization', link: '/docs/governance/organization' },
      { text: 'Members', link: '/docs/governance/members' },
      { text: 'Groups', link: '/docs/governance/groups' },
      { text: 'Roles and permissions', link: '/docs/governance/roles' },
      { text: 'Resources', link: '/docs/governance/resources' },
      { text: 'Usage and quotas', link: '/docs/governance/usage' },
    ],
  },
]

const enOperations = [
  {
    text: 'Deployment and operations',
    items: [
      { text: 'Deployment guide', link: '/docs/deployment/' },
    ],
  },
  {
    text: 'Deploy HyperFileLens Community',
    items: [
      { text: 'System requirements', link: '/docs/deployment/requirements' },
      { text: 'Network and ports', link: '/docs/deployment/network' },
      { text: 'Post-installation checks', link: '/docs/deployment/post-install' },
    ],
  },
  {
    text: 'Component deployment',
    items: [
      { text: 'Deploy an Agent', link: '/docs/deployment/agent' },
      { text: 'Deploy a Proxy', link: '/docs/deployment/proxy' },
      { text: 'Deploy a Private Data Gateway', link: '/docs/deployment/data-gateway' },
    ],
  },
  {
    text: 'Operations',
    items: [
      { text: 'Repository cache settings', link: '/docs/deployment/repository-cache' },
      { text: 'Jobs, alerts, and audit logs', link: '/docs/deployment/operations' },
      { text: 'Upgrade and recovery', link: '/docs/deployment/lifecycle' },
      { text: 'Uninstall Community', link: '/docs/deployment/uninstall' },
    ],
  },
  {
    text: 'Personal Edition Operations',
    items: [
      { text: 'Managed Storage Overview', link: '/docs/deployment/personal-edition/managed-storage/' },
      { text: 'Connect Huawei Cloud OBS', link: '/docs/deployment/personal-edition/managed-storage/huawei' },
      { text: 'Connect Alibaba Cloud OSS', link: '/docs/deployment/personal-edition/managed-storage/aliyun' },
      { text: 'Connect AWS S3', link: '/docs/deployment/personal-edition/managed-storage/aws' },
      { text: 'Connect RustFS', link: '/docs/deployment/personal-edition/managed-storage/rustfs' },
      { text: 'Connect MinIO', link: '/docs/deployment/personal-edition/managed-storage/minio' },
    ].filter(item => isPublishedDocRoute(item.link)),
  },
]

const enHelp = [
  {
    text: 'Help center',
    items: [],
  },
  {
    text: 'Product reference',
    items: [
      { text: 'Core concepts', link: '/docs/reference/' },
      { text: 'Supported configurations', link: '/docs/reference/support-matrix' },
      { text: 'Security and limits', link: '/docs/reference/limitations-security' },
    ],
  },
  {
    text: 'FAQ',
    items: [
      { text: 'Backup scope and system paths', link: '/docs/faq/backup-scope' },
      { text: 'Windows attributes and permissions', link: '/docs/reference/windows-limitations' },
    ],
  },
  {
    text: 'Troubleshooting',
    items: [
      { text: 'Troubleshooting guide', link: '/docs/troubleshooting/' },
      { text: 'Accounts and sign-in', link: '/docs/troubleshooting/account-sign-in' },
      { text: 'Installation and nodes', link: '/docs/troubleshooting/installation-nodes' },
      { text: 'Backup, storage, and restore', link: '/docs/troubleshooting/protection' },
      { text: 'Insights and Data Gateway', link: '/docs/troubleshooting/insights' },
    ],
  },
]

const modelDirectory = new URL('../../src/frontend/src/personal-billing/', import.meta.url)
const showSubscriptionPreview = process.env.VITE_HFL_SUBSCRIPTION_PREVIEW === '1'

export default defineConfig({
  vite: {
    resolve: {
      alias: {
        '@hfl/subscription-preview-model': fileURLToPath(showSubscriptionPreview
          ? new URL('model.ts', modelDirectory)
          : new URL('./theme/personalPlanCatalog.ts', import.meta.url)),
      },
    },
    server: {
      fs: { allow: [
        fileURLToPath(new URL('../', import.meta.url)),
        fileURLToPath(showSubscriptionPreview ? modelDirectory : new URL('../../tools/billing/personal-catalog.json', import.meta.url)),
      ] },
    },
  },
  lang: 'en-US',
  title: 'HyperFileLens',
  description: 'Open source backup with agentic AI insight — protect your files without touching production, then ask deep questions, no pre-built index required.',
  cleanUrls: true,
  srcExclude: unpublishedManagedStorageSources,
  sitemap: { hostname: 'https://hyperfilelens.com' },
  rewrites: (id) => id.startsWith('en/') ? id.slice(3) : id,
  head: [
    ['link', { rel: 'icon', type: 'image/svg+xml', href: '/brand/icons/favicon-on-light.svg', media: '(prefers-color-scheme: light)' }],
    ['link', { rel: 'icon', type: 'image/svg+xml', href: '/brand/icons/favicon-on-dark.svg', media: '(prefers-color-scheme: dark)' }],
    ['meta', { name: 'theme-color', content: '#07111f' }],
    ['meta', { name: 'viewport', content: 'width=device-width, initial-scale=1' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:title', content: 'HyperFileLens — Your backups know more than you think.' }],
    ['meta', { property: 'og:description', content: 'Open source backup with agentic AI insight — protect your files without touching production, then ask deep questions, no pre-built index required.' }],
    ['meta', { name: 'twitter:card', content: 'summary' }],
    ['script', { src: '/website-runtime-config.js' }],
  ],
  themeConfig: {
    logo: {
      light: '/brand/images/hyperfilelens-lockup-transparent-on-light.png',
      dark: '/brand/images/hyperfilelens-lockup-on-dark.png',
      alt: 'HyperFileLens',
    },
    siteTitle: false,
    // DocLanguageSwitcher owns page-aware links and missing-translation fallbacks.
    // Keep the hidden default menus from publishing nonexistent translated paths.
    i18nRouting: false,
    nav: [
      {
        text: 'Quick start',
        link: '/docs/getting-started/install',
        activeMatch: '^/docs/(?:$|getting-started/)',
      },
      {
        text: 'Product guide',
        link: '/docs/product/',
        activeMatch: '^/docs/(product|backup-restore|insights)/',
      },
      {
        text: 'Organization Management',
        link: '/docs/governance/',
        activeMatch: '^/docs/governance/',
      },
      { text: 'Deployment and operations', link: '/docs/deployment/' },
      {
        text: 'Help center',
        link: '/docs/help/',
        activeMatch: '^/docs/(help|reference|faq|troubleshooting)/',
      },
    ],
    sidebar: {
      '/docs/product/': enProduct,
      '/docs/backup-restore/': enProduct,
      '/docs/insights/': enProduct,
      '/docs/governance/': enGovernance,
      '/docs/deployment/': enOperations,
      '/docs/help/': enHelp,
      '/docs/reference/': enHelp,
      '/docs/faq/': enHelp,
      '/docs/troubleshooting/': enHelp,
      '/docs/': enQuickStart,
      '/docs/getting-started/': enQuickStart,
    },
    socialLinks: [
      { icon: 'github', link: 'https://github.com/oneprolabs/hyperfilelens' },
    ],
    search: {
      provider: 'local',
      options: {
        locales: {
          zh: {
            translations: {
              button: { buttonText: '搜索文档', buttonAriaLabel: '搜索文档' },
              modal: {
                noResultsText: '未找到相关内容',
                resetButtonTitle: '清除查询',
                footer: { selectText: '选择', navigateText: '切换', closeText: '关闭' },
              },
            },
          },
        },
      },
    },
  },
  locales: {
    root: {
      label: 'English',
      lang: 'en-US',
      link: '/',
      title: 'HyperFileLens',
      description: 'Open source backup with agentic AI insight — protect your files without touching production, then ask deep questions, no pre-built index required.',
      head: [
        ['meta', { property: 'og:title', content: 'HyperFileLens — Your backups know more than you think.' }],
        ['meta', { property: 'og:description', content: 'Open source backup with agentic AI insight — protect your files without touching production, then ask deep questions, no pre-built index required.' }],
      ],
    },
    zh: {
      label: '简体中文',
      lang: 'zh-Hans',
      link: '/zh/',
      title: 'HyperFileLens',
      description: '开源备份工具，内置 Agentic AI 洞察能力——在不影响生产环境的前提下保护你的文件，再对备份直接提问，无需预建索引。',
      themeConfig: zhThemeConfig,
      head: [
        ['meta', { property: 'og:title', content: 'HyperFileLens — 你的备份，藏着意想不到的答案。' }],
        ['meta', { property: 'og:description', content: '开源备份工具，内置 Agentic AI 洞察能力——在不影响生产环境的前提下保护你的文件，再对备份直接提问，无需预建索引。' }],
      ],
    },
    // Spanish covers the landing page and the blog only; documentation links
    // deliberately fall back to the English guides until /es/docs exists.
    es: {
      label: 'Español',
      lang: 'es-ES',
      link: '/es/',
      title: 'HyperFileLens',
      description: 'Backup de código abierto con insights de IA agéntica: protege tus archivos sin tocar producción y después hazles preguntas profundas, sin necesidad de un índice previo.',
      head: [
        ['meta', { property: 'og:title', content: 'HyperFileLens — Tus copias de seguridad saben más de lo que imaginas.' }],
        ['meta', { property: 'og:description', content: 'Backup de código abierto con insights de IA agéntica: protege tus archivos sin tocar producción y después hazles preguntas profundas, sin necesidad de un índice previo.' }],
      ],
    },
  },
})
