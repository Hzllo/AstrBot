# WebUI

The HaulBot admin panel features plugin management, log viewing, visual configuration, statistics viewing, and more. See the [HaulBot guide](./haulbot.md) for preview installation, update checks and source access.

Overview no longer displays resource cards. **System Settings → About** retains the brand, version and changelog without official documentation, FAQ, GitHub or source links. Plugin logos fit their square containers without cropping.

Open **System Settings → About → Changelog** to read the bundled HaulBot release notes offline, starting with v4.30.4. The dialog opens the release marked **Latest**. Use **Select Version** to switch to another bundled release.

## Navigation and Previous Entry Points

The main sidebar’s **List** contains Overview, Chat, Cockpit, Inbox, Today’s reminders and My assistants, in that order. System functions contains Assistant settings, Skill Center and Data & Logs. Extensions support collapsing, pinning and grouping by plugin.

| Previous entry point or name | Current entry point |
| --- | --- |
| Update AstrBot / update WebUI separately | Options → Update HaulBot → Download installer |
| Welcome / Welcome page | Overview (the `/welcome` URL remains available) |
| Top bar → Chat | List → Chat |
| Inbox → Edit reply | **Tell AI what to do** continues in chat. **Send suggestion** sends the displayed draft. |
| Inbox → Completed | **Finished** lists successes, failures and verified archives. |
| Chat sidebar → Inbox | List → Inbox (`/inbox`) |
| Chat sidebar → Today’s reminders | List → Today’s reminders (`/today-reminders`) |
| Chat header → Action permissions beside the model | Message box → Permission menu beside the microphone |
| Needs you banner above the message box | Approval or reply card above the message box |
| Chat header → Bot; Chat sidebar → Bot | Chat sidebar → Back to home below New chat; dual sidebars and mobile drawers retain their return controls |
| Chat sidebar → Model Configuration | Removed; models are provided centrally by TMS. The **Configure models** entry in the message box remains |
| System → Providers, Extensions, Data & Logs | System functions → Providers, Extensions, Data & Logs |
| Bots → Create bot → 飞书数字员工 → shared account authorization | System → Connect Feishu; no bot needs to be created or saved |
| Providers → Add Provider → Agent Runner | Config → Select a profile → AI → `…` beside the AI heading → Change execution mode |
| Providers → Decision (after Chat Completion) | Providers → Decision (balance-scale icon, between Text to Speech and Embedding) |
| Providers → Model configuration → Custom request body parameters → Modify | Providers → Model configuration → Advanced Configuration... → Custom request body parameters → Modify (Reasoning Effort appears in the main model dialog) |
| Data / Dashboard | Data & Logs → Statistics |
| Conversation Management / Conversations | Data & Logs → Conversations |
| Logs / Console | Data & Logs → Logs |
| Trace | Data & Logs → Trace |
| Config → Normal Config | Config → Select a profile |
| Config → System Config | System Settings → General, Appearance, Network, or Security, depending on the setting |
| Commands / Command Management | Extensions → Handlers → Command |
| Standalone MCP / Skills entries | Extensions → MCP Servers / Skills |
| Extensions → Account settings (Kunyun) | Skill Center → Plugins → External System Connector → gear icon (Extension Config) |
| System Settings → General → Cache → Export diagnostics | System Settings → Maintenance → Diagnostics → Export diagnostics |
| System Settings → Appearance → Customize Sidebar | Removed; the sidebar uses the default menu layout |
| Custom Rules / Session Management | Config → Manage session mappings; old links redirect automatically |
| Future Tasks / SubAgents | Extensions → Future Tasks → Scheduled and Run history. Subagents are under Config → AI → Capabilities → Subagents |
| New Long-term Memory entry | Extensions → Long-term Memory, below Future Tasks and above System Settings |
| Long-term Memory → Filesystem → Team knowledge (dedicated list) | Long-term Memory → Filesystem → Shared resources (standard OpenViking directory) |
| New virtual persona initialization | Connect Feishu → Initialize my virtual persona |

Old log, trace, conversation, and statistics URLs still redirect to the corresponding tabs. Agent runners are now saved in each profile; they are no longer created as model providers. See [Agent Execution Mode](./agent-runner.md) for the setup steps.

## Overview and current account

Select **Overview** in the sidebar to see **Hugo Technology**, the logistics-team assistant introduction and “Make every shipment feel effortless.” The status at the top right, today's Token usage, messages, active sessions and system resources use actual runtime data. Content sits in one rounded glass panel with visible space around its edges; use the existing top-right theme menu to switch between light and dark.

On wide windows, **Current account** places account details on the left and permissions on the right; narrow windows stack them. Details retain the name, login account, account type, sign-in time and expiry time. **TMS user ID** stays hidden until you select **Show**, after which you can copy it. The permission section shows the actual count: select **Show** to see all issued permissions or **Hide** to collapse them. Counts are not limited to design examples. A local emergency account displays its corresponding account notice.

## Custom workbench {#custom-workbench}

In a local user chat, including sessions in the sidebar Bots group, ask the AI to create a small app with a page and scripts. External chats such as Feishu cannot create or save apps.

1. Open the draft preview in the chat workbench. The AI chooses a method for each goal based on existing permissions. It can run an authorized live test in a test environment, use a tool’s dry run mode where available, or check sample data. Both previews and saved pages follow the main interface’s light or dark theme.
2. Review the method and result for each goal and the reasons any goals failed or remain unverified. For example, checking selected order IDs, a booking time and the displayed result with sample data verifies only those inputs and their display. It does not confirm an actual booking. Ask the AI to fix and retest the draft if the page is blank, fields are missing or an error appears. If the outcome is unknown, select **重新同步** (Resync) to retrieve the latest state without repeating the action.
3. Once all required goals, scripts and page checks pass for the current version, review the scripts, button actions, writes, tools and schedule. Select **确认保存** (Confirm save) once to save the tested version. Closing an unsaved preview leaves the original app unchanged. Previewing, replaying or saving an app grants no permission to make bookings, send messages or perform other business actions. Replaying and saving never repeat those actions.

