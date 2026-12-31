from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from astrbot.core.resource_settings import (
    SourceSelectionGroup,
    without_sandbox_skill_selections,
)

BotCleanupTarget = Literal[
    "custom_rules",
    "preferences",
    "routing",
    "cron_jobs",
    "conversations",
    "message_history",
    "traces",
    "stats",
]


class OpenModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class ConfigProfileCreateRequest(BaseModel):
    name: str | None = None
    config: dict[str, Any] | None = None


class ConfigContentRequest(OpenModel):
    pass


class RenameRequest(BaseModel):
    name: str | None = None


class EnabledPatch(BaseModel):
    enabled: bool


class VirtualPersonStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str | None = Field(default=None, min_length=1, max_length=128)
    collection_range: Literal["1m", "3m", "6m", "1y"] = "3m"
    missing_only: bool = Field(
        default=False,
        description="Only create missing persona and knowledge resources. Rebinding alone needs no model.",
    )

    @model_validator(mode="after")
    def require_initialization_provider(self) -> VirtualPersonStartRequest:
        if not self.missing_only and self.provider_id is None:
            raise ValueError("A provider is required for initialization.")
        return self


class VirtualPersonUseCollectedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=1, max_length=128)
    apply_to_employee: bool = True


class VirtualPersonApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    persona_prompt: str | None = Field(default=None, min_length=0, max_length=3000)
    memory_fact_ids: (
        list[Annotated[str, Field(min_length=1, max_length=128)]] | None
    ) = None
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    apply_to_employee: bool | None = None


class MemoryFileWriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uri: str = Field(min_length=1, max_length=2048)
    content: str = Field(max_length=1024 * 1024)
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class VirtualPersonProgressCount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    total: int | None = Field(
        ge=0, description="Null until this stage's total is calculated."
    )


class VirtualPersonProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analysis: VirtualPersonProgressCount
    merge: VirtualPersonProgressCount
    knowledge_base: VirtualPersonProgressCount
    memory: VirtualPersonProgressCount


class VirtualPersonOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal[
        "pending",
        "processing",
        "completed",
        "failed",
        "paused",
        "unavailable",
        "conflict",
        "empty",
    ] = Field(description="empty: nothing was selected; error holds the reason.")
    id: str | None
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    error: str | None


class VirtualPersonOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    persona: VirtualPersonOutput
    knowledge_base: VirtualPersonOutput
    memory: VirtualPersonOutput


class VirtualPersonTaskResult(OpenModel):
    progress: VirtualPersonProgress
    outputs: VirtualPersonOutputs
    missing_outputs: list[Literal["persona", "knowledge_base"]] | None = Field(
        default=None,
        description="Resources requested for repair. Empty for rebinding, null for full initialization.",
    )
    provider_name: str | None = Field(
        description="Model display name saved when the round started."
    )
    provider_available: bool = Field(
        description="Whether the round's model is still an enabled chat model."
    )


class VirtualPersonMemoryStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["ready", "no_identity", "unreachable"]


class VirtualPersonTaskResponse(BaseModel):
    status: Literal["ok"]
    message: str | None = None
    data: VirtualPersonTaskResult


class VirtualPersonStatusResult(OpenModel):
    memory: VirtualPersonMemoryStatus
    task: VirtualPersonTaskResult | None


class VirtualPersonStatusResponse(BaseModel):
    status: Literal["ok"]
    message: str | None = None
    data: VirtualPersonStatusResult


class MemorySearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=4096)


class MemoryRetrievalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["find", "search"] = "find"
    query: str = Field(min_length=1, max_length=4096)
    uri: str | None = Field(default=None, min_length=1, max_length=2048)
    context_type: Literal["all", "memory", "resource"] = "all"
    limit: int = Field(default=10, ge=1, le=100)


class ApiKeyCreateRequest(OpenModel):
    name: str | None = None
    scopes: list[str] | None = None
    expires_in_days: int | None = None


class ApiKeyIdRequest(BaseModel):
    key_id: str


class LoginRequest(OpenModel):
    username: str | None = None
    password: str | None = None
    source: str | None = None
    code: str | None = None
    trust_device_flag: bool | None = None


class AuthSetupRequest(OpenModel):
    username: str | None = None
    password: str | None = None
    confirm_password: str | None = None


class TotpSetupRequest(OpenModel):
    secret: str | None = None
    code: str | None = None


class AccountUpdateRequest(OpenModel):
    password: str | None = None
    new_password: str | None = None
    confirm_password: str | None = None
    new_username: str | None = None


class BackupUploadInitRequest(OpenModel):
    filename: str | None = None
    total_size: int | None = None


