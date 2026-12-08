"""Default system plugin registering the employee channel and authenticated API."""

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.web import error_response, json_response, request
from astrbot.core.agent.message import TextPart
from astrbot.core.platform.register import unregister_platform_adapters_by_module

from .adapter import TYPE, register_adapter
from .connection import EmployeeConnection, normalize_bot_config
from .worker_client import WorkerError


class Main(star.Star):
    async def initialize(self):
        self.connection = EmployeeConnection(self.context.platform_manager)
        register_adapter(self.connection)
        self.context.register_web_api(
            "/haulbot_feishu_employee/account",
            self.status,
            ["GET"],
            "Employee authorization status",
        )
        self.context.register_web_api(
            "/haulbot_feishu_employee/authorize",
            self.authorize,
            ["POST"],
            "Start employee authorization",
        )
        self.context.register_web_api(
            "/haulbot_feishu_employee/targets",
            self.targets,
            ["GET"],
            "Search employee groups and contacts",
        )
        self.context.register_web_api(
            "/haulbot_feishu_employee/validate",
            self.validate,
            ["POST"],
            "Validate a bot's exclusive reply targets",
        )
        manager = self.context.platform_manager
        if manager.initialized:
            for config in manager.platforms_config:
                if config.get("type") == TYPE and config.get("enable"):
                    await manager.resume_platform(config)

    @filter.on_llm_request()
    async def employee_reply_context(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """Tell the employee's model who is speaking and in which group.

        Applies only to this platform, whatever the profile's identifier and
        group-name switches are, so other Bots keep their configured prompts.
        """
        if event.get_platform_name() != TYPE:
            return
        settings = self.context.get_config(umo=event.unified_msg_origin).get(
            "provider_settings", {}
        )
        lines = []
        if not settings.get("identifier") and event.get_sender_name():
            lines.append(f"发言人：{event.get_sender_name()}")
        group = event.message_obj.group
        if group and group.group_name and not settings.get("group_name_display"):
            lines.append(f"群聊：{group.group_name}")
        if lines:
            req.extra_user_content_parts.append(
                TextPart(
                    text="<system_reminder>" + "\n".join(lines) + "</system_reminder>"
                )
            )

    def _account(self):
        if not request.username:
            raise PermissionError("Dashboard authentication is required.")
        return self.connection

    async def status(self):
        try:
            return json_response(
                {"status": "ok", "data": await self._account().auth_status()}
            )
        except (ValueError, WorkerError, TimeoutError) as exc:
            return error_response(str(exc), status_code=400)

    async def authorize(self):
        try:
            return json_response(
                {"status": "ok", "data": await self._account().auth_start()}
            )
        except (ValueError, WorkerError, TimeoutError) as exc:
            return error_response(str(exc), status_code=400)

    async def targets(self):
        try:
            data = await self._account().targets(
                request.query.get("kind", ""),
                request.query.get("query", ""),
                request.query.get("page_token", ""),
            )
            return json_response({"status": "ok", "data": data})
        except (ValueError, WorkerError, TimeoutError) as exc:
            return error_response(str(exc), status_code=400)

    async def validate(self):
        try:
            self._account()
            normalized = normalize_bot_config(
                await request.json(), self.context.platform_manager.platforms_config
            )
            return json_response({"status": "ok", "data": {"config": normalized}})
        except (ValueError, WorkerError, TimeoutError) as exc:
            return error_response(str(exc), status_code=400)

    async def terminate(self):
        self.connection._shutting_down = True
        manager = self.context.platform_manager
        for config in tuple(manager.platforms_config):
            if config.get("type") == TYPE:
                await manager.suspend_platform(config["id"])
        await self.connection.close()
        unregister_platform_adapters_by_module(__package__)
        self.context.registered_web_apis[:] = [
            item
            for item in self.context.registered_web_apis
            if not item[0].startswith("/haulbot_feishu_employee/")
        ]