Saved apps appear under **System → Custom workbench** and under **+ → New workbench** in the chat workbench, where you can rename or delete them; deleting removes the page, scripts, all data and the scheduled task. Pages run in a sandbox without network or local access. Scripts run on this computer, may call only the HaulBot tools listed in the manifest, and append dated data while keeping history. Write buttons ask for confirmation first. Scheduled apps appear in **Future tasks** and run their script directly, without the model.

## Initialize my virtual persona {#virtual-person-initialization}

Use **Connect Feishu → Initialize my virtual persona** to read accessible chats, documents and meeting notes under your connected Feishu employee's existing authorization. HaulBot distills business topics, an evidenced profile and durable facts before creating persona, work knowledge base and long-term memory resources. Raw material remains evidence; individual messages are not imported as knowledge documents. Select the analysis model here. Long-term memory is written to the current TMS account's personal space on the remote Memory Brain, not stored on this device.

Connection status and the reauthorization warning appear at the top. On wide windows, the initialization card places **Preparation** on the left and the four progress steps on the right. Narrow windows show preparation first, then progress. **Start initialization** and subsequent actions appear below these sections.

1. Under **Preparation**, check **Feishu employee connected** and the employee's name. If disconnected, select **View Feishu connection** and follow the [Feishu employee guide](./feishu-employee.md). A single chat model is selected automatically; with multiple models, choose one from the **Analysis model** dropdown. If none is available, use **Manage model providers** to add one. A Memory Brain that is not enabled or temporarily unreachable does not block starting. Select **Start initialization**.
2. Progress shows **Collect materials, Understand and organize, Generate persona and work knowledge base, Save to Memory Brain**. Collection shows message, document and meeting-note counts; understanding shows a percentage once the total is known. Expand the initially collapsed **View processing details** to inspect **Discovered, Body read, Skipped, Failed** counts under **Original materials covered in this run**, issues and the time window. Document discovery combines search, cloud-space folders, team knowledge spaces and your personal document library before deduplicating and reading text. Counts describe raw material acquired in this run, not complete account history or the number of business topics. A few failures do not block other sources.
3. **Stop** appears only while work is running. With usable material and eligibility to generate, it stops further collection, saves the current page, completes extraction and topic consolidation, then saves the persona, curated knowledge and filtered memories without another review. You may select another model during collection before stopping; it reextracts saved materials while retaining source snapshots and counts. Valid employee authorization, an available model and usable material are still required. When the task is not eligible to use collected material, Stop only cancels future processing and retains saved results. Tasks awaiting review, cancelled or failed tasks, and paused tasks that are not actively continuing have no Stop action.
4. If you wait for collection to finish, select **Review and save**. Check the **Persona prompt**, **Distilled work knowledge**, **Profile evidence**, **Expression evidence**, and **View sources and evidence**. Verify attribution, original text, evidence dates and **Current, Historical, Needs confirmation** states; other people's statements, quotations and a whole meeting are not your own statements. Review **Save to Memory Brain**: supported facts are preselected, while uncertain items require your verification. When profile evidence is insufficient or the generated prompt exceeds its size limit, leave the prompt empty to save knowledge and memory first. An existing valid generated prompt cannot be deleted entirely before saving. **Save reviewed resources** saves the current draft without calling the analysis model to extract it again. While the **Model for this run** is online, select that model to save the draft; to change models, save first, then select **Initialize again**. An unsaved draft awaiting review can still be saved when its model is offline, without selecting that model. Alternatively, initialize again and confirm discarding unsaved results.
5. Check the **Persona, Work knowledge base, Memory Brain** cards under **Results for this run**, using each card's **View** or **View results** action to open the resource or draft. A submitted memory task is not completed extraction; processing still requires waiting. Saving automatically selects the generated persona and adds the work and official knowledge bases to the existing selection in the default profile. All bots using that profile share these defaults. Other profiles, session overrides, models and tool selections stay unchanged. When no memory is written, the memory output explains why (no memories were extracted, only uncertain ones were, or none were selected during review); this is not a failure. An unavailable Memory Brain does not prevent saving other resources: when it is not enabled, contact your administrator; when it is temporarily unreachable, use **Complete unfinished work** after it recovers.
6. **Complete unfinished work** keeps the **Model for this run** and continues unfinished collection or retries failed extraction, consolidation and saving. It does not collect more after choosing collected data. Successful batches and write receipts are retained. Validated partial results remain usable; when every batch fails, source material remains available for retry. Resolve conflicts with manually edited resources first. Manually reviewed saves keep the original prompt and selection. Automatic processing can update its managed resources after recovering failed batches while avoiding duplicate submission of completed facts.

Once written to the Memory Brain, memories are extracted by the model configured on the server, not by this run's analysis model. If this run's model goes offline, **Complete unfinished work** is unavailable, but a draft awaiting review can still be saved directly, or you can select **Initialize again** and confirm discarding unsaved results. Stopping does not undo saved results or source materials; submitted memory extraction may still finish. Leaving the page or hiding the window keeps work running; fully quitting pauses it until the next launch resumes saved progress. Closing the review dialog keeps edits on this page.

After extraction and consolidation finish, the persona, curated knowledge and memory save independently. Knowledge progress counts business topics; memory progress shows actual write receipts rather than summaries or raw messages. Following failure, cancellation or exit, unfinished outputs show **Interrupted; retry to continue** with their actual counts and receipts retained. If an older draft requires curation, retry from its saved source material; saved resources and evidence remain available.

## Long-term Memory

Memories are stored on the remote Memory Brain service. Its address and your personal memory key are issued by the data service when you sign in with TMS; they cannot be entered locally. Signing out removes the key, and after switching accounts you only see the new account's memories.

Select **Long-term Memory** below **Future Tasks** in the sidebar. The header shows status and pending and failed counts. Whether memory is on is decided only by the TMS AI configuration; it cannot be turned off locally.