class BackupUploadSessionRequest(OpenModel):
    upload_id: str | None = None


class ChatUploadInitRequest(OpenModel):
    filename: str | None = None
    total_size: int | None = None
    content_type: str | None = None


class ChatUploadSessionRequest(OpenModel):
    upload_id: str | None = None


class BackupImportRequest(OpenModel):
    confirmed: bool | None = None


class BackupRenameRequest(OpenModel):
    new_name: str | None = None


class UpdateRequest(OpenModel):
    version: str | None = None
    proxy: str | None = None
    reboot: bool | None = None
    progress_id: str | None = None


class PipInstallRequest(OpenModel):
    package: str | None = None
    mirror: str | None = None


class ChatProjectRequest(OpenModel):
    project_id: str | None = None
    title: str | None = None
    emoji: str | None = None
    description: str | None = None
    workspace_type: str | None = Field(
        default=None,
        description=(
            "Workspace mode. API key callers may use only session or project; "
            "project is the default."
        ),
    )
    workspace_path: str | None = Field(
        default=None,
        description="Dashboard-only custom workspace path.",
    )


class ChatProjectSessionRequest(OpenModel):
    project_id: str | None = None
    session_id: str | None = None


class ChatSessionBatchDeleteRequest(OpenModel):
    session_ids: list[str]


class ChatSessionPatchRequest(OpenModel):
    display_name: str | None = None


class ChatMessagePatchRequest(OpenModel):
    content: dict[str, Any]


class ChatFlags(BaseModel):
    enable_inline_genui: bool = True
    enable_default_system_prompt: bool = True
    enable_streaming: bool = True
    enable_reasoning: bool = True


class ChatMessageRegenerateRequest(OpenModel):
    locale: str | None = None
    selected_provider: str | None = None
    selected_model: str | None = None
    enable_streaming: bool | None = None
    flags: ChatFlags | None = None


class ChatThreadCreateRequest(OpenModel):
    session_id: str
    parent_message_id: str | int
    selected_text: str


class ChatThreadMessageRequest(OpenModel):
    locale: str | None = None
    message: Any
    selected_provider: str | None = None
    selected_model: str | None = None
    enable_streaming: bool | None = None
    flags: ChatFlags | None = None


class SessionPermissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["ask", "auto", "full"]
    version: int = Field(ge=0, strict=True)


class SessionPermissionResponse(BaseModel):
    status: Literal["ok"]
    message: str | None = None
    data: SessionPermissionRequest


class ReminderView(BaseModel):
    id: str
    title: str
    content: str


class TodayRemindersResponse(BaseModel):
    status: Literal["ok"]
    message: str | None = None
    data: list[ReminderView]


class InboxItemView(BaseModel):
    id: str
    title: str
    content: str
    target: str | None
    operation_label: str | None
    kind: Literal["task", "approval"]
    status: Literal[
        "needs_you",
        "working",
        "done",
        "failed",
        "canceled",
        "expired",
        "unknown",
        "archived",
    ]
    version: int
    session_id: str
    thread_id: str | None = None
    history_pending: bool = False
    updated: float
    expires: float | None
    follow_up: float | None
    answer: str | None
    suggestions: list[str]
    recommendation: str | None
    draft: str | None


class InboxResponse(BaseModel):
    status: Literal["ok"]
    message: str | None = None
    data: list[InboxItemView]


class InboxAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    attachment_id: str = Field(min_length=1, max_length=36)
    filename: str = Field(min_length=1, max_length=255)


class InboxDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Literal["approve", "reject", "answer", "cancel", "send", "archive"]
    version: int = Field(ge=1, strict=True)
    answer: str | None = Field(default=None, min_length=1, max_length=2000)
    attachments: list[InboxAttachment] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_answer(self):
        if (self.action == "answer") != bool(self.answer or self.attachments):
            raise ValueError(
                "Only a reply to the assistant accepts text or attachments."
            )
        return self


class CronJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    note: str | None = None
    description: str | None = None
    cron_expression: str | None = None
    timezone: str | None = None
    session: str | None = None
    persona_id: str | None = None
    provider_id: str | None = None
    enabled: bool | None = None
    run_once: bool | None = None
    run_at: str | None = None
    payload: dict[str, Any] | None = None


class CronRunView(BaseModel):
    id: int
    job_id: str
    name: str
    session: str
    started_at: float
    finished_at: float | None
    status: Literal["running", "waiting", "completed", "failed", "unknown"]
    reason: str
    message_id: str
    mention_all: bool


