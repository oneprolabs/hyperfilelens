import type { DefaultTheme } from 'vitepress'
import { isPublishedDocRoute } from '../theme/languages'

const quickStart: DefaultTheme.SidebarItem[] = [
  {
    text: '快速开始',
    items: [
      { text: '安装社区版', link: '/zh/docs/getting-started/install' },
    ],
  },
  {
    text: '首次使用',
    items: [
      { text: '登录控制台', link: '/zh/docs/getting-started/sign-in' },
      { text: '配置外部访问（按需）', link: '/zh/docs/getting-started/configure-external-access' },
      { text: '添加备份源', link: '/zh/docs/getting-started/add-source' },
      { text: '配置备份源', link: '/zh/docs/getting-started/configure-source' },
      { text: '添加目标存储', link: '/zh/docs/getting-started/add-target' },
      { text: '创建并运行首次备份', link: '/zh/docs/getting-started/first-backup' },
      { text: '检查任务与快照', link: '/zh/docs/getting-started/verify-backup' },
      { text: '恢复测试文件', link: '/zh/docs/getting-started/first-restore' },
      { text: '配置 AI 模型', link: '/zh/docs/getting-started/configure-insights-model' },
      { text: '创建洞察会话', link: '/zh/docs/getting-started/first-insight' },
    ],
  },
]

const product: DefaultTheme.SidebarItem[] = [
  {
    text: '产品使用',
    items: [
      { text: '业务流程', link: '/zh/docs/product/' },
    ],
  },
  {
    text: '备份与恢复',
    items: [
      { text: '使用流程', link: '/zh/docs/backup-restore/' },
      { text: '管理备份源', link: '/zh/docs/backup-restore/sources' },
      { text: '管理目标存储', link: '/zh/docs/backup-restore/targets' },
      { text: '创建并运行备份', link: '/zh/docs/backup-restore/create-backup' },
      { text: '策略与保留', link: '/zh/docs/backup-restore/policies' },
      { text: '查看任务与快照', link: '/zh/docs/backup-restore/snapshots' },
      { text: '恢复文件和目录', link: '/zh/docs/backup-restore/restore' },
      { text: '源端主机损坏后恢复到新主机', link: '/zh/docs/backup-restore/recover-to-new-host' },
    ],
  },
  {
    text: '智能洞察',
    items: [
      { text: '使用流程', link: '/zh/docs/insights/' },
      { text: '准备快照', link: '/zh/docs/insights/prepare' },
      { text: '创建洞察会话', link: '/zh/docs/insights/copilot' },
      { text: '配置 AI 模型', link: '/zh/docs/insights/models' },
      { text: '使用 Private Data Gateway', link: '/zh/docs/insights/data-gateway' },
      { text: '会话与数据范围', link: '/zh/docs/insights/privacy' },
    ],
  },
]

const governance: DefaultTheme.SidebarItem[] = [
  {
    text: '组织管理',
    items: [
      { text: '概述', link: '/zh/docs/governance/' },
      { text: '组织', link: '/zh/docs/governance/organization' },
      { text: '成员', link: '/zh/docs/governance/members' },
      { text: '组', link: '/zh/docs/governance/groups' },
      { text: '角色与权限', link: '/zh/docs/governance/roles' },
      { text: '资源', link: '/zh/docs/governance/resources' },
      { text: '用量与配额', link: '/zh/docs/governance/usage' },
    ],
  },
]

const operations: DefaultTheme.SidebarItem[] = [
  {
    text: '部署运维',
    items: [
      { text: '部署指南', link: '/zh/docs/deployment/' },
    ],
  },
  {
    text: '部署社区版',
    items: [
      { text: '系统要求', link: '/zh/docs/deployment/requirements' },
      { text: '网络与端口', link: '/zh/docs/deployment/network' },
      { text: '安装后检查', link: '/zh/docs/deployment/post-install' },
    ],
  },
  {
    text: '组件部署',
    items: [
      { text: '部署 Agent', link: '/zh/docs/deployment/agent' },
      { text: '部署 Proxy', link: '/zh/docs/deployment/proxy' },
      { text: '部署 Private Data Gateway', link: '/zh/docs/deployment/data-gateway' },
    ],
  },
  {
    text: '运行维护',
    items: [
      { text: '仓库缓存配置', link: '/zh/docs/deployment/repository-cache' },
      { text: '任务、告警与审计', link: '/zh/docs/deployment/operations' },
      { text: '升级与恢复', link: '/zh/docs/deployment/lifecycle' },
      { text: '卸载社区版', link: '/zh/docs/deployment/uninstall' },
    ],
  },
  {
    text: '个人版运营',
    items: [
      { text: '托管存储概述', link: '/zh/docs/deployment/personal-edition/managed-storage/' },
      { text: '华为云 OBS 接入', link: '/zh/docs/deployment/personal-edition/managed-storage/huawei' },
      { text: '阿里云 OSS 接入', link: '/zh/docs/deployment/personal-edition/managed-storage/aliyun' },
      { text: 'AWS S3 接入', link: '/zh/docs/deployment/personal-edition/managed-storage/aws' },
      { text: 'RustFS 接入', link: '/zh/docs/deployment/personal-edition/managed-storage/rustfs' },
      { text: 'MinIO 接入', link: '/zh/docs/deployment/personal-edition/managed-storage/minio' },
    ].filter(item => isPublishedDocRoute(item.link)),
  },
]

