# HaulBot 改用 TMS 账号登录：技术方案

依据：产品方案冻结版 v1（`docs/design/haulbot-tms-login.md`，主人 2026-12-09 确认）。

日期：2026-12-09。本文只写方案，不含代码改动。代码位置相对各自仓库根目录，Core/WebUI 以 `origin/master` `e542df905` 为准，Desktop 以 `origin/master` `63d5f16` 为准。TMS 接口细节见产品方案附录 A，这里不重复。

原则：最小改动，不新增抽象层。沿用现有登录接口、JWT、Cookie、限流、401 跳登录页等机制，只在现有位置加分支；被取代的桌面免密会话整条删除，不留兼容开关。

## 1. 总体架构

```text
WebUI 登录页 ──POST /api/v1/auth/login {username, password}──▶ HaulBot 后端（Core）
                                                     │ 1. POST {TMS}/admin/auth/password-token
                                                     │ 2. GET  {TMS}/internal/auth/current-user（Bearer）
                                                     │ 3. permissions 非空才放行
                                                     │ 4. 写账号快照（不含 TMS Token、不含密码）
                                                     ▼
WebUI ◀── HaulBot 会话 JWT（HS256，3 天）+ HttpOnly Cookie ──┘
```

- 浏览器不能直连 TMS（TMS 不返回 CORS 头，见产品方案 A.4），所以由 Core 服务端代调。
- 密码只在一次请求的内存里中转给 TMS，不落盘、不写日志。
- TMS Access Token 只在这次登录请求里用来查一次 current-user，用完即丢，不保存（产品决定 Q2、Q7）。
- 登录成功后，HaulBot 继续用自己的 JWT 管会话，有效期 3 天（Q1），与 TMS Token 的 1 小时无关。

### 关键约束：JWT 里的 `username` 继续是本机数据的所有者名

读代码发现，JWT 的 `username` 不只是显示名，它是本机数据的归属键：WebChat 会话按 `owner/creator == username` 过滤（`astrbot/dashboard/services/chat_service.py:523,531`），对话项目按 `creator` 归属（`astrbot/dashboard/services/chatui_project_service.py:53,63`），Live Chat 会话 ID 也拼了它（`live_chat_service.py:156`），WebUI 的聊天偏好按 `localStorage.user` 分键（`dashboard/src/utils/chatPreferences.ts:57`）。

如果把 TMS 用户名写进 `username`，老用户升级后会“丢失”全部历史会话和项目，换账号也会看到不同数据，违反 Q8（一台电脑一套数据）。所以：

- TMS 登录签发的 JWT 里 `username` 仍取 `cmd_config.json` 的 `dashboard.username`（默认 `astrbot`），下游所有接口不用改。
- TMS 身份放在新增 claim 里：`auth_source: "tms"`、`tms_user_id`、`tms_env`。
- 页面上显示的姓名来自账号快照，不再来自 `localStorage.user`。

## 2. Core 改动点

### 2.1 登录接口：沿用 `POST /api/v1/auth/login`

不新开路径。限流（`astrbot/dashboard/server.py:129-137` 的 `_RATE_LIMITED_ENDPOINTS`）、WebUI 的 401 例外清单（`dashboard/src/api/http.ts:77-84`）、登录表单都已经挂在这个路径上，复用最省。旧路径 `/api/auth/login` 走同一个 `_login`，行为相同。

请求体在现有 `LoginRequest`（`astrbot/dashboard/schemas.py:156`）上加一个字段：

```json
{ "username": "TMS 账号", "password": "TMS 密码", "source": "tms" }
```

- `source` 取值 `tms`（默认）或 `local`。`local` 只在应急开关打开时可用，见第 3 节；开关关闭时返回 403“本地账号登录未开启”。
- `username`、`password` 先在本地校验非空和长度（账号 ≤ 256，密码 ≤ 1024，与 TMS 一致），不合法直接返回，不打 TMS。

