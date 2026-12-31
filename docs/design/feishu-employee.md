# HaulBot 第二期：飞书员工账号数字员工

日期：2026-12-02。本文描述当前二期设计；实施、测试、复审与安装包产出以实际结果为准。

## 1. 已确认的需求与实施边界

- 将同事项目的飞书员工账号收发能力复制移植后进行二开。用户已确认内部授权，保留来源与作者信息，不再以公开仓库许可证缺失阻止移植。
- 新增默认内置的“飞书数字员工”插件，并在“创建机器人”里提供“飞书数字员工”。
- 发送身份为实际授权的飞书员工账号；授权或权限失败时明确报错，不改用机器人身份。
- 一份桌面安装供一名员工使用，绑定全程扫码。首次依次完成本机应用初始化和员工授权，不要求填写 App ID/Secret 或操作开发者后台，不引入共用应用或多员工授权服务。
- 同一员工授权由多个命名机器人共用。机器人按群名和联系人姓名搜索、选择范围，不要求输入内部 ID；联系人选择仅处理与该人的私聊，不包括其群内发言。
- 内部机器人 ID 自动生成且不随名称改变。启用机器人的群聊和私聊目标不能重叠；每个机器人继续独立绑定 HaulBot 配置档案。
- 原有“飞书（Lark）”接入独立保留，不修改其配置、创建流程或 API，也不借用其凭据。
- 原项目的本地 Codex/其他 AI Runtime 接入 HaulBot 内部聊天 Agent，共用既有模型、人格、知识库、技能、MCP 和工具权限机制。
- 两仓需求分支均从最新产品 `master` 创建。用户已纠正此前门禁中的 `main` 为笔误；`main` 继续作为官方源码同步线。
- 用户已授权方案完成后直接实施，按编码、单元测试、独立复审、修复的流程推进。当前交付仅需 macOS arm64 DMG，已授权本地构建；无需浏览器或桌面界面操作，不再为本轮重建 EXE。
- 安装包与 Core 使用同一产品版本号，构建记录保留对应的 Core 和 Desktop 提交。

本期需求分支基线：Core `0e54b7e45d98f4421c6a458735b0406ce6bbe2ce`；Desktop `3f515333ce4dceca42f7d4d0d93c3e6c5bd4225e`。验收修订继续在原需求分支完成，不重新合并未验收的需求代码作为兼容基线。

## 2. 源码调研结论

