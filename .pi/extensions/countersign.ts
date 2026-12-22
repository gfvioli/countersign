/**
 * countersign guard: pi adapter.
 *
 * Sends every tool_call to the installed `countersign guard check-tool`, the same engine the Claude
 * Code and Antigravity adapters use. This is countersign's own repository, so the adapter calls the
 * installed guard (design 0004, "R11: which guard is live"): editing the guard's source here never
 * changes the guard that is checking the session. Fails closed when countersign is not installed.
 */

import { spawn } from "node:child_process";
import { homedir } from "node:os";
import { delimiter, join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const TIMEOUT_MS = 10_000;
const INSTALL_HINT =
	"countersign is not installed; ask the human to run `uv tool install git+https://github.com/gfvioli/countersign` (failing closed)";

type Verdict = { allowed: true } | { allowed: false; reason: string };

function checkTool(payload: string, cwd: string): Promise<Verdict> {
	// GUI-launched harnesses often lack ~/.local/bin, where `uv tool install` puts countersign.
	const PATH = [process.env.PATH ?? "", join(homedir(), ".local", "bin")].join(delimiter);
	return new Promise((done) => {
		const child = spawn("countersign", ["guard", "check-tool"], {
			cwd,
			env: { ...process.env, PATH },
			stdio: ["pipe", "ignore", "pipe"],
			timeout: TIMEOUT_MS,
		});
		let stderr = "";
		child.stderr.on("data", (d) => (stderr += d));
		child.on("error", (e: NodeJS.ErrnoException) =>
			done({
				allowed: false,
				reason: e.code === "ENOENT" ? INSTALL_HINT : `countersign guard failed to start: ${e.message}`,
			}),
		);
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
		if (ctx.hasUI) ctx.ui.setStatus("countersign", "🛡️ countersign guard");
	});

	pi.on("tool_call", async (event, ctx) => {
		const v = await checkTool(
			JSON.stringify({ tool: event.toolName, input: event.input, cwd: ctx.cwd }),
			ctx.cwd,
		);
		if (v.allowed) return undefined;
		if (ctx.hasUI) ctx.ui.notify(`🛡️ Blocked ${event.toolName} (countersign guard)`, "warning");
		return { block: true, reason: v.reason };
	});
}