`AuthService.login`（`astrbot/dashboard/services/auth_service.py:291`）开头按 `source` 分支：`local` 走现有逻辑（含 TOTP、可信设备），`tms` 走新增的 `_login_tms`。`_login_tms` 是同文件里的一个私有方法，不建新类。

`_login_tms` 流程：

1. 用 `httpx.AsyncClient`（已是依赖，`pyproject.toml:30`）调 `POST {base}/admin/auth/password-token`，`timeout=15s`（TMS 自身调 Logto 的超时是 10 秒，留余量），默认证书校验。
2. 拿到 `accessToken` 后调 `GET {base}/internal/auth/current-user`。
3. `data.permissions` 为空则拒绝（Q4）。
4. 写账号快照（2.4），签 JWT（2.3），设 Cookie。

成功响应沿用现有结构，`data` 内容：

```json
{
  "token": "<HaulBot JWT>",
  "username": "astrbot",
  "tms_user": { "account": "…", "userId": "…", "userType": 1, "username": "胡**",
                "permissions": ["…"], "environment": "production",
                "login_at": "2026-12-09T08:00:00Z", "expires_at": "2026-12-12T08:00:00Z" },
  "change_pwd_hint": false, "md5_pwd_hint": false, "password_upgrade_required": false
}
```

`username` 返回本机所有者名，WebUI 照旧写进 `localStorage.user`，聊天偏好不受影响。

### 2.2 错误映射

所有失败都返回现有的 `{"status":"error","message":…}` 结构，`message` 直接是给用户看的中文。

| TMS 侧情况 | 判断依据 | HaulBot HTTP 状态 | 提示文案 |
| --- | --- | --- | --- |
| 账号不存在、密码错误、Logto 账号被暂停 | password-token 返回 HTTP 200 且 `code=401`（`data=AUTH_CREDENTIALS_INVALID`） | 401（失败后沿用现有固定延迟 3 秒） | TMS 账号或密码错误 |
| 字段校验失败 | HTTP 200 且 `code=422` | 400 | 请输入正确的 TMS 账号和密码 |
| TMS 未开启账号密码登录 | HTTP 200 且 `code=503` | 503 | TMS 暂未开放账号密码登录，请联系管理员 |
| Logto 不可用或超时 | HTTP 200 且 `code=502` | 502 | TMS 登录服务暂时不可用，请稍后重试 |
| 账号在 TMS 被停用 | current-user 返回 HTTP 401 | 403 | 该账号已在 TMS 停用，请联系管理员 |
| 权限为空 | current-user `code=0` 但 `permissions` 为空 | 403 | 该 TMS 账号未开通 HaulBot 使用权限 |
| 网络不通、DNS 失败、连接或读取超时、证书错误 | httpx 异常 | 502 | 暂时无法连接 TMS，请检查网络后重试 |
| 其他（HTTP 5xx、非 JSON、缺字段、未知 `code`） | 兜底 | 502 | 暂时无法连接 TMS，请检查网络后重试 |

日志：失败时记一条 warning，包含打码账号（前 2 位 + `***`）、TMS 的 `code`、`data`、`traceId`、HTTP 状态和耗时；不记密码、不记 Token、不记 permissions 全量。

### 2.3 会话 JWT

- `generate_jwt`（`auth_service.py:454`）把有效期从 7 天改成 3 天，Cookie 的 `DASHBOARD_JWT_COOKIE_MAX_AGE`（`auth_service.py:82`）同步改成 3 天。本地应急登录也用 3 天，不分两套。
- TMS 会话的 payload：`{"username": <dashboard.username>, "auth_source": "tms", "tms_user_id": "…", "tms_env": "production|test", "exp": …}`。`generate_jwt` 只加一个可选的 `extra_claims` 参数。

