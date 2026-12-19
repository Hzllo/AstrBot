"""Default system plugin registering the employee channel and authenticated API."""

import asyncio
import hashlib
import json

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.web import error_response, json_response, request
from astrbot.core.agent.message import TextPart
from astrbot.core.platform.astr_message_event import is_local_chat_event
from astrbot.core.platform.register import unregister_platform_adapters_by_module
from astrbot.core.platform.sources.lark.shared_app import set_shared_app_provider
from astrbot.core.platform.sources.webchat.webchat_event import WebChatMessageEvent

from .adapter import TYPE, register_adapter
from .connection import EmployeeConnection, normalize_bot_config
from .worker_client import WorkerError

WEBCHAT_ONLY = "该能力仅在本机 HaulBot 聊天中可用"
NOT_AUTHORIZED = "飞书员工账号未授权或授权已失效，请先在「连接飞书」中扫码授权后再试。"
TOOL_ERRORS = {
    "AUTH_REQUIRED": NOT_AUTHORIZED,
    "IDENTITY_MISMATCH": NOT_AUTHORIZED,
    "ACCOUNT_CHANGED": NOT_AUTHORIZED,
    "NOT_CONFIGURED": NOT_AUTHORIZED,
    "MISSING_SCOPE": "飞书员工账号缺少所需权限，请在「连接飞书」中重新扫码授权后再试。",
    "INVALID_TARGET": "请只指定一个群（oc_ 开头）或一个联系人（ou_ 开头），可先用查人查群工具获取。",
    "INVALID_REQUEST": "参数无效：请检查查找类型、名称长度、条数（1-50）或翻页标记。",
    "INVALID_SEND": "消息内容不能为空，且不能超过长度上限。",
    "DELIVERY_UNCERTAIN": "消息可能已发出但飞书未确认，请先到飞书核对，不要直接重发。",
    "WORKER_FAILED": "飞书数字员工连接不可用，请在「连接飞书」中检查连接状态后再试。",
}
TOOL_FAILED = (
    "飞书未能完成该操作，请确认群或联系人是否正确且员工账号可以访问，稍后再试。"
)
# A send that timed out or returned no message ID may still have reached Feishu.
UNCERTAIN_SEND_CODES = {"PROCESS_TIMEOUT", "DELIVERY_UNCERTAIN"}


