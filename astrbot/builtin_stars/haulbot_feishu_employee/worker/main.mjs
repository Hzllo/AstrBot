import { createInterface } from "node:readline";
import { FeishuWorker } from "./transport.mjs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const write = (value) => process.stdout.write(`${JSON.stringify(value)}\n`);
export function serve(
  worker = new FeishuWorker((event, data) => write({ event, data })),
) {
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  let closing = false;
  input.on("line", async (line) => {
    let request;
    try {
      if (line.length > 4 * 1024 * 1024)
        throw new Error("Protocol line is too large");
      request = JSON.parse(line);
      if (
        !request ||
        typeof request.id !== "string" ||
        typeof request.method !== "string"
      ) {
        throw new Error("A request id and method are required");
      }
      if (closing) return;
      const result = await worker.dispatch(
        request.method,
        request.params || {},
      );
      write({ id: request.id, ok: true, result });
      if (request.method === "shutdown") {
        closing = true;
        input.close();
        process.stdin.destroy();
      }
    } catch (error) {
      write({
        id: request?.id ?? null,
        ok: false,
        error: {
          code: error.safe === true ? error.code : "INVALID_REQUEST",
          message:
            error.safe === true ? error.message : "Worker request failed",
        },
      });
    }
  });
  const finish = async () => {
    if (closing) return;
    closing = true;
    await worker.dispatch("shutdown");
  };
  input.once("close", finish);
  process.once("SIGTERM", finish);
  process.once("SIGINT", finish);
}

if (
  process.argv[1] &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url)
)
  serve();
