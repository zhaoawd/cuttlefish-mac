// 验证当前 HTTPS 地址与测试证书匹配，为本次 Chrome 进程固定证书公钥。
const assert = require("node:assert/strict");
const { X509Certificate, createHash } = require("node:crypto");
const fs = require("node:fs/promises");

async function lanChromeArgs(address, certFile) {
  const url = new URL(address);
  assert.equal(url.protocol, "https:");
  const cert = new X509Certificate(await fs.readFile(certFile));
  assert.equal(cert.checkIP(url.hostname), url.hostname);
  const publicKey = cert.publicKey.export({type:"spki", format:"der"});
  const pin = createHash("sha256").update(publicKey).digest("base64");
  return ["--ignore-certificate-errors-spki-list=" + pin, "--no-proxy-server"];
}

module.exports = {lanChromeArgs};
