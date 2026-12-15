# Feishu employee account integration

- Added a built-in Feishu employee plugin and a distinct employee account bot type.
- Previous Bots → Create bot → 飞书数字员工 → shared employee QR authorization now opens through System → Connect Feishu, without creating or saving a bot. Bot forms retain account status and a connection-page link; only forms with unsaved changes require discard confirmation, and cancelled navigation keeps the form. Existing Feishu (Lark) integration keeps its own entry.
- Chat header → Bot moved below New chat in the chat sidebar, preserving the previous admin page and conversation. Dual sidebar arrows and mobile drawers retain one return control; embedded Chatbox has no added admin entry.
- System → Providers / Extensions / Data & Logs moved to the new System functions group in that order. System contains Overview, Chat, Platforms, Connect Feishu, and Config; extension pinning and local preferences remain unchanged.
- The connection page retains the existing QR flow, permissions, errors and retries, and explains shared reauthorization effects and that leaving the page does not revoke authorization.
- Multiple bots share one employee account and worker, keep independent Agent profiles, and reject overlapping enabled reply targets before saving. Renaming a bot preserves its internal ID and history; disabling one bot leaves other bots running.
- Employee messages enter the normal internal Agent pipeline with independent per-bot, chat and thread history. Selected people are private-chat targets only; groups still require a real mention of the employee.
- Missing platform plugins lock configuration editing to protect credential fields.
- Fixed System theme selection to release the desktop appearance override and follow subsequent system changes.
- Plugin compatibility labels and warnings now consistently display HaulBot while keeping existing version checks.
- 完整使用步骤：[中文](../docs/zh/use/feishu-employee.md) / [English](../docs/en/use/feishu-employee.md)。
