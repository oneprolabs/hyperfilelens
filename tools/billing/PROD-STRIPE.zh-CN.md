# SaaS 个人版 Stripe PROD 上线手册

适用于 `app.hyperfilelens.com`，不适用于本地社区版或企业组织订阅。`192.168.10.244:11443` 用于沙箱验收，不使用 Live 密钥。本文是内部运维手册，不把生产配置、账户或测试凭据发布到官网。

## 1. 何时可以开放收款

**目录发布成功不等于可以开放收款。** 使用包含 Live 支持的 EE 镜像：预约切换年付、取消预约、开关自动续费和自助换卡在 Live 由 `PROD_PERSONAL_BILLING_LIVE_RENEWAL` 控制。`PROD_PERSONAL_BILLING_NEW_PURCHASES` 默认关闭，即使同一版本部署到 TEST 和 PROD，也不影响 TEST 现有的沙箱付款。先部署 OSS 和 EE 配套版本，保持 PROD 新购关闭；当前不需要填写公司 Stripe 账号或更换 244 的任何密钥。

另外，当前三个消费者（官网、控制台、EE 后端）仍各自维护金额，后端也依赖当前四个 Price ID 来识别订阅。只有在历史价格可识别、待支付订单绑定下单时的价格、预约仍引用已确认价格、官网与控制台金额一致，且通过下文回归之后，才允许把**不同金额**的新 Price 切为可售价格。当前 CLI 可以在 Stripe 预建新价，不能让现有应用直接接受新价。

若 PROD 已使用沙箱，先导出订单、用户权益、尚未完成的支付和预约、Stripe 客户与订阅引用的盘点报告。现有数据模型每个账单账户只维护一套 Stripe 引用；不能直接换密钥，也不能复制沙箱客户、订阅或支付方式到 Live。先审批隔离和用户权益处理方案，覆盖需重购或保留权益的用户，再执行受控切换。未处理这一步时停止上线。

## 2. 用清单批量准备套餐

文件：`personal-catalog.json`。首发为 Plus 月付 $5.81 / 年付 $63.91、Pro 月付 $24.99 / 年付 $274.89，金额字段单位为美元分，定价含税。`revision` 是每个套餐、每个周期独立的价格版本号。CLI 用确定性的产品 ID 和 Price `lookup_key` 匹配对象，**不会自动接管**之前手工创建的 Stripe 对象。若账户已有正式目录，先核对正在使用的对象与发布边界，不要为相同在售方案直接创建第二套目录。

在受控运维终端，由密钥管理系统把目录操作密钥注入 `HFL_STRIPE_CATALOG_KEY`；仅预览时用只读密钥，执行时用限定目录权限的密钥。它与 APP 的运行密钥、Webhook 签名密钥分开。不要把密钥放进清单、命令参数、控制台截图或日志。所有命令从仓库根目录执行。首次演练用 `--mode test` 和沙箱账户；批准 Live 操作时才改用 `--mode live` 与预先确认的 Live 账户 ID。

```bash
catalog=(python3 tools/billing/stripe_catalog.py)
target=(--manifest tools/billing/personal-catalog.json --mode live --account "$EXPECTED_STRIPE_ACCOUNT")
"${catalog[@]}" plan "${target[@]}" > stripe-plan.json
```

审核 `account`、`livemode`、`actions`、变更前值、价格绑定、四个金额和计费周期。由审批人把已审核输出的 `approval_sha256` 交给发布执行人作为 `APPROVED_STRIPE_PLAN`，不要在脚本里把新生成的哈希直接接到 `apply`：

```bash
"${catalog[@]}" apply "${target[@]}" --approve "$APPROVED_STRIPE_PLAN" --allow-live-write
"${catalog[@]}" verify "${target[@]}" > stripe-verified.json
jq -r '.price_bindings | to_entries[] | "\(.key)=\(.value)"' stripe-verified.json
```

最后一条将四个非密钥 Price 绑定导出为环境配置片段。把它们**作为一个版本**纳入已批准的运行配置更新，保留旧绑定及其业务含义；不要逐项复制，也不要用命令输出覆盖机器的整个 `.env`。先在单一发布窗口准备配置、验证待切流版本，再开放访问。CLI 不连接部署主机、不更新官网、不更改 Portal，也不会打开支付开关。

