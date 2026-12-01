"""Default system plugin registering the employee channel and authenticated API."""

from astrbot.api import star
from astrbot.api.web import error_response, json_response, request
from astrbot.core.platform.register import unregister_platform_adapters_by_module

from .adapter import TYPE, FeishuEmployeeAdapter, register_adapter
from .worker_client import WorkerError


class Main(star.Star):
    async def initialize(self):
        register_adapter()
        self.context.register_web_api(
            "/haulbot_feishu_employee/<bot_id>/status",
            self.status,
            ["GET"],
            "Employee authorization status",
        )
        self.context.register_web_api(
            "/haulbot_feishu_employee/<bot_id>/authorize",
            self.authorize,
            ["POST"],
            "Start employee authorization",
        )
        manager = self.context.platform_manager
        if manager.initialized:
            for config in manager.platforms_config:
                if config.get("type") == TYPE and config.get("enable"):
                    await manager.resume_platform(config)

    def _adapter(self, bot_id):
        if not request.username:
            raise PermissionError("Dashboard authentication is required.")
        adapter = self.context.get_platform_inst(bot_id)
        if not isinstance(adapter, FeishuEmployeeAdapter):
            raise ValueError("Enable the Feishu employee bot before authorizing it.")
        return adapter

    async def status(self, bot_id):
        try:
            return json_response(
                {"status": "ok", "data": await self._adapter(bot_id).auth_status()}
            )
        except (ValueError, WorkerError, TimeoutError) as exc:
            return error_response(str(exc), status_code=400)

    async def authorize(self, bot_id):
        try:
            return json_response(
                {"status": "ok", "data": await self._adapter(bot_id).auth_start()}
            )
        except (ValueError, WorkerError, TimeoutError) as exc:
            return error_response(str(exc), status_code=400)

    async def terminate(self):
        manager = self.context.platform_manager
        for config in tuple(manager.platforms_config):
            if config.get("type") == TYPE:
                await manager.suspend_platform(config["id"])
        unregister_platform_adapters_by_module(__package__)
        self.context.registered_web_apis[:] = [
            item
            for item in self.context.registered_web_apis
            if not item[0].startswith("/haulbot_feishu_employee/")
        ]
