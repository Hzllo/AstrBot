# HaulBot 内部试用版

HaulBot 由 HAULGO LOGISTICS 基于 AstrBot 与 AstrBot Desktop 维护。首次交付面向 Apple Silicon Mac，安装包包含 Python 内核和 WebUI；模型服务仍需在应用内配置。此版本为内部试用包，尚未公开发布，图标使用当前提供的位图素材。

## 安装和首次使用

1. 打开团队提供的 HaulBot arm64 DMG，将 `HaulBot.app` 拖入 Applications。
2. 启动 HaulBot，等待本机内核就绪。桌面端沿用本机可信会话；独立浏览器访问时按提示登录并设置账户。
3. 新账户首次完成设置后会进入对话式首次引导，可逐步配置 AI 模型、测试模型、连接消息平台及确认本机能力。已使用过的账户不会因升级自动重跑；随时可从「系统设置 → 维护 → 重新进入首次引导」打开。也可以继续使用「概览」的快速开始入口。
4. 切换到聊天模式，选择已配置的模型并发送消息。插件与知识库继续使用现有对应入口。

默认数据在 `~/.haulbot`，其中 `data/` 保存配置、插件、聊天和知识库，`logs/` 保存日志。安装和更新不会迁移 `~/.astrbot`。默认 WebUI 仅监听本机 `127.0.0.1:6185`；请避免与使用相同端口的其他应用同时启动。

![HaulBot 中文总览](./images/haulbot-overview-zh.jpg)

## 更新

右上角功能菜单的「更新 HaulBot」显示手动安装说明与[自有下载页](https://github.com/Hzllo/HaulBot-desktop/releases)。内部首包未公开时，请使用团队提供的完整 DMG。完全退出 HaulBot 后再覆盖 Applications 中的应用，然后重新启动。更新前可在「系统设置 → 备份与恢复」导出数据备份。

界面入口变化：

| 原入口 | HaulBot 入口 |
| --- | --- |
| 更新 AstrBot、在线切换内核版本 | 更新 HaulBot → 下载完整安装包 |
| 单独更新管理面板 | 随完整 HaulBot 安装包一起更新 |
| 总览相关资源、官方文档与 GitHub 入口 | 已移除；总览保留快速配置与运行状态 |
| 首次账户设置后进入总览 | 首次引导；可从系统设置 → 维护重新进入 |

HaulBot 不下载官方 AstrBot 内核、WebUI 或桌面更新。若提示 WebUI/内核版本不匹配，请安装匹配的完整 HaulBot 包；源码运行时从同一提交构建 `dashboard/`。

![HaulBot 手动更新说明](./images/haulbot-manual-update-zh.jpg)

## 来源和反馈

「关于」只显示 HaulBot 品牌、维护者、版本与 Build 编号。总览相关资源卡片，以及设置中的官方文档、FAQ、GitHub 和源码按钮均已移除。分发包仍附带对应源码、原始版权与许可证文件。技术命名空间和插件版本声明继续沿用现有契约。

品牌图标使用提供的方形 ICO，插件卡片和详情页按固定方形尺寸等比例完整显示，不裁切或拉伸标识。ICO 最大为 64×64，不能视为高清母版。

问题反馈使用 [HaulBot 核心仓库 Issues](https://github.com/Hzllo/AstrBot/issues)。导出诊断前检查内容，避免分享模型密钥、Token 和敏感会话。
