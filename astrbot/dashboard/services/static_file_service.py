from __future__ import annotations

from pathlib import Path


class StaticFileService:
    INDEX_ROUTES = (
        "/",
        "/auth/login",
        "/config",
        "/logs",
        "/extension",
        "/dashboard/default",
        "/alkaid",
        "/alkaid/knowledge-base",
        "/alkaid/long-term-memory",
        "/alkaid/other",
        "/console",
        "/chat",
        "/settings",
        "/platforms",
        "/providers",
        "/about",
        "/extension-marketplace",
        "/conversation",
        "/tool-use",
    )
    NOT_FOUND_MESSAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HaulBot · WebUI files are missing</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
font-family:-apple-system,BlinkMacSystemFont,sans-serif;background:#f6f7f9;color:#1f2328}
main{max-width:680px;padding:32px;background:white;border:1px solid #e5e7eb;border-radius:16px}
p{line-height:1.7}a{color:#004b80}a:focus-visible{outline:3px solid #f6b000;outline-offset:4px}
code{background:#f3f4f6;padding:2px 6px;border-radius:4px}
</style></head><body><main>
<h1>HaulBot WebUI 文件缺失</h1>
<p>请重新安装与当前版本匹配的 HaulBot 完整安装包。源码部署请在自己的源码中运行
<code>cd dashboard &amp;&amp; pnpm install --frozen-lockfile &amp;&amp; pnpm build</code>，
然后重启。HaulBot 不会自动下载官方 AstrBot 面板覆盖定制。</p>
<p><a href="https://github.com/Hzllo/HaulBot-desktop/releases">HaulBot 安装包</a> ·
<a href="https://github.com/Hzllo/AstrBot">HaulBot 源码</a></p>
<section lang="en"><h2>HaulBot WebUI files are missing</h2>
<p>Reinstall the matching full HaulBot installer. For a source deployment, run
<code>cd dashboard &amp;&amp; pnpm install --frozen-lockfile &amp;&amp; pnpm build</code>
in your own checkout and restart. HaulBot does not download upstream WebUI assets.</p></section>
</main></body></html>"""

    def list_index_routes(self) -> tuple[str, ...]:
        return self.INDEX_ROUTES

    def get_not_found_message(self) -> str:
        return self.NOT_FOUND_MESSAGE

    def resolve_index_file(self, static_folder: str | Path | None) -> Path | None:
        if not static_folder:
            return None
        index_file = Path(static_folder) / "index.html"
        if index_file.is_file():
            return index_file
        return None

    def resolve_static_file(
        self,
        static_folder: str | Path | None,
        requested_path: str,
    ) -> Path | None:
        if not static_folder or not requested_path:
            return None
        if requested_path.startswith("api/"):
            return None
        path_parts = requested_path.replace("\\", "/").split("/")
        if requested_path.startswith(("/", "\\")) or ".." in path_parts:
            return None

        static_root = Path(static_folder).resolve()
        target_file = (static_root / requested_path).resolve()
        try:
            target_file.relative_to(static_root)
        except ValueError:
            return None

        if target_file.is_file():
            return target_file
        return None
