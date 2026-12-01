/** Frozen regression for the local picker on the 122-item exam_hard set. The exam holds real request text and
 * stays out of this public repo: point SUPERJEV_TEST_PICKER_EXAM at the frozen JSONL (and SUPERJEV_TEST_PICKER_URL
 * at the live server); without them every test here is skipped.
 * Measured: the picker on the exam's own prompts 68/97 top-1, 19/25 none recall; the full path (own BM25 top 10) 61 to 66
 * of 97 and 17 to 19 of 25 across five candidate orders (mean about 63 and 18). The frozen floor is 60/97 and 16/25. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { loadJudgeProfile } from '../src/judge-profile.ts';
import { buildPickerMessages, pickSkill } from '../src/picker.ts';
import { runSkillSearch, SKILLS_JUDGE_ENV } from '../src/skill-search-cli.ts';

const EXAM = process.env.SUPERJEV_TEST_PICKER_EXAM;
const URL_ = process.env.SUPERJEV_TEST_PICKER_URL;
const FROZEN_SHA256 = process.env.SUPERJEV_TEST_PICKER_EXAM_SHA256;
const skip = EXAM ? false : 'set SUPERJEV_TEST_PICKER_EXAM to the frozen exam_hard.jsonl';
const FLOOR_TOP1 = 60, N_HAS = 97, FLOOR_NONE = 16, N_NONE = 25;

type Item = { request: string; label: string; prompts: { B_bm25_10: Array<{ role: string; content: string }> } };
const items: Item[] = EXAM ? readFileSync(EXAM, 'utf8').split('\n').filter(Boolean).map(l => JSON.parse(l)) : [];
function parse(item: Item): { request: string; cands: Array<{ name: string; description: string }> } {
  const user = item.prompts.B_bm25_10[1].content;
  const [head, tail] = user.split('\n\nCandidates:\n');
  const cands = tail.split('\n').map(l => { const i = l.indexOf(': '); return { name: l.slice(2, i), description: l.slice(i + 2) }; });
  return { request: head.slice('Request: '.length), cands };
}
function score(picks: string[]) {
  let top1 = 0, none = 0, has = 0, nn = 0;
  items.forEach((it, i) => { if (it.label === 'none') { nn++; if (picks[i] === 'none') none++; } else { has++; if (picks[i] === it.label) top1++; } });
  return { top1, has, none, nn };
}

test('exam is the frozen 122 items', { skip }, () => {
  assert.equal(items.length, 122);
  if (FROZEN_SHA256) assert.equal(createHash('sha256').update(readFileSync(EXAM!)).digest('hex'), FROZEN_SHA256);
  const s = score(items.map(i => i.label));
  assert.equal(s.has, N_HAS); assert.equal(s.nn, N_NONE);
});

test('our prompt builder reproduces every frozen exam prompt exactly', { skip }, () => {
  for (const it of items) {
    const { request, cands } = parse(it);
    assert.deepEqual(buildPickerMessages(request, cands), it.prompts.B_bm25_10);
  }
});

test('LIVE: frozen prompts through the client meet the frozen floors (top-1 >= 60/97, none >= 16/25)', { skip: skip || (URL_ ? false : 'set SUPERJEV_TEST_PICKER_URL'), timeout: 600_000 }, async () => {
  const profile = loadJudgeProfile('skillpick-r4');
  const env = { SUPERJEV_PICKER_URL: URL_! } as NodeJS.ProcessEnv;
  const picks: string[] = [];
  for (const it of items) {
    const { request, cands } = parse(it);
    try { picks.push((await pickSkill(profile, request, cands, { env, timeoutMs: 60_000 })).pick); } catch { picks.push('error'); }
  }
  const s = score(picks);
  console.log(`picker exam: top1 ${s.top1}/${s.has}, none ${s.none}/${s.nn}, errors ${picks.filter(p => p === 'error').length}`);
  assert.ok(s.top1 >= FLOOR_TOP1, `top-1 ${s.top1}/${s.has} below ${FLOOR_TOP1}`);
  assert.ok(s.none >= FLOOR_NONE, `none recall ${s.none}/${s.nn} below ${FLOOR_NONE}`);
});

test('LIVE end to end: runSkillSearch (own BM25 top 10 over the exam catalog) meets the same floors', { skip: skip || (URL_ ? false : 'set SUPERJEV_TEST_PICKER_URL'), timeout: 900_000 }, async () => {
  // The catalog is every skill the exam shows (names + 220-char descriptions); the real catalog is larger.
  const catalog = new Map<string, string>();
  for (const it of items) for (const c of parse(it).cands) catalog.set(c.name, c.description);
  const root = await mkdtemp(join(tmpdir(), 'picker-exam-'));
  for (const [name, d] of catalog) {
    await mkdir(join(root, name), { recursive: true });
    await writeFile(join(root, name, 'SKILL.md'), `---\nname: ${name}\ndescription: |\n  ${d.replace(/\s+/g, ' ')}\n---\n`);
  }
  const env = { SUPERJEV_PICKER_URL: URL_! } as NodeJS.ProcessEnv;
  const picks: string[] = [];
  for (const it of items) {
    const { result } = await runSkillSearch({ roots: [root], request: it.request, env, timeoutMs: 60_000 });
    picks.push(result.status === 'no_match' ? 'none' : result.status === 'suggestions' && result.source === 'picker' ? result.candidates[0].id : 'error:' + result.status);
  }
  const s = score(picks);
  console.log(`end-to-end exam: top1 ${s.top1}/${s.has}, none ${s.none}/${s.nn}, other ${picks.filter(p => p.startsWith('error')).length}`);
  assert.ok(s.top1 >= FLOOR_TOP1, `top-1 ${s.top1}/${s.has} below ${FLOOR_TOP1}`);
  assert.ok(s.none >= FLOOR_NONE, `none recall ${s.none}/${s.nn} below ${FLOOR_NONE}`);
});
