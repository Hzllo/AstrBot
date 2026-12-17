const LOCAL_PLATFORM = "webchat";

/**
 * Readable "bot · session" name of a UMO for delivery targets.
 *
 * @param {string} umo Unified message origin, "platform:type:session".
 * @param {Record<string, string>} botNames Bot display names by bot ID.
 * @param {{ user_alias?: string, auto_name?: string } | undefined} info The
 *   UMO's alias record; local ChatUI chats are named "用户聊天" there.
 * @returns {string} The readable name, or the UMO itself when unknown.
 */
export function umoLabel(umo, botNames = {}, info = undefined) {
  const [platform, , ...rest] = String(umo || "").split(":");
  const session = rest.join(":");
  const name = info?.user_alias || info?.auto_name || "";
  if (!name || !session) return umo;
  // The plain local chat is not a bot; its name alone says where it goes.
  if (platform === LOCAL_PLATFORM) return name;
  return `${botNames[platform] || platform} · ${name}`;
}
