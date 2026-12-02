/**
 * Local widened lexical skill retrieval (`widened_skills`).
 *
 * Pure zero-dependency TypeScript implementation of the blind-validated
 * `widened_skills` lexical ranker:
 *  - Indexes skill name tokens (4x) + fused name (4x) + frontmatter description (2x)
 *    + local-only SKILL.md headings (2x), trigger/use-when lines (2x), and body intro (1x).
 *  - Local-only metadata is strictly used for in-memory BM25 ranking and is NEVER
 *    printed to stdout or transmitted to any picker or judge.
 *  - Conversational stopword filtering (with base-stopword fallback), lightweight
 *    English suffix stemming, general everyday synonyms, adjacent bigram fusion,
 *    and Ratcliff/Obershelp + character-trigram typo recovery.
 */

export type SkillLocalMeta = {
  fullDescription: string;
  headings: string;
  triggers: string;
  intro: string;
};

export type IndexableSkill = {
  id: string;
  name: string;
  path: string;
  description: string;
  /** Local-only indexing metadata extracted from SKILL.md; never emitted or sent to judges. */
  localMeta?: SkillLocalMeta;
};

const ASCII_WORD_RE = /[a-z0-9]+/g;
const UNICODE_WORD_RE = /[\p{L}\p{N}]+/gu;
const COMBINING_RE = /\p{M}+/gu;
const CONTEXT_WEIGHT = 0.35;

export const BASE_STOPWORDS: ReadonlySet<string> = new Set([
  'a', 'an', 'the', 'is', 'was', 'are', 'were', 'did', 'does', 'do', 'what', 'where',
  'who', 'how', 'why', 'when', 'which', 'of', 'for', 'to', 'in', 'on', 'and', 'or',
  'his', 'her', 'their', 'my', 'your', 'its', 'it', 'this', 'that', 'with', 'at',
  'by', 'from', 'as', 'be', 'been', 'has', 'have', 'had',
  'i', 'me', 'we', 'our', 'us', 'you', 'can', 'could', 'should', 'would', 'will', 'get',
  'got', 'much', 'many', 'any', 'now', 'still', 'need', 'there', 'about', 'into', 'out',
  'whats', 'hows', 'whens', 'wheres', 'whos', 'im', 'ive', 'dont', 'not', 'no', 'yes',
  'all', 'some', 'just', 'so', 'if', 'than', 'then', 'up', 'tell', 'know', 'right',
  // Spanish functional words (mirrors ask.py)
  'que', 'cual', 'cuales', 'quien', 'quienes', 'como', 'donde', 'cuando', 'cuanto', 'cuanta',
  'cuantos', 'cuantas', 'por', 'para', 'con', 'sin', 'del', 'los', 'las', 'una', 'uno', 'unos',
  'unas', 'mis', 'tus', 'sus', 'esta', 'este', 'estos', 'estas', 'esa', 'ese', 'eso',
  'fue', 'muy', 'pero', 'tiene', 'tengo'
]);

// Pure discourse/conversational filler words (distinguishing qualifiers such as
// old/new/first/last/next/work/today/back/down/real/best/good/better/big/small are kept).
export const CONVERSATIONAL_STOPWORDS: ReadonlySet<string> = new Set([
  ...BASE_STOPWORDS,
  'yet', 'too', 'also', 'even', 'very', 'more', 'most', 'really', 'actually', 'already',
  'since', 'before', 'after', 'over', 'under', 'through', 'between', 'these', 'those',
  'each', 'every', 'other', 'another', 'same', 'such', 'own', 'only', 'here', 'again',
  'once', 'always', 'never', 'maybe', 'perhaps', 'please', 'hey', 'ok', 'okay', 'well',
  'like', 'kind', 'sort', 'lot', 'lots', 'bit', 'thing', 'things', 'something', 'anything',
  'everything', 'nothing', 'way', 'one', 'two', 'let', 'lets', 'make', 'made', 'done',
  'doing', 'using', 'used', 'use', 'go', 'going', 'went', 'come', 'came', 'see', 'look',
  'looks', 'looking', 'say', 'said', 'says', 'want', 'wanted', 'trying', 'try', 'think',
  'thought', 'find', 'found', 'keep', 'keeps', 'take', 'give', 'given', 'put',
  'weve', 'youve', 'theyve', 'thats', 'theres', 'heres', 'doesnt', 'didnt', 'cant',
  'wont', 'couldnt', 'wouldnt', 'shouldnt', 'isnt', 'arent', 'wasnt', 'werent',
  'currently', 'basically', 'simply', 'easily', 'theoretically', 'curious', 'understand',
  'walk', 'left', 'able', 'mean', 'meant', 'guess', 'forgot', 'ahead', 'off'
]);