**会话准入校验**。升级前签发的桌面免密 JWT（`auth_source: "desktop"`，7 天有效）和本地密码 JWT 与新 JWT 用同一个 `jwt_secret`，不处理的话老用户升级后会直接跳过登录页。所以在 `auth_service.py` 加一个模块级函数 `is_dashboard_session_allowed(payload, config) -> bool`：

- `auth_source == "tms"` 且 `tms_env` 等于当前环境：放行。
- 没有 `auth_source` 或为 `password`（本地登录）且应急开关已开：放行。
- 其余（包括 `desktop`）：按“Token 无效”返回 401。

在 4 个已有的 JWT 解码点各加一行调用：`server.py:_validate_dashboard_token`（约 406 行，跳过插件页面资源 Token）、`api/auth.py:require_dashboard_user`（116 行）、`api/auth.py:require_scope` 的 JWT 分支（176 行）、`services/live_chat_service.py:authenticate_token`（148 行）。WebUI 收到 401 会自动清 Token 并跳登录页（`http.ts:59-105`），不用另写升级逻辑。

服务端仍不维护会话列表，已签发的 JWT 在 3 天内一直有效（与现状相同，只是从 7 天缩到 3 天）。退出会清掉本机 Token、Cookie 和账号快照，见 2.6。

### 2.4 账号快照存哪

存在现有的 SharedPreferences 全局作用域里（`astrbot/core/utils/shared_preferences.py:439 global_put`），键名 `dashboard_tms_account`，值就是 2.1 里的 `tms_user` 对象。只存一份（Q8：一台电脑一套数据，后登录的覆盖先登录的）。

- 不存 TMS Token、不存密码。
- 不放进 JWT：permissions 有 60 项，放进 JWT 会让 Cookie 逼近 4 KB 上限。
- 不放进 `cmd_config.json`：那是用户可编辑的配置文件，也会被备份导出。

### 2.5 首页账号信息接口

新增 `GET /api/v1/auth/me`，依赖 `require_dashboard_user`，加在 `api/auth.py`：

- TMS 会话：读快照；快照不存在、`userId` 与 JWT 的 `tms_user_id` 不一致（已退出或已被另一个账号顶替）时返回 401，WebUI 自动回登录页。一致时返回 `tms_user`。
- 本地应急会话：返回 `{"source":"local","username":"astrbot","environment":…}`，首页显示“本地应急账号”。

### 2.6 退出

`POST /api/v1/auth/logout`（`api/auth.py:415`）在清 Cookie 之外，再 `global_remove("dashboard_tms_account")`。WebUI 侧 `authStore.logout()`（`dashboard/src/stores/auth.ts:194`）已经会清 `localStorage` 并调这个接口。不调用 TMS（TMS 没有吊销接口，Q3）。

### 2.7 TMS 地址与环境标记

- 环境只由环境变量 `HAULBOT_TMS_ENV` 决定，取值 `production`（缺省）或 `test`。不做 `cmd_config.json` 配置项：配置文件用户能改，放在那里等于给员工一个“切到测试”的口子，违反 Q9。
- Core 里两个常量写死根地址：`production → https://tms.haulgonb.com/api`，`test → https://tms.test.haulgonb.com/api`。放在 `auth_service.py` 顶部，和现有常量一起。
- 桌面安装包在构建时写死这个值并注入后端进程（见 4.3）；源码运行或浏览器部署时由启动脚本自己设置。
- `GET /api/v1/auth/setup-status`（公开接口）返回里加 `tms_environment` 和 `local_login_enabled`，登录页据此显示“测试环境”标记和本地登录入口。

### 2.8 登录限流

沿用现有限流（`server.py:424-433`，默认每秒 1 次、突发 3 次，配置在 `dashboard.auth_rate_limit`），TMS 登录走同一路径，自动生效。加上失败后固定 3 秒延迟，足以挡住把 HaulBot 当成撞库入口。从 `_RATE_LIMITED_ENDPOINTS` 里删掉 `/api/v1/auth/desktop-session`。

