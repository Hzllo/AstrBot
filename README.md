# HaulBot

HAULGO LOGISTICS 的本地 AI 助手，基于 AstrBot 定制，支持 macOS Apple Silicon 和 Windows x64。

HaulBot 保留 AstrBot 的聊天、模型接入、插件、知识库、MCP 和消息平台能力，使用自己的产品品牌、应用数据目录和完整安装包发行流程。

侧栏“公司资产”下的“智能大脑”提供我的记忆、我的资料、团队资料、搜索记忆和检索大脑五个入口。记忆存放在远程
[OpenViking](https://github.com/volcengine/OpenViking) 服务，地址和本人密钥随 TMS 登录由 data 服务下发，
退出登录即清除；记忆服务不可用时对话照常回复。安装包随附 512 维 BGE 向量模型，供知识库和虚拟人使用。

- [核心与 WebUI 源码](https://github.com/Hzllo/AstrBot)
- [桌面端源码与安装包](https://github.com/Hzllo/HaulBot-desktop)
- [问题反馈](https://github.com/Hzllo/AstrBot/issues)
- [使用说明（中文）](docs/zh/use/haulbot.md) · [User guide (English)](docs/en/use/haulbot.md)
- [上游 AstrBot](https://github.com/AstrBotDevs/AstrBot) · [上游文档](https://docs.astrbot.app)

## 桌面安装与升级

**从未隔离账号的桌面版升级后，首次启动会直接清空本机旧数据和授权，包括应用内备份。** 请先把要保留的文件和备份导出到 `~/.haulbot` 以外。详见[升级与换号说明](docs/zh/use/haulbot.md#local-data)。

从 [HaulBot Releases](https://github.com/Hzllo/HaulBot-desktop/releases) 获取完整安装包。Apple Silicon Mac 打开 DMG 后将 `HaulBot.app` 拖入 Applications，Windows x64 运行安装程序。安装包包含桌面壳、Core、WebUI、CPython 和基础 Python 依赖。模型服务账号及额外插件/MCP 所需的外部程序由用户按需配置。

在右上角选择「选项 → 更新 HaulBot」检查正式版本。桌面端可下载匹配的安装包并校验 SHA-256。请先备份 `~/.haulbot`，完全退出应用，再手动安装。试用包的 Windows 安装程序未签名，macOS 应用采用临时签名且未经公证。请保留系统安全保护。

HaulBot 仅使用自有安装包。数据默认存放在 `~/.haulbot`，独立于官方 `~/.astrbot`，首次安装不自动搬迁官方数据。

## 本地源码开发

技术模块名、插件 API 和 `astrbot` CLI 保留上游契约。`pyproject.toml` 与 `astrbot/__init__.py` 声明同一产品版本，WebUI、桌面端、安装包和发布标签沿用该版本。

```bash
uv sync --group dev
cd dashboard
pnpm install --frozen-lockfile
pnpm build
cd ..
uv run main.py
```

WebUI 构建会写入与 Core 匹配的版本标记。源码启动使用本地 `dashboard/dist`，桌面包使用经 manifest 校验的内置资源；缺失资源时应重新构建或安装自有 HaulBot 包。开发时可在另一个终端的 `dashboard/` 中运行 `pnpm dev`。

桌面默认 WebUI 监听本机 `127.0.0.1:6185`。若已有程序占用该端口，请先退出已有实例或使用现有配置机制指定端口。HaulBot 不会自动更改模型、平台、插件、认证和会话业务规则。

## 检查与上游同步

```bash
uv run ruff format --check .
uv run ruff check .
uv run pytest tests/test_haulbot_distribution.py tests/test_main.py tests/test_runtime_env.py
cd dashboard
pnpm i18n:check
pnpm typecheck
pnpm build
```

两仓都以 `main` 保存官方同步源码、以 `master` 保存 HaulBot 产品代码。需求从各自产品 `master` 创建；核心 `main` 跟踪官方 `master`，桌面 `main` 跟踪官方 `main`。桌面构建默认获取本仓库 `master`，开始时固定提交 SHA，再内置同一份 Core/WebUI。分支、验证和上游升级步骤见 [开发指南](docs/development.md)，渐进加载入口见 [AGENTS.md](AGENTS.md)。

## 来源与许可证

HaulBot 派生自 [AstrBot](https://github.com/AstrBotDevs/AstrBot)，感谢 Soulter 与所有上游贡献者；桌面端派生自 [AstrBot Desktop](https://github.com/AstrBotDevs/AstrBot-desktop)。本仓库保留原作者版权与 [GNU Affero General Public License](LICENSE)。自有品牌修改始于 2026-12-01。

分发修改后的安装包时，须一并提供或清晰链接到该安装包对应的完整修改后源码、构建脚本和许可证；只链接上游原版源码不能代替本发行版的对应源码。若以修改版提供网络服务，也应按 AGPL 第 13 条向远程交互用户提供对应源码获取入口。第三方插件和依赖遵循各自许可证。