class CronRunsResponse(BaseModel):
    status: Literal["ok"]
    message: str | None = None
    data: list[CronRunView]


class CommandUpdateRequest(BaseModel):
    enabled: bool | None = None
    alias: str | None = None
    aliases: list[str] | None = None
    permission_group: str | None = None


class CommandToggleRequest(BaseModel):
    handler_full_name: str
    enabled: bool


class CommandRenameRequest(BaseModel):
    handler_full_name: str
    new_name: str
    aliases: list[str] | None = None


class CommandPermissionRequest(BaseModel):
    handler_full_name: str
    permission: str


class AgentConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    enabled: bool = True
    runtime: str = Field(min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)


class TraceSettingsRequest(BaseModel):
    trace_enable: bool | None = None


class StorageCleanupRequest(BaseModel):
    target: Literal["logs", "cache", "traces", "all"] = "all"


class GhProxyTestRequest(BaseModel):
    proxy_url: str | None = None


class PypiIndexTestRequest(BaseModel):
    index_url: str | None = None


class ChatWorkbenchContext(BaseModel):
    """A selection hint only. The owning plugin resolves and validates the instance."""

    model_config = ConfigDict(extra="forbid", strict=True)
    plugin_name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$")
    view_name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$")
    instance: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")


class OpenApiChatRequest(OpenModel):
    workbench_context: ChatWorkbenchContext | None = None
    locale: str | None = None
    message: Any = None
    session_id: str | None = None
    conversation_id: str | None = None
    username: str | None = Field(
        default=None,
        description=(
            "Caller-declared WebChat sender/session owner. Configured AstrBot "
            "administrator IDs require the chat:admin API key subscope."
        ),
    )
    config_id: str | None = None
    config_name: str | None = None
    platform_id: str | None = None
    enable_streaming: bool | None = None
    flags: ChatFlags | None = None


class ImMessageRequest(OpenModel):
    umo: str | None = None
    message: Any = None
    type: str | None = None


class KnowledgeBaseRequest(OpenModel):
    kb_name: str | None = Field(None, alias="name")
    description: str | None = None
    emoji: str | None = None
    embedding_provider_id: str | None = None
    rerank_provider_id: str | None = None
    chunk_size: int | None = None
    chunk_overlap: int | None = None
    top_k_dense: int | None = None
    top_k_sparse: int | None = None
    top_m_final: int | None = None

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    def canonical_payload(self) -> dict[str, Any]:
        """Return the service-facing knowledge base payload.

        Returns:
            Dictionary accepted by KnowledgeBaseService.
        """
        return self.model_dump(
            exclude_unset=True,
            include={
                "kb_name",
                "description",
                "emoji",
                "embedding_provider_id",
                "rerank_provider_id",
                "chunk_size",
                "chunk_overlap",
                "top_k_dense",
                "top_k_sparse",
                "top_m_final",
            },
            by_alias=False,
        )


class KnowledgeBaseCreateRequest(KnowledgeBaseRequest):
    model_config = ConfigDict(
        populate_by_name=True,
        extra="allow",
        json_schema_extra={"required": ["name", "embedding_provider_id"]},
    )


class KnowledgeBaseImportRequest(OpenModel):
    documents: list[dict[str, Any]] | None = None
    batch_size: int | None = None
    tasks_limit: int | None = None
    max_retries: int | None = None


class KnowledgeBaseUrlImportRequest(OpenModel):
    url: str | None = None
    urls: list[str] | None = None
    chunk_size: int | None = None
    chunk_overlap: int | None = None
    batch_size: int | None = None
    tasks_limit: int | None = None
    max_retries: int | None = None


class KnowledgeBaseRetrieveRequest(OpenModel):
    query: str | None = None
    top_k: int | None = None
    threshold: float | None = None
    rerank: bool | None = None


class ToolEnabledRequest(BaseModel):
    enabled: bool
    resource_key: str | None = None


class ToolPermissionRequest(BaseModel):
    permission: Literal["admin", "member"]
    resource_key: str | None = None


class McpServerRequest(OpenModel):
    name: str | None = None
    oldName: str | None = None
    active: bool | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = None
    mcpServers: dict[str, Any] | None = None


class McpServerByNameRequest(OpenModel):
    server_name: str
    config: dict[str, Any] | None = None
    mcp_server_config: dict[str, Any] | None = None
    enabled: bool | None = None


class ModelScopeSyncRequest(BaseModel):
    access_token: str | None = None


class T2iTemplateRequest(BaseModel):
    name: str | None = None
    content: str | None = None


class T2iActiveTemplateRequest(BaseModel):
    name: str


