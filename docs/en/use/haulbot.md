# HaulBot internal preview

HAULGO LOGISTICS maintains HaulBot based on AstrBot and AstrBot Desktop. The first installer targets Apple Silicon Macs and bundles the Python core and WebUI. Configure a model service inside the app before chatting. This internal build has not been publicly released and uses the supplied bitmap branding assets.

## Installation and first use

1. Open the HaulBot arm64 DMG supplied by your team and drag `HaulBot.app` into Applications.
2. Start HaulBot and wait for the local backend. Desktop uses its existing trusted local session. When accessing from a separate browser, follow the login and account setup prompts.
3. A new account enters conversational setup after its first account setup. Configure and test a model, connect a messaging platform if needed, and review local capabilities. Upgrades do not automatically repeat this guide for existing accounts. Reopen it through **System Settings → Maintenance → Reopen setup**, or keep using the quick-start entries in Overview.
4. Switch to Chat, select your model, and send a message. Plugins and the knowledge base retain their existing entry points.

Data lives in `~/.haulbot`: `data/` holds configuration, plugins, conversations, and knowledge bases; `logs/` holds logs. Installation does not migrate `~/.astrbot`. The WebUI listens on `127.0.0.1:6185` by default; avoid running another app on that port at the same time.

![HaulBot overview](./images/haulbot-overview-en.jpg)

## Initialize my virtual persona {#virtual-person-initialization}

New entry: **Overview → below Quick Onboarding → Initialize my virtual persona**. After connecting your Feishu employee account, use its existing authorization to gather accessible chats, documents and meeting notes. An unavailable source does not stop the others; granting additional permissions is not a prerequisite.

Documents combine search, cloud-space folders, team knowledge spaces and your personal document library, with duplicates removed before accessible text is read.

1. Check the employee account, choose **Apply to configuration**, review the **Analysis model** and **Affected bots**, then select **Start initialization**.
2. Inspect the actual counts under **Sources covered in this run** and expand **Processing details and recovery**. These counts describe this run, not complete account history.
3. Once usable material is available, select **Generate and apply collected data** to stop further collection, analyze the retrieved material with the model and automatically save results without another review. A few read failures do not block processing. Alternatively, wait for the draft and select **Review and apply**. Edit the persona prompt, check sources and speaker attribution, review **Facts to save in long-term memory**, then select **Apply reviewed results**. Evidenced facts are selected by default; select **Needs confirmation** items only after checking them yourself. Memory is shared by bots on this device.
4. Check **Persona, Work knowledge base, Long-term memory** separately. Memory still processing is not completed memory. **Retry unfinished work** resumes unfinished collection or retries failed analysis and saving; after choosing collected data, it does not collect more. Failure details and completed results are retained. Disabled memory stays disabled while other results can continue.

The flow retains existing knowledge bases, tool/skill selections, model settings, bot reply scopes and conversation routing. **Cancel this run** stops future work without undoing saved results or submitted memory extraction. Leaving the page or hiding the window keeps work running; fully quitting pauses it, and the next launch resumes saved progress.

See [WebUI: Initialize my virtual persona](./webui.md#virtual-person-initialization) for the full procedure.

## Long-term memory models

Memory extraction follows the selected configuration profile's default model and supports OpenAI-compatible Chat Completions and Responses. It starts with **Default configuration**; select another profile on the Long-term Memory page when needed. The installer supplies the shared local embedding model, while extraction uses your existing model service configuration.

Long-term memory follows HaulBot's existing conversation admission rules. Authorized conversations entering the native main Agent, including internal chat and Feishu private/group chats, recall memory before a request and submit extraction asynchronously through MCP after the turn. OpenViking decides whether to create memories; a retrieval count does not indicate that a new memory was written.

These conversations share the existing single-user memory store across channels and bots, while source conversations remain separately archived. The memory switch controls automatic recall and capture; persona tool selection controls explicit memory tools. Capture starts with new turns, without importing past conversations automatically.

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
