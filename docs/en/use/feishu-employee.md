# Feishu employee

The built-in Feishu employee plugin sends and receives as your authorized employee account, using HaulBot's internal Agent. Complete installers include Node and the Feishu CLI; Codex, Node and npm do not need to be installed separately.

1. Prepare a dedicated Feishu application with message search/read and user message sending permissions. Candidate scopes are `offline_access`, `search:message`, `im:message`, `im:message.send_as_user`, plus `im:message.p2p_msg:get_as_user` and `im:message.group_msg:get_as_user` where needed. Organization policies and the employee's actual authorization still apply.
2. Enable **Feishu employee** under **Extensions → Installed**.
3. Open **Bots → Create bot**, select **飞书数字员工（员工账号）**, and enter the App ID and App Secret. Set explicit allowed `chat_id` values; enable processing all accessible chats only if you intend that scope. The default empty scope does not automatically reply anywhere.
4. Save and enable the bot. In its connection settings, select **Authorize / reauthorize employee**, open the provided Feishu authorization page, and approve as the employee. Return to inspect the actual account, tenant and authorization status; use **Refresh status** if needed.
5. Select an existing configuration profile in the bot's routes to reuse its model, persona, knowledge bases, skills, MCP and tool permissions.

Natural direct messages and real group mentions of the employee within the allowed scope enter the normal message pipeline. Configured wake rules, access control, rate limits and content checks still apply. Manual employee messages pause automatic replies; the application's own echoes do not invoke the Agent again. Invalid authorization, permissions or an account mismatch stop transport with an error; delivery never silently switches to a bot identity.

First activation establishes a history baseline without replying to old messages. Polling normally checks every 30 seconds; search indexing, network, queueing and model time add latency. Text, images and files use ordinary employee messages; model streaming is collected before delivery. Instances, employees/tenants, chats and threads have separate context. Inspect history under **Data & Logs → Conversations**; it is not automatically added to or shared with the ChatUI sidebar.

Disabling the system plugin stops all its employee instances while preserving configuration and history. A bot's switch controls only that instance. Missing platform plugins lock configuration editing so credentials are never rendered as ordinary fields without their schema. Re-enabling restores only previously enabled instances.

Use a dedicated HaulBot Feishu application where possible. CLI secure storage is keyed by App ID and employee identity; separate profiles do not isolate shared credentials from other programs using the same identity. Removing an instance does not delete shared credentials. Per-instance transport data resides in HaulBot's plugin data directory, while the official CLI and operating system manage credentials.

The App ID is fixed once an instance's worker is first configured, even if employee authorization is incomplete. Changing the App ID requires a new bot instance; reauthorization and App Secret updates for the same App ID remain supported to protect shared credentials.

Delivery uses persisted state and stable idempotency keys. A failed delivery retries saved output without rerunning the Agent or tools. Feishu's idempotency window and process crash boundaries prevent a universal exactly-once guarantee; inspect Feishu and conversation history before manually retrying an uncertain message.
