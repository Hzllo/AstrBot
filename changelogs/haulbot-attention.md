# HaulBot 消息中心、今日提醒与会话权限

| 旧入口 | 新入口 |
| --- | --- |
| 聊天侧栏 → 消息中心、今日提醒 | 主导航 → 清单 → 驾驶舱下方的两个独立页面 |
| 聊天顶栏 → 会话权限 | 输入框底部 → 麦克风右侧的权限菜单 |
| 输入框上方的「需要你」提示条 | 自动展开的操作卡，可直接批准一次、拒绝或答复 |

确认今日提醒只移除该条提醒。聊天内和消息中心共用同一条审批或问题。

- 机器人问题可直接点选建议，也可自定义回复。
- 审批卡先展示业务摘要，工具名和脱敏参数移到「操作详情」。外发仍显示收件人和内容。
- 审批时提交自定义回复会取消旧操作，AI 在原会话按新要求继续处理。新操作仍需遵守会话权限。
- 原固定三分钟审批改为 **助手配置 → AI → 通用设置 → 消息处理 → 操作审批限时**。默认不限时，开启后可以设置分钟数。新设置只影响新申请。
- 飞书数字员工可选智能判断、不回复或自动回复。需要决定的来信作为普通消息出现在消息中心。聊天里的查询结果和操作说明保留在本机。

测试包 Build 2 的收件箱表已落盘。升级时补齐建议选项和原消息投递信息两列，保留原消息。待所有受支持的升级来源均包含这两列后，移除检查。

## Inbox, today’s reminders and action permissions

| Previous entry | Current entry |
| --- | --- |
| Chat sidebar → Inbox and Today’s reminders | Main sidebar → List → Two separate pages below Cockpit |
| Chat header → Action permissions | Message box → Permission menu beside the microphone |
| Needs you banner | A card opens above the message box with Allow once, Reject or a reply field |

Acknowledging a reminder removes only that reminder. Chat and Inbox share each request and its outcome.

- Bot questions support suggested and custom replies.
- Approval cards show a summary. Expand Action details for the tool name and redacted parameters. Outgoing messages still show the recipient and content.
- A custom reply cancels the pending action and resumes the original conversation. New actions still follow the chat’s permissions.
- The fixed three-minute approval window moves to **Assistant settings → AI → Common Settings → Message Handling → Limit approval time**. The default is unlimited. Choose a duration in minutes for new requests.
- Feishu employee bots support Smart, No replies and Automatic. Pending replies appear as ordinary Inbox messages. Local queries and instructions stay in ChatUI.

Test Build 2 already stores inbox items. Core adds the suggestions and delivery columns at startup and preserves existing items. Remove the check once all supported upgrade sources include both columns.
