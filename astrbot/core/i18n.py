"""Localized Core replies, selected by the session's configuration profile."""

from collections.abc import Mapping
from typing import Any

CORE_MESSAGES = {
    "zh-CN": {
        "tool_call": "🔨 调用工具: {name}",
        "tool_call_pending": "🔨 调用工具...",
        "tool_result": "📎 返回结果: {result}",
        "llm_response_error": "LLM 响应错误: {detail}",
        "unknown_error": "未知错误",
        "delivery_unconfirmed": "未确认消息已发出。请先在原会话核对，以免重复发送。",
        "inbox_result_unconfirmed": "暂时无法核实处理结果。请先核对，再决定是否重试。",
        "reasoning": "🤔 思考: {content}\n\n────\n",
        "permission_denied": "您(ID: {sender_id})的权限不足以使用此指令。通过 /sid 获取 ID 并请管理员添加。",
        "plugin_filter_error": "插件 {plugin}: {detail}",
        "plugin_handler_error": ":(\n\n在调用插件 {plugin} 的处理函数 {handler} 时出现异常：{detail}",
        "greedy_param_not_last": "参数 '{name}' (GreedyStr) 必须是最后一个参数。",
        "missing_required_param": "必要参数缺失。该指令完整参数: {params}",
        "invalid_boolean_param": "参数 {name} 必须是布尔值（true/false, yes/no, 1/0）。",
        "invalid_param_type": "参数 {name} 类型错误。完整参数: {params}",
        "command_no_params": "无参数指令",
        "command_group_help": "参数不足。{group} 指令组下有如下指令，请参考：\n{tree}",
        "virtual_person_name": "我的人格",
        "virtual_person_kb_name": "我的知识库",
        "virtual_person_persona_who": "我是谁",
        "virtual_person_persona_personality": "性格",
        "virtual_person_persona_reply": "回复方式",
        "virtual_person_persona_examples": "示范",
        "virtual_person_persona_rules": "固定规则",
        "virtual_person_persona_rule_text": "- 用“我”说话，像平时发飞书一样回复；不使用标题、列表等文档排版，除非对方要文档。\n- 下文附带的知识库资料和记忆是你自己知道的事，自然地说出来，不说“根据知识库/资料/记忆”。\n- 资料里没有、你也不确定的，按“不确定时”的方式处理。",
        "virtual_person_example_situation": "示例",
        "virtual_person_reply_length": "长度",
        "virtual_person_reply_tone": "语气与用词",
        "virtual_person_reply_address": "称呼",
        "virtual_person_reply_group_private": "群聊与私聊",
        "virtual_person_reply_uncertain": "不确定时",
        "virtual_person_topic_scope": "适用范围：{scope}",
        "virtual_person_topic_current": "现行要点",
        "virtual_person_topic_historical": "历史变化",
        "virtual_person_topic_uncertain": "未定与冲突",
        "virtual_person_topic_sources": "来源数：{count}",
        "virtual_person_relation": "{name}：{role}。",
        "virtual_person_relation_topics": "常和我聊：{topics}。",
        "virtual_person_relation_tone": "我和对方沟通时：{tone}。",
        "virtual_person_relation_last": "最近一次交流：{date}。",
        "virtual_person_employee_profile": "飞书数字员工 · {employee}",
        "virtual_person_historical": "历史信息",
        "virtual_person_uncertain": "待确认信息",
        "file_extract_default_prompt": "总结一下文件里面讲了什么？",
        "kb_context_header": "以下是相关的知识库内容,请参考这些信息回答用户的问题:\n",
        "kb_context_item": "【知识 {index}】\n来源: {kb_name} / {doc_name}\n内容: {content}\n相关度: {score:.2f}\n",
        "dify_image_default_prompt": "请描述这张图片。",
        "gemini_image_fallback": "这是图片",
    },
    "en-US": {
        "tool_call": "🔨 Calling tool: {name}",
        "tool_call_pending": "🔨 Calling tool...",
        "tool_result": "📎 Result: {result}",
        "llm_response_error": "LLM response error: {detail}",
        "unknown_error": "Unknown error",
        "delivery_unconfirmed": "Delivery is unconfirmed. Check the original chat before sending again.",
        "inbox_result_unconfirmed": "The result is unconfirmed. Check what happened before trying again.",
        "reasoning": "🤔 Thinking: {content}\n\n────\n",
        "permission_denied": "You (ID: {sender_id}) do not have permission to use this command. Use /sid to get your ID and ask an administrator to grant access.",
        "plugin_filter_error": "Plugin {plugin}: {detail}",
        "plugin_handler_error": ":(\n\nAn error occurred in handler {handler} of plugin {plugin}: {detail}",
        "greedy_param_not_last": "Parameter '{name}' (GreedyStr) must be the last parameter.",
        "missing_required_param": "Missing required parameter. Full command parameters: {params}",
        "invalid_boolean_param": "Parameter {name} must be a boolean (true/false, yes/no, 1/0).",
        "invalid_param_type": "Invalid type for parameter {name}. Full parameters: {params}",
        "command_no_params": "No parameters",
        "command_group_help": "Missing parameters. Available commands in group {group}:\n{tree}",
        "virtual_person_name": "My persona",
        "virtual_person_kb_name": "My knowledge base",
        "virtual_person_persona_who": "Who I am",
        "virtual_person_persona_personality": "Personality",
        "virtual_person_persona_reply": "How I reply",
        "virtual_person_persona_examples": "Examples",
        "virtual_person_persona_rules": "Fixed rules",
        "virtual_person_persona_rule_text": '- Speak as "I" and reply like an ordinary Feishu message; no headings or lists unless a document is requested.\n- The attached knowledge and memories are things you know; say them naturally, never "according to the knowledge base, materials or memory".\n- When the materials do not say and you are unsure, answer the way described under "When unsure".',
        "virtual_person_example_situation": "Example",
        "virtual_person_reply_length": "Length",
        "virtual_person_reply_tone": "Tone and wording",
        "virtual_person_reply_address": "Addressing people",
        "virtual_person_reply_group_private": "Group and private chats",
        "virtual_person_reply_uncertain": "When unsure",
        "virtual_person_topic_scope": "Applies to: {scope}",
        "virtual_person_topic_current": "Current points",
        "virtual_person_topic_historical": "History of changes",
        "virtual_person_topic_uncertain": "Open questions and conflicts",
        "virtual_person_topic_sources": "Sources: {count}",
        "virtual_person_relation": "{name}: {role}. ",
        "virtual_person_relation_topics": "We usually discuss: {topics}. ",
        "virtual_person_relation_tone": "How I talk with them: {tone}. ",
        "virtual_person_relation_last": "Last contact: {date}.",
        "virtual_person_employee_profile": "Feishu employee · {employee}",
        "virtual_person_historical": "Historical",
        "virtual_person_uncertain": "Unconfirmed",
        "file_extract_default_prompt": "Please summarize what this file is about.",
        "kb_context_header": "Here is the relevant knowledge base content. Please refer to this information when answering the user's question:\n",
        "kb_context_item": "[Knowledge {index}]\nSource: {kb_name} / {doc_name}\nContent: {content}\nRelevance: {score:.2f}\n",
        "dify_image_default_prompt": "Please describe this image.",
        "gemini_image_fallback": "Here is the image.",
    },
}


def get_config_locale(config: Mapping[str, Any]) -> str:
    """Read the bot reply language from an effective configuration.

    Args:
        config: Default or UMO-resolved configuration profile.

    Returns:
        A supported locale, defaulting to Chinese for missing or invalid values.
    """
    locale = config.get("platform_settings", {}).get("locale", "zh-CN")
    return locale if isinstance(locale, str) and locale in CORE_MESSAGES else "zh-CN"


def translate(key: str, locale: str = "zh-CN", **params: Any) -> str:
    """Format a built-in reply in the requested language.

    Args:
        key: Core message key.
        locale: Bot reply locale; unsupported locales fall back to Chinese.
        **params: Values interpolated into the translated message.

    Returns:
        The formatted reply.

    Raises:
        KeyError: The message key or a required interpolation parameter is missing.
    """
    return CORE_MESSAGES.get(locale, CORE_MESSAGES["zh-CN"])[key].format(**params)
