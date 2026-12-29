# HaulBot 改用 TMS 账号登录：产品方案（冻结版 v1.1，主人 2026-12-09 修正第 9 条）

冻结版 v1.1（主人 2026-12-09 修正第 9 条）。本文只描述产品行为，技术方案见 `docs/design/haulbot-tms-login-tech.md`。附录里的接口与现状信息分“实测”和“读代码”两类标注；所有样例里的 Token、账号和个人信息都已打码。

## 1. 背景与目标

现在打开 HaulBot 桌面端会直接进入 WebUI，不需要输入任何账号。用浏览器访问时，用的是 HaulBot 自己的一套本地账号（默认用户名 `astrbot`，密码在本机生成），它和公司的 TMS 账号没有任何关系。

TMS 已经提供了两个可用的接口：一个用账号密码换 Token，一个用 Token 查当前用户。两个接口都已经在生产基线上。本期目标：

1. 启动 HaulBot 后必须用 TMS 后台账号和密码登录，登录成功才能使用。
2. 登录后在首页显示当前 TMS 账号的信息。
3. HaulBot 和 TMS 开始打通：HaulBot 知道“现在是谁在用”，为后续让插件和工具以这个身份调用 TMS 打好基础。

约束：只改 HaulBot 自己的两个仓库（Core/WebUI 和桌面壳），不改 TMS。

## 2. 本期范围

做：

- 登录页改成 TMS 账号登录，输入 TMS 后台账号和密码。
- 桌面端不再自动免密进入，和浏览器访问一样先登录。
- 首页显示账号卡片，顶栏显示当前用户名，提供退出登录。
- 登录失败、账号停用、TMS 连不上、登录过期都有明确的中文提示。
- 只有一个安装包，固定连 TMS 生产环境，没有环境切换。
- 只有在 TMS 里分配了权限的账号才能登录。

不做：

- 不改 TMS：不新增接口、不加白名单、不改 TMS 的权限和角色。
- 不在 HaulBot 里注册、改密码或找回密码。这些都去 TMS 后台做，登录页只给提示。
- 同一台电脑只保留一份本机数据，归属一个 TMS 账号。切换账号的清理范围见 3.3。
- 第三方 OpenAPI 的 API Key 访问方式本期保持不变，它不走登录页。
- 插件和工具本期不使用登录 Token 调用 TMS。

## 3. 用户流程

### 3.1 启动与登录

1. 用户打开 HaulBot，桌面端或浏览器都先看到登录页。
2. 登录页有“TMS 账号”“密码”两个输入框和“登录”按钮。
3. 点击登录后：
   - 成功：进入首页。
   - 账号或密码错误：提示“TMS 账号或密码错误”。TMS 对账号不存在、密码错误、账号被 TMS 登录系统暂停这三种情况返回同一个错误，所以 HaulBot 也无法区分。
   - 账号在 TMS 后台被禁用：Token 能拿到，但查询用户信息时被拒绝。提示“该账号已在 TMS 停用，请联系管理员”。
   - TMS 暂时不可用或网络不通：提示“暂时无法连接 TMS，请检查网络后重试”。断网时不能登录，已经登录且在有效期内的用户继续可用。
   - 账号在 TMS 里没有任何权限（例如第一次登录、TMS 刚为它自动建的空权限用户）：提示“该 TMS 账号未开通 HaulBot 使用权限”。
4. 登录页不提供注册和找回密码，只显示一行提示“账号和密码与 TMS 后台相同，如需修改请在 TMS 后台操作”。

### 3.2 首页显示的账号信息

TMS 的“当前用户”接口只返回四个字段（实测）：用户 ID、用户类型、显示名称、权限码列表。它不返回邮箱、手机号、角色名称、公司、部门或租户。首页能显示的只有这些：

| 显示项 | 来源字段 | 说明 |
| --- | --- | --- |
| 姓名 | `username` | TMS 里的显示名称，例如“胡**”。没设置时 TMS 显示“OIDC用户” |
| 登录账号 | 登录时输入的账号 | TMS 不返回账号本身，由 HaulBot 记下用户输入的账号 |
| TMS 用户 ID | `userId` | 18 位字符串，默认折叠，供排查问题时复制 |
| 账号类型 | `userType` | 后台账号固定为 1，显示为“TMS 后台账号” |
| 权限 | `permissions` | 显示权限数量，展开后列出权限码（测试账号有 60 项）。能登录的账号至少有 1 项。角色名称 TMS 不返回，暂不显示 |
| 登录时间、到期时间 | HaulBot 记录 | 到期时间 = 登录时间 + 3 天 |