1. Wait for **Ready**. **Not signed in** means the current account has no memory identity; **Unavailable** means the remote service cannot be reached. Replies continue meanwhile, and those conversations are submitted after it recovers.
2. In **Filesystem**, browse directories by path or search memories and resources. **All** provides **My memory**, **My resources** and **Shared resources** (`viking://resources`). Team content is browsed as ordinary files in the shared directory, without a dedicated compiled list, contributor counts or administrator withdrawal button. Open files to view, edit and save them; privacy projections and session sources remain read-only. **New file** accepts a destination path and content. Updates check the loaded revision and preserve drafts on conflicts. Deletion requires confirmation and includes a directory’s children. Browsing, writing, deleting and retrieval use the current account’s standard OpenViking APIs; permission denials remain failures. Ordinary deletion is not permanent withdrawal and does not guarantee later processing will not recreate the content; the current standard API has no administrator permanent-withdrawal contract. Conversation recall and the memory search tool use the original MCP search results, without automatic team-body reads or team-specific result filtering. After an account switch, old pages and conversation turns cannot use the new account’s memory. The existing sign-in flow for model configuration and memory connection identity is preserved.
3. In **Retrieval**, select `find` or `search` to retrieve memories and resources by meaning. Set an optional scope path, content type and result limit of 1–100. Results show abstracts and scores; select a result to read its content without editing.
4. In **Agent Experience**, select an item to read its content, related task outcomes and application trajectories. Open a trajectory to inspect its source. Missing execution or actual read evidence remains an empty state; search hits are not counted as applications. Not every conversation turn produces experience.

Turning memory off in TMS stops new capture and recall while the remote data is retained. File drafts remain when switching tabs; save or confirm discarding changes before leaving the page.

For longer file and experience lists, select **Load more** at the bottom to continue browsing.

**Extensions → MCP Servers** shows the built-in Memory Brain's actual status and three memory tools. Select **Manage long-term memory** to return here. HaulBot manages its connection.

New knowledge bases preselect **Built-in default · Local · 512 dimensions**. Enter a name to continue creating a base without an extra embedding API key, or explicitly select another configured model. Existing bases keep their bound models; editing does not change their vector space. View the built-in model under **Providers → Embedding**.

The Knowledge Bases page no longer has the top-right introduction link or the bottom legacy-view link. Continue managing data in the current list.

## Documentation Navigation

Under **Bots → Create bot**, select the message platform first. Feishu employee bots then ask for a recognizable name and support renaming without changing identifiers, routes or history. Other platforms retain their existing setup forms.

Employee account integration is under **System → Connect Feishu**, for use with Feishu employee bots without creating or saving a bot. After authorizing the shared account, use **Bots → Create bot → 飞书数字员工** to select this bot's groups or direct-message contacts by name. Bot forms show account status and a link to the connection page. Leaving a form with unsaved changes asks you to discard them: cancel to keep editing, or confirm to leave without saving or restoring the draft. Multiple named bots share one employee account. Internal identifiers are generated automatically; ordinary settings need no identifiers or application credentials. The original **Feishu (Lark)** integration remains independent. The Feishu employee system plugin stays enabled; control individual bots on the Bots page. See [Feishu employee](./feishu-employee.md) for permissions and setup.

The **Usage → Plugins** documentation group contains Plugins, MCP, and Skills. **Usage → AstrBot Built-in AI** contains Agent Sandbox, SubAgent Orchestration, Proactive Capabilities, Web Search, Knowledge Base, and Context Compression. Their URLs remain unchanged.

The Usage sidebar order is WebUI, AstrBot CLI, Built-in Commands, Plugins, AstrBot Built-in AI, Custom Rules, Agent Execution Mode, and Unified Webhook Mode.

| Previous documentation entry | Current documentation entry |
| --- | --- |
| Usage → Plugins, MCP, Skills | Usage → Plugins → Corresponding guide |
| Usage → Agent Sandbox, SubAgent Orchestration, Proactive Tasks, Web Search, Knowledge Base, Auto Context Compression | Usage → AstrBot Built-in AI → Corresponding guide |
| Usage → Tool Use / Function Calling | Removed; the Web Search guide explains the required function-calling capability directly |
| Usage → Agent Runner | Usage → Agent Execution Mode (URL unchanged) |
| Usage → CLI Commands | Usage → AstrBot CLI (URL unchanged) |

## Accessing the Admin Panel

After starting AstrBot, you can access the admin panel by visiting `http://localhost:6185` in your browser.

> [!TIP]
> - If you're deploying AstrBot on a cloud server, replace `localhost` with your server's IP address.

## Login