### 2.9 删除桌面免密会话（Core 侧）

- 删 `POST /api/v1/auth/desktop-session` 路由（`api/auth.py:394-403`）、`DESKTOP_SESSION_HEADER` 常量（`api/auth.py:30`）和 `AuthService.desktop_session`（`auth_service.py:149-172`）。
- 删 `astrbot/core/desktop_runtime.py` 里的会话密钥函数：`DESKTOP_SESSION_SECRET_ENV`、`get_desktop_session_secret`、`is_desktop_session_auth_enabled`、`is_loopback_client_host`、`verify_desktop_session_secret`。`is_desktop_managed_backend` 保留。
- `setup_status`（`auth_service.py:129-136`）去掉桌面分支，改为：应急开关关闭时 `setup_required=false`。
- `stat_service.py:113,136` 的两处 `is_desktop_session_auth_enabled()`：`is_default_cred` 改为“应急开关关闭时返回 False”；`get_version` 改用 `is_desktop_managed_backend()`。

## 3. 本地 `astrbot` 账号：默认关闭的应急入口

- **开关在哪**：`cmd_config.json` 的 `dashboard.local_login_enable`，在 `astrbot/core/config/default.py:258` 的 `dashboard` 段新增，默认 `false`。
- **怎么开**：管理员在本机编辑 `data/cmd_config.json`，把它改成 `true`，然后重启 HaulBot。这需要能访问本机文件系统，普通员工不会碰到。
- **开了以后怎么进**：登录页底部出现“使用本地应急账号登录”链接，切到现有的用户名密码表单，提交时带 `source: "local"`，后端走现有本地登录逻辑（含 TOTP）。密码是 `cmd_config.json` 里已有的本地账号密码；忘记时用现有 CLI `astrbot conf set dashboard.password <新密码>` 重置（`astrbot/cli/commands/cmd_conf.py:177-191`）。桌面用户之前一直免密进入，大多不知道这个密码，应急时需要开发人员在本机用 CLI 重置，写进运维文档。
- **关闭时**：`source: "local"` 的登录返回 403；`PATCH /api/v1/auth/account`（修改本地账号密码）也返回 403，WebUI 隐藏该入口；`/auth/setup` 首次设置流程不触发。
- 用完把开关改回 `false` 并重启，本地会话的 JWT 随即失效（准入校验不再放行）。

## 4. Desktop 改动点

### 4.1 拆掉免密会话和定时自动重登

整条链路删除：

- `src-tauri/src/desktop_auth.rs` 整个文件和 `main.rs:11` 的 `mod desktop_auth;`。
- `src-tauri/src/backend/launch.rs:156` 不再注入 `ASTRBOT_DESKTOP_SESSION_SECRET`，相关参数从 `mark_as_desktop_managed` 及调用链移除。
- `src-tauri/src/backend/http.rs` 的 `request_desktop_auth_session`、`parse_desktop_auth_session`（334-370 一带）和请求头拼接（244 行）。
- `src-tauri/src/app_types.rs` 里的 `DesktopSessionSecret` 状态字段。
- `src-tauri/src/bridge/commands.rs:92-115` 的 `desktop_bridge_get_auth_token` 命令，以及 `app_runtime.rs:426` 一带的命令注册。
- `src-tauri/src/bridge_bootstrap.js`：删 `BRIDGE_COMMANDS.GET_AUTH_TOKEN`、`DESKTOP_AUTH_BOOTSTRAP_RELOAD_KEY`、`DESKTOP_AUTH_REFRESH_INTERVAL_MS`（468 行）、`refreshDesktopAuthSession`（513-568 行）及 `window.astrbotDesktop.refreshAuthSession` 暴露；`removeItem`/`clear` 拦截里不再调重登（1083-1098 行）；启动时的立即调用和 6 小时定时器（1268-1269 行）删除。
- 保留 `syncAuthToken`/`SET_AUTH_TOKEN`：壳侧还要拿当前 Token 调插件 UI 扩展等接口。

