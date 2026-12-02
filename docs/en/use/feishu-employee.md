# Feishu employee

The built-in Feishu employee plugin sends and receives as your authorized employee account, using HaulBot's internal Agent. Complete installers include Node and the Feishu CLI; Codex, Node and npm do not need to be installed separately.

This integration is for one employee using one desktop installation. Initial binding uses QR scans throughout, with no App ID, App Secret or developer-console setup. HaulBot initializes the local employee application and stores its credentials securely. The original **Feishu (Lark)** integration remains independent and needs no changes or prior setup.

1. Enable **Feishu employee** under **Extensions → Installed**.
2. Open **Bots → Create bot**, select **飞书数字员工（员工账号）**, then save and connect.
3. Scan the QR code in connection settings with Feishu and confirm initialization on your phone. The page automatically switches to the employee authorization QR code; scan it and approve message access and sending as the employee. Initial binding normally requires two sequential scans, without copying application credentials.
4. Check the displayed employee and tenant after authorization. Retry scanning after expiry or denial; reopening the page resumes a pending, unexpired authorization. App restarts reuse the saved local configuration and employee authorization; scan again when authorization expires.
5. Select an existing configuration profile in the bot's routes to reuse its model, persona, knowledge bases, skills, MCP and tool permissions.

Binding does not enable automatic replies by default. Turn on **Allow the internal Agent to reply to my Feishu messages automatically** and save, or enter allowed Feishu `chat_id` values under **Advanced settings (optional) → Handle only these chat IDs**. Authorization requests `offline_access`, `search:message`, `im:message`, `im:resource`, `im:message.send_as_user`, `im:message.p2p_msg:get_as_user` and `im:message.group_msg:get_as_user`. Organization policies and the permissions approved by the employee still limit access; QR authorization does not bypass those restrictions.

Your phone may report successful authorization even when only some permissions were granted. All permissions listed above are required before this integration can send or receive messages. If the page lists missing permissions, such as sending as the employee (`im:message.send_as_user`), click **Scan to authorize again** to grant them. If Feishu requires administrator approval, ask your organization administrator to approve access, then authorize again.

Natural direct messages and real group mentions of the employee within the allowed scope enter the normal message pipeline. Configured wake rules, access control, rate limits and content checks still apply. Manual employee messages pause automatic replies; the application's own echoes do not invoke the Agent again. Invalid authorization, permissions or an account mismatch stop transport with an error; delivery never silently switches to a bot identity.

First activation establishes a history baseline without replying to old messages. Polling normally checks every 30 seconds; search indexing, network, queueing and model time add latency. Text, images and files use ordinary employee messages; model streaming is collected before delivery. Chats and threads keep separate context under the authorized employee and tenant. Inspect history under **Data & Logs → Conversations**; it is not automatically added to or shared with the ChatUI sidebar.

Disabling the system plugin stops employee transport while preserving configuration and history. A bot's switch controls its connection. Missing platform plugins lock configuration editing; re-enabling restores only previously enabled connections.

The bundled official CLI and operating system manage application and employee credentials; neither the UI nor bot configuration contains the App Secret. This integration uses its own private CLI configuration without adopting another program's Feishu setup. Once initialized, the application binding is fixed; reauthorization must retain the same employee and tenant. Removing the connection does not delete credentials belonging to other programs.

Delivery uses persisted state and stable idempotency keys. A failed delivery retries saved output without rerunning the Agent or tools. Feishu's idempotency window and process crash boundaries prevent a universal exactly-once guarantee; inspect Feishu and conversation history before manually retrying an uncertain message.
