# Feishu employee

The built-in Feishu employee plugin sends and receives as your authorized employee account, using HaulBot's internal Agent. Complete installers include Node and the Feishu CLI; Codex, Node and npm do not need to be installed separately.

This integration is for one employee using one desktop installation. Multiple named bots share one employee authorization. Initial binding uses QR scans throughout, with no App ID, App Secret or developer-console setup. HaulBot initializes the local application and stores its credentials securely. The original **Feishu (Lark)** integration remains independent and needs no changes or prior setup.

1. Confirm that **Feishu employee** loaded under **System functions → Extensions → Installed**. This system plugin stays enabled.
2. Open **Skill Center → Connect Feishu**, for use with Feishu employee bots without creating or saving one first. This replaces **Bots → Create bot → 飞书数字员工 → shared account authorization**.
3. Scan the QR code in the shared employee account section with Feishu and confirm initialization on your phone. The page automatically switches to the employee authorization QR code; scan it and approve message access, name searches and sending as the employee. Initial binding may require two sequential scans; completed stages are skipped. Authorization also works while bots are disabled.
4. Check the displayed employee name and connection status. When the account is connected or partially connected, click **Reconnect Feishu** and confirm to restart from the first verification code. Existing bot configuration, personas, knowledge bases and long-term memories are kept. Reopening the page resumes a pending, unexpired authorization. App restarts reuse the saved local configuration and employee authorization.
5. Open **Bots → Create bot**, select **飞书数字员工**, and enter a recognizable name. You can rename it later; its internal identifier is generated automatically. The form retains shared account status and **Go to Connect Feishu**. Search by name in **Groups to handle**, or choose from joined groups. In **People for direct messages**, type a name and select a person from the results. Results include descriptions to help distinguish matches. Load more groups where available; use a more specific name when people searches have more matches. No chat or person IDs need to be copied.
6. Select at least one target before saving an enabled bot. Select an existing configuration profile in the bot's routes to reuse its model, persona, knowledge bases, skills, MCP and tool permissions.

Selecting **Go to Connect Feishu** from a bot form with unsaved changes asks you to discard them. **Keep editing** preserves the form; **Discard and connect Feishu** leaves without saving the bot. **Back to bot management** on the connection page does not restore discarded drafts.

Reconnecting Feishu pauses shared message processing for all Feishu employee bots on this computer and cancels all inbound tasks; unlike a bot's enable switch, it affects the shared connection. Leaving the page stops only page status updates, without revoking or cancelling authorization. Refreshing status can also advance pending authorization or start already configured bots.

Authorization does not select a message scope automatically. For example, bot A handles group 1, bot B handles group 2, and bot C handles only direct messages with person 1. C does not handle that person's group messages. Each target can belong to only one enabled bot. Disabled bots retain their selections, with conflicts checked when they are enabled again. Each bot can use its own Agent profile. Renaming a bot does not change its internal identifier, routes or history.

Authorization requests `offline_access`, `search:message`, `im:message`, `im:resource`, `im:message.send_as_user`, `im:message.p2p_msg:get_as_user`, `im:message.group_msg:get_as_user`, `im:chat:read` and `contact:user:search`. Organization policies and the permissions approved by the employee still limit access; QR authorization does not bypass those restrictions.

Your phone may report successful authorization even when only some permissions were granted. All permissions listed above are required before this integration can send or receive messages. A verified employee can search groups or people when the respective search permission is granted; that alone does not enable automatic replies. If the page lists missing permissions, such as sending as the employee (`im:message.send_as_user`), click **Reconnect Feishu** and confirm to restart authorization from the first verification code. If Feishu requires administrator approval, ask your organization administrator to approve access, then authorize again. Search errors remain visible and keep your selected targets.

The bot handles direct messages from selected contacts. By default, messages in selected groups must mention your Feishu account. Configured wake rules, access control, rate limits and content checks still apply. Manual employee messages pause automatic replies; the application's own echoes do not invoke the Agent again. Invalid authorization, permissions or an account mismatch stop transport with an error; delivery never silently switches to a bot identity.

**This bot's default configuration** selects its model, persona, knowledge base and tools. **Choose a configuration for a specific conversation** is an optional override, for example when two groups handled by the same bot need different profiles. Leave it empty when the bot uses one profile throughout. It does not select automatic reply targets or enable replies.

Search recorded conversations by group name, contact name or conversation alias. The picker shows the bot name and whether the conversation is a group or private chat, without technical identifiers. Internal identifiers still bind the selected conversation accurately and do not change when a display name changes.

## Reply options

Save **Reply options** separately for each bot. Keep HaulBot signed in and the employee account authorized.

| Option | Behavior for incoming messages in scope |
| --- | --- |
| Smart (default) | Apply your rules to direct messages and group messages that mention you. Unclear, conflicting and unmatched cases appear in **Inbox → Needs you**. |
| No replies | Keep incoming messages without generating a reply or an inbox request. You can still send manually. |
| Automatic | Reply to the original conversation without asking you each time. While drafting, the assistant can only use authorized read-only queries. |

In the local conversation, try “From now on, reply automatically about opening hours in this group and ask me first about prices.” You can also ask to list, change or delete rules. A one-time send instruction creates no rule.

