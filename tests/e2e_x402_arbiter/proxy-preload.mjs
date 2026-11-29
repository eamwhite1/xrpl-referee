// Sandbox only: the demo apps open the xrpl.js WebSocket without a proxy agent, and this environment has no direct DNS.
// Wrap the `ws` WebSocket xrpl.js uses so every connection goes through the environment's HTTPS proxy.
import { createRequire } from "node:module";
import { HttpsProxyAgent } from "https-proxy-agent";
const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
if (proxy) {
  const req = createRequire(createRequire(import.meta.url).resolve("xrpl/package.json"));
  const wsPath = req.resolve("ws");
  const WS = req(wsPath);
  const agent = new HttpsProxyAgent(proxy);
  class ProxiedWebSocket extends WS {
    constructor(address, protocols, options) {
      if (protocols && !Array.isArray(protocols) && typeof protocols === "object") { options = protocols; protocols = undefined; }
      super(address, protocols, { ...(options || {}), agent: (options && options.agent) || agent });
    }
  }
  ProxiedWebSocket.WebSocket = ProxiedWebSocket;
  req.cache[wsPath].exports = ProxiedWebSocket;
}