export const GENERAL_SYNONYMS: Readonly<Record<string, readonly string[]>> = {
  verify: ['check', 'feedback', 'validate', 'confirm'],
  rebalance: ['watchlist', 'allocation'],
  holdings: ['positions', 'watchlist'],
  money: ['funding', 'revenue', 'cash'],
  kidney: ['renal'],
  renal: ['kidney'],
  mom: ['mother'],
  mother: ['mom'],
  dad: ['father'],
  father: ['dad'],
  computer: ['hardware', 'machine', 'desktop', 'workstation'],
  hardware: ['computer', 'machine', 'gpu', 'cpu'],
  quirk: ['bug', 'issue', 'gotcha', 'glitch'],
  kick: ['ban', 'cancel', 'terminate', 'discipline', 'suspend'],
  failing: ['broken', 'error', 'retry', 'down', 'failure'],
  fail: ['broken', 'error', 'retry', 'failure'],
  stuck: ['frozen', 'hung', 'unresponsive', 'stopped', 'dead'],
  stopped: ['stuck', 'frozen', 'hung', 'unresponsive'],
  philosophy: ['framework', 'principles', 'guidelines', 'rules'],
  information: ['fact', 'facts', 'data', 'claim', 'evidence'],
  open: ['pending', 'unresolved', 'outstanding', 'todo'],
  pending: ['open', 'unresolved', 'outstanding', 'todo'],
  signup: ['register', 'registration', 'enroll', 'account', 'portal'],
  increment: ['improve', 'improvement', 'upgrade', 'enhancement'],
  flow: ['pipeline', 'workflow', 'process'],
  steps: ['workflow', 'pipeline', 'process', 'stages'],
  cycle: ['loop', 'pipeline', 'workflow'],
  buying: ['buy', 'purchase'],
  win: ['winning', 'winner'],
  winning: ['win', 'winner']
};

function isAscii(text: string): boolean {
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) > 0x7f) return false;
  }
  return true;
}

export function foldText(text: string): string {
  if (isAscii(text)) return text.toLowerCase();
  return text.toLowerCase().normalize('NFKD').replace(COMBINING_RE, '');
}

export function extractWords(text: string): string[] {
  if (!text) return [];
  if (isAscii(text)) return text.toLowerCase().match(ASCII_WORD_RE) ?? [];
  const matches = text.normalize('NFC').toLowerCase().match(UNICODE_WORD_RE);
  if (!matches) return [];
  return matches.map(w => (isAscii(w) ? w : foldText(w)));
}

const ER_EXCLUDE = ['ter', 'ber', 'der', 'her', 'ver', 'ner', 'mer'];
const S_EXCLUDE = ['ss', 'us', 'is'];
const ES_SUFFIX = ['sses', 'xes', 'zes', 'ches', 'shes'];

/** Lightweight general English suffix stemmer (exact match to retrieval_bench.stem_word). */
export function stemWord(t: string): string {
  if (t.length <= 3 || /^\d+$/.test(t)) return t;
  if (t.endsWith('ies') && t.length > 4) return t.slice(0, -3) + 'y';
  if (t.length > 4 && ES_SUFFIX.some(s => t.endsWith(s))) return t.slice(0, -2);
  if (t.endsWith('ing') && t.length > 5) {
    let base = t.slice(0, -3);
    if (base.length >= 3 && base[base.length - 1] === base[base.length - 2] && !'lsz'.includes(base[base.length - 1])) {
      base = base.slice(0, -1);
    }
    return base;
  }
  if (t.endsWith('ied') && t.length > 4) return t.slice(0, -3) + 'y';
  if (t.endsWith('ed') && t.length > 4) {
    let base = t.slice(0, -2);
    if (base.length >= 3 && base[base.length - 1] === base[base.length - 2] && !'lsz'.includes(base[base.length - 1])) {
      base = base.slice(0, -1);
    }
    return base;
  }
  if (t.endsWith('ly') && t.length > 5) return t.slice(0, -2);
  if (t.endsWith('er') && t.length > 5 && !ER_EXCLUDE.some(s => t.endsWith(s))) return t.slice(0, -2);
  if (t.endsWith('s') && t.length > 3 && !S_EXCLUDE.some(s => t.endsWith(s))) return t.slice(0, -1);
  return t;
}

