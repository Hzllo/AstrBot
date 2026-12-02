# Feishu employee account integration

- Added a built-in Feishu employee plugin and a distinct employee account bot type.
- New entry: Bots → Create bot → name the bot → 飞书数字员工（员工账号） → shared employee QR authorization → search and select groups/private contacts → save. Existing Feishu bot integration keeps its own entry.
- Multiple bots share one employee account and worker, keep independent Agent profiles, and reject overlapping enabled reply targets before saving. Renaming a bot preserves its internal ID and history; disabling one bot leaves other bots running.
- Employee messages enter the normal internal Agent pipeline with independent per-bot, chat and thread history. Selected people are private-chat targets only; groups still require a real mention of the employee.
- Missing platform plugins lock configuration editing to protect credential fields.
- Fixed System theme selection to release the desktop appearance override and follow subsequent system changes.
- Plugin compatibility labels and warnings now consistently display HaulBot while keeping existing version checks.
- 完整使用步骤：[中文](../docs/zh/use/feishu-employee.md) / [English](../docs/en/use/feishu-employee.md)。
