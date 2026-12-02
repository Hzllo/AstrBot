# Feishu employee account integration

- Added a built-in Feishu employee plugin and a distinct employee account bot type.
- New entry: Bots → Create bot → 飞书数字员工（员工账号） → save and enable → employee authorization. Existing Feishu bot integration keeps its own entry.
- Employee messages enter the normal internal Agent pipeline with independent per-account, chat and thread history.
- Missing platform plugins lock configuration editing to protect credential fields.
- Fixed System theme selection to release the desktop appearance override and follow subsequent system changes.
- Plugin compatibility labels and warnings now consistently display HaulBot while keeping existing version checks.
- 完整使用步骤：[中文](../docs/zh/use/feishu-employee.md) / [English](../docs/en/use/feishu-employee.md)。