const help: DefaultTheme.SidebarItem[] = [
  {
    text: '帮助中心',
    items: [],
  },
  {
    text: '产品参考',
    items: [
      { text: '核心概念', link: '/zh/docs/reference/' },
      { text: '支持范围', link: '/zh/docs/reference/support-matrix' },
      { text: '限制与安全建议', link: '/zh/docs/reference/limitations-security' },
    ],
  },
  {
    text: '常见问题',
    items: [
      { text: '备份范围与系统路径', link: '/zh/docs/faq/backup-scope' },
      { text: 'Windows 文件属性与权限', link: '/zh/docs/reference/windows-limitations' },
    ],
  },
  {
    text: '问题排查',
    items: [
      { text: '排查方法', link: '/zh/docs/troubleshooting/' },
      { text: '账户与登录', link: '/zh/docs/troubleshooting/account-sign-in' },
      { text: '安装与节点', link: '/zh/docs/troubleshooting/installation-nodes' },
      { text: '备份、存储与恢复', link: '/zh/docs/troubleshooting/protection' },
      { text: '智能洞察与 Data Gateway', link: '/zh/docs/troubleshooting/insights' },
    ],
  },
]

export const zhThemeConfig: DefaultTheme.Config = {
  logo: {
    light: '/brand/images/hyperfilelens-lockup-transparent-on-light.png',
    dark: '/brand/images/hyperfilelens-lockup-on-dark.png',
    alt: 'HyperFileLens',
  },
  logoLink: '/zh/',
  siteTitle: false,
  // Corresponding-page links and fallbacks are rendered by DocLanguageSwitcher.
  i18nRouting: false,
  nav: [
    {
      text: '快速开始',
      link: '/zh/docs/getting-started/install',
      activeMatch: '^/zh/docs/(?:$|getting-started/)',
    },
    {
      text: '产品使用',
      link: '/zh/docs/product/',
      activeMatch: '^/zh/docs/(product|backup-restore|insights)/',
    },
    {
      text: '组织管理',
      link: '/zh/docs/governance/',
      activeMatch: '^/zh/docs/governance/',
    },
    { text: '部署运维', link: '/zh/docs/deployment/' },
    {
      text: '帮助中心',
      link: '/zh/docs/help/',
      activeMatch: '^/zh/docs/(help|reference|faq|troubleshooting)/',
    },
  ],
  sidebar: {
    '/zh/docs/product/': product,
    '/zh/docs/backup-restore/': product,
    '/zh/docs/insights/': product,
    '/zh/docs/governance/': governance,
    '/zh/docs/deployment/': operations,
    '/zh/docs/help/': help,
    '/zh/docs/reference/': help,
    '/zh/docs/faq/': help,
    '/zh/docs/troubleshooting/': help,
    '/zh/docs/getting-started/': quickStart,
    '/zh/docs/': quickStart,
  },
  outline: { label: '本页内容', level: [2, 3] },
  docFooter: { prev: '上一页', next: '下一页' },
  returnToTopLabel: '返回顶部',
  sidebarMenuLabel: '目录',
  langMenuLabel: '切换语言',
  skipToContentLabel: '跳到正文',
  darkModeSwitchLabel: '外观',
  lightModeSwitchTitle: '切换为浅色模式',
  darkModeSwitchTitle: '切换为深色模式',
  lastUpdated: { text: '最后更新', formatOptions: { dateStyle: 'medium' } },
  socialLinks: [
    { icon: 'github', link: 'https://github.com/oneprolabs/hyperfilelens' },
  ],
  search: {
    provider: 'local',
    options: {
      detailedView: false,
      locales: {
        zh: {
          translations: {
            button: { buttonText: '搜索文档', buttonAriaLabel: '搜索文档' },
            modal: {
              displayDetails: '显示详细列表',
              backButtonTitle: '关闭搜索',
              noResultsText: '未找到相关内容',
              resetButtonTitle: '清除查询',
              footer: {
                selectText: '选择',
                selectKeyAriaLabel: '打开结果',
                navigateText: '切换',
                navigateUpKeyAriaLabel: '上一个结果',
                navigateDownKeyAriaLabel: '下一个结果',
                closeText: '关闭',
                closeKeyAriaLabel: '关闭搜索',
              },
            },
          },
        },
      },
    },
  },
}