页面右上角头像菜单显示姓名，菜单里有“退出登录”。

### 3.3 退出与切换账号

退出登录后返回登录页，结束会话，保留数据归属。同一账号重新登录或重启应用均保留数据。按 TMS 返回的用户 ID 和服务环境确认身份，登录名或显示名变化不会清空数据。

另一个账号通过 TMS 验证并具备使用权限后，HaulBot 桌面端才会提示切换。取消时原账号的记录仍在。确认后清除本机受管数据和授权，包括应用内工作区、备份和日志，再让新账号登录。安装程序、外部文件和云端数据保留。

旧版本机记录无法可靠分配给员工。首次升级到使用账号归属的桌面版本时，启动即清理一次，不弹确认。范围和恢复方式见[使用说明](../zh/use/haulbot.md#local-data)。

## 4. 最终决定

主人 2026-12-09 确认以下 9 条。

- **Q1 记住登录**：登录成功后记住 3 天。3 天内重开应用不用再登录，到期后重新输入 TMS 账号密码。HaulBot 不保存 TMS 密码。
- **Q2 TMS Token 1 小时过期**：不影响 HaulBot 的使用。首页账号信息使用登录时的快照。本期不长期保存 TMS Token，以后需要调用 TMS 时再要求重新输入密码。
- **Q3 退出登录**：结束本机登录，清理登录凭据与会话快照，保留本机数据及其归属。
- **Q4 哪些账号能登录**：只有 TMS“当前用户”接口返回的权限列表不为空的账号才能登录。权限为空时提示“该 TMS 账号未开通 HaulBot 使用权限”。原因：任何 Logto 账号第一次登录都会在 TMS 自动建一条权限为空的后台用户，不能让这类账号直接进入 HaulBot。开通方式是在 TMS 后台给该账号分配角色，HaulBot 和 TMS 都不用改代码。
- **Q5 本地账号（`astrbot`）**：保留为默认关闭的应急入口。只有管理员按文档在本机打开开关后，登录页才出现本地账号登录入口。普通用户看不到。
- **Q6 断网或 TMS 不可用**：无法登录，等 TMS 恢复。已经登录且还在 3 天有效期内的用户继续可用。长时间故障走 Q5 的应急入口。
- **Q7 和 TMS 打通的程度**：本期只做登录和账号展示，HaulBot 记住当前是哪个 TMS 用户。插件和工具本期不拿 TMS Token。
- **Q8 多人共用一台电脑**（2026-12-29 修订）按 3.3 执行。确认切换后，原账号再登录也不会找回已经清除的本机数据。
- **Q9 连接哪个 TMS 环境**：只有一个安装包，固定连 TMS 生产环境（`https://tms.haulgonb.com/api`），没有环境切换，也没有测试包标记。

## 5. 风险与依赖

- TMS 两个接口都属于 TMS 现有契约。HaulBot 只依赖它们，不能要求 TMS 改动。其中“当前用户”接口挂在 `/internal/` 路径下，TMS 代码注释写的是“向受信任的内部调用方暴露”，目前对公网开放且只要求登录（实测）。如果 TMS 以后在网关收紧 `/internal/`，HaulBot 需要改用 `/admin/customer/user/me`，这个接口只返回 ID 和姓名，没有权限。建议主人知会 TMS 侧：HaulBot 成为该接口的新调用方。
- 第一次用某个账号登录时，TMS 会自动为它建后台用户记录（生产写入），权限为空，行为和第一次登录 TMS 网页一样。这类账号会被 HaulBot 拦下，需要 TMS 管理员先在 TMS 后台给它分配角色。
- 账号在 TMS 被禁用后，TMS 最多可能沿用 24 小时的用户状态缓存（读代码推断，取决于 TMS 禁用操作是否同时清缓存），所以停用在 HaulBot 里不一定立刻生效。
- TMS 换 Token 接口没有限流和失败锁定（读代码）。HaulBot 需要自己限制登录频率，避免被当作撞库入口。
- 生产地址还没实测（任务禁止用账号调用生产接口）。上线前需要主人用自己的账号在生产验证一次登录。

## 附录 A：TMS 接口说明

代码位置都是相对 `hg-tms-svc` 仓库根目录，基于 2026-12-09 的 `main`（两个接口分别由提交 `95c75391`、`d96e88d8` 引入，已在 `origin/main`）。

### A.1 账号密码换 Token

- 路径：`POST {TMS}/api/admin/auth/password-token`。服务内路径是 `/admin/auth/password-token`，`/api` 前缀由网关加（实测测试环境）。代码：`app/app-admin/src/main/java/com/linktrans/tms/app/admin/interfaces/auth/password/controller/AdminPasswordTokenController.java:19,38-41`。
- 鉴权：匿名可调。`app/app-admin/src/main/resources/application.yml:36-39` 把它配成匿名接口。没有验证码，也不需要客户端类型或租户头，只要 `Content-Type: application/json`（实测）。
- 入参：`{"account": string, 必填, 最长 256, "password": string, 必填, 最长 1024}`。代码：`.../password/request/AdminPasswordTokenRequest.java:16-25`。
- 成功返回：HTTP 200，**不带** `code/message/data` 包装（README.md:137-158，实测一致）：

  ```json
  { "accessToken": "eyJhbG***", "tokenType": "Bearer", "expiresIn": 3600 }
  ```

  代码：`.../password/response/AdminPasswordTokenResponse.java:14-24`。
- Token 性质（实测解码）：Logto 签发的 JWT，有效期 3600 秒；`iss` 为 `https://tms-login.<环境>.haulgonb.com/oidc`，`aud` 为 `https://tms.<环境>.haulgonb.com`；claims 包括 `sub`、`display_name`、`client_id`、`scope`（为空）、`jti`、`iat`、`exp`。和 TMS 网页登录拿到的是同一类 Token（README.md:137-139）。
- 刷新和吊销：没有 refresh token，不滑动续期，过期后重新提交账号密码（README.md:157-158）。TMS 没有吊销接口；Token 无状态，校验只看签名和有效期，外加后台用户状态（见 A.2）。
- 内部流程（读代码）：TMS 先用 M2M 凭据查 Logto 用户（账号需精确匹配且唯一，被暂停视同账密错误），再校验密码、创建 subject token，最后换出 Access Token。代码：`platform/platform-auth/src/main/java/com/linktrans/tms/platform/auth/service/AdminPasswordTokenService.java:75-82,112-175`。实测耗时约 0.5 秒。
- 错误：失败时 HTTP 状态仍是 200，响应体是 `CommonResult` 包装，业务码放在 `code`，错误标识放在 `data`。由 `framework/framework-web/src/main/java/com/linktrans/tms/framework/web/exception/GlobalExceptionHandler.java:23-29,42-55` 统一处理：

  | 情况 | 返回 | 来源 |
  | --- | --- | --- |
  | 账号不存在、密码错误、Logto 账号被暂停 | `{"code":401,"message":"账号或密码错误","data":"AUTH_CREDENTIALS_INVALID","traceId":"…"}` | 实测前两种；代码 `AdminPasswordTokenService.java:124-129,145-146,283-285` |
  | 字段为空或超长 | `{"code":422,"message":"password:must not be blank","data":null,…}` | 实测 |
  | TMS 未配置该功能 | `code 503`，`data:"AUTH_PASSWORD_TOKEN_UNAVAILABLE"` | 代码 `:251-260` |
  | Logto 不可用或超时（10 秒） | `code 502`，`data:"AUTH_LOGTO_UPSTREAM_FAILED"` | 代码 `:216-225,287-289`；超时见 `LogtoPasswordTokenProperties.java:36` |

- 限流和锁定：TMS 代码里没有针对该接口的限流或失败锁定（读代码，全仓只在客户报价匿名查询处有限流）。Logto 管理 API 校验密码时是否触发 Logto 自身的锁定策略没有核实。

### A.2 用 Token 查当前用户

- 路径：`GET {TMS}/api/internal/auth/current-user`，请求头 `Authorization: Bearer <accessToken>`。代码：`app/app-admin/src/main/java/com/linktrans/tms/app/admin/interfaces/auth/CurrentUserController.java:21,36-55`。hg-automation-data 已经在用同一路径（`src/auth/tms_client.py:52`）。
- 权限：只要求登录，不要求权限码。`app/app-admin/src/main/java/com/linktrans/tms/app/admin/security/AdminPermissionPolicy.java:59-79` 里没有 `/internal` 规则，所以权限要求为空。实测返回 200。
- 返回：标准 `CommonResult` 包装 `{code, message, data, traceId}`，成功时 `code=0`、`message="ok"`（`framework/framework-web/src/main/java/com/linktrans/tms/framework/web/api/CommonResult.java:3-7`）。打码样例（实测）：

  ```json
  {
    "code": 0,
    "message": "ok",
    "data": {
      "userId": "******************",
      "userType": 1,
      "username": "胡**",
      "permissions": ["admin-profile:read", "carrier-performance:view", "carrier-rate:disable", "…共 60 项"]
    },
    "traceId": "…"
  }
  ```

  字段定义见 `CurrentUserResponse.java:16-31`：`userId` 是 TMS 后台用户 ID，雪花 ID，用字符串表示避免精度丢失；`userType` 是用户类型，后台固定为 1，`application.yml:40-41` 只允许类型 1；`username` 是显示名称，取自 Token 的 `display_name/name/username/login_name/email`，都没有时为“OIDC用户”；`permissions` 是权限码集合，已排序。**没有账号、邮箱、角色名称、公司或租户字段。**
- 身份解析（读代码）：`platform/platform-auth/src/main/java/com/linktrans/tms/platform/auth/oidc/LogtoTokenAuthenticationFilter.java:47-75` 校验 JWT，`service/OidcAdminUserResolver.java:65-141` 按 `iss + sub` 找本地后台用户，找不到就自动建档（`:137-140,143-175`）；状态为禁用时拒绝（`:220-227`）。用户状态在 Redis 缓存 24 小时（`:27,190-198`）。
- 错误：Token 无效、过期、缺失或后台用户被禁用时都返回 HTTP 401，响应体为空，没有业务码（实测无效和缺失两种；代码 `LogtoTokenAuthenticationFilter.java:56-63,103-105`）。
- 其他可选接口：`GET /api/admin/customer/user/me` 只返回 `userId` 和 `username`（`app/app-admin/.../customer/AdminCustomerUserController.java:94-101`）；`/api/admin/auth/me/permissions` 只返回权限（`.../permission/controller/CurrentPermissionController.java:18`）。`current-user` 的信息最全。

### A.3 环境地址

| 环境 | 接口根地址 | 登录系统 | 依据 |
| --- | --- | --- | --- |
| 测试 | `https://tms.test.haulgonb.com/api` | `https://tms-login.test.haulgonb.com` | 实测；hg-tms-web `.env.test` |
| 生产 | `https://tms.haulgonb.com/api`（**推断**，未实测） | `https://tms-login.haulgonb.com` | hg-tms-web `.env.prod`：`VITE_API_RESOURCE='https://tms.haulgonb.com'`，`VITE_REQUEST_BASE_URL='/api'`，与测试环境同构 |

### A.4 跨域、证书和白名单

- 跨域：TMS 不给浏览器跨域请求返回 CORS 头。从 `http://localhost:6185` 发起的预检请求返回 401，没有 `Access-Control-*` 头（实测测试环境）。所以 WebUI 页面不能直接调用 TMS，必须由 HaulBot 后端代为调用，服务端之间调用不受 CORS 限制。
- 证书：测试域名的公网 HTTPS 证书用系统默认 CA 就能通过校验（实测）。生产证书没验证。
- 白名单：TMS 侧没有 IP 白名单或客户端白名单（读代码）。测试环境可以从办公网直接访问（实测）。生产能否从员工网络访问没验证；推断和 TMS 网页同样对公网开放。

## 附录 B：HaulBot 现状

代码位置相对各自仓库根目录，Core 以 `origin/master` `e542df905` 为准，Desktop 以 `origin/master` `63d5f16` 为准。

### B.1 Core 和 WebUI 的本地登录

- 账号存储：只有一个账号，保存在 `data/cmd_config.json` 的 `dashboard` 段：`username`（默认 `astrbot`）、`pbkdf2_password`（PBKDF2 哈希）、`jwt_secret`、TOTP 二次验证配置、登录限流配置（每秒 1 次，突发 3 次）。见 `astrbot/core/config/default.py:257-279`。旧版默认密码 `astrbot` 已改成首次启动随机生成强密码并打印在日志里（`astrbot/dashboard/services/auth_service.py:88-101`）。
- 登录：`POST /api/v1/auth/login`（`astrbot/dashboard/api/auth.py:385-391`），校验用户名、密码，开启了 TOTP 时再校验验证码；失败后固定延迟 3 秒（`auth_service.py:291-397`）。
- 会话：HS256 JWT，有效期 7 天，不续期（`auth_service.py:454-464`）。前端存在 `localStorage` 的 `token` 里（`dashboard/src/stores/auth.ts:27-28`），后端也写 Cookie；接口从 `Authorization: Bearer` 或 Cookie 读取（`auth.py:94-104`）。
- 鉴权范围：除登录、初始化、桌面会话之外，所有 `/api/v1` 接口都要求 JWT 或带权限范围的 API Key（`auth.py:107-195`）。登录限流在 `astrbot/dashboard/server.py:330,424-433`。
- 改密码和退出：`edit_account` 修改账号密码（`auth_service.py:399`）；`POST /api/v1/auth/logout` 清 Cookie（`auth.py:415-422`）。服务端不维护会话列表，所以无法吊销已签发的 JWT。
- 前端：登录页 `dashboard/src/views/authentication/auth/LoginPage.vue`（表单 `authForms/AuthLogin.vue`），路由守卫在 `dashboard/src/router/index.ts:31-52`（公开页面只有 `/auth/login` 和 `/auth/setup`，没有 token 就跳到登录页）。首页 `/` 是 `dashboard/src/views/WelcomePage.vue`（`dashboard/src/router/MainRoutes.ts:28-29`）。

### B.2 桌面端启动与自动登录

- 后端启动：桌面壳拉起 Python 后端，监听 `127.0.0.1:6185`（`src-tauri/src/backend/launch.rs:40-41`），注入环境变量 `ASTRBOT_DESKTOP_MANAGED=1`，以及每次启动随机生成、不落盘的 256 位 `ASTRBOT_DESKTOP_SESSION_SECRET`（`launch.rs:153-156`，`src-tauri/src/desktop_auth.rs:3-20`）。
- 免密登录：桌面壳在 WebUI 里注入 bridge 脚本，由它带上会话密钥调用 `POST /api/v1/auth/desktop-session`（只接受本机回环地址），直接拿到本地账号的 7 天 JWT 并写进 `localStorage`（Core `auth.py:394-403`、`auth_service.py:149-172`；Desktop `src-tauri/src/backend/http.rs:334`、`src-tauri/src/bridge/commands.rs:92-110`、`src-tauri/src/bridge_bootstrap.js:513-568`）。
- 触发时机：页面加载时、token 被删除或清空时（也就是点了“退出登录”之后）、以及每 6 小时，都会重新免密登录（`bridge_bootstrap.js:468,1083-1098,1268-1269`）。桌面模式下初始化检查直接返回“无需设置”（`auth_service.py:129-136`）。
- 结论：桌面用户现在既看不到登录页，也退不出登录。要做到“启动必须输入 TMS 账号密码”，**桌面壳的免密会话必须一起改掉**，这属于 HaulBot-desktop 仓库。

### B.3 “只改 HaulBot、不动 TMS”是否可行

可行。需要同时改 HaulBot 的 Core/WebUI 和 Desktop 两个仓库，TMS 不用动：

1. TMS 两个接口都已经在生产基线上，换 Token 接口匿名可调，查当前用户只要求登录，没有白名单、客户端类型或租户头要求。
2. 拦路点和对策：
   - 跨域：浏览器不能直连 TMS，改由 HaulBot 后端调用。
   - 桌面免密会话：需要在 Desktop 仓库关闭或改造。
   - `/internal/` 路径的语义风险，以及首次登录会在 TMS 自动建档，见第 5 节。
   - 生产地址、生产证书和员工网络能否访问都没实测，需要主人上线前用自己的账号验证一次。
3. 已知限制：Token 只有 1 小时、没有刷新也不能吊销；当前用户信息里没有账号、角色名、公司字段。这些直接决定了 Q1、Q2、Q3、Q7 的最终决定。