### 4.2 启动、会话保存和退出

- 启动后 WebUI 没有有效 Token 时，路由守卫（`dashboard/src/router/index.ts:31-52`）自然跳到登录页，桌面壳不用做任何事。
- 会话保存：沿用 WKWebView/WebView2 的持久化 `localStorage`（`token`）和后端 HttpOnly Cookie。关掉应用重开，3 天内免登录（Q1）。壳侧不另存任何凭据，不用系统钥匙串。
- 退出：WebUI 退出后停在登录页。删掉重登逻辑后，不会再被自动登回去。

### 4.3 环境标记（测试包）

- 构建时读环境变量 `HAULBOT_TMS_ENV`，Rust 里用 `option_env!("HAULBOT_TMS_ENV")` 写死，缺省 `production`；`launch.rs` 的 `mark_as_desktop_managed` 里 `command.env("HAULBOT_TMS_ENV", …)` 注入后端。
- 构建脚本 `scripts/build-macos-arm64.sh` 和 `scripts/build-windows-x64.ps1`：`HAULBOT_TMS_ENV=test` 时产物文件名加 `_test`，例如 `HaulBot_<版本>_build2_test_macos_arm64.dmg`。
- 界面上的“测试环境”标记由 WebUI 根据 `setup-status` 显示（见第 5 节），壳不做。

## 5. WebUI 改动点

- **登录页**（`dashboard/src/views/authentication/auth/LoginPage.vue`、`authForms/AuthLogin.vue`）：标签改为“TMS 账号”“密码”；表单下方一行提示“账号和密码与 TMS 后台相同，如需修改请在 TMS 后台操作”；测试包显示醒目的“测试环境”标记；应急开关打开时显示本地登录链接，切换后提交 `source: "local"`。错误直接显示后端 `message`。
- **auth store**（`dashboard/src/stores/auth.ts`）：`login` 带上 `source`；登录成功后把 `tms_user` 放进 store，`localStorage.user` 仍写后端返回的本机所有者名。
- **首页账号卡片**（`dashboard/src/views/WelcomePage.vue`）：调 `GET /api/v1/auth/me`，显示姓名、登录账号、TMS 用户 ID（折叠、可复制）、账号类型、权限数量（展开列权限码）、环境、登录时间和到期时间，字段见产品方案 3.2。测试环境加醒目标记。
- **顶栏**（`dashboard/src/layouts/full/vertical-header/VerticalHeader.vue:43`）：头像菜单的名字改从 `/auth/me` 取 TMS 姓名，不再读 `localStorage.user`；隐藏 TMS 会话下的“修改账号密码”入口。
- **过期跳登录**：现有 `http.ts:59-105` 已经在任意接口 401 时清 Token 并跳 `#/auth/login`，JWT 3 天过期、准入校验拒绝、`/auth/me` 返回 401 都走这条路，不用新写。
- **文案**：新增文案按仓库现有 i18n 机制加中英文键。

## 6. 兼容与迁移

- **老用户升级后第一次启动**：本机 `localStorage` 里残留的桌面免密 JWT（`auth_source: "desktop"`）被准入校验拒绝，第一个接口请求得到 401，WebUI 自动清 Token 并跳到 TMS 登录页。用户输入 TMS 账号密码后进入，历史会话、项目、配置都还在（`username` 仍是本机所有者名）。浏览器访问的老用户（本地密码 JWT）同理被拦，跳到 TMS 登录页。
- **`cmd_config.json` 里现有的本地账号**：不删不改。`username`、`pbkdf2_password`、`jwt_secret`、TOTP 配置都保留：`username` 继续当数据所有者名，`jwt_secret` 继续签 TMS 会话，密码和 TOTP 只在应急开关打开时使用。新增的 `local_login_enable` 由现有默认配置补齐机制写入 `false`。
- **飞书数字员工等插件**：不受影响。插件不拿 TMS Token（Q7）；插件页面和扩展接口拿到的 `username` 没变；插件页面资源 Token 不经过准入校验。
- **第三方 OpenAPI 的 API Key**：不变，不经过登录页，也不经过准入校验。
- **Core 与 Desktop 版本对应**：桌面安装包内置 Core，两仓改动必须进同一个安装包发布。开发时如果新 Desktop 配旧 Core 或反过来，最多是免密接口 404 或多注入一个无用环境变量，不会出错。

