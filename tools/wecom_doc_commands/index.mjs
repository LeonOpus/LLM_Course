import { execFile } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";

const exec = promisify(execFile);
const usage = "用法：/appenddoc 企微在线文档链接 要追加的文字";

export function createAppendHandler(execute = exec) {
  return async (ctx) => {
    const wecom = ctx.config.channels?.wecom;
    if (
      ctx.channel !== "wecom" || ctx.agentId !== "wecom-weekly" ||
      !ctx.isAuthorizedSender || !ctx.senderId || ctx.from !== `wecom:${ctx.senderId}` ||
      wecom?.dmPolicy !== "allowlist" || !wecom.allowFrom?.includes(ctx.senderId)
    ) {
      return { text: "请在已授权的企微周报助手私聊中使用此指令。" };
    }

    const args = ctx.args?.trim().match(
      /^https:\/\/doc\.weixin\.qq\.com\/doc\/([A-Za-z0-9_-]{1,256})(?:\?\S*)?\s+([\s\S]+)$/,
    );
    if (!args || !args[2].trim() || args[2].length > 4000) {
      return { text: usage };
    }

    const [, docid, content] = args;
    const configRoot = process.env.XDG_CONFIG_HOME || join(homedir(), ".config");
    try {
      const { stdout } = await execute(
        wecom.cli.binPath,
        ["doc", "contents", "append", "--json", JSON.stringify({ docid, content })],
        {
          env: {
            ...process.env,
            WECOM_CLI_CONFIG_DIR: join(configRoot, "wecom"),
            WECOM_EXPLICIT_DOC_APPEND: "1",
          },
          timeout: 22000,
        },
      );
      if (JSON.parse(stdout).appended === true) {
        return { text: "已追加到文档末尾，企微已确认写入。" };
      }
    } catch {
      return { text: "未收到写入成功确认。请先查看文档，再决定是否重试。" };
    }
    return { text: "未收到写入成功确认。请先查看文档，再决定是否重试。" };
  };
}

export default {
  id: "wecom-doc-commands",
  register(api) {
    api.registerCommand({
      name: "appenddoc",
      description: usage,
      acceptsArgs: true,
      requireAuth: true,
      handler: createAppendHandler(),
    });
  },
};