export function charTrigrams(w: string): Set<string> {
  if (w.length < 3) return new Set([w]);
  const p = `^${w}$`;
  const out = new Set<string>();
  for (let i = 0; i <= p.length - 3; i++) out.add(p.slice(i, i + 3));
  return out;
}

/**
 * Exact Ratcliff/Obershelp similarity ratio matching Python's difflib.SequenceMatcher.ratio().
 * Uses length and character-multiset upper bounds plus flat typed arrays for fast OOV matching.
 */
export function sequenceRatio(a: string, b: string, cutoff = 0): number {
  const la = a.length;
  const lb = b.length;
  const total = la + lb;
  if (total === 0) return 1;
  if (cutoff > 0 && (2 * Math.min(la, lb)) / total < cutoff) return 0;

  // Quick upper bound via character multiset overlap (same idea as difflib.quick_ratio).
  if (cutoff > 0) {
    if (isAscii(a) && isAscii(b)) {
      const counts = new Uint16Array(128);
      for (let i = 0; i < lb; i++) counts[b.charCodeAt(i)]++;
      let overlap = 0;
      for (let i = 0; i < la; i++) {
        const code = a.charCodeAt(i);
        if (counts[code] > 0) {
          overlap++;
          counts[code]--;
        }
      }
      if ((2 * overlap) / total < cutoff) return 0;
    } else {
      const counts = new Map<string, number>();
      for (let i = 0; i < lb; i++) counts.set(b[i], (counts.get(b[i]) ?? 0) + 1);
      let overlap = 0;
      for (let i = 0; i < la; i++) {
        const c = counts.get(a[i]) ?? 0;
        if (c > 0) {
          overlap++;
          counts.set(a[i], c - 1);
        }
      }
      if ((2 * overlap) / total < cutoff) return 0;
    }
  }

  // Iterative longest-common-substring decomposition (Ratcliff/Obershelp matching blocks).
  let matches = 0;
  let prev = new Uint16Array(lb + 1);
  let curr = new Uint16Array(lb + 1);
  const queue: Array<[number, number, number, number]> = [[0, la, 0, lb]];
  while (queue.length > 0) {
    const [alo, ahi, blo, bhi] = queue.pop()!;
    let bestI = alo;
    let bestJ = blo;
    let bestSize = 0;
    prev.fill(0, blo, bhi + 1);
    for (let i = alo; i < ahi; i++) {
      curr[blo] = 0;
      const ch = a.charCodeAt(i);
      for (let j = blo; j < bhi; j++) {
        if (b.charCodeAt(j) === ch) {
          const k = prev[j] + 1;
          curr[j + 1] = k;
          if (k > bestSize) {
            bestSize = k;
            bestI = i - k + 1;
            bestJ = j - k + 1;
          }
        } else {
          curr[j + 1] = 0;
        }
      }
      const tmp = prev;
      prev = curr;
      curr = tmp;
    }
    if (bestSize > 0) {
      matches += bestSize;
      if (alo < bestI && blo < bestJ) queue.push([alo, bestI, blo, bestJ]);
      if (bestI + bestSize < ahi && bestJ + bestSize < bhi) queue.push([bestI + bestSize, ahi, bestJ + bestSize, bhi]);
    }
  }
  return (2 * matches) / total;
}

export function closeMatches(word: string, vocab: Iterable<string>, n = 2, cutoff = 0.78): string[] {
  const hits: Array<{ score: number; word: string }> = [];
  const la = word.length;
  const minLen = cutoff > 0 ? Math.ceil((cutoff * la) / (2 - cutoff)) : 0;
  const maxLen = cutoff > 0 ? Math.floor(((2 - cutoff) * la) / cutoff) : Number.MAX_SAFE_INTEGER;
  for (const cand of vocab) {
    const lb = cand.length;
    if (lb < minLen || lb > maxLen) continue;
    const r = sequenceRatio(word, cand, cutoff);
    if (r >= cutoff) hits.push({ score: r, word: cand });
  }
  hits.sort((a, b) => b.score - a.score || a.word.localeCompare(b.word));
  return hits.slice(0, n).map(h => h.word);
}