## 7. 安全

- 密码只在 `_login_tms` 的一次请求里作为局部变量转发给 TMS，不落盘、不写日志、不进异常信息。
- TMS Token 用完即丢，不落盘、不写日志、不返回给前端。
- 日志打码：账号只记前 2 位加 `***`；不记 Token、密码、permissions 全量；保留 TMS `traceId` 方便和 TMS 对账。
- HTTPS：`httpx` 默认校验证书，不设 `verify=False`，不跟随跨域重定向。HaulBot 的 `http_proxy` 配置是否用于这两个请求：沿用 httpx 默认读系统代理环境变量，不额外接 `cmd_config.json` 的代理项。
- 不新增对 TMS 的依赖改动：只调用 TMS 已上线的两个接口，不要求 TMS 加接口、白名单或权限。

## 8. 风险

1. **current-user 是 TMS 内部接口，以后可能被收紧。** 它挂在 `/internal/` 路径下，TMS 代码注释写明面向受信任的内部调用方，目前只要求登录。TMS 若在网关收紧 `/internal/`，HaulBot 登录会整体失败（落到“暂时无法连接 TMS”）。退路是改用 `/admin/customer/user/me` + `/admin/auth/me/permissions` 两个接口，Core 内改动约半天。建议主人知会 TMS 侧 HaulBot 是新调用方。
2. **生产地址和员工网络都还没实测。** 生产根地址 `https://tms.haulgonb.com/api` 是按测试环境同构推断的；生产证书、员工办公网和家里网络能否访问都没验证。上线前必须由主人用自己的账号在生产包里登录一次。
3. **TMS 账号停用后最多 24 小时才生效。** TMS 把后台用户状态在 Redis 缓存 24 小时，停用后 current-user 可能仍返回成功，HaulBot 会照常放行；再加上 HaulBot 自己的会话 3 天有效，已登录的被停用账号最长可继续用 3 天。
4. 第一次登录的账号会被 TMS 自动建一条空权限后台用户（生产写入），随即被 HaulBot 拦下。需要 TMS 管理员先给账号分配角色，否则员工会卡在“未开通 HaulBot 使用权限”。上线前要把使用人员名单交给 TMS 管理员。
5. 服务端不维护会话列表，退出只清本机。已被复制走的 HaulBot JWT 在 3 天内仍有效（与现状一致，只是从 7 天缩短）。
6. 应急入口的本地密码，桌面用户大多不知道，应急时需要开发人员用 CLI 重置，响应会慢。

## 9. 需要主人定的技术点

1. **测试安装包能否和正式包装在同一台电脑上？** 现在两个包的应用标识都是 `com.haulgo.haulbot`（`src-tauri/tauri.conf.json`），装测试包会覆盖正式包，数据目录也共用。推荐：本期不并存，测试包只发给测试人员，靠文件名 `_test` 和界面“测试环境”标记区分；如果主人自己要在同一台电脑上来回切，再给测试包单独的标识和数据目录（Desktop 约加半天）。

除此之外没有需要主人拍板的技术点。

## 10. 要改的测试

### Core（`tests/`）

要改：

