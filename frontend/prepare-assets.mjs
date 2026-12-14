import { cp, mkdir } from "node:fs/promises";

const publicDir = new URL("./public/", import.meta.url);
await mkdir(publicDir, { recursive: true });
await cp(new URL("../booking/static/", import.meta.url), new URL("static/", publicDir), { recursive: true });
await cp(new URL("./static-config/", import.meta.url), publicDir, { recursive: true });