/**
 * Extract local-only indexing metadata from a SKILL.md file:
 * headings, trigger/use-when lines, and opening body intro.
 * Strictly for local BM25 scoring; never serialized to stdout or sent to judges.
 */
export function extractSkillLocalMeta(source: string, fullDescription: string): SkillLocalMeta {
  const raw = source.slice(0, 6000);
  const headings: string[] = [];
  const triggerLines: string[] = [];

  const fmMatch = /^---([\s\S]*?)---/.exec(raw);
  if (fmMatch) {
    for (const line of fmMatch[1].split(/\r?\n/)) {
      if (/^\s*(purpose|trigger|triggers|when|rails)\s*:/i.test(line)) {
        triggerLines.push(line.trim());
      }
    }
  }
  const body = raw.replace(/^---[\s\S]*?---/, '').trim();
  for (const line of body.split(/\r?\n/)) {
    const s = line.trim();
    if (s.startsWith('#')) {
      const h = s.replace(/^#+\s*/, '').trim();
      if (h) headings.push(h);
    } else if (/\b(trigger|triggers|use when|when to use|use for|invoke|call this)\b/i.test(s)) {
      triggerLines.push(s);
    }
  }
  const intro = body.split(/\s+/).filter(Boolean).join(' ').slice(0, 700);
  return {
    fullDescription,
    headings: headings.slice(0, 12).join(' '),
    triggers: triggerLines.slice(0, 8).join(' '),
    intro
  };
}

function expandDocTokens(tlist: string[]): string[] {
  const out: string[] = [];
  const clean = tlist.filter(w => w.length > 1 && !BASE_STOPWORDS.has(w));
  for (const w of clean) {
    out.push(w);
    const st = stemWord(w);
    if (st !== w) out.push(st);
    const syns = GENERAL_SYNONYMS[w];
    if (syns) {
      for (const s of syns) out.push(s);
    }
  }
  for (let i = 0; i < clean.length - 1; i++) {
    const a = clean[i];
    const b = clean[i + 1];
    if (a.length >= 2 && b.length >= 2) out.push(a + b);
  }
  return out;
}

function addWeightedTokens(tf: Map<string, number>, tokens: string[], weight: number): number {
  for (let i = 0; i < tokens.length; i++) {
    const tok = tokens[i];
    tf.set(tok, (tf.get(tok) ?? 0) + weight);
  }
  return tokens.length * weight;
}

function buildQueryTerms(text: string): { clean: string[]; qterms: Set<string> } {
  const raw = extractWords(text.replace(/['\u2019]/g, ''));
  let clean = raw.filter(w => w.length > 1 && !CONVERSATIONAL_STOPWORDS.has(w));
  if (clean.length === 0) clean = raw.filter(w => w.length > 1 && !BASE_STOPWORDS.has(w));
  if (clean.length === 0) clean = raw;

  const qterms = new Set<string>();
  for (const w of clean) {
    qterms.add(w);
    const st = stemWord(w);
    if (st !== w) qterms.add(st);
    for (const s of GENERAL_SYNONYMS[w] ?? []) qterms.add(s);
    for (const s of GENERAL_SYNONYMS[st] ?? []) qterms.add(s);
  }
  for (let i = 0; i < clean.length - 1; i++) {
    const a = clean[i];
    const b = clean[i + 1];
    if (a.length >= 2 && b.length >= 2) {
      const fused = a + b;
      qterms.add(fused);
      for (const s of GENERAL_SYNONYMS[fused] ?? []) qterms.add(s);
    }
  }
  return { clean, qterms };
}

/**
 * Rank skills locally with `widened_skills` lexical BM25 + stemming + synonyms +
 * adjacent bigram fusion + typo recovery (Ratcliff/Obershelp + character trigrams).
 * Deterministic; zero network calls; zero external dependencies.
 */
export function scoreSkillsWidened<T extends IndexableSkill>(
  skills: T[],
  request: string,
  context: string[] = [],
  topN: number = skills.length
): T[] {
  if (skills.length === 0 || topN <= 0) return [];

  const nDocs = skills.length;
  const docLens = new Int32Array(nDocs);
  const tfs: Array<Map<string, number>> = new Array(nDocs);
  const trigrams: Array<Set<string>> = new Array(nDocs);
  const df = new Map<string, number>();
  let totalLen = 0;

  for (let i = 0; i < nDocs; i++) {
    const s = skills[i];
    const meta = s.localMeta;
    const descText = meta?.fullDescription ?? s.description;
    const nameToks = extractWords(s.name.replace(/[-_]/g, ' '));
    const fusedName = s.name.replace(/[-_]/g, '').toLowerCase();
    const descToks = extractWords(descText);
    const headToks = meta?.headings ? extractWords(meta.headings) : [];
    const trigToks = meta?.triggers ? extractWords(meta.triggers) : [];
    const introToks = meta?.intro ? extractWords(meta.intro) : [];

    const tf = new Map<string, number>();
    let docLen = 0;
    docLen += addWeightedTokens(tf, expandDocTokens(nameToks), 4);
    if (fusedName) docLen += addWeightedTokens(tf, [fusedName], 4);
    docLen += addWeightedTokens(tf, expandDocTokens(descToks), 2);
    if (headToks.length) docLen += addWeightedTokens(tf, expandDocTokens(headToks), 2);
    if (trigToks.length) docLen += addWeightedTokens(tf, expandDocTokens(trigToks), 2);
    if (introToks.length) docLen += addWeightedTokens(tf, expandDocTokens(introToks), 1);

    docLens[i] = docLen;
    totalLen += docLen;
    tfs[i] = tf;
    for (const tok of tf.keys()) df.set(tok, (df.get(tok) ?? 0) + 1);

    const tgs = new Set<string>();
    for (const w of new Set([...nameToks, ...descToks, ...trigToks, ...headToks])) {
      if (w.length >= 4 && !BASE_STOPWORDS.has(w)) {
        for (const tg of charTrigrams(w)) tgs.add(tg);
      }
    }
    trigrams[i] = tgs;
  }

  const avgLen = totalLen / Math.max(1, nDocs) || 1;
  const vocab = new Set(df.keys());

  const { clean, qterms } = buildQueryTerms(request);
  const oovWords = clean.filter(w => w.length >= 4 && !vocab.has(w) && !vocab.has(stemWord(w)));
  const oovTgs = oovWords.map(charTrigrams);
  for (const w of oovWords) {
    for (const m of closeMatches(w, vocab, 2, 0.78)) qterms.add(m);
  }

  const contextText = context.filter(c => typeof c === 'string' && c.trim()).join(' ');
  const contextQterms = contextText ? buildQueryTerms(contextText).qterms : null;

  const bm25For = (docIdx: number, terms: Set<string>): number => {
    const L = docLens[docIdx];
    const tf = tfs[docIdx];
    let v = 0;
    for (const t of terms) {
      const f = tf.get(t);
      if (!f) continue;
      const d = df.get(t) ?? 0;
      const idf = Math.log(1 + (nDocs - d + 0.5) / (d + 0.5));
      v += (idf * f * 2.2) / (f + 1.2 * (0.25 + (0.75 * L) / avgLen));
    }
    return v;
  };

  const scored: Array<{ score: number; order: number; skill: T }> = new Array(nDocs);
  for (let i = 0; i < nDocs; i++) {
    let v = bm25For(i, qterms);
    if (contextQterms && contextQterms.size > 0) {
      v += CONTEXT_WEIGHT * bm25For(i, contextQterms);
    }
    if (oovTgs.length > 0) {
      const dtgs = trigrams[i];
      for (const tg of oovTgs) {
        let hit = 0;
        for (const g of tg) if (dtgs.has(g)) hit++;
        const ov = hit / Math.max(1, tg.size);
        if (ov >= 0.45) v += 1.5 * ov;
      }
    }
    scored[i] = { score: v, order: i, skill: skills[i] };
  }

  scored.sort((a, b) => b.score - a.score || a.order - b.order);
  return scored.slice(0, topN).map(r => r.skill);
}