- `tests/test_dashboard.py`
  - 删除：`test_desktop_session_issues_jwt_without_password`（528 行）、`test_desktop_session_rejects_wrong_secret`（561 行）、`test_desktop_session_endpoint_is_hidden_when_not_managed`（582 行）、`test_desktop_session_suppresses_password_setup_and_warnings`（602 行）。
  - `authenticated_header` 夹具（453 行）和其余用本地账号登录的用例（`test_auth_login`、TOTP 系列、`test_md5_login_failure_includes_upgrade_faq_hint`、`test_authenticated_default_password_login_can_complete_setup`、`test_auth_rate_limit_applies_to_v1_login` 等）：夹具里打开 `local_login_enable` 并在请求体加 `source: "local"`。
  - `test_logout_clears_cookie_for_plugin_page`（2284 行）：补断言快照被删除。
- `tests/test_desktop_runtime.py`：删除 3 个会话密钥用例（10、18、26 行）；保留或补一个 `is_desktop_managed_backend` 用例。
- `tests/test_fastapi_v1_dashboard.py`：888-913 行的 `desktop_auth` 参数化用例改为按应急开关参数化（`is_default_cred`）。
- `tests/test_api_key_open_api.py:106`、`tests/test_kb_import.py:100`：本地登录取 Token 的地方同样打开开关并带 `source: "local"`。

新增（放进 `tests/test_dashboard.py`，用 `httpx.MockTransport` 或 monkeypatch 假 TMS，不打真实 TMS）：

- TMS 登录成功：返回 JWT，`username` 是本机所有者名，claim 含 `auth_source=tms`、`tms_user_id`、`tms_env`；快照写入；有效期 3 天。
- 错误映射逐条：`code=401`、`code=422`、`code=503`、`code=502`、current-user HTTP 401、`permissions` 为空、连接超时、非 JSON，各断言 HTTP 状态和中文文案。
- 密码不进日志：用 `caplog` 断言失败日志里没有密码和 Token，账号已打码。
- 准入校验：`auth_source=desktop` 的 JWT 被拒；本地 JWT 在开关关闭时被拒、打开时放行；`tms_env` 与当前环境不一致被拒。覆盖 `require_dashboard_user`、`require_scope`、legacy `/api` 中间件、Live Chat 四个入口。
- `GET /api/v1/auth/me`：正常返回快照；退出后 401；快照 `userId` 与 JWT 不一致时 401。
- `source: "local"` 在开关关闭时 403；`PATCH /api/v1/auth/account` 在开关关闭时 403。
- `setup-status` 返回 `tms_environment` 和 `local_login_enabled`；`HAULBOT_TMS_ENV` 缺省为 `production`。

### WebUI（`dashboard/tests/`）

- 要改：`dashboard/tests/httpAuth.test.mjs`，补一条“`/api/v1/auth/me` 返回 401 时清 Token 并跳登录页”的断言（现有逻辑已覆盖，测试锁住行为）。
- 新增：`dashboard/tests/tmsLogin.test.mjs`，覆盖登录请求带 `source`、成功后 `localStorage.user` 写本机所有者名而不是 TMS 姓名、应急开关关闭时不显示本地入口。

### Desktop

- 要改：`scripts/prepare-resources/bridge-bootstrap-updater-contract.test.mjs`
  - 删除 `bridge bootstrap owns desktop passwordless authentication lifecycle`（366 行）及其后基于 `desktop_bridge_get_auth_token` 的用例（约 400-445 行，含 `handles rejected desktop authentication bridge calls`）；模拟桥里的 `desktop_bridge_get_auth_token` 分支（89-96 行）删除；396 行对 6 小时定时器的断言删除。
  - 新增一条：bridge 源码不再含 `desktop_bridge_get_auth_token`、`refreshDesktopAuthSession`，删除 `token` 后不会触发任何桥调用。
