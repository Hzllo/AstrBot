# HaulBot internal preview

HAULGO LOGISTICS maintains HaulBot based on AstrBot and AstrBot Desktop. Installers for Apple Silicon Macs and Windows x64 include the Python core and WebUI. Configure a model service inside the app before chatting.

## Installation and first use

1. On an Apple Silicon Mac, open the HaulBot DMG and drag `HaulBot.app` into Applications. On Windows x64, run the HaulBot installer.
2. Start HaulBot and wait for the local backend. Desktop uses its existing trusted local session. When accessing from a separate browser, follow the login and account setup prompts.
3. A new account enters conversational setup after its first account setup. Configure and test a model, connect a messaging platform if needed, and review local capabilities. Upgrades do not automatically repeat this guide for existing accounts. Reopen it through **System Settings → Maintenance → Reopen setup**, or keep using the quick-start entries in Overview.
4. Switch to Chat, select your model, and send a message. Plugins and the knowledge base retain their existing entry points.

Data lives in `~/.haulbot`: `data/` holds configuration, plugins, conversations, and knowledge bases; `logs/` holds logs. Installation does not migrate `~/.astrbot`. The WebUI listens on `127.0.0.1:6185` by default; avoid running another app on that port at the same time.

## Initialize my virtual persona {#virtual-person-initialization}

Open **Connect Feishu → Initialize my virtual persona**. Use your connected Feishu employee's existing authorization to gather chats, documents and meeting notes, distill business topics, an evidenced profile and durable facts, then save persona, knowledge and memory separately. Raw sources remain evidence instead of becoming one knowledge document per message. Select an **Analysis model** here; each bot chooses the generated persona and knowledge base in its existing configuration.

1. Check the employee account and model under **Preparation**. A single chat model is selected automatically; with multiple models, use the **Analysis model** dropdown. Select **Start initialization**, or use **Manage model providers** to add a model if needed. Memory Brain readiness does not block starting.
2. Progress shows **Collect materials, Understand and organize, Generate persona and work knowledge base, Save to Memory Brain**. Collection shows message, document and meeting-note counts; understanding shows a percentage; memory shows actual written counts or why nothing was written. Expand the initially collapsed **View processing details** for **Original materials covered in this run**, issues and the time window. Raw source counts and curated business topic counts are separate; validated partial results remain usable.
3. **Stop** appears only while work is running: with usable material and eligibility to generate, it completes extraction and consolidation, then saves automatically; when the task is not eligible to use collected material, it only cancels future processing and retains saved results. Tasks awaiting review, cancelled or failed tasks, and paused tasks that are not actively continuing have no Stop action. Alternatively, **Review and save** the topics, profile, expression samples, sources, evidence dates and confidence states, and check the selection under **Save to Memory Brain**. Supported facts are preselected. When no usable persona prompt was generated, save knowledge and memory first. **Save reviewed resources** saves the existing draft without calling the analysis model to extract it again. Online drafts require their original model to be selected; to switch models, save first, then select **Initialize again**. A draft awaiting review can still be saved when its model is offline, without selecting that model; initializing again requires confirmation to discard unsaved results.
4. Check the **Persona, Work knowledge base, Memory Brain** cards under **Results for this run**, using **View** or **View results** to open the resource or draft. Interrupted outputs retain their counts and receipts and await retry. **Complete unfinished work** keeps successful batches and completed results, uses the model for this run, and does not collect more after choosing collected data. Long-term memory is written to the remote Memory Brain; when it is not enabled or unreachable, the persona and knowledge base are still saved. If this run's model goes offline, unfinished work cannot be retried, but a draft awaiting review can still be saved before initializing again. Upgrading to the remote-memory release clears earlier initialization tasks and their materials once; generated personas and work knowledge bases are kept and updated in place by the next initialization. See [WebUI: Initialize my virtual persona](./webui.md#virtual-person-initialization) for review, stopping, exit and recovery behavior.

## Long-term memory service

Long-term memory connects to a remote OpenViking service. Its extraction and embedding models are configured on the server and do not follow your local default chat model. The address and your personal key are issued at TMS sign-in and removed on sign-out. When the service is unreachable, replies continue and recall waits at most 3 seconds; after 3 consecutive failures recall pauses for 60 seconds. Conversations queue locally meanwhile and are submitted after recovery.

Long-term memory follows HaulBot's existing conversation admission rules. Authorized conversations entering the native main Agent, including internal chat and Feishu private/group chats, recall memory through MCP before a request and submit extraction asynchronously through the official session API after the turn. OpenViking decides whether to create memories; a retrieval count does not indicate that a new memory was written.

These conversations share the signed-in account's memory store across channels and bots, while source conversations remain separately archived. The memory switch controls automatic recall and capture; persona tool selection controls explicit memory tools. Capture starts with new turns, without importing past conversations automatically.

## Theme and plugin version requirements

Use **Options → Theme** in the top-right menu to choose Light, Dark, or System. System clears the desktop window's appearance override and updates the page when the system appearance changes. Light and Dark keep the selected appearance.

The **HaulBot Version Requirement** on a plugin card is the range of supported core versions, separate from the plugin's own version.

## Updates

1. Choose **Options → Update HaulBot** in the top-right corner. HaulBot checks for updates only when you open the dialog or choose **Check again**. You can see the current version, the latest stable version and its release notes. The dialog tells you if there is no stable release yet. Retry later if a network error or a rate limit prevents the check.
2. When an update is available, the desktop app selects a DMG for macOS ARM64 or an EXE for Windows x64. Select **Download installer** and wait for SHA-256 verification. The dialog shows the saved file in your Downloads folder. Failed downloads are discarded. Existing files are preserved. In a browser, click the platform button to download directly. If the browser cannot identify the architecture, choose **macOS ARM64** or **Windows x64**. Your browser manages the download.
3. Back up `~/.haulbot`, quit HaulBot completely, install manually and reopen the app. Windows preview builds are unsigned. Mac previews are ad-hoc signed and have no Apple notarization. Checksums verify file integrity. Follow your operating system's security prompts.

Your team distributes test installers separately. To read the bundled changelog offline, open **System Settings → About → Changelog**.

| Previous entry | HaulBot entry |
| --- | --- |
| Update AstrBot / switch core version online | Update HaulBot → download the complete installer |
| Update the dashboard separately | Update together with the complete HaulBot installer |
| Overview resource cards, official documentation and GitHub entries | Removed; Overview retains setup and runtime status |
| Overview after first account setup | First-use guide; reopen through System Settings → Maintenance |

HaulBot does not download official AstrBot core, WebUI, or desktop updates. Reinstall the matching complete HaulBot package if the core and WebUI versions differ. For source deployments, build `dashboard/` from the same core commit.

## Attribution and support

About displays the HaulBot brand, maintainer, product version and changelog. Overview resource cards and the documentation, FAQ, GitHub and source buttons have been removed. Distributed packages still include corresponding source, original copyright and license files. Technical namespaces and plugin version declarations keep their existing contracts.

Brand icons use the supplied square ICO. Plugin cards and detail pages contain each image within fixed square dimensions without stretching or cropping it. The ICO has a maximum size of 64×64; it is not a high-resolution master.

Report issues in [our core repository](https://github.com/Hzllo/AstrBot/issues). Review exported diagnostics before sharing them; do not include model keys, tokens, or sensitive conversations.
