// Only preloaded by the opt-in contract test. Never log requests, keys or headers.
const fs = require("node:fs");
const path = require("node:path");
const net = require("node:net");
const blocked = () => { throw new Error("Network disabled by Gemini contract test"); };
net.Socket.prototype.connect = blocked;
require("node:dgram").createSocket = blocked;
const dns = require("node:dns");
dns.lookup = dns.promises.lookup = blocked;

globalThis.fetch = async function (url, opts) {
  const request = new Request(url, opts);
  const target = new URL(request.url);
  const match = target.pathname.match(/^\/v1beta\/models\/([\w.-]+):streamGenerateContent$/);
  if (!match || target.host !== "generativelanguage.googleapis.com" || request.method !== "POST") {
    return new Response("{}", { status: 400 });
  }
  const body = await request.json();
  const metadata = {
    model: match[1],
    tools: (body.tools || []).reduce((n, t) => n + (t.functionDeclarations?.length ?? 1), 0),
    level: body.generationConfig?.thinkingConfig?.thinkingLevel,
    mime: body.generationConfig?.responseMimeType,
    task: JSON.stringify(body.contents).includes("测量数据分析"),
    system: JSON.stringify(body.systemInstruction).includes("complete")
  };
  const images = body.contents.flatMap(content => content.parts).filter(part => part.inlineData);
  if (images.length) {
    metadata.png = images.map(({inlineData: {mimeType, data}}) =>
      [mimeType, require("node:crypto").createHash("sha256").update(Buffer.from(data, "base64")).digest("hex")]);
  }
  fs.appendFileSync(path.join(process.env.HOME, "mock.jsonl"), JSON.stringify(metadata) + "\n");
  const answer = {
    complete: true, checks: ["仅限离线测试"], zip: "",
    files: [{name: "统计.docx", content: "平均值=5\n极差=6\n数据项等距。"}]
  };
  const data = {
    candidates: [{index: 0, content: {role: "model", parts: [{text: JSON.stringify(answer)}]}, finishReason: "STOP"}],
    usageMetadata: {promptTokenCount: 11, candidatesTokenCount: 4, totalTokenCount: 15},
    modelVersion: match[1], responseId: "fixture"
  };
  return new Response("data: " + JSON.stringify(data) + "\n\n", {headers: {"Content-Type": "text/event-stream"}});
};
