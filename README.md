# HaulBot

HAULGO LOGISTICS 的本地 AI 助手，基于 AstrBot 定制。**HaulBot Build 2 · macOS Apple Silicon / Windows x64 内部试用版**。

HaulBot 保留 AstrBot 的聊天、模型接入、插件、知识库、MCP 和消息平台能力，使用自己的产品品牌、应用数据目录和完整安装包发行流程。

长期记忆在同一窗口的“未来任务”下方提供统计、文件系统、上下文编排、检索和 Agent 经验页面，沿用 HaulBot
单人登录。核心直接采用 [OpenViking 0.5.7 源码](third_party/openviking/HAULBOT.md)二开，
不另建一套记忆引擎。桌面资源准备会从该源码构建隔离运行环境，并随包提供 512 维 BGE 向量模型，
供长期记忆与新建知识库共用；源码开发环境缺少这些资源时会显示待配置，不自动下载或调用收费服务。

- [核心与 WebUI 源码](https://github.com/Hzllo/AstrBot)
- [桌面端源码与安装包](https://github.com/Hzllo/HaulBot-desktop)
- [问题反馈](https://github.com/Hzllo/AstrBot/issues)
- [使用说明（中文）](docs/zh/use/haulbot.md) · [User guide (English)](docs/en/use/haulbot.md)
- [上游 AstrBot](https://github.com/AstrBotDevs/AstrBot) · [上游文档](https://docs.astrbot.app)

## macOS 安装与升级

一期安装包面向 Apple Silicon（arm64），包含桌面壳、Core、WebUI、CPython 和基础 Python 依赖。下载与你的架构匹配的 HaulBot DMG，将 `HaulBot.app` 拖入 Applications 后启动。模型服务账号及额外插件/MCP 所需的外部程序由用户按需配置。

Build 1 是内部试用构建，不代表经过 Apple 公证的正式发行。请以交付的校验和、构建记录和签名状态为准；不要通过关闭系统保护来安装。

HaulBot 使用完整安装包手动升级：先备份 `~/.haulbot`，完全退出应用，再用新的 HaulBot 安装包覆盖。应用不会下载官方 AstrBot Core、WebUI 或桌面安装包覆盖定制。数据默认存放在 `~/.haulbot`，独立于官方 `~/.astrbot`；首次安装不自动搬迁官方数据。首期尚未发布的安装包由项目维护者直接提供，不存在于 Releases 的文件不会自动生成。

## 本地源码开发

技术模块名、插件 API 和 `astrbot` CLI 保留上游契约。Core 兼容版本以 `pyproject.toml` 和 `astrbot/__init__.py` 为准；HaulBot 构建编号独立记录，不将插件兼容版本改为 `0.1.0`。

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
