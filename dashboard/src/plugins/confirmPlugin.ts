import type { App } from "vue";
import { h, render } from "vue";
import ConfirmDialog from "@/components/ConfirmDialog.vue";
import type { ConfirmDialogOptions } from "@/utils/confirmDialog";

export default {
  install(app: App) {
    const mountNode = document.createElement("div");
    document.body.appendChild(mountNode);

    const vNode = h(ConfirmDialog);
    vNode.appContext = app._context;
    render(vNode, mountNode);

    const confirm = (options: ConfirmDialogOptions): Promise<boolean> =>
      vNode.component?.exposed?.open(options) ?? Promise.resolve(false);

    app.config.globalProperties.$confirm = confirm;
    app.provide("$confirm", confirm);
  },
};