class Main(star.Star):
    async def initialize(self):
        self.connection = EmployeeConnection(self.context.platform_manager)
        register_adapter(self.connection)
        set_shared_app_provider(self.connection.native_app_credentials)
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

    @staticmethod
    def _local_chat(event: AstrMessageEvent) -> bool:
        # Tools of a reserved plugin bypass per-bot plugin selection; limit them to
        # input the owner typed in the local ChatUI, whatever the event's platform.
        return (
            is_local_chat_event(event)
            and event.get_platform_name() != "haulbot_workbench"
        )

    @staticmethod
    def _cli_turn(event):
        turn = event.get_extra("feishu_turn")
        if (
            not isinstance(event, WebChatMessageEvent)
            or not Main._local_chat(event)
            or turn is None
            or not callable(getattr(turn, "current", None))
            or not turn.current()
            or turn.turn_id != event.message_obj.message_id
            or turn.conversation != event.get_extra("view_session_id")
        ):
            raise ValueError(WEBCHAT_ONLY)
        return turn

    @filter.llm_tool(name="feishu_cli")
    async def feishu_cli(
        self, event: AstrMessageEvent, argv: list[str], stdin: str = ""
    ) -> str:
        """以绑定员工身份直调随包飞书 CLI。先查同版官方帮助和技能，按本人请求选择参数；直接读取官方 stdout、stderr、exit_code 和业务结果。由官方 CLI 处理原生授权、权限与确认，不增加宿主确认步骤。指定应用使用原应用消息通路，不用员工兜底。仅本人本机聊天，失败或未知结果不自动重试、不切换通道。不能传 Shell、程序路径、凭据或覆盖独立配置。整理文档须说明来源及实际读取范围。文档缺权可在原员工连接页由本人重新扫码，仍需应用开通及资源分享。

        Args:
            argv(array[string]): 官方子命令参数数组，不含程序名或 Shell。
            stdin(string): 官方命令需要的内存文本输入，原样传入，不加换行。
        """
        try:
            turn = self._cli_turn(event)
        except ValueError:
            return WEBCHAT_ONLY
        connection = getattr(self, "connection", None)
        if connection is None or connection._closed:
            return TOOL_ERRORS["WORKER_FAILED"]
        try:
            result = await connection.cli_execute(
                turn, {"argv": argv, **({"stdin": stdin} if stdin else {})}
            )
            if self._cli_turn(event) is not turn:
                raise ValueError("Owner turn changed.")
            return json.dumps(result, ensure_ascii=False)
        except asyncio.CancelledError:
            raise
        except (WorkerError, TimeoutError, OSError, ValueError):
            return "飞书未返回可确认的结果，请核对官方状态；不要自动重试或更换通道。"

    async def _employee_tool(self, event: AstrMessageEvent, call, *, send=False) -> str:
        try:
            turn = self._cli_turn(event)
        except ValueError:
            return WEBCHAT_ONLY
        connection = getattr(self, "connection", None)
        if connection is None or connection._closed:
            return TOOL_ERRORS["WORKER_FAILED"]
        try:
            identity = await connection.cli_identity(turn)
            if self._cli_turn(event) is not turn:
                raise ValueError("Owner turn changed.")
            result = await call(connection)
            if self._cli_turn(event) is not turn:
                raise ValueError("Owner turn changed.")
            if identity != await connection.cli_identity(turn):
                raise WorkerError("Employee binding changed.", code="ACCOUNT_CHANGED")
            if self._cli_turn(event) is not turn:
                raise ValueError("Owner turn changed.")
        except WorkerError as exc:
            if send and (
                exc.code in UNCERTAIN_SEND_CODES
                or isinstance(exc.__cause__, (TimeoutError, ConnectionError))
            ):
                return TOOL_ERRORS["DELIVERY_UNCERTAIN"]
            return TOOL_ERRORS.get(exc.code, TOOL_FAILED)
        except TimeoutError:
            return TOOL_ERRORS["DELIVERY_UNCERTAIN"] if send else TOOL_FAILED
        except (ValueError, OSError):
            return TOOL_ERRORS["DELIVERY_UNCERTAIN"] if send else TOOL_FAILED
        if send and not (isinstance(result, dict) and result.get("message_id")):
            return TOOL_ERRORS["DELIVERY_UNCERTAIN"]
        return json.dumps(result, ensure_ascii=False)

    @filter.llm_tool(name="feishu_search_targets")
    async def feishu_search_targets(
        self, event: AstrMessageEvent, kind: str, query: str = "", page_token: str = ""
    ) -> str:
        """按名称查找飞书员工账号可见的联系人或群聊，得到后续读消息、发消息所需的 ID。

        Args:
            kind(string): 查找类型：user 表示联系人，group 表示群聊。
            query(string): 联系人或群名称关键字；查群时留空则列出已加入的群。
            page_token(string): 仅查群时使用，填上一页返回的 page_token 获取下一页。
        """
        return await self._employee_tool(
            event,
            lambda connection: connection.targets(kind, query, page_token),
        )

    @filter.llm_tool(name="feishu_read_messages")
    async def feishu_read_messages(
        self,
        event: AstrMessageEvent,
        chat_id: str = "",
        user_id: str = "",
        limit: int = 20,
        page_token: str = "",
    ) -> str:
        """读取飞书员工账号所在的某个群或与某个联系人私聊的最近消息，按时间从新到旧返回发送人、时间、文本，附件只给名称和类型。

        Args:
            chat_id(string): 群聊 ID（oc_ 开头），与 user_id 二选一。
            user_id(string): 私聊联系人 ID（ou_ 开头），与 chat_id 二选一。
            limit(number): 本页条数，1-50，默认 20。
            page_token(string): 填上一页返回的 page_token 继续读更早的消息。
        """
        return await self._employee_tool(
            event,
            lambda connection: connection.tool(
                "messages",
                {
                    "chat_id": chat_id,
                    "user_id": user_id,
                    "limit": int(limit),
                    "page_token": page_token,
                },
            ),
        )

    @filter.llm_tool(name="feishu_send_message")
    async def feishu_send_message(
        self, event: AstrMessageEvent, text: str, chat_id: str = "", user_id: str = ""
    ) -> str:
        """以飞书员工本人身份给一个群或一个联系人发送一条文本消息。只有用户在当前对话里明确要求发送时才可调用，不要自行决定发送；一次只发给一个对象，不发附件。发送后必须在回复里告诉用户发给了谁、发了什么。

        Args:
            text(string): 要发送的文本内容。
            chat_id(string): 群聊 ID（oc_ 开头），与 user_id 二选一。
            user_id(string): 联系人 ID（ou_ 开头），与 chat_id 二选一。
        """
        if not self._local_chat(event):
            return WEBCHAT_ONLY
        # One user turn re-sending the same text to the same target is one message.
        key = hashlib.sha256(
            json.dumps(
                [
                    event.unified_msg_origin,
                    event.message_obj.message_id,
                    chat_id,
                    user_id,
                    text,
                ]
            ).encode()
        ).hexdigest()[:50]
        return await self._employee_tool(
            event,
            lambda connection: connection.tool(
                "send",
                {
                    "chat_id": chat_id,
                    "user_id": user_id,
                    "text": text,
                    "idempotency_key": key,
                },
            ),
            send=True,
        )

    def _account(self):
        if not request.username:
            raise PermissionError("Dashboard authentication is required.")
        return self.connection

    async def status(self):
        try:
            connection = self._account()
            data = await connection.auth_status()
            # Whether a native Feishu bot can be created from this connection.
            data["native_app_ready"] = (
                await asyncio.to_thread(connection.native_app_credentials) is not None
            )
            return json_response({"status": "ok", "data": data})
        except (ValueError, WorkerError, TimeoutError) as exc:
            return error_response(str(exc), status_code=400)

    async def authorize(self):
        try:
            owner = None
            if request.auth_via == "jwt" and request.client_host in {
                "127.0.0.1",
                "::1",
            }:
                from astrbot.dashboard.api.auth import _decode_dashboard_session

                host_request = request._request
                owner = host_request.app.state.services.auth.feishu_turn(
                    _decode_dashboard_session(host_request)
                )
            return json_response(
                {"status": "ok", "data": await self._account().auth_start(owner=owner)}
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
        set_shared_app_provider(None)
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
