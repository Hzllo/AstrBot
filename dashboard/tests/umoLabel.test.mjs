import assert from "node:assert/strict";
import test from "node:test";

import { umoLabel } from "../src/utils/umoLabel.mjs";

const bots = { lark: "lark", employee: "数字员工" };

test("delivery targets read as bot and session names", () => {
  assert.equal(
    umoLabel("lark:FriendMessage:ou_peer", bots, { auto_name: "胡泽林" }),
    "lark · 胡泽林",
  );
  assert.equal(
    umoLabel("employee:GroupMessage:oc_1", bots, { auto_name: "研发群", user_alias: "日报群" }),
    "数字员工 · 日报群",
  );
  assert.equal(
    umoLabel("employee:FriendMessage:employee!owner!1", bots, { auto_name: "用户聊天" }),
    "数字员工 · 用户聊天",
  );
  assert.equal(
    umoLabel("webchat:FriendMessage:webchat!owner!1", bots, { auto_name: "用户聊天" }),
    "用户聊天",
  );
  assert.equal(umoLabel("gone:FriendMessage:x", bots, { auto_name: "Ann" }), "gone · Ann");
});

test("unknown sessions stay as the raw UMO", () => {
  assert.equal(umoLabel("lark:FriendMessage:ou_peer", bots, undefined), "lark:FriendMessage:ou_peer");
  assert.equal(umoLabel("lark:FriendMessage:ou_peer", bots, { auto_name: "" }), "lark:FriendMessage:ou_peer");
  assert.equal(umoLabel("not-a-umo", bots, { auto_name: "x" }), "not-a-umo");
});
