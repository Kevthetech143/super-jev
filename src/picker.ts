/** Local skill picker: the r4 2B model served by llama-server (OpenAI-compatible chat). It speaks the
 * exact prompt it was trained on: request + candidate skills -> {"skill": "<name or none>", "reason": "..."}.
 * Advisory only, skills path only (src/skill-search-cli.ts). Any failure throws; the caller falls back to
 * the local ranking. Profile kind "picker" in judge_profiles.json names the endpoint. */
import type { JudgeProfile } from './judge-profile.ts';

/** The training prompt, byte for byte. Do not reword: the model was fine-tuned on this. */
export const PICKER_SYSTEM = 'You pick the one skill that fits a user request, from a short candidate list, or say none fits. Reply with JSON only: {"skill": "<name or none>", "reason": "<one short sentence>"}.';
/** Each candidate line keeps the first 220 characters of the description (the training format). */
export const PICKER_DESC_CAP = 220;
/** Candidates shown to the picker: the local BM25 top 10 (the measured configuration). */
export const PICKER_TOP_N = 10;
export const PICKER_TIMEOUT_MS = 20_000;

export type PickerCandidate = { name: string; description: string };
export type PickerMessage = { role: 'system' | 'user'; content: string };

export function buildPickerMessages(request: string, candidates: PickerCandidate[]): PickerMessage[] {
  const lines = candidates.map(c => `- ${c.name}: ${c.description.slice(0, PICKER_DESC_CAP)}`);
  return [
    { role: 'system', content: PICKER_SYSTEM },
    { role: 'user', content: `Request: ${request}\n\nCandidates:\n${lines.join('\n')}` }
  ];
}

/** The picked name from the model's reply: a candidate name, or 'none'; null when the reply is unusable. */
export function parsePick(content: string, names: string[]): string | 'none' | null {
  const m = /"skill"\s*:\s*"([^"]*)"/.exec(content);
  if (!m) return null;
  const pick = m[1].trim();
  if (pick.toLowerCase() === 'none') return 'none';
  return names.includes(pick) ? pick : null;
}

/** The chat-completions URL: the profile's api_url_env override, else its api_url. */
export function pickerUrl(profile: JudgeProfile, env: NodeJS.ProcessEnv = process.env): string {
  const override = profile.apiUrlEnv ? env[profile.apiUrlEnv]?.trim() : '';
  return override || profile.apiUrl;
}

/** One pick. Throws on a network error, timeout, non-2xx, or a reply that names no usable skill. */
export async function pickSkill(
  profile: JudgeProfile, request: string, candidates: PickerCandidate[],
  options: { fetch?: typeof fetch; timeoutMs?: number; env?: NodeJS.ProcessEnv } = {}
): Promise<{ pick: string | 'none'; model: string }> {
  const doFetch = options.fetch ?? fetch;
  const res = await doFetch(pickerUrl(profile, options.env), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model: profile.model, messages: buildPickerMessages(request, candidates), max_tokens: 40, temperature: 0 }),
    signal: AbortSignal.timeout(options.timeoutMs ?? PICKER_TIMEOUT_MS)
  });
  if (!res.ok) throw new Error(`${profile.judgeName} HTTP ${res.status}`);
  const body = await res.json() as { choices?: Array<{ message?: { content?: unknown } }>; model?: unknown };
  const content = body.choices?.[0]?.message?.content;
  const pick = typeof content === 'string' ? parsePick(content, candidates.map(c => c.name)) : null;
  if (pick === null) throw new Error(`${profile.judgeName} gave no usable pick`);
  return { pick, model: profile.model };
}