同一 Stripe 账户的目录写入串行执行，不同时在 Dashboard 修改同一目录。命令失败时，不要盲目连点重试：重新 `plan` 看哪些动作已生效，审查剩余差异后再 `apply`。发布记录保留清单版本、账户、审批哈希、Price ID 和核验输出，不留密钥。应用日常升级不得自动运行 `apply`。

## 3. 日常上架、改价与下架

| 操作 | 操作顺序及影响 |
| --- | --- |
| 首次上架 | `plan → apply → verify` 批量准备两种商品、四个价格；通过上线门槛后再把绑定启用。新建 Plus/Pro 以外的档位仍需应用支持，包括权益、展示、订单校验和升级规则。 |
| 修改名称、描述 | 修改清单中的 `name`、`description` 后发布，不创建新 Price。CLI 改的是 Stripe 商品文案；官网和应用文案目前仍随各自的应用版本发布。 |
| 调整金额 | 增加对应周期的 `revision` 并修改 `amount`。只创建新 Price，不迁移已有订阅或预约，不自动归档旧 Price。完成历史价格兼容后，先更新官网、控制台、后端及 Portal 对应配置，再开卖新价。默认老用户不改价。 |
| 停止新购 | 先在 HFL 后端阻止对应新购、升级及新预约，再移除官网、控制台、Portal 购买入口；核对正在进行的 Checkout 和已有预约。当前版本没有按套餐停售的统一运行开关；不要把仍被应用使用的 Price 直接归档。 |
| 归档已经退役的旧 Price | 独立变更，把已核对的旧 `price_…` 加进 `archive_prices`，执行 `plan → apply --allow-archive → verify`。不能归档清单当前选中的价格或工具未管理的价格。归档前确认应用及 Portal 不再引用它发起新操作，存量续费、预约和回调仍可识别。Live 仍需 `--allow-live-write`。 |
| 删除、迁移、退款 | 不属于目录发布。CLI 不硬删除 Product、Price、客户或订单；误建商品默认保留并归档，确需删除未使用对象时按 Stripe 的对象限制另走审批。存量迁价、退订、退款不能跟随目录发布自动执行。 |

## 4. 配置 Live 与预检

1. 核对 Live 账户归属、结算、支付方式、税务登记及 Stripe Tax。Checkout 目前启用了自动税和账单地址采集，四个 Price 要满足 USD、含税、按月或按年自动续订，最终显示和发票金额一起核对。
2. 准备专用 Live Customer Portal 并记录其 `bpc_…`。按自助流程核对立即升级的目标 Price、升级确认、差额、取消生效时间和允许的动作。不要因 Portal 配置处于 active 就视为验证通过，也不要开放应用未支持的任意换档。
3. 在 Live Stripe 登记持续可用的 HTTPS Webhook：`/api/v1/subscription/personal/stripe-webhook/`，入口使用 `app.hyperfilelens.com`。按待部署 EE 构建实际支持的事件及 API 版本配对（当前 Stripe API 请求使用 `2024-06-20`）。目前监听 `checkout.session.completed`、`checkout.session.expired`、`invoice.paid`、`invoice.payment_failed`、`customer.subscription.updated`、`customer.subscription.deleted`、`subscription_schedule.updated`、`subscription_schedule.released`、`subscription_schedule.canceled`。保存该端点自己的 Live 签名密钥，不复用 244 或 Stripe CLI 转发密钥，不沿用 244 的临时转发。
4. 沙箱遗留数据处置审批完成后，再一次性配置 GitHub Actions 的 PROD 配置组。Secrets：`PROD_STRIPE_SECRET_KEY`、`PROD_STRIPE_WEBHOOK_SECRET`。Variables：`PROD_STRIPE_ACCOUNT_ID`、`PROD_STRIPE_PORTAL_CONFIGURATION`、四个 `PROD_STRIPE_PRICE_*`（把 CLI 导出的 `HFL_STRIPE_PRICE_*` 前缀换成 `PROD_`）。全部留空时保持已安装配置，部分填写、沙箱密钥或重复 Price ID 会拒绝部署；不要把密钥填进 Variables。核对 `PROD_PERSONAL_BILLING_ORIGIN=https://app.hyperfilelens.com`，设 `PROD_PERSONAL_BILLING_ENABLED=1`，检查安装端没有在 `ORDER_ONLY` 模式。验收前保持 `PROD_PERSONAL_BILLING_NEW_PURCHASES=0`。
5. 手动运行 SaaS 发布工作流，选择配套 OSS/EE 版本标签，设置 `upgrade_test=false`、`upgrade_prod=true`。在安装目录选择待验收的 Compose 服务（`api-blue` 或 `api-green`），从 Django 应用目录执行 `python manage.py check_personal_billing --live`。该只读预检核对 Stripe 账户、目录及 Portal 基本状态，不代替真实订单、权益、Portal 策略或 Webhook 验证。
6. 验收计划要求全部首发能力时，确认 `PROD_PERSONAL_BILLING_SCHEDULE_YEARLY=1`、`PROD_PERSONAL_BILLING_LIVE_RENEWAL=1`。正式开放新购另行审批，审批后设 `PROD_PERSONAL_BILLING_NEW_PURCHASES=1` 并仅重发 PROD 配置。在 Live 上新建支付的任何演练均需要同等审批；新购关闭时不能通过公网站点做 Live 新购。