参考仓库固定为 [3d5ca801](https://github.com/James19890801/feishu-codex-digital-employee/tree/3d5ca801e71aee2226c7bde9845e5a8520fdd514)。当前源码是完整的多渠道数字员工应用，发行主路径已偏向钉钉；飞书代码仍在，但不是可直接导入的插件库。入口 `src/index.mjs` 有六千余行，并带整应用启动副作用，因此应抽出飞书链路后移植。

已核实的飞书链路：

1. 使用 `lark-cli ... --as user` 搜索员工可见的新消息，默认约每 30 秒检查一次。
2. 通过重叠时间窗、首次历史基线、持久化入站队列与消息 ID 去重防止反复回复。
3. 文本发送本身已有用户身份检查和幂等键；原代码另有 bot 识别和发送回退，按本期明确的员工身份契约删除这些分支。
4. 本地 AI 是一个子进程调用边界，可以由 HaulBot 的事件处理与 Agent 执行接管。
5. 原入口同时包含人格、记忆、其他渠道、独立 Dashboard 等职责；本期移植飞书连接与必要可靠性逻辑，其余职责由 HaulBot 现有模块承接。

源码证据：[轮询与游标](https://github.com/James19890801/feishu-codex-digital-employee/blob/3d5ca801e71aee2226c7bde9845e5a8520fdd514/src/index.mjs#L4374-L4466)、[入队与消费](https://github.com/James19890801/feishu-codex-digital-employee/blob/3d5ca801e71aee2226c7bde9845e5a8520fdd514/src/index.mjs#L4147-L4361)、[用户身份发送](https://github.com/James19890801/feishu-codex-digital-employee/blob/3d5ca801e71aee2226c7bde9845e5a8520fdd514/src/index.mjs#L1035-L1075)、[本地 AI 调用](https://github.com/James19890801/feishu-codex-digital-employee/blob/3d5ca801e71aee2226c7bde9845e5a8520fdd514/src/ai-runtime.mjs#L190-L280)。

## 3. 推荐架构：原 Node 代码作为插件私有进程

```mermaid
flowchart LR
  F[飞书员工账号] --> L[内置飞书 CLI]
  L --> W[移植的 Node 飞书模块]
  W -->|bot_id 路由| P[多个 Python 平台适配器]
  P --> Q[HaulBot 正常消息流水线]
  Q --> A[内部 Agent 与配置档案]
  A --> P
  P --> W
  W --> L
  L --> F
```

Python 插件属于 Core 的 `astrbot/builtin_stars/haulbot_feishu_employee/`，注册独立平台类型 `feishu_employee`。Node 进程只负责飞书授权、消息收发与传输状态；人格、模型调用、知识库、Agent 工具与会话历史统一由 HaulBot 管理。

插件统一管理一个员工账号、Node 进程、CLI profile、轮询游标和 SQLite 数据库，通过标准输入输出交换 JSON 行；日志走 stderr。每个逻辑机器人保存自己的名称、目标、回复选项与 Agent 路由，入站按固定 `bot_id` 分发。不增加 HTTP 服务、额外监听端口或另一套管理界面。所有入站消息保持真实发送者身份，经 `Platform.commit_event()` 进入既有白名单、唤醒、限流、内容处理、Agent 和发送流程。

此路线保留原 JavaScript 业务算法，避免将轮询、持久化与 CLI 进程逻辑整体翻译为 Python。Node 和官方飞书 CLI 随安装包内置，用户无需另装 Node、npm、CLI 或 Codex。

### 源码移植清单

| 原代码 | 移植和二改内容 |
| --- | --- |
| `polling.mjs` | 保留时间窗、筛选、排序、归一化、退避；补齐真实话题字段和分页完整性处理 |
| `human-takeover.mjs` | 保留员工手动回复后的接管判断，防止数字员工继续抢答 |
| `reliability.mjs` | 保留输入校验、窗口规划和必要重试逻辑 |
| `process-runner.mjs`、必要延迟辅助 | 保留 CLI 安全启动、超时和输出限制；补齐宿主取消、stdin EOF 和子进程退出 |
| `index.mjs` 的飞书相关函数 | 抽出 CLI 调用、员工发送、轮询、入队与消费；不直接导入整应用入口 |
| `state.mjs` 的传输子集 | 保留游标、入站去重、处理状态、发送回声与必要审计；共享数据库中的消息与投递固定逻辑机器人所有权 |
| 媒体相关函数 | 保留飞书下载和发送部分；图片理解、文件提取、转写复用 HaulBot |
| `AiRuntimeClient` 调用点 | 改为等待 HaulBot 内部 Agent 的消息处理结果及实际发送确认 |

移植文件记录原仓库、固定提交及来源路径。只带入本功能实际使用的依赖。

## 4. 插件、机器人、配置档案各自负责什么

| 入口 | 用户操作与配置归属 |
| --- | --- |
| 插件 → 已安装 | 默认出现“飞书数字员工”系统插件，提供全局启停；随 HaulBot 安装包升级 |
| 机器人 → 创建机器人 | 先选择“飞书数字员工”，再填写名称，搜索群名或人名并选择目标后保存；内部 ID 自动生成 |
| 机器人 → 接入设置 | 共用员工账号的扫码授权、姓名和状态；分别配置本机器人启停、群聊与联系人私聊范围 |
| 配置文件 | 继续选择模型、人格、知识库、技能、MCP 和业务工具插件；沿用当前机器人绑定配置档案的方式 |

App 凭证不进入插件全局配置或机器人配置，由随包 CLI 管理。授权在机器人保存前、停用时均可进行；添加第二个机器人直接使用同一员工身份，不重复初始化应用。普通表单用多选搜索框选择处理目标，不提供“处理全部”或手填 ID。插件总开关控制全部员工机器人，机器人开关只控制自己的目标和在途任务，不解除账号授权。配置档案中的工具插件勾选维持既有作用范围。

群名通过官方 CLI 的群列表/搜索接口查询，联系人通过用户搜索接口查询；仅返回授权范围内的 `{id,name,description}`。群结果支持分页；联系人结果没有可用 continuation token 时提示缩小姓名范围。前端搜索做防抖并丢弃过期响应，查询失败保留已选目标。保存为 `group_targets:[{id,name}]`、`private_targets:[{id,name}]`；ID 仅用于内部路由。创建、更新和启用 API 在持久化前使用适配器同一校验函数拒绝目标冲突；前端预检查与 worker 更新快照亦执行校验。最多 100 个启用机器人、合计 200 个目标。

HaulBot 已支持插件动态注册平台模板、显示名与字段 schema。需让创建机器人下拉统一消费动态显示名，并在平台插件停用后为已有实例显示“平台插件不可用”，禁止缺失 schema 时把 Secret 回退成普通文本字段。

证据：[平台注册接口](https://github.com/Hzllo/AstrBot/blob/0e54b7e45d98f4421c6a458735b0406ce6bbe2ce/astrbot/core/platform/register.py#L11)、[平台类型元数据](https://github.com/Hzllo/AstrBot/blob/0e54b7e45d98f4421c6a458735b0406ce6bbe2ce/astrbot/dashboard/services/config_service.py#L1394)、[插件加载先于平台启动](https://github.com/Hzllo/AstrBot/blob/0e54b7e45d98f4421c6a458735b0406ce6bbe2ce/astrbot/core/core_lifecycle.py#L259)。

## 5. 员工授权与权限

使用固定版官方 [lark-cli v1.0.100](https://github.com/larksuite/cli/releases/tag/v1.0.100)，其发行包已有 `darwin-arm64`、`windows-amd64` 和校验和。

应用初始化复用现有 `astrbot/core/platform/sources/lark/app_registration.py`，员工 OAuth 由 CLI 统一管理：

1. 未初始化时，Python 向官方 `accounts.feishu.cn/oauth/v1/app/registration` 发起 `PersonalAgent` 注册，界面只展示公开验证 URL 生成的二维码、用户码和期限。私有 device code 留在后端。
2. 员工扫码确认后，后端按官方间隔轮询取得应用凭据，通过内部 `app.configure` 写入私有 CLI 配置。App Secret 经 stdin 传给 CLI，不进入 argv、日志或界面。实际保存成功后默认固定应用绑定；只有用户明确点击“重新连接飞书”时，内部请求才携带替换标记并允许替换绑定。网络探测失败不能把已保存应用当成未初始化而重复创建。
3. 自动调用 CLI 的非等待授权接口取得员工验证 URL，页面替换为员工授权二维码。后台 CLI 使用 device-code 流程等待同意，核验实际员工、租户和完整权限后固定身份。
4. 重复点击或重新打开页面复用有效二维码；过期、拒绝或终态错误后由用户明确重试。已连接或部分连接状态下的“重新连接飞书”会清理未完成授权，从应用注册二维码开始重新初始化，再进入员工授权；已有机器人配置和记忆数据不受影响。后台临时状态在停用时清理，迟到通知不恢复连接。
5. CLI 负责访问凭据刷新，重启复用本机私有 profile；不维护第二套员工 OAuth 回调或刷新实现。

当前请求并校验 `offline_access`、`search:message`、`im:message`、`im:message.send_as_user`、`im:message.p2p_msg:get_as_user`、`im:message.group_msg:get_as_user`、用于员工身份上传图片和文件的 `im:resource`，以及名称搜索需要的 `im:chat:read`、`contact:user:search`。用户身份发送要求 `im:message` 与 `im:message.send_as_user` 同时具备，不能互相替代。企业策略和员工实际授权仍须满足；扫码不绕过平台权限限制。

飞书显示登录成功不代表全部所需权限已授予。部分授权时，状态查询仍返回已初始化应用、已核验的员工姓名和具体 `missing_scopes`，供界面说明缺权并重新连接飞书；重新连接从应用注册二维码开始，并重新进入员工授权。具备相应查询权限时可以搜索目标；开始处理、发送和投递仍执行完整权限校验，缺权时停止。管理员审批提示仅在飞书要求时适用，不根据本机缺权状态推断企业审批结果。

业务命令固定用户身份，且核对实际登录员工、租户和实例绑定。授权失效、账号变化、权限不足时暂停收发并展示原因。默认不会借用系统当前 profile，也不静默切换 bot 身份。

**凭据存储的实际边界：**HaulBot 自动初始化自己的飞书应用并使用私有 CLI 配置。官方 CLI 的安全存储仍按 App ID + 员工身份命名，Mac 使用系统安全存储与加密文件，Windows 使用 DPAPI；profile 本身不是独立凭据命名空间，不能宣称全部 token 都在插件目录中。接入不读取或接管系统当前 CLI 配置，解除连接时不擅自删除其他程序的凭据。

来源：[CLI 扫码初始化](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/cmd/config/init_interactive.go#L181-L232)、[CLI 非交互授权](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/cmd/auth/login.go#L340-L370)、[CLI 凭据键](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/internal/auth/token_store.go#L47-L69)、[飞书搜索消息](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/search.md)、[用户身份发送权限](https://open.feishu.cn/document/server-docs/im-v1/message/create.md)。

## 6. 会话与可靠性契约

- 首次启用先保存激活时间，再建立历史基线，不自动回复旧消息。每个绑定群用 `im +chat-messages-list` 按时间升序独立翻页，私聊继续用 `im +messages-search`。按消息 ID 回读详情核验，复用同一 SQLite 收件表去重。分页不全、读取失败时保留该会话进度，按目标退避。
- 允许回复的范围必须按机器人明确选择：群聊按 chat ID、私聊按对方 open ID 路由。未选目标、其他联系人的私聊及所选联系人在未选群中的发言不进入 Agent。
- 每个新增目标记录激活时间，重叠轮询不回复激活前的旧消息。入站与待投递消息的 owner 固定；目标移交后不重新运行旧机器人的 Agent，旧 owner 的发送与完成回执不能跨到新 owner。
- 默认处理选定联系人的自然私聊，以及选定群内由真人或其他飞书智能体发送、并明确 `@员工` 的消息。员工手动回复触发原有人工接管机制，HaulBot 自己发送的回声不触发接管。
- 仅在 `smart` 模式下，本人可为指定已绑定群明确设置无需提及本人的长期规则。自该群启用例外起，未提及任何人的普通文本只匹配该群明确允许的例外规则。模型可以按需读取当前群或话题最近最多 200 条消息。无有效匹配继续静默，无法确认、证据不足或规则冲突交给本人决定。只提及他人的消息仍跳过。既有规则不自动扩大范围，删除最后一条例外后该群恢复默认。
- 原始消息 ID、实际发送者、chat_id、thread_id、root/parent 关联保持完整。会话按实例、员工/租户、聊天和话题隔离。
- 来信复用会话模型、人格和知识库。智能草稿、规则命中的自动回复和自动模式在生成群聊、私聊回复时均可召回当前登录账号的私人长期记忆，记忆工具只开放 `search`。处理与发送决策仍由原有规则控制。其他工具限于已授权的本会话读取、知识库、只读业务查询和请求本人决策。禁止来信操作本机、委派任务或改变规则。
- 在 ChatUI 打开机器人会话或从消息中心继续处理时，Core 把当前平台、机器人、会话类型和对象名称作为当轮数据提供给模型。名称仅供识别。数字员工按机器人、租户、员工、聊天和话题核验实际绑定，绑定失效时停止读写，不按群名猜测收件人。
- 绑定群聊或私聊时，查找只返回当前对象，读写留空对象即使用当前会话，有话题时仅访问该话题。管理员、完全权限和同一机器人的其他绑定都不能扩大范围。聊天委托工作台执行的脚本沿用来源会话的限制，飞书 CLI 不能绕过会话工具直接操作聊天。
- 普通「用户聊天」和机器人下的「用户聊天」可按已有权限指定其他会话。数字员工的「用户聊天」默认只查该机器人配置的群和联系人，显式使用 `scope=account` 才搜索员工账号可见范围。独立执行的工作台操作继续按工作台授权处理。
- 同群读取串行，普通轮询最多同时读取 3 个目标。默认每 30 秒增量读取，重叠 3 分钟，每 5 分钟回查最近 15 分钟。重启后逐段追赶，超过 24 小时的缺口告警并重建基线。搜索片段不作为可执行正文。
- 30 秒是检查间隔，私聊搜索索引、网络、排队和模型生成另有耗时。日志只记录收件窗口、数量、过滤原因、回复决策和处理结果，排查时不打印原文或凭据。
- 插件使用真实引用和同一激活期、同会话、同话题最近 8 条文本。规则判断和答复共享补读预算，最多 4 页、每页 1–50 条、总计 200 条且仍受 12000 字符限制，首次补读起 35 秒内可继续读取，规则判断限时 45 秒。可按日期、发言人、关键词缩小结果。模型不提供消息来源或翻页令牌。
- 同一轮同一发送者连续 3 秒内的简短群提及最多合并 3 条。群回复发送前复查最近 50 条消息，遇到本人已回复、原消息不可见或相关新消息时停止发送。智能判断需要重新核实时保留原事项，撤下旧草稿和选项，展示最新补充。本人按当前版本答复，发送前再次检查后续变化。
- 通用定时任务只负责排期、账号和权限核对、唤醒与执行记录。插件根据本人原始指令识别动作，主会话跨到具体群时必须明确命中同一机器人的一个已绑定群。聊天改期时另核对本轮改期指令和原排期。执行受来源与目标两边权限约束。定时检查复用收件流程，既不单独生成回复也不改回复规则。主动发言按原指令核验正文和发送回执。全员提及需按已发消息 ID 回读，核对群、发送人和提及记录。无法确认时保留消息 ID，不自动重发。
- 缺少插件核验记录的旧版数字员工任务暂停并保留历史。本人重新填写指令、核对排期并明确启用后才恢复。
- 恢复已有游标时，成功读完且仍落后于本次检查时间的历史窗口会立即继续；追上后才等待正常检查间隔。窗口继续按时间顺序推进，不丢弃已启用范围内的历史，不跳过分页或降低失败退避与 24 小时缺口门禁。
- 每个机器人通过 `reply_mode` 选择 `smart`（默认）、`off`、`auto`。智能规则存放在现有偏好表中，以登录人、机器人、租户、员工与群或联系人隔离。聊天中设置或删除规则需要核验本人明确要求。设置时默认要求群内提及，只有工具明确申请无需提及且独立核验返回本人原文依据时才登记例外。匹配模型只返回规则标识与原文依据，动作由宿主读取。私聊和提及本人的消息有歧义或规则冲突时交给本人。
- 待回复与普通问题共用 `task`。调用 `report_bot_item` 提问时，宿主把选项和可选的首项推荐理由附到这一条事项。用户点选的文字和自定义输入都走 `answer`，按登录人、事项版本和会话权限在来源会话继续。附件沿用 ChatUI 上传与编号解析机制，附件内容不能授权操作。
- 用户补充作为本机 WebChat 输入运行。原会话为 AI 提供上下文，私有输入、附件引用、工具步骤、处理结果与回执记入登录人可见的插件事件。外部来信只读取同会话已标记的来信和实际发出的正文。未发出时保留原事项供用户继续决定，并撤下旧草稿与旧选项。
- `send` 只接受服务端保存的建议正文，`cancel` 跳过本次来信。AI 按本人要求答复时仍走发送工具和会话审批。Worker 记录 `pending_reply`，通过 `reply.states` 核对人工回复和接管，通过 `reply.decide` 校验账号、原群、话题、机器人和状态。确认发送需要员工身份及有效消息编号。未知结果需人工核实，`archive` 只归档。
- 本机会话的说明、工具输出和回执保留在本机。外部来信的上下文只选取本会话已标记的来信和确认发出的回复。本人直接在本机聊天里要求发送时，按现有工具权限执行，保留登录身份、目标、敏感内容与回执核对，去掉第二次模型授权判断。答卡、待回复审核和定时任务继续按各自原有规则执行。图片和文件先在本地校验后再交给 CLI，禁止上传失败时发送 URL。
- 普通用户聊天和机器人下的用户聊天答卡续办时，Core 核对登录人、原会话与处理中事项。工作台预览、未来任务和规则管理沿用该身份与原会话权限。规则和排期核验只使用本人原始指令与补充，助手的问题不能授权。外部会话的普通任务卡只续办原事项。飞书待回复审核中的“告诉 AI 如何处理”沿用本人对当前会话的规则权限，“发送建议回复”和“不回复”只处理当前来信。群聊答卡点名时，若本轮尚未取成员信息，按同一会话的读取权限核对当前群记录，再执行原有发送审核。

### 必须补齐的处理完成回执

原代码等待消息处理结束后才标记入站完成；HaulBot 当前 `commit_event()` 只入队。直接移植时不能把“已入队”当作“已处理并发送”。需补一个小型的可选宿主回执，覆盖正常完成、被过滤、失败、取消和无可用调度器；不改变未请求回执的平台行为。

发送成功确认与 Agent 处理完成分别关联到原始消息。发送成功要求员工身份和有效的消息 ID。仅明确限流拒绝的自动文本可在幂等窗口内用原键重试。未确认结果须人工核实，不重新执行 Agent 或工具。飞书相同 uuid 的去重窗口为一小时。

来源：[现有事件总线](https://github.com/Hzllo/AstrBot/blob/0e54b7e45d98f4421c6a458735b0406ce6bbe2ce/astrbot/core/event_bus.py#L60)、[内部 Agent 入口](https://github.com/Hzllo/AstrBot/blob/0e54b7e45d98f4421c6a458735b0406ce6bbe2ce/astrbot/core/pipeline/process_stage/method/agent_sub_stages/internal.py#L133)、[发送 uuid](https://open.feishu.cn/document/server-docs/im-v1/message/create.md)。

### 启停契约

系统插件默认内置，但未授权、未配置允许范围时不开始代回复。启动 worker 时先带入完整已启用路由快照，全部 owner 的 Python 适配器注册后再开始派发。停用一个机器人只移除其路由和待处理/投递工作，其他机器人与授权流程继续运行。插件关闭时保留持久化待投递状态，停止共享 worker 与 CLI 子进程；重新启用或重载只恢复用户原先启用的机器人一次。

账号引用保存在插件私有目录的 `account.json`，只包含 CLI 目录和 profile 名称，不复制凭据。已有唯一插件自有的已初始化 profile 时复用其授权和数据库；存在多个候选时明确报错，不猜测员工身份。新安装使用一个稳定 account 目录。机器人名称和 ID 不再决定凭据目录。

复用现有 `terminate_platform` 和 `EventBus.stop_platform` 等原语，补最小宿主暂停/恢复接点及平台初始化状态；不调用删除机器人来模拟暂停。

## 7. 改动范围

| 仓库/模块 | 本期改动 |
| --- | --- |
| Core / `builtin_stars` | Python 插件、平台适配器、消息事件、原源码移植的 worker 与来源说明 |
| Core / 平台和事件生命周期 | 可选处理回执；插件启停时的自有实例暂停、恢复、注销与取消 |
| Core / WebUI 与 API | 动态类型显示名、员工授权引导/状态、缺失平台插件提示；复用当前机器人与配置档案入口 |
| Desktop / 资源准备 | 在复制后的资源目录准备固定版本 Node 与飞书 CLI；避免修改固定 Core checkout |
| Desktop / 资源校验与签名 | 将新增可执行文件、worker 源码与实际依赖纳入同资源根校验；Mac 嵌套签名后生成最终二进制摘要，再编入壳 |
| Desktop / 构建记录与退出 | 记录随包 Node/CLI 的版本、架构、来源、摘要；覆盖 Windows 安装清理及 Mac 子进程退出 |

现有桌面打包会复制整个 `astrbot` 目录，插件源码可随 Core 打包；但原安装包只有 CPython，Node 和 CLI 必须新增。生成的运行时二进制留在构建资源中，不提交进业务 Git 历史。

Node 建议固定为当前桌面构建使用的兼容版本 `24.13.0`；CLI 固定 `1.0.100`。原项目所需 Node 最低版本为 22.13.0。只准备移植模块实际需要的依赖，纯用户轮询不带入原有多渠道 SDK 集合。

本期保持两个产品仓库，不增加第三个产品仓库。后续同事源码更新通过明确选择提交、在需求分支更新移植模块并复审；不在安装时自动拉取原仓库代码。

## 8. 实施顺序与验收

1. 同步两仓最新 `master`，创建二期需求分支并保存本方案和移植来源。
2. 编写必要行为测试，抽取并复制原飞书模块，完成 CLI 授权与用户身份收发 worker。
3. 完成 Python 适配器、内部 Agent 链路、处理回执、会话隔离、发送确认和启停收尾。
4. 完成插件默认展示、机器人新类型与授权状态界面。
5. 运行相关单元与构建检查，安排独立需求/规范复审，修复后重新验证失败项。
6. 提交并推送需求分支，以固定 Core SHA 构建 macOS arm64 DMG；可以按已授权的本地构建流程执行，保留资源、源码洁净与签名门禁。
7. 构建失败读取日志并回到需求分支修复；成功核对安装包摘要、构建记录、固定源码提交与对应源码归档。
8. 仅交付 DMG，不进行界面操作、真实员工账号授权或业务消息代发。目标租户的实际扫码和收发由用户验收。

验收重点：默认插件与新类型可见；一次授权供 A/B/C 共用；群名、人名搜索选择；名称修改不影响 ID 和历史；A/B 分别处理目标群，C 仅处理目标联系人的私聊；冲突在保存前拒绝；分别绑定 Agent 配置档案；新增范围不回复旧消息；重启和发送失败不重复运行 Agent；停用 A 不影响 B/C；授权失效提示重新授权。内置运行时不要求用户另装 Node/CLI。

## 9. 已知限制与后续确认项

- 飞书应用后台权限、企业管理员策略和外部/跨租户会话限制仍约束实际收发。公开 API 支持用户身份并不等于任意好友、外部群均可直接操作；限制透明显示，不切换身份。
- 搜索不是有严格实时保证的增量事件流；轮询与恢复范围会在界面和说明中如实描述。
- 应用由扫码初始化；接入真实账号时由员工本人同意权限并选择自动处理的聊天范围。本轮编码与测试不需要真实 Secret 或员工 Token。
- 本期先验收文本、富文本/引用及图片、文件的员工消息闭环。语音/视频等能力按 HaulBot 配置与跨平台可用组件提供，不把原项目的 Mac 专属命令作为 Windows 默认依赖。
- 用户已授权源码移植和实施；上述限制不是重复索取源码授权或暂停工作的理由。

本次调研仅静态读取源码、官方文档和工作流状态，未运行同事项目、登录飞书或发送消息。后续实施的实际完成情况另据提交、检查与安装包产物记录。

## 10. 实施集成协议

插件名 `haulbot_feishu_employee`，平台类型 `feishu_employee`。私有 worker 入口为插件目录内的 `worker/main.mjs`；生成的可执行文件位于同插件的 `runtime/`，不提交二进制。

- 请求为 `{id, method, params}`；响应为 `{id, ok, result}` 或 `{id, ok:false, error:{code,message}}`；通知为 `{event, data}`。一行一个 JSON；stdout 只承载协议，stderr 为日志。
- 方法为 `configure`、`routes.configure`、`targets.search`、`app.configure`、`auth.start`、`auth.status`、`start`、`stop`、`group.reconcile`、`reply.context`、`send`、`complete`、`shutdown`。`auth.start` 返回验证 URL/用户码/期限，员工 device-code 保持在 worker 内；后台继续授权，`auth.status` 查询进展。
- `configure` 接收受宿主控制的 `cli_path`、`data_dir`、`profile`、完整 `routes` 和内部检查间隔 `poll_interval_ms`；默认间隔 30000 毫秒。每条路由包含 `bot_id`、`reply_mode`、`group_chat_ids` 和 `private_user_ids`。宿主从当前有效规则生成可选的 `unmentioned_group_ids`，仅允许 `smart` 模式下已绑定群的子集。`routes.configure` 原子替换快照，不新建轮询或中止其他机器人的 CLI。尚无应用时返回 `unauthorized`、`app_ready:false`。
- `targets.search` 接收 `kind`（group/user）、`query`、`page_token`，返回安全搜索元数据；群查询最多 64 字符、人名最多 50、分页 token 最多 4096。所有业务命令固定员工身份，不接受客户端传入 CLI 参数或凭据。
- `app.configure` 接收后端扫码获得的 `app_id`、`app_secret`，以及仅由“重新连接飞书”链路传入的内部 `replace` 标记，用于安全初始化或明确替换应用绑定；界面不得调用此内部方法或获得其凭据。
- 状态结果包含 `status`、`app_ready`、`account`、`scope`、`missing_scopes`、`last_error`。状态采用 `unauthorized`、`authorizing`、`authorized`、`running`、`stopped`、`error`；`account` 包含实际 `open_id`、`tenant_key` 和可用的 `name`。缺权时 `auth.status` 返回 `unauthorized` 和已知缺失权限，保留 `app_ready:true`，使员工能够补授权；操作方法仍以 `MISSING_SCOPE` 拒绝执行。
- 已鉴权的全局插件 API 为 `GET /haulbot_feishu_employee/account`、`POST /haulbot_feishu_employee/authorize`、`GET /haulbot_feishu_employee/targets?kind=group|user&query=...&page_token=...` 和 `POST /haulbot_feishu_employee/validate`。状态额外包含 `authorization:null` 或 `{stage,verification_url,user_code,expires_in}`；stage 为 application 或 employee。targets 返回 `{items:[{id,name,description}],has_more,page_token}`；validate 返回最终六字段配置 `data.config`。保持 `{status:"ok",data:...}` 包装，不保留按 bot_id 授权的旧接口。
- `inbound` 通知的 data 包含固定 `bot_id`、原始 `message_id`、`chat_id`、`chat_type`、私聊 `peer_id`、`message_type`、`content`、`sender_id`、`sender_name`、`create_time`、`self_id`、`tenant_key`、`thread_id`、`parent_id`、`root_id`、`mentions:[{id,name}]`、`attachments:[{type,path,name}]`；缺失的可选字段为空。`content` 保留飞书消息正文 JSON 字符串。引用消息可读取时附带 `reply:{message_id,sender_id,sender_name,content,message_type}`，映射成真实 `Reply` 组件；无权限或已撤回时不伪造引用正文。
- `send` 接收固定 `bot_id`、`kind`（text/image/file）、`chat_id`、可选 `peer_id`、`chat_type`、`thread_id`、`reply_to`、`inbound_id`、`idempotency_key` 以及 `text` 或 `path`。响应返回实际飞书 `message_id` 与 `identity:user`。发送前重新核验员工、租户、全部权限、owner 和目标；私聊主动发送仅允许持久化记录中已知的 bot/chat/thread/peer 组合。
- `group.reconcile` 校验员工、租户、机器人和群归属后调用日常收件流程。`reply.context` 仅在原消息已派发且仍归当前机器人处理时从原会话或话题读取，禁止跨目标。
- `complete` 接收固定 `bot_id`、`message_id`、`outcome`（completed/failed/cancelled/pending_reply）和可选错误摘要。只有宿主实际处理结束才确认；已有发送结果失败时重试发送，不重新运行 Agent。移除单机器人时取消自己的任务，迟到回执不得恢复已取消工作。
- Python 消息事件入队前调用 `event.request_processing_receipt()` 获得 `Future[None]`，再使用现有 `commit_event()`；宿主在成功/过滤时完成 future，失败时设异常，取消时取消 future。不请求回执的原有平台保持现有行为。
- 宿主平台管理器提供只读 `initialized` 状态及 `suspend_platform(platform_id)`、`resume_platform(platform_config)`，供本插件调用已有停止/恢复原语；不改变既有 `terminate_platform` 的业务语义。
