# HaulBot 消息中心、今日提醒与会话权限

| 旧入口 | 新入口 |
| --- | --- |
| 聊天侧栏 → 消息中心、今日提醒 | 主导航 → 清单 → 驾驶舱下方的两个独立页面 |
| 聊天顶栏 → 会话权限 | 输入框底部 → 麦克风右侧的权限菜单 |
| 消息中心 → 编辑后发送 | 告诉 AI 如何处理，或直接发送建议回复 |
| 消息中心 → 已完成 | 已结束，区分执行成功、失败和已核实归档 |
| 输入框上方的「需要你」提示条 | 自动展开的操作卡，可直接批准一次、拒绝或答复 |
| 未来任务 → 任务列表 | 未来任务 → 待执行、执行记录 |
| 新建 → 只添加到今日提醒 | 新建 → 任务需求、执行时间、执行会话 |

确认今日提醒只移除该条提醒。聊天内和消息中心共用同一条审批或问题。

未来任务到点按原会话权限执行。一次性任务和每次周期执行都有独立记录。飞书群发以发送回执为准，结果不明时请核实后再操作。已安装版本保存过仅供本人查看的 `reminder_title` 计划。升级时停用并保留这些计划，防止把旧内容自动外发。当所有支持的升级来源均已停用或删除这类计划后，移除启动检查。

- 机器人问题可带选项和推荐理由。自定义回复支持文字、图片和文件，也可以只交附件给 AI。
- 处理过程与飞书回执显示在原会话。运行结束时结果未知的事项进入「需要你」，核实后可归档，不会自动重发。
- 审批卡先展示业务摘要，工具名和脱敏参数移到「操作详情」。外发仍显示收件人和内容。
- 审批时提交自定义回复会取消旧操作，AI 在原会话按新要求继续处理。新操作仍需遵守会话权限。
- 原固定三分钟审批改为 **助手配置 → AI → 通用设置 → 消息处理 → 操作审批限时**。默认不限时，开启后可以设置分钟数。新设置只影响新申请。
- 飞书数字员工可选智能判断、不回复或自动回复。需要决定的来信作为普通消息出现在消息中心。聊天里的查询结果和操作说明保留在本机。

测试包 Build 2 已保存收件箱消息。`master` 的表已有建议选项和原消息投递信息，本次新增可为空的推荐理由。启动时仅补齐缺少的列，保留原消息。所有受支持的升级来源都包含这些列后移除检查。

## Inbox, today’s reminders and action permissions

| Previous entry | Current entry |
| --- | --- |
| Chat sidebar → Inbox and Today’s reminders | Main sidebar → List → Two separate pages below Cockpit |
| Chat header → Action permissions | Message box → Permission menu beside the microphone |
| Inbox → Edit reply | Tell AI what to do or send the suggested text |
| Inbox → Completed | Finished, with separate success, failure and archived results |
| Needs you banner | A card opens above the message box with Allow once, Reject or a reply field |
| Future Tasks → Task list | Future Tasks → Scheduled and Run history |
| New Task → Only add to today’s reminders | New Task → Instructions, schedule and target conversation |

Acknowledging a reminder removes only that reminder. Chat and Inbox share each request and its outcome.

Scheduled actions respect the original chat’s permissions. Every run has a separate record. Check unconfirmed Feishu messages in the original chat before retrying. Installed builds saved private schedules with `reminder_title`. Upgrades disable and retain them to prevent unintended delivery. Remove the startup check once all supported upgrade sources have disabled or removed these schedules.

- Questions can offer options and a reason for the recommended choice. Custom replies accept text, images or files, including files alone.
- The source chat shows tool activity and Feishu receipts. An interrupted action with no verified result moves to Needs you for manual verification. Archiving never repeats it.
- Approval cards show a summary. Expand Action details for the tool name and redacted parameters. Outgoing messages still show the recipient and content.
- A custom reply cancels the pending action and resumes the original conversation. New actions still follow the chat’s permissions.
- The fixed three-minute approval window moves to **Assistant settings → AI → Common Settings → Message Handling → Limit approval time**. The default is unlimited. Choose a duration in minutes for new requests.
- Feishu employee bots support Smart, No replies and Automatic. Pending replies appear as ordinary Inbox messages. Local queries and instructions stay in ChatUI.

Test Build 2 already stores inbox items. The `master` schema includes suggestions and delivery. This update adds an optional recommendation reason. Startup adds only missing columns and preserves existing items. Remove the check once all supported upgrade sources include these columns.