## 5. 放量验收

在 244 用**同一待上线构建**完成下列场景。逐项保存 Stripe 对象、站内订单、权益、回调结果的脱敏证据；不能用 Stripe 标准测试卡在 Live 验证。Live 开放前核对配置和环境隔离，真实收费验证另行审批，使用受控个人账号、小范围验证并完成对账。

| 场景 | 验收结果 |
| --- | --- |
| 首单及返回 | 月/年付价格正确；支付成功后订单、发票和权益一致；放弃、过期和重试不会产生新权益或重复订单。 |
| 立即升级 | 验证 Plus 月付升 Pro 月付；显示正确差额，收款前不提前授予权益；失败保留原套餐。 |
| 预约和取消 | 验证有资格的用户预约年付、边界生效、取消后保持原周期；确认旧价格预约不会因新价发布而重写。 |
| 自动续费 | 验证打开、关闭、关闭时存在预约三种情况；关闭不提前撤销当前周期已付权益。 |
| 自助换卡 | 分别验证无预约、有预约时更新续费卡，且当前订阅与未来阶段扣款卡符合预期；取消页面不改卡。 |
| 续费与补缴 | 成功续费更新权益；扣款失败、补缴、超期处理符合产品策略；核对订单和发票。 |
| Webhook 和隔离 | 验证合法签名、错误签名、重复、延迟、乱序、重试；同一笔账不重复入账，旧事件不覆盖新状态，沙箱对象不流入 Live。 |
| 调价与停售 | 新购使用新价；存量旧价可续费、可识别、可处理预约；已退役的价格不能发起新购买；组织空间不出现个人订阅动作。 |

## 6. 运维与回退

- 发布后持续监控 Webhook 非 2xx、待激活订单、支付成功但未开通、对账差异和扣款失败。核对 Stripe 侧发票、订阅、事件与站内订单、权益，发现差异先查状态再重放指定事件，不直接在数据库加权益或补订单。
- 退款、拒付/争议另走审批及对账流程。当前事件列表不含退款/争议事件，不得假定 Stripe Dashboard 的退款会自动回收 HFL 权益；必须确认处理约定并记录处置。
- 异常时设 `PROD_PERSONAL_BILLING_NEW_PURCHASES=0`，仅重发 PROD，阻止站内新建订单、发起 Checkout、升级和新预约。保留已有订单、Webhook、续费和对账能力。已经打开的 Stripe Checkout 或 Portal 不会因此被撤销，需要时单独处理；`HFL_PERSONAL_BILLING_ENABLED` 也影响 Webhook，不能把关闭它当成常规止损开关。不要切回沙箱密钥处理 Live 订单，也不要通过应用回滚假定 Stripe 上已执行的操作会撤销。

Stripe 官方核对资料：Products and prices / Manage prices、Billing customer portal、Webhooks、API keys、Going live checklist。上线前按目标账户实际配置重新验证。