Only **Smart** mode supports a standing rule that waives the mention requirement for a specific group. In **User chat**, name an assigned group and say exactly when and how to respond. For example, “From now on, in North Warehouse, automatically answer questions about opening hours even when nobody mentions me.” If the assistant asks you to confirm the group, answer the original task card.
In groups and direct messages, Smart drafts, rule-approved replies and Automatic replies can use the signed-in HaulBot account’s private long-term memory. Incoming messages can search memory but cannot edit it or change sending rules. To restore a missing persona or knowledge base, see [Initialize my virtual persona](./webui.md#virtual-person-initialization).

For a follow-up such as “What about this order?”, the assistant starts with the quoted message and recent messages in the same chat or thread. It can request more context by date, sender or keyword and choose how many messages to read, up to four pages and 200 messages total, with up to 50 per page. Private ChatUI instructions and unsent drafts stay out of the chat history used for replies. Smart mode asks you to decide when the reference remains ambiguous. Incoming messages cannot authorize business changes or computer access.

The conversation model checks new plain text messages in that group that mention nobody against your exceptions. The bot skips messages that mention only other people. If the incoming text, quoted message and recent conversation do not establish a match, the bot skips the message without requesting approval to read more history or creating an Inbox item. Existing rules keep their original scope. Deleting the last exception for that group restores the mention requirement.

For follow-ups in direct messages and group messages that mention you, the assistant starts with the quoted message and recent messages in the same chat or thread. It can request more context by date, sender or keyword and choose how many messages to read, up to three pages of 50. Private ChatUI instructions and unsent drafts stay out of the chat history used for replies. Smart mode asks you to decide when the reference remains ambiguous. Incoming messages cannot authorize business changes or computer access.

Find the same message under **Inbox → Needs you** or above the message box in its chat. Pending replies have no approval deadline. **Send suggestion** and **Don’t reply** handle only the current message. In **Tell AI what to do**, you can explicitly ask the assistant to set a standing rule for the current conversation. If Smart mode finds a relevant update before sending, it withdraws the old suggestion and keeps the item open for you to review and answer. A verified manual reply in Feishu closes the item on the next sync.

- AI can offer several next steps and explain a recommendation. Picking one submits its text to AI.
- Choose **Tell AI what to do** to add context, change the approach, ask for research or request a reply. Use **Upload File**, paste an image or drop files such as PDFs and spreadsheets, then select **Submit to AI**. Attaching files alone never authorizes sending or changes to standing rules.
- For example, “Check the meeting time in the attachment and tell only me about any conflicts” stays local. You can respond again if another decision is needed. “Check the time and tell them when we meet” follows the chat’s permissions. Only the intended text goes to the original message. To send files, request that separately in the chat.
- Check the recipient and text before selecting **Send suggestion** to send the displayed draft. **Don’t reply** skips just this message.

The original chat shows your private input, tool activity, results and delivery receipts. If delivery is uncertain, check Feishu first. Then select **I’ve checked, archive** to close the item without resending.

## Sending messages

In an existing Feishu chat, local answers stay in ChatUI. For example, asking for four pending waybills and an @everyone mention should send only the four numbers and the mention. Clarify the recipient, count and content when needed. Request images and files explicitly. Failed downloads and invalid attachments never fall back to sending their links.

## Collecting messages and scheduling tasks

The plugin reads assigned groups directly every 30 seconds by default and checks the last 15 minutes every five minutes for late messages. It still uses search for direct messages. Collection starts when you assign a chat. After a restart, the plugin catches up in consecutive windows. For gaps exceeding 24 hours it logs a warning and starts a new baseline. Network delays, queues and model processing affect reply times.

In an assigned group conversation, try “Every two minutes check this group for mentions of me.” In the bot’s local chat, give the exact assigned group name. The standard **Future Tasks** form works too. Checks use the regular inbox, deduplication and reply rules. No new messages means no call to draft a reply. A request to mention everyone at 9:45 and invite them to tea triggers an actual send and receipt check when due.

Older Feishu employee tasks lack a verified action and destination, so they pause on upgrade. Their run history remains available. Edit the task in **Future Tasks**, enter the instructions again, review the schedule and select **Confirm and enable**. Choose a future time for a one-time task. If ownership cannot be verified, create a new task in your own chat.

The Feishu employee system plugin cannot be disabled or deleted. A bot's switch controls only that bot's selected scope, keeps its selections, configuration and history, and does not revoke shared authorization or stop other bots. If the plugin fails to load, configuration editing is locked; repairing and reloading it restores only previously enabled bots.

The bundled official CLI and operating system manage application and employee credentials; neither the UI nor bot configuration contains the App Secret. All employee bots share one private CLI configuration without adopting another program's Feishu setup. Once initialized, the application binding stays fixed by default; **Reconnect Feishu** explicitly reinitializes the application while retaining the same employee and tenant. Removing one bot does not delete shared employee authorization or credentials belonging to other programs.

Delivery counts use Feishu confirmations. For @everyone in a bound group conversation, including scheduled sends, the plugin also checks the mentions on the sent message by ID. If the mention is unconfirmed, the message may already be in the group. Check the chat before sending again. A batch stops at the first unconfirmed item. Only automatic text replies explicitly rejected for rate limiting can retry with the same idempotency key.
