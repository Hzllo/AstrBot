# HaulBot internal preview

HAULGO LOGISTICS maintains HaulBot based on AstrBot and AstrBot Desktop. The first installer targets Apple Silicon Macs and bundles the Python core and WebUI. Configure a model service inside the app before chatting. This internal build has not been publicly released and uses the supplied bitmap branding assets.

## Installation and first use

1. Open the HaulBot arm64 DMG supplied by your team and drag `HaulBot.app` into Applications.
2. Start HaulBot and wait for the local backend. Desktop uses its existing trusted local session. When accessing from a separate browser, follow the login and account setup prompts.
3. A new account enters conversational setup after its first account setup. Configure and test a model, connect a messaging platform if needed, and review local capabilities. Upgrades do not automatically repeat this guide for existing accounts. Reopen it through **System Settings → Maintenance → Reopen setup**, or keep using the quick-start entries in Overview.
4. Switch to Chat, select your model, and send a message. Plugins and the knowledge base retain their existing entry points.

Data lives in `~/.haulbot`: `data/` holds configuration, plugins, conversations, and knowledge bases; `logs/` holds logs. Installation does not migrate `~/.astrbot`. The WebUI listens on `127.0.0.1:6185` by default; avoid running another app on that port at the same time.

## Initialize my virtual persona {#virtual-person-initialization}

Open **Overview → below Quick Onboarding → Initialize my virtual persona**. Use your connected Feishu employee's existing authorization to gather chats, documents and meeting notes, distill business topics, an evidenced profile and durable facts, then save persona, knowledge and memory separately. Raw sources remain evidence instead of becoming one knowledge document per message. Select an **Analysis model** here; each bot chooses the generated persona and knowledge base in its existing configuration.

1. Check the employee account, choose a configured chat model under **Analysis model**, and select **Start initialization**. Use **Manage model providers** to add a model if needed.
2. Inspect **Original materials covered in this run** and **Processing details and recovery**. Raw source counts and curated business topic counts are separate. Each stage shows completed, failed and total work; validated partial results remain usable.
3. Select **Generate and save collected data** to stop collection, complete extraction and consolidation, then save automatically. Alternatively, **Review and save** the topics, profile, expression samples, sources, evidence dates and confidence states. Supported facts are preselected for memory. When no usable persona prompt was generated, save knowledge and memory first. A draft cannot be saved while a different model is selected. Saved tasks without a model require an explicit selection.
4. Check **Persona, Work knowledge base, Long-term memory** separately. Interrupted outputs retain their counts and receipts and await retry. **Retry unfinished work** keeps successful batches and completed results, uses the model for this run, and does not collect more after choosing collected data. Long-term memory is written to the remote Memory Brain; when it is not enabled or unreachable, the persona and knowledge base are still saved. If this run's model goes offline, retry is unavailable; initialize again. Upgrading to the remote-memory release clears earlier initialization tasks and their materials once; generated personas and work knowledge bases are kept and updated in place by the next initialization. See [WebUI: Initialize my virtual persona](./webui.md#virtual-person-initialization) for review, cancellation, exit and recovery behavior.

## Long-term memory service

Long-term memory connects to a remote OpenViking service. Its extraction and embedding models are configured on the server and do not follow your local default chat model. The address and your personal key are issued at TMS sign-in and removed on sign-out. When the service is unreachable, replies continue and recall waits at most 3 seconds; after 3 consecutive failures recall pauses for 60 seconds. Conversations queue locally meanwhile and are submitted after recovery.

Long-term memory follows HaulBot's existing conversation admission rules. Authorized conversations entering the native main Agent, including internal chat and Feishu private/group chats, recall memory through MCP before a request and submit extraction asynchronously through the official session API after the turn. OpenViking decides whether to create memories; a retrieval count does not indicate that a new memory was written.

These conversations share the signed-in account's memory store across channels and bots, while source conversations remain separately archived. The memory switch controls automatic recall and capture; persona tool selection controls explicit memory tools. Capture starts with new turns, without importing past conversations automatically.

## Theme and plugin version requirements

Use **Options → Theme** in the top-right menu to choose Light, Dark, or System. System clears the desktop window's appearance override and updates the page when the system appearance changes. Light and Dark keep the selected appearance.

The **HaulBot Version Requirement** on a plugin card is the range of supported core versions, separate from the plugin's own version.

## Updates

The top-right menu's **Update HaulBot** action explains manual installation and links to [our downloads](https://github.com/Hzllo/HaulBot-desktop/releases). Until an installer is published, use the complete DMG supplied by your team. Fully quit HaulBot, replace the app in Applications, then reopen it. Back up data through **Settings → Backup & Restore** before upgrading.

| Previous entry | HaulBot entry |
| --- | --- |
| Update AstrBot / switch core version online | Update HaulBot → download the complete installer |
| Update the dashboard separately | Update together with the complete HaulBot installer |
| Overview resource cards, official documentation and GitHub entries | Removed; Overview retains setup and runtime status |
| Overview after first account setup | First-use guide; reopen through System Settings → Maintenance |

HaulBot does not download official AstrBot core, WebUI, or desktop updates. Reinstall the matching complete HaulBot package if the core and WebUI versions differ. For source deployments, build `dashboard/` from the same core commit.

![HaulBot manual update instructions](./images/haulbot-manual-update-en.jpg)

## Attribution and support

About displays only the HaulBot brand, maintainer, version and build. Overview resource cards and the documentation, FAQ, GitHub and source buttons have been removed. Distributed packages still include corresponding source, original copyright and license files. Technical namespaces and plugin version declarations keep their existing contracts.

Brand icons use the supplied square ICO. Plugin cards and detail pages contain each image within fixed square dimensions without stretching or cropping it. The ICO has a maximum size of 64×64; it is not a high-resolution master.

Report issues in [our core repository](https://github.com/Hzllo/AstrBot/issues). Review exported diagnostics before sharing them; do not include model keys, tokens, or sensitive conversations.
