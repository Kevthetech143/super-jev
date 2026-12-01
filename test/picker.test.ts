/** Local skill picker (profile kind "picker"): prompt format, reply parsing, and the skill-search path with a
 * fake or dead endpoint. No test here touches the network except a refused connection to a closed local port. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { loadJudgeProfile } from '../src/judge-profile.ts';
import { PICKER_DESC_CAP, PICKER_SYSTEM, buildPickerMessages, parsePick, pickSkill, pickerUrl } from '../src/picker.ts';
import { runSkillSearch, SKILLS_JUDGE_ENV } from '../src/skill-search-cli.ts';

const SKILLS: Array<[string, string]> = [
  ['pdf-merge', 'Merge several PDF files into one document.'],
  ['image-resize', 'Resize and compress photos for the web.'],
  ['calendar-sync', 'Sync a team calendar with a phone calendar.'],
  ['invoice-send', 'Create and email a customer invoice.']
];
async function root(): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), 'picker-root-'));
  for (const [name, d] of SKILLS) {
    await mkdir(join(dir, name), { recursive: true });
    await writeFile(join(dir, name, 'SKILL.md'), `---\nname: ${name}\ndescription: "${d}"\n---\n\nBody.\n`);
  }
  return dir;
}
const PICKER_ENV = {} as NodeJS.ProcessEnv; // unset = the skills default, the picker
const reply = (content: string, status = 200) => (async () => new Response(JSON.stringify({ choices: [{ message: { content } }] }), { status })) as unknown as typeof fetch;

test('the picker profile is selectable by name; it is the skills default, typesafe-jev stays the general default', () => {
  assert.equal(loadJudgeProfile(undefined, undefined, {}).name, 'typesafe-jev');
  const p = loadJudgeProfile('skillpick-r4');
  assert.equal(p.kind, 'picker');
  assert.equal(p.keyRequired, false);
  assert.equal(p.calibrated, false);
  assert.equal(loadJudgeProfile('picker').name, 'skillpick-r4');
  assert.equal(pickerUrl(p, { [p.apiUrlEnv]: 'http://127.0.0.1:9/x' }), 'http://127.0.0.1:9/x');
  assert.match(pickerUrl(p, {}), /^http:\/\/.+\/v1\/chat\/completions$/);
});

test('the prompt is the r4 training format: fixed system line, request, one "- name: description" line per candidate', () => {
  const long = 'x'.repeat(PICKER_DESC_CAP + 50);
  const m = buildPickerMessages('merge my pdfs', [{ name: 'a', description: 'short one' }, { name: 'b', description: long }]);
  assert.deepEqual(m[0], { role: 'system', content: PICKER_SYSTEM });
  assert.equal(m[1].role, 'user');
  assert.equal(m[1].content, `Request: merge my pdfs\n\nCandidates:\n- a: short one\n- b: ${'x'.repeat(PICKER_DESC_CAP)}`);
});

test('parsePick takes a candidate name or none and nothing else', () => {
  const names = ['pdf-merge', 'go'];
  assert.equal(parsePick('{"skill": "pdf-merge", "reason": "r"}', names), 'pdf-merge');
  assert.equal(parsePick('{"skill":"none","reason":"r"}', names), 'none');
  assert.equal(parsePick('{"skill": "None"}', names), 'none');
  assert.equal(parsePick('{"skill": "not-a-candidate"}', names), null);
  assert.equal(parsePick('I think pdf-merge', names), null);
  assert.equal(parsePick('', names), null);
});

test('a pick is suggestions with the one skill; none is no_match; source is picker', async () => {
  const r = await root();
  const hit = await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', env: PICKER_ENV, pickerFetch: reply('{"skill": "pdf-merge", "reason": "x"}') });
  assert.equal(hit.result.status, 'suggestions');
  assert.equal(hit.result.source, 'picker');
  assert.deepEqual(hit.result.candidates.map(c => c.id), ['pdf-merge']);
  const none = await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', env: PICKER_ENV, pickerFetch: reply('{"skill": "none", "reason": "x"}') });
  assert.equal(none.result.status, 'no_match');
  assert.equal(none.result.source, 'picker');
});

test('the picker sees the request and the local top candidates in the training format', async () => {
  const r = await root();
  let sent: { messages: Array<{ role: string; content: string }> } | null = null;
  const spy = (async (_u: string, init: RequestInit) => { sent = JSON.parse(String(init.body)); return new Response(JSON.stringify({ choices: [{ message: { content: '{"skill":"none"}' } }] })); }) as unknown as typeof fetch;
  await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', env: PICKER_ENV, pickerFetch: spy });
  assert.ok(sent);
  assert.equal(sent!.messages[0].content, PICKER_SYSTEM);
  assert.match(sent!.messages[1].content, /^Request: merge my pdfs into one file\n\nCandidates:\n- /);
  assert.ok(sent!.messages[1].content.includes('\n- pdf-merge: Merge several PDF files into one document.'));
});

test('picker down, slow, erroring or unreadable falls back to local-only, never no_match', async () => {
  const r = await root();
  const cases: Record<string, typeof fetch> = {
    'HTTP 500': reply('{}', 500),
    'unreadable reply': reply('sure, pdf-merge'),
    'unknown skill': reply('{"skill": "made-up"}'),
    'network error': (async () => { throw new TypeError('fetch failed'); }) as unknown as typeof fetch
  };
  const local = (await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', localOnly: true, env: {} })).result.candidates.map(c => c.id);
  assert.ok(local.length > 0);
  for (const [label, f] of Object.entries(cases)) {
    const { result } = await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', env: PICKER_ENV, pickerFetch: f });
    assert.equal(result.status, 'fallback', label);
    assert.equal(result.source, 'local', label);
    assert.match(result.error ?? '', /Picker unavailable/, label);
    assert.deepEqual(result.candidates.map(c => c.id), local, label);
  }
});

test('a real refused connection (the mini is down) is the same clean fallback', async () => {
  const r = await root();
  const env = { ...PICKER_ENV, SUPERJEV_PICKER_URL: 'http://127.0.0.1:1/v1/chat/completions' } as NodeJS.ProcessEnv;
  const { result } = await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', env, timeoutMs: 3000 });
  assert.equal(result.status, 'fallback');
  assert.ok(result.candidates.length > 0);
});

test('SUPERJEV_SKILLS_JUDGE=typesafe-jev keeps the Jev path; the picker is never called', async () => {
  const r = await root();
  let called = false;
  const spy = (async () => { called = true; return new Response('{}'); }) as unknown as typeof fetch;
  const { result } = await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', env: { [SKILLS_JUDGE_ENV]: 'typesafe-jev' } as NodeJS.ProcessEnv, pickerFetch: spy });
  assert.equal(called, false);
  assert.equal(result.source, 'local');
  assert.equal(result.status, 'fallback'); // no TypeSafe key in the clean test env: the old path, unchanged
});

test('an unknown SUPERJEV_SKILLS_JUDGE name falls back to the local ranking, never stops the search', async () => {
  const r = await root();
  const local = (await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', localOnly: true, env: {} })).result.candidates.map(c => c.id);
  const { result } = await runSkillSearch({ roots: [r], request: 'merge my pdfs into one file', env: { [SKILLS_JUDGE_ENV]: 'no-such-judge' } as NodeJS.ProcessEnv });
  assert.equal(result.status, 'fallback');
  assert.equal(result.source, 'local');
  assert.match(result.error ?? '', /SUPERJEV_SKILLS_JUDGE: unknown judge "no-such-judge"/);
  assert.deepEqual(result.candidates.map(c => c.id), local);
});

test('pickSkill errors are plain Errors (the caller turns them into a fallback)', async () => {
  const p = loadJudgeProfile('skillpick-r4');
  await assert.rejects(() => pickSkill(p, 'q', [{ name: 'a', description: 'd' }], { fetch: reply('{}', 503), env: {} }), /HTTP 503/);
});