class PersonaRequest(OpenModel):
    persona_id: str | None = None
    system_prompt: str | None = None
    begin_dialogs: list[Any] | None = None
    tools: list[str | SourceSelectionGroup] | None = None
    skills: list[str | SourceSelectionGroup] | None = None
    custom_error_message: str | None = None
    folder_id: str | None = None
    sort_order: int | None = None

    @field_validator("skills", mode="before")
    @classmethod
    def discard_sandbox_selections(cls, value: Any) -> Any:
        return without_sandbox_skill_selections(value)

    @model_validator(mode="after")
    def validate_selection_kinds(self) -> PersonaRequest:
        for kind, entries in (("tool", self.tools), ("skill", self.skills)):
            if any(
                isinstance(entry, SourceSelectionGroup) and entry.kind != kind
                for entry in entries or []
            ):
                raise ValueError(f"Expected {kind} selection group")
        return self


class PersonaByIdRequest(OpenModel):
    persona_id: str


class PersonaMoveRequest(BaseModel):
    persona_id: str
    folder_id: str | None = None


class PersonaReorderItem(BaseModel):
    id: str
    type: Literal["persona", "folder"]
    sort_order: int


class PersonaReorderRequest(BaseModel):
    items: list[PersonaReorderItem]


class PersonaFolderRequest(OpenModel):
    folder_id: str | None = None
    name: str | None = None
    parent_id: str | None = None
    description: str | None = None
    sort_order: int | None = None


class SkillUpdateRequest(OpenModel):
    resource_key: str | None = None
    enabled: bool | None = None
    active: bool | None = None

    def active_value(self) -> bool:
        if self.enabled is not None:
            return self.enabled
        if self.active is not None:
            return self.active
        return True


class SkillByNameUpdateRequest(SkillUpdateRequest):
    skill_name: str


class SkillFileUpdateRequest(OpenModel):
    skill_name: str
    path: str
    content: str = ""
    resource_key: str | None = None


class SkillNeoRequest(OpenModel):
    skill_name: str | None = None
    name: str | None = None
    candidate_id: str | None = None
    release_id: str | None = None
    profile_id: str | None = None
    payload: dict[str, Any] | None = None


class ConversationRef(BaseModel):
    user_id: str
    cid: str


class ConversationPatchRequest(OpenModel):
    user_id: str | None = None
    title: str | None = None
    persona_id: str | None = None


class ConversationMessagesReplaceRequest(OpenModel):
    user_id: str | None = None
    history: list[Any] | str | None = None
    messages: list[Any] | str | None = None


class ConversationBatchDeleteRequest(BaseModel):
    conversations: list[ConversationRef]


class ConversationExportRequest(BaseModel):
    conversations: list[ConversationRef]


class BotConfigRequest(OpenModel):
    bot_id: str | None = None
    id: str | None = None
    name: str | None = None
    type: str | None = None
    enabled: bool | None = None
    enable: bool | None = None
    config: dict[str, Any] | None = None

    def to_dashboard_config(self, *, fallback_id: str | None = None) -> dict[str, Any]:
        config = dict(
            self.config
            or self.model_dump(
                exclude={"bot_id", "config", "enabled"},
                exclude_none=True,
            )
        )
        if fallback_id and "id" not in config:
            config["id"] = fallback_id
        if self.type and "type" not in config:
            config["type"] = self.type
        if self.id and "id" not in config:
            config["id"] = self.id
        if config.get("type") == "feishu_employee":
            if self.name is not None:
                config["name"] = self.name
            if "name" in config:
                if not isinstance(config["name"], str):
                    raise ValueError("Bot name must be a string")
                config["name"] = config["name"].strip()
        if self.enabled is not None:
            config["enable"] = self.enabled
        elif self.enable is not None:
            config["enable"] = self.enable
        elif "enable" not in config:
            config["enable"] = True
        return config


class BotRegistrationRequest(OpenModel):
    action: Literal["start", "poll"] | str | None = None
    platform_config: dict[str, Any] | None = None
    registration_code: str | None = None
    device_code: str | None = None


class ProviderSourceRequest(OpenModel):
    source_id: str | None = None
    id: str | None = None
    config: dict[str, Any] | None = None

    def to_dashboard_config(self, *, fallback_id: str | None = None) -> dict[str, Any]:
        config = dict(
            self.config
            or self.model_dump(exclude={"source_id", "config"}, exclude_none=True)
        )
        if not config.get("id"):
            # 不覆盖已有 id；self.id（显式指定）优先于 fallback_id（旧值兜底）
            if fallback := (self.id or fallback_id):
                config["id"] = fallback
        return config