HaulBot Desktop uses TMS sign-in. Signing out and returning with the same account keeps your local data. Switching accounts requires **Delete and switch** in the desktop app. Cancelling lets you sign back in with the original account. Read [what the first upgrade and account switches erase](./haulbot.md#local-data).

Local emergency sign-in is disabled by default. The two-factor settings below apply to local accounts enabled by an administrator.

## Two-Factor Authentication

AstrBot WebUI supports TOTP (Time-based One-Time Password) based two-factor authentication.

### Enabling Two-Factor Authentication

1. Open `System Settings → Security` at the bottom of the sidebar and find `WebUI Security`.
2. Toggle on "Enable WebUI TOTP"; a setup dialog with a QR code will appear.
3. Scan the QR code using any TOTP-compatible authenticator app (e.g., Google Authenticator, etc.).
4. Enter the 6-digit verification code generated by the authenticator app to complete the verification.
5. The system will generate recovery codes for logging in if the authenticator device is lost. Be sure to save them securely.

To replace the TOTP secret, you can do so in the TOTP management window, where you will need to verify the current TOTP code first.

### Recovery Codes

- Each recovery code can be used only once. After logging in with a recovery code, two-factor authentication will be automatically disabled, and you will need to set it up again.
- Recovery codes can be regenerated in the TOTP management window.
- If you lose the recovery codes, you will not be able to regain account access through normal means. You will need to manually edit `data/cmd_config.json`, set `dashboard.totp.enable` to `false`, and manually clear `dashboard.totp.secret` and `dashboard.totp.recovery_code_hash` to disable two-factor authentication.

### Security Related

- Once two-factor authentication is enabled, modifying TOTP-related configurations requires verifying the current TOTP code to prevent unauthorized changes.
- Changing the admin panel password will revoke all trusted devices.
- The **Bots** group in the sidebar lists each bot. **User chat** is its local conversation using the bot’s configuration. Recorded groups and direct chats appear below it. In an existing Feishu employee chat, instructions, query results and receipts stay local. To send a message, specify the recipient, text and any mentions or attachments. For other platforms, check the forwarding notice above the input.
- After selecting "Trust this device for 30 days" at login, the browser stores the trusted-device token in a cookie, while the database only keeps its hash and expiry time. Closing a private window, clearing cookies, or switching browsers requires verifying again; clearing cookies does not revoke the trusted records already stored on the server. The cookie carries the `Secure` flag, so access the WebUI over HTTPS (or `localhost`); otherwise the browser drops it and device trust does not take effect.

## ChatUI

AstrBot includes a built-in ChatUI for talking to configured models directly in your browser.

Select **Chat** under **List** in the main sidebar, between **Overview** and **Cockpit**. Use the Chat icon when the sidebar is collapsed. This replaces the **Top bar → Chat** entry.

The **Show Chat in the sidebar** option under **System Settings → Appearance** controls the dual-sidebar layout. When enabled, selecting **Chat** on desktop smoothly narrows the main navigation: labels fade out while icons and the logo move into the left rail, with the chat sidebar alongside it. The Chat icon becomes a **left arrow (Back to navigation)**. Select it to return to the previous page and restore the previous navigation width, or select any rail icon to navigate directly. The system settings button at the bottom of the rail is hidden in this mode; chat settings remain in the chat sidebar. Reduced-motion preferences disable the animation; narrow screens keep a single drawer.

This option only changes the chat layout and how you return to the admin panel; **List → Chat** stays in the same location. When it is off, use **Back to home** below **New chat** in the chat sidebar to return to the previous admin page. On mobile, open the chat drawer to return. The header no longer duplicates this action; switching neither creates a new conversation nor clears the current one. The embedded `/chatbox` view has no added admin entry.

ChatUI supports these common workflows:

- Open an existing group or direct conversation under **Bots**. In a Feishu employee chat, local instructions, query results and receipts stay in ChatUI. Specify the recipient, text, mentions and attachments when you want a message sent. Check the forwarding notice for other platforms.

- The sidebar initially loads the 30 most recent conversations. Scroll near the bottom to automatically load older conversations, with a progress bar while loading. Automatic requests pause after a failure; select **Retry** to continue.
  If the list does not fill the sidebar, more pages load automatically. Opening an older conversation by URL keeps its title and selected sidebar entry visible before its page loads.
- On desktop, drag the sidebar's right edge to resize it (200–480 px); double-click the edge to restore the default width. The width is saved in the current browser and cannot be changed while the sidebar is collapsed to the rail.
- Create, rename, and delete conversations, and switch previous conversations from the sidebar; you can also rename the current conversation in place by double-clicking its title in the middle of the header (or focusing the title and pressing Enter or F2).
- Select the config profile, model provider, and model on the chat page; if Provider session separation is enabled, you can also choose a model for the current session only.
- Send text, images, files, and voice input; uploaded attachments show previews and use file signature checks to help identify file types.
- View model thinking, tool-call status, knowledge-base or web-search references, and per-message token and latency statistics.
- Copy or regenerate existing replies, including regenerating with another model.
- Edit a user message and continue generation from that point, or start a thread from a specific excerpt.
- Switch between streaming/normal response modes and SSE/WebSocket transport modes.

To return to the model configured in the selected profile, open the model selector and choose **Default model** (**Follow the selected profile's default model**). This clears the override for the current conversation; other conversations retain their saved model choices. Logging out clears all saved ChatUI model choices in this browser.

> [!NOTE]
> To keep message delivery ordered, keep only one ChatUI page open for the same browser session. If you open chat in multiple tabs, the system may ask you to reconnect.

### Inbox, today’s reminders and chat permissions

After signing in, open **Inbox** or **Today’s reminders** below **Cockpit** in the main sidebar’s **List**. The counters show requests that need your attention and reminders you have yet to acknowledge today. In a single-sidebar chat, select **Back to home** to reach the main sidebar.

- **Today’s reminders** lists notices you have yet to acknowledge today. Try asking “Remind me to eat today.” Select **Got it** to remove that reminder. Your conversations, approvals, workbench data and next scheduled run stay unchanged. HaulBot uses the configured time zone or the local system time.
- **Inbox** groups bot items under **Needs you**, **In progress**, **Waiting for others**, **Finished** and **Canceled**. On another page, select **View** in a notification to open **Needs you**. Dismissing a notification leaves the item available. Select **Open chat** to return to its conversation.
- **When work needs your input**, the built-in assistant puts requests for a decision, correction or missing information in **Needs you**. A card opens in the original chat or thread and pauses regular messages there. You can use other chats. Unanswered questions remain available when you sign back in to the same account.
- **To respond**, use the card in the original chat or Inbox. Choose an option, enter a **Custom reply**, attach files or cancel the task. **AI recommends** explains a suggested choice. Answer or cancel all pending questions to resume typing in that chat. Collapsing a card keeps the question open. A reply grants no approval.
- **Tasks from User chat** continue under your account in the original conversation with its existing permissions. This also applies to **User chat** under a bot. Return there to preview a workbench draft, adjust your scheduled tasks or finish setting up [Feishu reply rules](./feishu-employee.md). A normal task card from an external conversation only resumes that original task.
- **To see the result**, return to the original local chat or thread. You’ll see two messages. The first contains your answer and any attachments. The second contains the assistant’s reply and any files it prepared for you. If a file can’t be saved, the item returns to **Needs you** for verification. Viewing these messages never repeats the task or sends an external message. If more information is needed, the assistant updates the same card.
- **When a bot’s external connection is disabled**, you can still answer task cards in its local chat under **Bots**. The original chat permissions apply and the external connection stays disabled.
- **Embedded chat** (`/chatbox`) and the main chat share the same cards for each conversation. Answer or cancel a card in either view. Embedded chat has no admin links.
- **When several cards are open**, the approval that expires first takes priority. Select a card’s heading to collapse or reopen it. Respond once in either chat or Inbox.
- **To attach files**, select **Upload File**, paste an image or drag files into the editor. Submit files alone or include instructions. Retry or remove failed uploads before submitting. The model and tools determine which formats the assistant can read.
- **To review an action**, check the summary. An order search can show pickup dates, appointment status and page size. For outgoing messages, check the recipient and message. Expand **Action details** for the tool name and a redacted preview of its arguments. Choose **Allow once** to approve this specific action or **Reject** to stop it. To change the request, select **Custom reply**, enter instructions such as “Only search the Los Angeles warehouse and sort by pickup time” and select **Send reply**. This cancels the original request. The AI continues with the new instructions. Replies grant no permission. The chat’s permissions apply to each new action.
- **To set an approval deadline**, choose the chat’s profile under **Assistant settings → AI → Common Settings → Message Handling**. **Limit approval time** is off by default. Requests can wait while the original task is active. Turn it on, enter a positive whole number of minutes (initially 3), then save at the lower right. Changes apply to new requests. A pending action expires without running when its deadline passes, you stop the task, sign out, change chat permissions or restart Core.
- **Feishu replies** appear under **Needs you** with no approval deadline. Choose a next step or select **Tell AI what to do**. Check the recipient and text before using **Send suggestion**. Choose **Don’t reply** to skip this message. See [Feishu employee](./feishu-employee.md).
- **To check a result**, look under **In progress** for running tasks. If a run ends without a reliable outcome, the item returns to **Needs you** for verification. Check the target system and select **I’ve checked, archive**. Archiving closes the item without repeating the action. **Finished** lists successes, failures and archived items.
- **Action permissions** appear to the right of the microphone at the bottom of the message box. Select the current mode to open the menu above it. The default, **Full access**, respects existing role, tool and sandbox restrictions. **Ask for approval** prompts before network access, file writes and external messages. **Approve for me** permits trusted low-risk actions and prompts before sending, deleting, executing scripts or performing unknown actions. Set the mode for each chat, including before the first message. Side threads share their parent chat’s permissions. If verification fails, reload permissions before sending.

### Future Tasks

Ask the assistant in the target chat or open **Future Tasks → New Task**. Enter a name, instructions and time, then select a **Target conversation**. **Scheduled** lists one-time and recurring tasks. Creating a task confirms the schedule. At the scheduled time the assistant acts in the selected chat. Workbench scripts run directly. Keep Core running and the original account signed in.

For example, “At 9:45, mention everyone in this group and remind them to meet for tea at the mall” calls for a message with a real @everyone mention in a group that supports it. “Remind me at 9:45 to have tea” adds a personal reminder at that time. Use **Inbox** for decisions and approvals. Acknowledging a personal reminder leaves approvals and schedules unchanged.

**Run history** shows the time, conversation and status of each run. One-time tasks leave **Scheduled** when triggered. Recurring tasks keep their next run. **Run now** adds a run and preserves the schedule. Message IDs and mentions are verified separately. If a message has an ID but the mention is unconfirmed, or the status is **Needs verification**, check the original chat before sending again. Tasks missing the owner’s instructions or required platform verification pause until you re-enter the instructions, review the schedule and select **Confirm and enable**. Old **Only add to today’s reminders** schedules are disabled. You can review or delete them. To continue, create a task and select its conversation.

Chat models and authorized workbench scripts can call the built-in `add_today_reminder(title, content)` tool. Declare it in the workbench tool list. Scheduled scripts created in chat require the original account to be signed in and respect the originating chat’s permissions. Only the account owner can acknowledge reminders in the interface. Use `report_bot_item` for questions that require a response. With status `needs_you`, the optional `suggestions` array accepts up to four distinct replies of at most 80 characters each. To recommend a choice, put it first and give a short reason in `recommendation`. The interface provides the custom reply option. No extra skill installation is required.

## Visual Configuration

Select `Config` in the sidebar, then choose the profile to edit from the selector at the top. Sections appear in this order: `AI`, `Platforms & Messages`, `Access Control`, `Plugin`, and `Ext.`. Use the search control at the top to find a setting. The profile selector, search button, and section navigation stay fixed while only the configuration pane on the right scrolls.

- In `AI`, built-in AI settings have `Model`, `Persona`, `Capabilities`, and `Advanced` tabs. Use `… → Change execution mode` beside the AI heading to connect a third-party agent.
- In `AI → Capabilities`, settings appear in this order: Web Search, Agent Computer Use, Subagents, Knowledge Base, and Proactive Agent.
- New installations and [local data resets](./haulbot.md#local-data) select **Local environment** under **Default profile → AI → Capabilities → Agent Computer Use → Runtime**. Members can access workspace files only, with code execution and networking disabled. Administrators can run code, access the network and use the entire host filesystem. Give this role only to trusted accounts. Upgrades that keep local data preserve the saved runtime.
- `Access Control` contains administrator IDs and the session whitelist, including whitelist logs and administrator exemptions.
- `Platforms & Messages` contains message-trigger, session-isolation, and delivery settings.
- `Plugin` selects the plugins enabled for this profile. To edit an individual plugin's parameters, open `Extensions` and click that plugin's gear icon (`Extension Config`).
- **External System Connector** comes preinstalled. Enter your Kunyun account and password and select **Save and Close**. The first query signs in to Kunyun. No requests are made until you configure the account. Credentials stay in the system vault. Reopening the form shows only the masked account. All authorized sessions share it. Clear both fields and save to stop queries.
- `Ext.` contains segmented reply, group chat context, and text-to-image settings (output toggle, word count threshold, rendering strategy, service endpoint, and custom templates).

Under `Ext. → Segmented Reply`, turn on `Enable Segmented Reply` to configure segmentation, intervals, and content cleanup. Turning it off hides the detailed options. Random intervals, the log base, the segmentation regex, and split-word lists also depend on the selected mode.

| Previous location | Current location |
| --- | --- |
| Platform | Platforms & Messages |
| Platform → General → Administrator IDs | Access Control → Administrators → Administrator IDs |
| Platform → Whitelist | Access Control → Whitelist |

After selecting an explicit model, click the gear beside the selector to open its settings dialog. Gears are also available in model and fallback-model menus. Clicking a gear does not change the selection or fallback order. Saving model settings immediately affects every profile using that model; the current profile's model selection still requires `Save Configuration`. Automatic selection has no gear beside the selector.

After editing, click the disk icon labeled `Save Configuration` in the lower-right corner and check for a successful save message.

When you switch profiles or leave the page with unsaved edits, **Unsaved changes** asks how to proceed. **Discard changes and switch** leaves without saving the edits. **Save and switch** switches only after saving succeeds. Close the dialog with **×** in the upper-right corner to stay on the current page and keep editing.

Use the `{}` icon labeled `Edit Configuration File` to edit the current profile as JSON. Select `Apply This Configuration` to stage the changes in the visual editor, close the editor, and then select `Save Configuration`.

### System Language

In a configuration profile, open **Platforms & Messages → General → System language**, select **🇨🇳 简体中文** or **🇺🇸 English**, and save. The configuration key is `platform_settings.locale`: `zh-CN` by default, or `en-US` for English.

This controls Core tool activity messages, tool result labels, model response errors, reasoning prefixes, permission notices, command validation and group help, and plugin filter and handler error messages. Built-in plugin replies and command descriptions in `/help` also use this language. Third-party plugin error details, command descriptions, and reply bodies keep their original text unless the plugin adopts the system language. Model-generated content and the WebUI display language are unaffected.

Use existing profile routing or session configuration overrides to select different languages for different sessions. Missing or unsupported values fall back to Simplified Chinese.

### System Settings

Global settings are under `System Settings` at the bottom of the sidebar:

The page title and section navigation stay fixed while only the settings pane on the right scrolls.

- `General`: timezone, external callback address, logs, cache, and the user experience improvement program. Below `Cache`, find `User Experience Improvement Program` and turn on `Disable User Experience Improvement Program` to stop uploading usage statistics.
- `Appearance`: theme colors.
- `Network`: HTTP proxy, Python package sources, and GitHub proxy. For the address to use when AstrBot runs in Docker, see [Deploy with Docker](../deploy/astrbot/docker.md).
- `Security`: WebUI HTTPS, login rate limits, and TOTP.
- `Maintenance`: backup, restore, diagnostic export, restart, and Reopen setup.
- `OpenAPI`: developer access keys.

System configuration changes save automatically. Check for a successful save message and restart AstrBot if the page indicates that a restart is required.

Backups under `Maintenance` include session aliases, model usage statistics, OpenAPI access keys, and MCP server configuration. Workspace files require a separate backup. TOTP trusted devices are excluded; replacing data from a backup clears existing device trust and requires device verification again. Older backups cannot recover data they did not include: export a new backup from the original instance before migrating. If a backup has no MCP configuration, the target instance's MCP configuration is kept.

## Plugins

Select `Extensions` in the sidebar. The top tabs are `Plugins`, `Skills`, `MCP Servers`, and `Handlers`. Within `Plugins`, switch between `Installed` and `AstrBot Plugin Market` to view local and market plugins.

On either plugin list, you can also click `Install Plugin` (+) in the bottom right corner to manually install plugins via URL or file upload.

HaulBot, built-in commands, and Feishu employee are system plugins that stay enabled. Their cards omit disable, delete, reinstall, and change-source actions; details, configuration, and reload remain available. Third-party plugins keep their existing management actions.

> Due to the plugin update mechanism, the AstrBot Team cannot fully guarantee the security of plugins in the plugin market. Please carefully verify them. The AstrBot Team is not responsible for any losses caused by plugins.

### Handling Plugin Load Failures

The **Failed to Load Plugins** panel at the top of `Installed` lists errors and offers **Reload** and **Delete**. When a new version is available, its row also offers **Update**. The plugin card’s **…** menu also lets you update or reinstall it.

## Data & Logs {#data}

Select `Data & Logs` in the left sidebar to switch between `Statistics`, `Conversations`, `Logs`, and `Trace` from the tabs at the top of one workspace. `Statistics` opens by default the first time; afterwards, the page reopens the tab you last used.

### Statistics

The `Statistics` tab summarizes platform instances, messages, model calls, tokens, and uptime. It also shows message trends, platform message rankings, model-call trends, and token usage by provider and conversation. The call count includes historical Agent turns and individual Chat Provider request attempts, including retries and fallbacks. Use the range selector at the top to view 1 day, 3 days, or 1 week.

Average cache hit rate is the share of input tokens served from cache in the selected range.

### Conversations

Use the `Conversations` tab to find and manage saved conversation records:

- Filter by keyword, bot ID, private/group conversation type, or UMO, and sort by creation or update time.
- The list shows 30 records per page by default. With **Group by session** enabled, each group counts as one entry. Matching WebChat conversations share a single group, and other platforms group by UMO. Expand a group to see its conversations, then select one to load its full message history in the preview on the right.
- Edit titles, export multiple selected conversations, or delete multiple selected conversations.
- Use the `{}` button in the preview header to inspect the raw `history` JSON in a read-only, word-wrapped Monaco editor.
- Select `Back to legacy` in the upper-right corner if you still need the original table-based view.

### Logs

The `Logs` tab shows AstrBot runtime logs in real time. You can filter by log level and install missing Pip packages from this page. To view DEBUG logs, first set `Console Log Level` to `DEBUG` under `System Settings → General → Logs`.

Click `Export diagnostics` and confirm the content and privacy notice to download a ZIP. It includes available disk and rotated logs, configured custom logs, up to 500 cached events, available trace history, configuration profiles and routes, plugin versions and status, environment details and a manifest. Existing data remains exportable when file logging or tracing is disabled; missing trace history is recorded without enabling tracing. Trace history is limited to the latest 50 traces and 16 MiB in total. Disk logs are limited to 256 MiB of source data, skipping individual files larger than 64 MiB and, in redacted mode, oversized lines. Truncation and missing items are recorded. Raw databases and plugin source code are excluded. The dialog enables `Redact credentials (recommended)` by default. Recognized credentials are masked, and public IPv4/IPv6 addresses use consistent aliases such as `[PUBLIC_IP_1]` across the bundle. Alternate spellings of the same address share an alias; protocols, ports, paths, local and other non-public addresses remain. No original-address mapping is included. Conversations and personal data may remain; review before sharing. Uncheck this option when diagnosis requires original values. This retains passwords, keys, tokens, public IPs and other sensitive data, and adds `raw` to the filename; share only privately with someone you trust. Reopening the dialog resets the option to enabled. Only authenticated dashboard administrators can download bundles; developer API keys are not accepted. The `Export diagnostics` button under `System Settings → Maintenance → Diagnostics` uses the same export. This settings entry was moved from `System Settings → General → Cache`.

The export dialog offers `Last hour`, `Last 12 hours`, `Last day`, `Last 3 days` and `Custom`, with `Last day` selected by default. Preset ranges are calculated when you click download. Select `Custom` to enter start and end times using your browser’s local time. Only disk logs, cached logs and traces within that range are exported. Timestamp-free continuation lines follow the preceding disk-log record; standalone content without a recognized timestamp is excluded. Disk timestamps without an explicit offset use the server’s local time. Traces are selected by start time and retain their complete details, with the existing limit of the latest 50 matching traces and 16 MiB. Configuration, plugin status and environment details remain current snapshots. The selected range is recorded in `manifest.json`.

In the diagnostic bundle, cached logs are stored in `logs/astrbot.in-memory.log`, cached traces in `traces/history.in-memory.jsonl`, and persisted trace history in `traces/history.jsonl`. The `webui_version` field in `environment.json` records the version declared by the WebUI assets being served, or `null` when unavailable.

Use `Filters` beside the search box to filter by level, source, plugin, or bot platform, or exclude user-chat logs. Filters work with text search. The plugin list includes plugins named in the current logs, including loading failures; entries show display names and plugin IDs.

The toolbar contains search, fullscreen, font-size controls, and `Install Pip packages`. The default font size is 12px, adjustable from 8–16px in 2px steps. The former auto-scroll switch is replaced by bottom-following behavior: new logs follow when you are at the bottom, without interrupting reading older entries. Top-row filters move into the `Filters` sidebar; closing it preserves selections. Logs remain in memory, without new file-reading or database persistence.

### Trace

The Agent execution heading shows chips for recorded model and persona IDs, plus the number of actual tool calls when nonzero. Hover over a model chip to see its provider ID. These remain visible when the execution chain is collapsed; nested and parallel Agents are counted separately, and unavailable metadata is omitted.

Below the detail title, UMO and sender appear on separate icon-and-value rows. UMO aliases retain their hover tooltip showing the full identifier.

When recorded, the configuration profile selected for the message appears below the sender. The trace keeps the name as it was at dispatch time.

Trace text and tooltips use the system UI font rather than Outfit. Running status is blue; completed and error statuses remain green and red.

List and detail timestamps include month and day using `MM-DD HH:mm:ss.SSS` in the browser's local time zone; timeline timestamp tooltips use the same format.

Traces containing Agent calls add a borderless Tokens statistics card. Its total sums this execution's input (including cached input) and output, displayed with two-decimal k/M notation while the tooltip retains exact counts; hover or focus to inspect input, output, and cached-input counts. Only the latest cumulative snapshot per Agent is used, and separate Agents are summed. Unavailable usage shows an em dash rather than a reported zero.

The Type column precedes UMO. Blue Agent indicates an Agent call; green Command indicates a command-handler call. Neutral Group chat / Private chat chips appear independently alongside them. Ordinary listeners and event hooks do not count as commands. Message type comes from the summary, falling back to UMO for older records; unknown types have no chat chip. Legacy command flags are derived for the current page without opening each trace's details.

New spans identify calls with `astrbot.kind` and describe execution through timestamps and status. They no longer store `astrbot.action`, `astrbot.end_action`, or `astrbot.duration_ms`; duration is calculated from nanosecond timestamps and `astrbot.handler_type` remains. Existing trace history stays readable without rewriting stored records.

Long titles show two lines and received/sent message previews show four lines by default. Overflowing text offers Show full text / Collapse. This only folds the display; recorded content is not truncated.

Complete means the entire event has finished processing, not just its model request or response delivery. Ordinary messages and Cron tasks share the event execution lifecycle. Cron does not run through the message Pipeline; its trace ends after Agent execution and history saving, and failures or cancellations also close the trace with an error.

The detail timeline uses a compact grouped layout: "Plugin handler triggered (Type)" becomes "Call plugin" with a category chip, and "Start Agent" becomes "Agent execution". A consistent right-hand chevron replaces repeated standalone View details links; click a regular node's heading to inspect its raw data, or a plugin call group to expand its calls. Platform IDs move to secondary chips, metadata chips use neutral colors, and times show offsets from trace start with precise timestamps on hover.

Agents fold their execution chain by default. Click Agent execution to expand request preparation, tools, and plugin hooks; Raw data exposes the Agent's own fields. Folding follows actual span parent relationships, without capturing unrelated interleaved branches. Expansion preserves record order and final responses stay on the main line. Collapsed headers retain internal error indicators, and folding does not change call, response, or span counts.

![Compact grouped timeline with a collapsed Agent (preview data)](images/trace-timeline-en.jpg)

Under Settings → General, Log & Cache Cleanup is now Log, Cache & Trace Cleanup. Total usage includes the trace database and its sidecar files. The menu adds Clear Trace Data, and Clean All includes historical traces. Confirmation warns that completed/interrupted traces are permanently removed while running traces are retained; the database file is not deleted directly. Clean Logs and Clean Cache do not clear traces.

Toggle Enable Trace Recording under Settings → General → Logs. It shares the same global setting as the trace toolbar’s start/pause button; disabling recording stops collecting new traces without deleting history. Below it, configure the database path, capacity budget (MB), and retention days. Defaults are `logs/traces.db`, 80 MB, and 7 days; restart the backend after changing the path. Top-level text fields such as system prompts have no separate 4 KB truncation limit; whole-trace content and node budgets still apply.

The trace tab has no outer gray card; its toolbar and list sit directly on the page with only the necessary separators. The former hint and switch are replaced by a toolbar button showing Pause (enabled and connected), Connecting (enabled but disconnected), or Start (disabled). Filters, recording, and refresh use matching light-gray icon-and-text buttons sharing the input's background color, all 36px high. Search fills the remaining width, pushing actions to the right. Its placeholder includes the message count instead of a separate counter. Click to pause or resume. Updates show loading and prevent repeated clicks; failures preserve the previous state and display an error. Pausing retains the list and open details in both themes.

The `Trace` tab shows message execution chains: receipt, plugin handlers, Agent requests, responses, and completion. It opens as a full-width Vuetify datatable with columns ordered as status chip, platform logo, timestamp, duration, message, type, UMO, sender, and Spans. Header and cell text uses 13px with a 40px header height, while body row height and spacing use Vuetify defaults; only cell content such as status, platform icons, and messages is customized. Status chips use the flat variant; the platform column is 80px wide with a non-wrapping header. Duration updates while execution is active. Click a row to open its timeline details on the right; use the close button or Escape to return to the list. History loading, incoming records, and filtering never automatically open another trace. Scroll horizontally on narrow screens. Spans counts actual spans including the message root, excluding span events; collapsing does not change the count. The search placeholder shows the total message traces matching the current filters. History is searched, filtered, and paginated server-side. Vuetify's datatable pager replaces Load more, with 50 rows by default, options of 25/50/100, and previous/next and first/last page controls. The browser retains only the current page's summaries and loads full detail only for the selected trace, releasing it on close. Search/filter changes return to page one. New records refresh the first page without inserting into historical pages. Open `Filters` next to search to select `Has errors`, `Has model calls`, and `Has plugin calls`. Multiple selections require all conditions and can be combined with search. No selection shows all traces; `Reset` clears selections, and closing the sidebar preserves them. This sidebar replaces the former `All / Errors / Agent / Plugins` single-select tabs. Use the toolbar recording button to enable or disable trace recording.

Session aliases replace raw UMOs when available; hover over the dotted underline to see the full UMO. Plugins use their display name when available; hover to see the plugin ID. Handler names and duration are also shown. Listener nodes omit the redundant `AdapterMessageEvent` type; other hook event types remain visible. Plugin handler nodes use the plugin logo when available and the plugin card's default blue star icon if it is missing or fails to load. Neutral chips next to the title show the category, matching the plugin detail page: command/command group, event listener, event hook, or LLM tool.

> [!NOTE]
> Traces are persisted in dedicated SQLite at `data/logs/traces.db` by default, with 7-day retention and an 80 MB capacity target. Old traces are evicted as complete units. WAL and checkpoints may temporarily add disk usage; the target is not an instantaneous hard limit. Pausing leaves history readable and allows existing traces to finish. Traces unfinished at restart are marked errored/interrupted. Queue pressure or storage failures show a warning without blocking message processing. Legacy JSONL files are neither appended nor imported; ordinary logs keep their existing file settings.

Handler names also have a dotted underline. Hover to lazily fetch plugin details and show that handler's description, including nested commands, using the same description as the plugin detail page. Details are cached for the current page; hover again to retry a failed request.

Streaming responses show one final aggregated response after delivery finishes, without intermediate chunks or protocol closing frames. Messages sent independently by tools or plugins during generation remain separate responses.

Timeline chips show the runner name without an execution-mode prefix, using the profile page's labels (`local` uses the AstrBot built-in AI title), and plugin names (comma-separated in collapsed groups). Response ownership chips are removed: successful public sends through `event.send()` and `Context.send_message()` record message outlines without a source field. Context sends attach to the current event execution, without creating a new trace when none is active. Nested forwarding is recorded once; streaming keeps only its final aggregate and separate tool messages.

Consecutive nodes of the same type are collapsed by default, such as "Call plugin" with an "Event listener" chip, with a record count and stacked icons. Click to expand or collapse the individual records. Different handler categories and records separated by another node type remain separate, preserving execution order. Collapsed groups still show error counts, and summary cards continue to count actual calls.

The message list and message-received node show the platform logo. The message-received node shows `platform_id` in a secondary chip. A generic icon is used when no logo matches or the image fails to load; text still indicates processing status. The former standalone Select persona node is removed; the resolved `persona_id` appears in the Agent request prepared details. The search placeholder is "Search messages, sessions, or plugins in X records". Summary cards show duration, plugin handler calls, and responses, without counting steps.

## Command Management

Use `Extensions → Handlers → Command` to centrally manage all registered commands; system plugins are hidden by default.

Filter by plugin, type (command / command group / subcommand), permission, and status, and combine with the search box for quick lookup. Command group rows can expand to show subcommands, badges display the subcommand count, and subcommand rows are indented to indicate hierarchy.

You can enable/disable and rename each command.

## Updating the Admin Panel

Choose **Options → Update HaulBot** in the top-right corner to check for stable releases and read the latest notes. In the desktop app, select **Download installer**. Once verification succeeds, quit HaulBot and install manually. In a browser, click the button for your platform to download the installer directly. The complete installer updates the WebUI and Core together. See [HaulBot updates](./haulbot.md#updates).

## Customizing WebUI Port

Modify the `port` in the `dashboard` configuration in the data/cmd_config.json file.

## Forgot Password

Modify the `password` in the `dashboard` configuration in the data/cmd_config.json file and delete the entire password key-value pair.

> [!TIP]
> For more details, see [FAQ - Forgot Dashboard Password](../faq.md#forgot-dashboard-password).

## ChatUI workbench

The workbench button at the right of the ChatUI header opens a reading and visualization area. Click **+** in its tab bar to open **New workbench**, then choose a registered plugin view. A context-usage view can follow the active session; tools and plugin messages can also open file previews directly.

The built-in browser workbench reuses one page in the current conversation. Ask the AI to open and operate an HTTP or HTTPS page, or click **Take over** in the sidebar to operate it yourself and **Return to AI** when finished. Workbench links open inside HaulBot by default. If no compatible Chromium is available, click **Install Chromium** in the workbench. The pending page opens after installation completes. Chromium is not bundled with the installer.

Tabs sit in the main header. Drag the left divider to resize, expand for full-screen reading, or hide and reopen using the same header control. All tabs, including resident plugin views and New workbench, belong to their chat session. Switching sessions restores its tabs, selected view, and open/hidden state. This is a new entry point and does not replace standalone plugin pages in the extensions sidebar.

See [Workbench page](../dev/star/guides/plugin-views/workbench.md) for plugin development.


The workbench remembers open tabs, the active tab, visibility, and width. Closed tabs stay closed after a reload; use the compact entry in a chat message to reopen one. New tool results can still open new tabs, while loading older messages does not expand the workbench.

ChatUI uses one `astrbot.chat.preferences` localStorage record, containing global and per-session preferences for each account. Model selections, configuration, speech recognition, expanded projects, drafts, and workbench layouts share this record. Existing scattered keys migrate automatically and are removed only after a successful write. Preferences apply to the current browser.
