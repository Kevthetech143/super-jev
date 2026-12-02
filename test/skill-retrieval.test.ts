/**
 * Unit tests for widened lexical skill retrieval (`widened_skills` in src/skill-retrieval.ts
 * and its integration with src/skill-search-cli.ts).
 *
 * Strictly zero external dependencies and zero network calls.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  CONVERSATIONAL_STOPWORDS,
  charTrigrams,
  closeMatches,
  extractSkillLocalMeta,
  extractWords,
  scoreSkillsWidened,
  sequenceRatio,
  stemWord,
  type IndexableSkill
} from '../src/skill-retrieval.ts';
import { runSkillSearch, scanSkillRoots, scoreLocal } from '../src/skill-search-cli.ts';
import type { Answer, Evaluation, Evaluator, Question, Request } from '../src/types.ts';
import { choiceAnswer } from '../src/enhance/stub.ts';

const tempDirs: string[] = [];
test.after(async () => {
  for (const d of tempDirs) await rm(d, { recursive: true, force: true });
});

async function makeSkillRoot(defs: Array<{ name: string; md: string }>): Promise<string> {
  const root = await mkdtemp(join(tmpdir(), 'skill-widened-'));
  tempDirs.push(root);
  for (const { name, md } of defs) {
    const dir = join(root, name);
    await mkdir(dir, { recursive: true });
    await writeFile(join(dir, 'SKILL.md'), md);
  }
  return root;
}

test('stemWord handles plurals, -ing/-ed double consonants, -ies, -ly, -er safely', () => {
  assert.equal(stemWord('policies'), 'policy');
  assert.equal(stemWord('boxes'), 'box');
  assert.equal(stemWord('running'), 'run');
  assert.equal(stemWord('stopped'), 'stop');
  assert.equal(stemWord('copied'), 'copy');
  assert.equal(stemWord('quickly'), 'quick');
  assert.equal(stemWord('taxes'), 'tax');
  assert.equal(stemWord('glass'), 'glass');
  assert.equal(stemWord('status'), 'status');
  assert.equal(stemWord('analysis'), 'analysis');
  assert.equal(stemWord('2026'), '2026');
});

test('sequenceRatio and closeMatches recover realistic typos deterministically', () => {
  assert.equal(sequenceRatio('marketplace', 'marketplace'), 1);
  assert.ok(sequenceRatio('markepltace', 'marketplace', 0.78) >= 0.85);
  assert.equal(sequenceRatio('xyz', 'marketplace', 0.78), 0);
  const vocab = ['marketplace', 'market', 'shipping', 'label', 'inventory', 'premium'];
  assert.deepEqual(closeMatches('markepltace', vocab, 2, 0.78), ['marketplace']);
  assert.deepEqual(closeMatches('shpping', vocab, 2, 0.78), ['shipping']);
});

test('charTrigrams pads words >= 3 chars with ^ and $', () => {
  const tgs = charTrigrams('lab');
  assert.deepEqual([...tgs].sort(), ['$'.length ? '^la' : '', 'ab$', 'lab'].sort());
  assert.deepEqual([...charTrigrams('go')], ['go']);
});

test('extractSkillLocalMeta captures headings, trigger lines, and intro while staying local-only', () => {
  const md = [
    '---',
    'name: demo-skill',
    'description: Short summary of demo skill.',
    'triggers: use when checking invoices',
    '---',
    '',
    '# Demo Skill Guide',
    'Use when reconciling monthly billing statements.',
    '## Invoice Matching',
    'Matches line items against receipts.'
  ].join('\n');
  const meta = extractSkillLocalMeta(md, 'Short summary of demo skill.');
  assert.equal(meta.fullDescription, 'Short summary of demo skill.');
  assert.ok(meta.headings.includes('Demo Skill Guide'));
  assert.ok(meta.headings.includes('Invoice Matching'));
  assert.ok(meta.triggers.includes('triggers: use when checking invoices'));
  assert.ok(meta.triggers.includes('Use when reconciling monthly billing statements.'));
  assert.ok(meta.intro.includes('Matches line items against receipts.'));
});

test('widened_skills beats plain token matching on stemming, synonyms, bigrams, and typos', () => {
  const skills: IndexableSkill[] = [
    {
      id: 'bm-buybox-report',
      name: 'bm-buybox-report',
      path: '/r/bm-buybox-report/SKILL.md',
      description: 'Daily count of Back Market trade-in listings not winning the BackBox.'
    },
    {
      id: 'marketplace-post',
      name: 'marketplace-post',
      path: '/r/marketplace-post/SKILL.md',
      description: 'Post an inventory item to Facebook Marketplace with photos and price.'
    },
    {
      id: 'premium-status',
      name: 'premium-status',
      path: '/r/premium-status/SKILL.md',
      description: 'Report options-wheel premium income collected from Robinhood.'
    },
    {
      id: 'unrelated-skill',
      name: 'unrelated-skill',
      path: '/r/unrelated-skill/SKILL.md',
      description: 'Generate bedtime stories and lullabies.'
    }
  ];

  // Adjacent bigram fusion ("buy box" -> "buybox", "back market" -> "backmarket")
  const buybox = scoreSkillsWidened(skills, 'check our back market buy box wins', [], 3);
  assert.equal(buybox[0].id, 'bm-buybox-report');

  // Typo recovery ("markepltace" -> "marketplace")
  const typo = scoreSkillsWidened(skills, 'put up markepltace ads with photos', [], 3);
  assert.equal(typo[0].id, 'marketplace-post');

  // Stemming ("premiums" -> "premium", "collecting" -> "collect")
  const stem = scoreSkillsWidened(skills, 'how much have we been collecting from premiums', [], 3);
  assert.equal(stem[0].id, 'premium-status');
});

test('widened_skills uses localMeta triggers/headings locally and NEVER leaks them to stdout or judge', async () => {
  const secretMarker = 'LOCAL_BODY_TRIGGER_TOKEN_98765';
  const root = await makeSkillRoot([
    {
      name: 'invoice-helper',
      md: [
        '---',
        'name: invoice-helper',
        'description: "Handles routine paperwork."',
        '---',
        '',
        '# Quarterly Billing Workflow',
        `Use when reconciling ${secretMarker} accounts.`,
        'Detailed internal steps stay on disk.'
      ].join('\n')
    },
    {
      name: 'other-skill',
      md: '---\nname: other-skill\ndescription: "Generic helper tool."\n---\n\n# Other\nNothing here.\n'
    }
  ]);

  const { skills } = await scanSkillRoots([root]);
  const ranked = scoreLocal(skills, `reconcile ${secretMarker}`, [], 2);
  assert.equal(ranked[0].id, 'invoice-helper');

  // Local-only result must NOT emit localMeta or body text.
  const localOut = await runSkillSearch({ roots: [root], request: `reconcile ${secretMarker}`, localOnly: true });
  assert.equal(localOut.result.candidates[0].id, 'invoice-helper');
  const serialized = JSON.stringify(localOut.result);
  assert.ok(!serialized.includes(secretMarker), 'body trigger must never appear in stdout JSON');
  assert.ok(!serialized.includes('localMeta'), 'localMeta key must never appear in stdout JSON');

  // Judge transport must receive ONLY frontmatter description, never body or localMeta.
  const seen: Request[] = [];
  const transport: Evaluator = {
    evaluate: async (req: Request): Promise<Evaluation> => {
      seen.push(req);
      const answers: Record<string, Answer> = {};
      for (const [k, q] of Object.entries(req.questions) as [string, Question][]) {
        if (q.type === 'choice') answers[k] = choiceAnswer('high', 0.95, Object.keys(q.criteria));
      }
      return { model: 'fake-judge', answers };
    }
  };
  await runSkillSearch({ roots: [root], request: 'reconcile quarterly billing', apiKey: 'dummy', transport });
  assert.equal(seen.length, 1);
  assert.ok(!JSON.stringify(seen[0].state).includes(secretMarker), 'body must never be sent to judge');
});

test('widened_skills respects context turns and is deterministic', () => {
  const skills: IndexableSkill[] = [
    { id: 'pdf-editor', name: 'pdf-editor', path: '/r/pdf-editor/SKILL.md', description: 'Merge and split PDF files.' },
    { id: 'image-resize', name: 'image-resize', path: '/r/image-resize/SKILL.md', description: 'Resize photos.' }
  ];
  const a = scoreLocal(skills, 'process it', ['we are working on merging PDF files'], 2);
  const b = scoreLocal(skills, 'process it', ['we are working on merging PDF files'], 2);
  assert.equal(a[0].id, 'pdf-editor');
  assert.deepEqual(a.map(s => s.id), b.map(s => s.id));
  assert.deepEqual(extractWords('Café naïve 2026'), ['cafe', 'naive', '2026']);
});

test('distinguishing qualifiers are preserved and not stripped as conversational filler', () => {
  const mustKeep = [
    'old', 'new', 'first', 'second', 'third', 'last', 'next', 'work', 'today', 'back',
    'left', 'right', 'up', 'down', 'in', 'out', 'on', 'off', 'before', 'after',
    'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten',
    'no', 'not', 'never', 'without', 'top', 'bottom', 'front', 'high', 'low',
    'all', 'both', 'each', 'only', 'same', 'other', 'real', 'best', 'good', 'better', 'big', 'small'
  ];
  for (const w of mustKeep) {
    assert.equal(CONVERSATIONAL_STOPWORDS.has(w), false, `${w} must not be a stopword`);
  }
  const skills: IndexableSkill[] = [
    { id: 'old-backup', name: 'old-backup', path: '/r/old-backup/SKILL.md', description: 'Restore an old backup archive.' },
    { id: 'new-backup', name: 'new-backup', path: '/r/new-backup/SKILL.md', description: 'Create a new backup snapshot.' },
    { id: 'left-knee', name: 'left-knee', path: '/r/left-knee/SKILL.md', description: 'Review left knee MRI result.' },
    { id: 'right-knee', name: 'right-knee', path: '/r/right-knee/SKILL.md', description: 'Review right knee MRI result.' }
  ];
  assert.equal(scoreSkillsWidened(skills, 'restore my old backup', [], 2)[0].id, 'old-backup');
  assert.equal(scoreSkillsWidened(skills, 'create a new backup', [], 2)[0].id, 'new-backup');
  assert.equal(scoreSkillsWidened(skills, 'what was my left knee result', [], 2)[0].id, 'left-knee');
});

test('Object.prototype property names in skill text or queries never crash or corrupt ranking', async () => {
  const protoWords = ['constructor', 'toString', 'valueOf', 'hasOwnProperty', '__proto__'];
  const skills: IndexableSkill[] = [
    {
      id: 'class-ctor',
      name: 'class-ctor',
      path: '/r/class-ctor/SKILL.md',
      description: 'Explains a class constructor, toString, valueOf, hasOwnProperty, and __proto__ hooks.'
    },
    {
      id: 'csv-parser',
      name: 'csv-parser',
      path: '/r/csv-parser/SKILL.md',
      description: 'Parse and validate CSV spreadsheet files.'
    }
  ];

  // Query containing each Object.prototype property name must never throw
  for (const pw of protoWords) {
    const ranked = scoreSkillsWidened(skills, `explain ${pw} behavior in javascript`, [], 2);
    assert.equal(ranked.length, 2);
    assert.equal(ranked[0].id, 'class-ctor', `expected class-ctor first for ${pw}`);
  }
  // Ordinary query when a catalog skill contains prototype property names must also succeed
  const csvRanked = scoreSkillsWidened(skills, 'parse csv spreadsheet', [], 2);
  assert.equal(csvRanked[0].id, 'csv-parser');

  // End-to-end local-only check with a skill whose description says "Explains a class constructor"
  const root = await mkdtemp(join(tmpdir(), 'sj-proto-skill-'));
  tempDirs.push(root);
  const dir = join(root, 'class-ctor');
  await mkdir(dir, { recursive: true });
  await writeFile(
    join(dir, 'SKILL.md'),
    '---\nname: class-ctor\ndescription: "Explains a class constructor and toString valueOf hasOwnProperty __proto__"\n---\n# Class constructor\n'
  );
  const res = await runSkillSearch({ roots: [root], request: 'how does a class constructor work', localOnly: true });
  assert.equal(res.result.status, 'suggestions');
  assert.equal(res.result.candidates[0]?.id, 'class-ctor');
});
