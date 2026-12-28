/**
 * countersign guard: pi adapter (managed by countersign; edit .countersign.toml or upstream).
 *
 * Sends every tool_call to the repository's vendored guard, `python3 tools/countersign/guard.py
 * check-tool`, the same engine the Claude Code and Antigravity adapters use. The guard also
 * dispatches `[guard] extra_engines` from .countersign.toml. Fails closed when the guard is missing
 * or errors.
 */

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const ENGINE_REL = join("tools", "countersign", "guard.py");
const TIMEOUT_MS = 10_000;

function findEngine(cwd: string): string | undefined {
	for (let dir = resolve(cwd); ; dir = dirname(dir)) {
		const candidate = join(dir, ENGINE_REL);
		if (existsSync(candidate)) return candidate;
		if (dirname(dir) === dir) return undefined;
	}
}

type Verdict = { allowed: true } | { allowed: false; reason: string };

function checkTool(engine: string | undefined, payload: string, cwd: string): Promise<Verdict> {
	if (!engine) {
		return Promise.resolve({ allowed: false, reason: `countersign guard: ${ENGINE_REL} not found (failing closed)` });
	}
	return new Promise((done) => {
		const child = spawn("python3", [engine, "check-tool"], {
			cwd,
			stdio: ["pipe", "ignore", "pipe"],
			timeout: TIMEOUT_MS,
		});
		let stderr = "";
		child.stderr.on("data", (d) => (stderr += d));
		child.on("error", (e) => done({ allowed: false, reason: `countersign guard failed to start: ${e.message}` }));
		child.on("close", (code) =>
			done(
				code === 0
					? { allowed: true }
					: { allowed: false, reason: stderr.trim() || `countersign guard exit ${code} (failing closed)` },
			),
		);
		child.stdin.end(payload);
	});
}

export default function (pi: ExtensionAPI) {
	pi.on("session_start", (_event, ctx) => {
		if (ctx.hasUI) {
			ctx.ui.setStatus("countersign", findEngine(ctx.cwd) ? "🛡️ countersign guard" : "🛡️ countersign guard: MISSING");
		}
	});

	pi.on("tool_call", async (event, ctx) => {
		const v = await checkTool(
			findEngine(ctx.cwd),
			JSON.stringify({ tool: event.toolName, input: event.input, cwd: ctx.cwd }),
			ctx.cwd,
		);
		if (v.allowed) return undefined;
		if (ctx.hasUI) ctx.ui.notify(`🛡️ Blocked ${event.toolName} (countersign guard)`, "warning");
		return { block: true, reason: v.reason };
	});
}