class ProviderConfigRequest(OpenModel):
    provider_id: str | None = None
    source_id: str | None = None
    id: str | None = None
    provider_source_id: str | None = None
    provider_config: dict[str, Any] | None = None
    capability: str | None = None
    enabled: bool | None = None
    enable: bool | None = None
    config: dict[str, Any] | None = None

    def to_dashboard_config(
        self,
        *,
        fallback_id: str | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any]:
        config = dict(
            self.config
            or self.model_dump(
                exclude={
                    "provider_id",
                    "source_id",
                    "provider_config",
                    "config",
                    "capability",
                    "enabled",
                },
                exclude_none=True,
            )
        )
        if fallback_id and "id" not in config:
            config["id"] = fallback_id
        if self.id and "id" not in config:
            config["id"] = self.id
        if source_id:
            config["provider_source_id"] = source_id
        elif self.provider_source_id and "provider_source_id" not in config:
            config["provider_source_id"] = self.provider_source_id
        if self.enabled is not None:
            config["enable"] = self.enabled
        elif self.enable is not None:
            config["enable"] = self.enable
        elif "enable" not in config:
            config["enable"] = True
        if self.capability and "provider_type" not in config:
            capability_map = {
                "chat": "chat_completion",
                "stt": "speech_to_text",
                "tts": "text_to_speech",
                "embedding": "embedding",
                "rerank": "rerank",
                "decision": "decision",
            }
            config["provider_type"] = capability_map.get(
                self.capability, self.capability
            )
        return config


class ProviderListQuery(BaseModel):
    capability: str | None = None
    source_id: str | None = None
    enabled: bool | None = None


class PluginVersionSupportRequest(OpenModel):
    astrbot_version: str | None = None
    plugin_ids: list[str] | None = None


class PluginInstallRequest(OpenModel):
    repository: str | None = None
    url: str | None = None
    download_url: str | None = None
    proxy: str | None = None
    ignore_version_check: bool | None = Field(
        default=None,
        deprecated=True,
        description="Accepted for compatibility. Installation always checks AstrBot version requirements.",
    )


class PluginValidateRepoRequest(OpenModel):
    repository: str | None = None
    url: str | None = None
    proxy: str | None = None


class PluginSourceBindRequest(OpenModel):
    install_method: str | None = None
    registry_url: str | None = None
    market_plugin_id: str | None = None


class PluginUpdateRequest(OpenModel):
    plugin_id: str | None = None
    plugin_ids: list[str] | None = None
    name: str | None = None
    names: list[str] | None = None
    proxy: str | None = None
    download_url: str | None = None
    download_urls: dict[str, str] | None = None


class PluginByIdRequest(OpenModel):
    plugin_id: str


class PluginEnabledRequest(PluginByIdRequest):
    enabled: bool


class PluginConfigUpdateRequest(PluginByIdRequest):
    config: dict[str, Any] | None = None


class PluginConfigPayload(OpenModel):
    config: dict[str, Any] | None = None


class PluginLogLevelPayload(OpenModel):
    level: str | None = None
    """Log level name (DEBUG/INFO/WARNING/ERROR/CRITICAL), or null to follow the global level."""


class PluginSourceRequest(OpenModel):
    id: str | None = None
    name: str | None = None
    url: str | None = None
    sources: list[Any] | None = None


class PluginUninstallRequest(OpenModel):
    delete_config: bool | None = None
    delete_data: bool | None = None


class PluginConfigFileDeleteRequest(OpenModel):
    path: str | None = None
    file: str | None = None
    filename: str | None = None
    key: str | None = None


class ConfigRoutesReplaceRequest(BaseModel):
    routing: dict[str, str]


class ConfigRouteUpsertRequest(BaseModel):
    config_id: str = Field(..., min_length=1)


class SessionRuleRequest(OpenModel):
    profile_id: str | None = Field(None, min_length=1, max_length=255)
    user_alias: str | None = Field(None, max_length=255)
    umo: str | None = None
    rule_key: str | None = None
    rule_value: Any = None


class UmoListRequest(OpenModel):
    umo: str | None = None
    umos: list[str] | None = None
    scope: Literal["all", "group", "private", "custom_group"] | None = None
    group_id: str | None = None
    rule_key: str | None = Field(
        None,
        description="For rule deletion, config_binding clears both profile selection "
        "and overrides; config_overrides or omission clears only overrides.",
    )


class SessionGroupRequest(OpenModel):
    id: str | None = None
    name: str | None = None
    umos: list[str] | None = None
    add_umos: list[str] | None = None
    remove_umos: list[str] | None = None
