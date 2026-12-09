import assert from "node:assert/strict";
import test from "node:test";

test("next.config.ts disables dangerouslyAllowLocalIP for non-local API URLs and sets security headers", async () => {
  const prevApiUrl = process.env.NEXT_PUBLIC_API_URL;
  const configPath = require.resolve("../next.config");

  try {
    process.env.NEXT_PUBLIC_API_URL = "https://api.driverxtra.com/api/v1";
    delete require.cache[configPath];
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const prodConfig = require(configPath).default;
    assert.equal(prodConfig.images.dangerouslyAllowLocalIP, false);

    assert.equal(typeof prodConfig.headers, "function");
    const headerRules = await prodConfig.headers();
    assert.ok(Array.isArray(headerRules) && headerRules.length > 0);
    const headerMap = Object.fromEntries(
      headerRules[0].headers.map((h: { key: string; value: string }) => [h.key, h.value]),
    );
    assert.equal(headerMap["X-Content-Type-Options"], "nosniff");
    assert.equal(headerMap["X-Frame-Options"], "DENY");
    assert.equal(headerMap["Referrer-Policy"], "strict-origin-when-cross-origin");

    process.env.NEXT_PUBLIC_API_URL = "http://127.0.0.1:8000/api/v1";
    delete require.cache[configPath];
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const devConfig = require(configPath).default;
    assert.equal(devConfig.images.dangerouslyAllowLocalIP, true);
  } finally {
    if (prevApiUrl === undefined) {
      delete process.env.NEXT_PUBLIC_API_URL;
    } else {
      process.env.NEXT_PUBLIC_API_URL = prevApiUrl;
    }
    delete require.cache[configPath];
  }
});