- 要改：`scripts/prepare-resources/bridge-plugin-ui-extensions.test.mjs:163`，删掉模拟桥里的 `desktop_bridge_get_auth_token` 分支。
- 要改：`src-tauri/src/backend/http.rs` 内的 `parse_desktop_auth_session_requires_successful_complete_payload`（855 行）删除。
- 要改：`src-tauri/src/backend/launch.rs` 测试（904、938 行）把对 `ASTRBOT_DESKTOP_SESSION_SECRET` 的断言改为断言 `HAULBOT_TMS_ENV` 被注入、会话密钥不再注入。
- 要改：`scripts/build-macos-arm64.test.mjs`、`scripts/build-windows-x64.test.mjs`，补 `HAULBOT_TMS_ENV=test` 时产物名带 `_test` 的断言。

## 11. 验收清单

test 环境（测试安装包，`HAULBOT_TMS_ENV=test`，用 OpenViking 里记录的测试账号，不在文档里写账号密码）：

- [ ] 全新安装：启动后停在 TMS 登录页，显示“测试环境”标记。
- [ ] 正确账号密码登录成功，首页账号卡片显示姓名、账号、用户 ID、账号类型、权限数量和列表、环境、登录和到期时间。
- [ ] 错误密码提示“TMS 账号或密码错误”，约 3 秒后返回；连续快速提交触发限流。
- [ ] 一个权限为空的 TMS 账号提示“该 TMS 账号未开通 HaulBot 使用权限”。
- [ ] 断网后登录提示“暂时无法连接 TMS，请检查网络后重试”；已登录用户断网后仍可用。
- [ ] 关闭并重开应用，3 天内不用重新登录；把系统时间或 JWT 调到过期后，任意操作跳回登录页。
- [ ] 退出后停在登录页，不会被自动登回去；`/auth/me` 返回 401。
- [ ] 升级安装：在装有旧版的电脑上覆盖安装，首次启动跳 TMS 登录页，登录后历史会话、项目、插件配置都在。
- [ ] 飞书数字员工插件升级后照常收发消息。
- [ ] 应急入口：开关默认看不到本地登录；改 `cmd_config.json` 打开并重启后可用本地账号登录，关回去后本地会话失效。
- [ ] 后端日志里搜索测试密码和 `eyJ`，没有命中。

生产（主人自己用正式安装包验证一次）：

- [ ] 主人账号在办公网能登录，首页信息正确，没有“测试环境”标记。
- [ ] 换一个员工网络（例如家里）再登录一次，确认生产地址和证书可达。

## 12. 按仓库拆分的改动清单与工作量

| 仓库 | 改动 | 估计 |
| --- | --- | --- |
| Core（AstrBot `astrbot/`） | `auth_service.py`：`_login_tms`、错误映射、准入校验函数、`generate_jwt` 3 天和 `extra_claims`、删 `desktop_session`、`setup_status` 调整；`api/auth.py`：`LoginRequest.source`、`GET /auth/me`、退出清快照、删免密路由；`server.py`、`live_chat_service.py`：各加一行准入校验、删限流项；`desktop_runtime.py`：删会话密钥函数；`stat_service.py` 两处；`default.py` 加 `local_login_enable` | 1.5 天（含测试 0.5 天） |
| WebUI（AstrBot `dashboard/`） | 登录页文案、测试环境标记、本地入口切换；auth store 带 `source` 和 `tms_user`；首页账号卡片；顶栏姓名和隐藏改密入口；i18n；测试 | 1 天 |
| Desktop（HaulBot-desktop） | 删 `desktop_auth.rs` 及 launch/http/commands/app_types/app_runtime 相关代码；`bridge_bootstrap.js` 删免密和定时重登；`HAULBOT_TMS_ENV` 构建注入；两个构建脚本产物名；测试 | 0.5–1 天 |
| 联调与验收 | 打测试包，按第 11 节在 test 环境走一遍；生产由主人验证 | 0.5–1 天 |

合计约 3.5–4.5 个工作日。Core 和 WebUI 在同一仓库同一分支；Desktop 需要从 `master` 另开需求分支，两边一起进同一个安装包。
