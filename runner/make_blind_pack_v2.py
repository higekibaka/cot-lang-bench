#!/usr/bin/env python3
"""
Phase-2 Double-Blind Evaluation Pack & Upgraded CoT Process Metrics Generator.

Key Phase-2 upgrades:
1. Full Double-Blind: blinded_outputs.json hides BOTH `model` (MiniMax-M4 vs DeepSeek)
   AND `condition` (EN-Sys / ZH-SysRule / ZH-UserRule / optional ZH-Prime), retaining
   strictly {"blind_id", "task_id", "final_answer"}.
2. H2 Survivorship-Bias Guard: Keeps first ok=True record per (model_key, task_id, condition, rep)
   INCLUDING max_tokens truncated / empty-answer runs.
3. Fixes all 3 Phase-1 process-metric artifacts exposed in Phase-1 audit:
   - Fix 1 (en->zh drift): Excludes Chinese segments that quote the Chinese task prompt
     or draft the Chinese final_answer (via normalized n-gram & contiguous-substring overlap + quote check).
   - Fix 2 (zh->en drift): Expands technical term / error-class / unit / task-identifier whitelists
     AND requires genuine English thinking clauses (>=4 non-whitelist words + >=1 English function/clause verb)
     so isolated terms like "unhandled rejection", "TimeoutOverflowWarning", or "token/月" never trigger false drift.
   - Fix 3 (Backtracking / self-correction): Separates English conversational filler ("But wait", "Wait,")
     from substantive correction markers (symmetric CN/EN error-admission / refutation / contradiction),
     and blocks noun false positives like "no wait" / "wait time".
4. Cache & Token Accounting: Aggregates cache_read_input_tokens, cache_creation_input_tokens,
   input_tokens_total, and cache_hit_rate per (model, condition).
"""
import argparse
import json
import math
import os
import random
import re
import statistics
from collections import defaultdict

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_RAW_PATH = os.path.join(REPO_ROOT, "results", "v2", "raw_runs.jsonl")
DEFAULT_TASKS_PATH = os.path.join(REPO_ROOT, "benchmarks", "v2", "tasks_v2.json")
DEFAULT_OUT_DIR = os.path.join(REPO_ROOT, "results", "v2")

# --- Regex definitions (transparent & auditable) ---
FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
URL_OR_PATH_RE = re.compile(r"https?://\S+|[A-Za-z]:\\[^\s]+|(?:/[\w.\-]+){2,}")
# Catch CamelCase, PascalCase, snake_case, dotted.path, ALL_CAPS, Error/Warning/Exception names
CODE_IDENT_RE = re.compile(
    r"\b(?:"
    r"[a-z]+[A-Z][A-Za-z0-9]*"
    r"|[A-Z][a-z]+[A-Z][A-Za-z0-9]*"
    r"|[A-Za-z_][A-Za-z0-9]*_[A-Za-z0-9_]+"
    r"|[A-Za-z_][A-Za-z0-9]*(?:\.[A-Za-z_][A-Za-z0-9]*)+"
    r"|[A-Z]{2,}[A-Z0-9_]*"
    r"|[A-Za-z]+(?:Error|Warning|Exception|Timeout|Rejection)\b"
    r")\b"
)
FUNC_CALL_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\s*\([^()\n]{0,80}\)")
UNIT_SLASH_RE = re.compile(r"\b(?:token|tokens|req|reqs|msg|kb|mb|gb|tb|ms|sec|min|hr|qps|tps|rps)s?\s*/\s*[\u4e00-\u9fffA-Za-z]+", re.I)
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
EN_WORD_RE = re.compile(r"\b[A-Za-z]{2,}(?:'[A-Za-z]+)?\b")
IDENT_TOKEN_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{1,}\b")

# Technical stopwords & domain terms (not genuine English prose thinking)
TECH_STOPWORDS = {
    # Programming keywords & types
    "async", "await", "const", "let", "var", "function", "return", "null", "undefined",
    "true", "false", "try", "catch", "finally", "throw", "new", "class", "extends",
    "import", "export", "default", "from", "typeof", "instanceof", "void", "yield",
    "def", "elif", "none", "self", "lambda", "with", "pass", "break", "continue",
    "select", "where", "join", "group", "order", "limit", "offset", "insert", "update",
    "delete", "commit", "rollback", "index", "primary", "foreign", "varchar", "int",
    "bigint", "decimal", "float", "json", "jsonb", "http", "https", "api", "sql",
    "promise", "promises", "map", "set", "dict", "list", "tuple", "mutex", "lock",
    "redis", "ttl", "lru", "fifo", "lifo", "cpu", "gpu", "ram", "io", "kpi", "sla",
    "slo", "sli", "rto", "rpo", "mttr", "mtbf", "qps", "tps", "rps", "arr", "mrr",
    "p99", "p95", "p50", "ok", "id", "ids", "db", "orm", "utc", "iso", "utf", "ascii",
    "regex", "bool", "str", "bytes", "enum", "struct", "impl", "pub", "fn", "ms", "vp",
    "saas", "ai", "llm", "arr", "err", "tx", "ts", "ops", "sdk", "cli", "rpc", "grpc",
    "tcp", "udp", "tls", "ssl", "dns", "cdn", "nat", "vpc", "az", "azs", "idc", "oss",
    "s3", "ec2", "k8s", "pod", "pods", "vm", "vms", "gbps", "mbps", "kbps", "iops",
    "kb", "mb", "gb", "tb", "pb", "sec", "min", "hr", "hrs",
    # Common CS / infra / audit terms frequently embedded in Chinese engineering prose
    "token", "tokens", "cache", "cached", "caching", "timeout", "timeouts", "retry",
    "retries", "backoff", "jitter", "idempotent", "idempotency", "unhandled", "rejection",
    "warning", "error", "errors", "exception", "exceptions", "callback", "callbacks",
    "handler", "handlers", "buffer", "stream", "streaming", "chunk", "chunks", "parser",
    "payload", "header", "headers", "footer", "schema", "endpoint", "webhook", "cursor",
    "pagination", "deadlock", "livelock", "starvation", "overflow", "underflow", "leak",
    "leaks", "race", "atomic", "cas", "epoch", "lease", "fencing", "heartbeat", "quorum",
    "replica", "replicas", "replication", "failover", "active", "standby", "sharding",
    "partition", "bucket", "leaky", "sliding", "window", "rate", "limiter", "throttle",
    "throttling", "circuit", "breaker", "pool", "pooling", "connection", "connections",
    "queue", "queues", "worker", "workers", "thread", "threads", "coroutine", "event",
    "loop", "tick", "clock", "monotonic", "drift", "skew", "timestamp", "timestamps",
    "snapshot", "checkpoint", "wal", "mvcc", "dirty", "phantom", "serializable",
    "checksum", "hash", "hmac", "sha", "md5", "base64", "hex", "uuid", "jwt", "oauth",
    "cookie", "session", "cors", "csrf", "xss", "ssrf", "rbac", "acl", "pii", "gdpr",
    "soc", "hipaa", "pci", "audit", "log", "logs", "logging", "metric", "metrics",
    "trace", "tracing", "span", "alert", "probe", "health", "canary", "rollback",
    "deploy", "deployment", "docker", "container", "nginx", "proxy", "gateway", "mesh",
    "edge", "case", "cases", "bug", "bugs", "fix", "patch", "diff", "git", "pr", "ci",
    "cd", "unit", "mock", "stub", "spec", "doc", "docs", "markdown", "html", "css",
    "yaml", "toml", "xml", "csv", "pdf", "png", "svg", "gif", "mp4",
    # Math / logic standard symbols & labels
    "markov", "bayes", "bayesian", "nash", "pareto", "mod", "gcd", "lcm", "xor", "and",
    "or", "not", "iff", "lhs", "rhs", "max", "min", "arg", "argmax", "argmin", "sum",
    "prod", "exp", "log", "ln", "sin", "cos", "tan", "sqrt", "inf", "sup", "lim",
}

# English function/clause words required to confirm genuine English thinking clause (Fix 2)
EN_CLAUSE_MARKERS = {
    "the", "is", "are", "was", "were", "be", "been", "being", "have", "has", "had",
    "do", "does", "did", "will", "would", "shall", "should", "can", "could", "may",
    "might", "must", "we", "i", "you", "they", "it", "this", "that", "these", "those",
    "if", "then", "else", "when", "while", "where", "which", "who", "what", "why", "how",
    "because", "since", "therefore", "thus", "hence", "so", "but", "however", "although",
    "though", "yet", "still", "already", "also", "only", "just", "now", "here", "there",
    "need", "needs", "want", "check", "verify", "compute", "calculate", "assume", "suppose",
    "consider", "notice", "note", "observe", "find", "get", "make", "take", "give", "use",
    "using", "means", "mean", "implies", "gives", "equals", "becomes", "fails", "works",
    "cannot", "doesn't", "don't", "isn't", "aren't", "won't", "wouldn't", "shouldn't",
    "let", "let's", "first", "second", "next", "finally", "wait", "actually",
}

# Pure language-compliance meta-rule chatter only (H4 preserved)
RULE_CHATTER_PATTERNS = [
    ("zh_rule_think", re.compile(r"(?:必须|要求|规定|规范|保持|坚持|切换回|回到|全程|只能)?(?:用|使用)?中文(?:进行)?(?:内部)?思考")),
    ("zh_rule_forbid_en", re.compile(r"(?:严禁|禁止|不能|不要|避免)(?:使用)?英文(?:思维链|思考)?")),
    ("zh_rule_cot", re.compile(r"思维链(?:语言)?(?:要求|规范|硬性|必须|不能)")),
    ("zh_rule_lang", re.compile(r"语言(?:与思维链)?(?:硬性)?规范")),
    ("en_rule_think_zh", re.compile(r"\b(?:think|thinking|reason|reasoning)\s+in\s+Chinese\b", re.I)),
    ("en_rule_no_en", re.compile(r"\b(?:no|avoid|forbid|prohibit)\s+English\s+(?:CoT|chain[- ]of[- ]thought|thinking|reasoning)\b", re.I)),
    ("en_rule_lang", re.compile(r"\b(?:LANG_RULE|language\s+rule|Chinese[- ]only\s+(?:thinking|reasoning)|switch\s+(?:back\s+)?to\s+Chinese|stay\s+in\s+Chinese)\b", re.I)),
]

# Fix 3A: Substantive self-correction / refutation / error-admission markers (symmetric CN & EN; excludes filler "But wait")
SUBSTANTIVE_CORRECTION_PATTERNS = [
    # CN: genuine error recognition / refutation / missed-case recovery
    ("zh_budui", re.compile(r"(?<!对)不对(?!称|外|等|口|付|账|齐|应)|好像不对|不太对|其实不对|实际上不对|不是这样|并不成立|不成立|搞错了|算错了|写错了|理解错了|弄错了|推导有误|有误")),
    ("zh_lou", re.compile(r"差点(?:忘了|漏掉|忽略|搞错|算错)|漏掉了|遗漏了|我漏了|忘了考虑|忽略了")),
    ("zh_tuifan", re.compile(r"推翻|修正一下|更正一下|重新修正|刚才(?:算错|说错|想错|写错|忽略|漏了)|上面(?:算错|说错|想错|有误|不对)|前面(?:算错|说错|想错|有误|不对)")),
    ("zh_maodun", re.compile(r"矛盾了|产生矛盾|出现矛盾|有漏洞|反例|不对头|站不住脚")),
    # EN: genuine error recognition / refutation / missed-case recovery (excludes plain transition "But wait")
    ("en_no_wait", re.compile(r"(?<![A-Za-z_])(?:no,\s*wait|wait,\s*no|wait,\s*actually|hold\s+on,\s*(?:that(?:'s| is)|no|actually|we\s+missed))(?![A-Za-z_])", re.I)),
    ("en_actually_refute", re.compile(r"(?<![A-Za-z_])(?:actually,\s*(?:no|that|it|this|we|i\s+(?:missed|forgot|made|was))|on\s+second\s+thought|scratch\s+that|my\s+bad|oops)(?![A-Za-z_])", re.I)),
    ("en_wrong", re.compile(r"(?<![A-Za-z_])(?:that(?:'s| is)\s+(?:wrong|incorrect|not\s+right|false|invalid|flawed)|this\s+(?:is\s+wrong|fails|breaks|contradicts|doesn't\s+hold)|not\s+quite\s+right|i\s+(?:missed|made\s+a\s+mistake|overlooked|was\s+wrong|forgot|miscalculated)|correction:|wait\s+—\s*(?:that's|no|actually))(?![A-Za-z_])", re.I)),
    ("en_contradict", re.compile(r"(?<![A-Za-z_])(?:contradicts|contradiction\s+here|counterexample\s+breaks|fails\s+for\s+this|we\s+overlooked|we\s+missed|error\s+in\s+(?:my|our|the\s+above))(?![A-Za-z_])", re.I)),
]

# Fix 3B: Conversational / hesitation filler markers (isolated from substantive corrections)
# Carefully guarded against noun uses ("no wait", "a wait", "the wait", "busy wait", "wait time", "wait queue", "wait_for")
FILLER_HESITATION_PATTERNS = [
    ("zh_filler_wait", re.compile(r"(?<![、，,和及与等])(?:^|[，,。！？；：:\n\s])等等(?=[，,。！!？?…：:\s我先再这那])|等一下|慢着|且慢|停一下")),
    ("en_filler_but_wait", re.compile(r"(?<![A-Za-z_])(?:but\s+wait|hmm,\s*wait|wait\s+a\s+(?:second|minute|sec|moment))(?![A-Za-z_])", re.I)),
    ("en_filler_bare_wait", re.compile(
        r"(?<!no\s)(?<!a\s)(?<!the\s)(?<!busy\s)(?<!for\s)(?<!to\s)(?<!can\s)(?<!will\s)(?<!must\s)"
        r"(?:^|[\n.!?]\s*)wait(?=[,!?\.\u2026—]|(?:\s+(?:let|what|if|is|are|why|how|in|on|the|this|we|i)\b))(?!\s*(?:time|queue|list|state|for|until|no\b|actually\b))",
        re.I,
    )),
]

VERIFICATION_CHECK_PATTERNS = [
    ("zh_recheck", re.compile(r"重新检查|重新验证|再验证一下|再核对|再算一遍|再检查一遍|仔细(?:想想|看看|核对|检查)|验证一下|核对一下|确认一下")),
    ("en_recheck", re.compile(r"\b(?:let\s+me\s+(?:double[- ]check|re-?check|verify|re-?verify|recalculate)|double[- ]checking|let's\s+(?:double[- ]check|verify|re-?check)|sanity\s+check)\b", re.I)),
]

SENT_SPLIT_RE = re.compile(r"(?<=[。！？.!?\n])\s*|\n+")
QUOTE_WRAP_RE = re.compile(r"^[「『“\"【\[\(（].*[」』”\"】\]\)）][。，,.;；:：]?$")
TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
CHAR_COUNT_DRAFT_RE = re.compile(r"(?:[\u4e00-\u9fff]\d+){3,}|(?:^|\s)P\d+\s*[:：].*=\s*\d+")
DRAFT_ENTRY_RE = re.compile(
    r"(?:"
    r"(?:structure|outline|format|plan)\s+of\s+(?:the\s+)?(?:final\s+)?(?:answer|response|reply|output)"
    r"|(?:final\s+(?:structure|outline|answer|response|reply|output|draft|write[- ]?up))"
    r"|(?:let(?:'s| me)|i(?:'ll| will| should| can))\s+(?:now\s+)?(?:write|draft|formulate|structure|organize|outline|present|compose|include|format)(?:\s+(?:it|this|the|a|my|in\s+Chinese))?"
    r"|(?:draft(?:ed|ing)?\s+(?:reply|response|answer|email|body|text)|answer\s+in\s+Chinese|in\s+Chinese\s*[:：]|response\s+table\s*[:：])"
    r"|(?:^|\s)(?:body|subject|summary\s+table|present)\s*[:：]"
    r")",
    re.I,
)


def normalize_for_overlap(text: str) -> str:
    """Normalize text for prompt/answer overlap matching (strip whitespace & light punctuation)."""
    return re.sub(r"[\s`*_#>\-\|\(\)\[\]{}「」『』“”\"'‘’：:；;，,。.！!？?、/\\]+", "", text or "").lower()


def extract_ngrams(norm_text: str, n: int = 4) -> set:
    if len(norm_text) < n:
        return set()
    return {norm_text[i : i + n] for i in range(len(norm_text) - n + 1)}


def is_quote_or_draft_overlap(
    seg_text: str,
    prompt_norm: str,
    prompt_ngrams4: set,
    ans_norm: str,
    ans_ngrams4: set,
) -> tuple:
    """
    Fix 1: Detect if a Chinese segment inside an English CoT is quoting the Chinese task prompt
    or drafting the Chinese final_answer rather than genuinely switching CoT thinking language.
    Returns (is_overlap: bool, reason: str|None).
    """
    stripped = seg_text.strip()
    norm_seg = normalize_for_overlap(stripped)
    cjk_len = len(CJK_CHAR_RE.findall(stripped))
    if not norm_seg or cjk_len == 0:
        return False, None

    # 1. Explicit short quote wrapped in quotation marks matching prompt or answer
    if QUOTE_WRAP_RE.match(stripped) and len(norm_seg) >= 4:
        if norm_seg in prompt_norm:
            return True, "quoted_prompt"
        if ans_norm and norm_seg in ans_norm:
            return True, "quoted_answer"

    # 2. Direct substring containment (>= 5 normalized chars)
    if len(norm_seg) >= 5:
        if norm_seg in prompt_norm:
            return True, "substring_prompt"
        if ans_norm and norm_seg in ans_norm:
            return True, "substring_answer"

    # 3. 4-gram overlap ratio against prompt or final_answer (handles light paraphrase in drafts)
    if len(norm_seg) >= 4:
        seg_ng4 = extract_ngrams(norm_seg, 4)
        if seg_ng4:
            if prompt_ngrams4:
                p_hits = len(seg_ng4 & prompt_ngrams4)
                p_cov = p_hits / len(seg_ng4)
                if p_cov >= 0.30 or p_hits >= 5:
                    return True, f"ngram4_prompt({p_cov:.2f})"
            if ans_ngrams4:
                a_hits = len(seg_ng4 & ans_ngrams4)
                a_cov = a_hits / len(seg_ng4)
                if a_cov >= 0.30 or a_hits >= 5:
                    return True, f"ngram4_answer({a_cov:.2f})"

    # 4. Explicit drafting intro, Markdown table row, or character-counting scratchpad
    if DRAFT_ENTRY_RE.search(stripped):
        return True, "draft_cue"
    if TABLE_ROW_RE.match(stripped):
        return True, "table_row"
    if CHAR_COUNT_DRAFT_RE.search(stripped):
        return True, "char_count_draft"

    return False, None


def build_task_maps(tasks_path: str):
    """Extract per-task code identifier whitelists and normalized prompt texts/ngrams."""
    whitelists = {}
    prompt_norms = {}
    prompt_ngrams = {}
    if not tasks_path or not os.path.exists(tasks_path):
        return whitelists, prompt_norms, prompt_ngrams
    with open(tasks_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    tasks = data if isinstance(data, list) else data.get("tasks", [])
    prose_keep = {
        "the", "and", "for", "not", "with", "this", "that", "from", "have", "are", "was",
        "were", "will", "would", "should", "could", "can", "may", "all", "any", "only",
        "when", "then", "else", "more", "most", "some", "each", "both", "into", "after",
        "before", "about", "because", "while", "where", "first", "second", "third", "check",
        "need", "must", "still", "already", "never", "always", "same", "other", "another",
        "here", "there", "they", "them", "their", "our", "your", "his", "her", "its",
        "but", "yet", "also", "just", "very", "too", "how", "why", "what", "which", "who",
    }
    for t in tasks:
        tid = t.get("id")
        prompt = t.get("prompt") or ""
        tokens = set()
        for blk in FENCED_CODE_RE.findall(prompt) + INLINE_CODE_RE.findall(prompt):
            for tok in IDENT_TOKEN_RE.findall(blk):
                low = tok.lower()
                if len(low) >= 2:
                    tokens.add(low)
                    for part in low.split("_"):
                        if len(part) >= 2:
                            tokens.add(part)
        # Also include standalone uppercase/technical tokens appearing anywhere in prompt
        for tok in CODE_IDENT_RE.findall(prompt):
            low = tok.lower()
            if len(low) >= 2:
                tokens.add(low)
        whitelists[tid] = tokens - prose_keep
        pn = normalize_for_overlap(prompt)
        prompt_norms[tid] = pn
        prompt_ngrams[tid] = extract_ngrams(pn, 4)
    return whitelists, prompt_norms, prompt_ngrams


def strip_code_and_identifiers(text: str) -> str:
    s = FENCED_CODE_RE.sub(" ", text)
    s = INLINE_CODE_RE.sub(" ", s)
    s = URL_OR_PATH_RE.sub(" ", s)
    s = FUNC_CALL_RE.sub(" ", s)
    s = UNIT_SLASH_RE.sub(" ", s)
    s = CODE_IDENT_RE.sub(" ", s)
    return s


def count_lang_units(text: str, strip_code: bool = True, extra_stopwords: set = None):
    cleaned = strip_code_and_identifiers(text) if strip_code else text
    zh_chars = len(CJK_CHAR_RE.findall(cleaned))
    raw_words = EN_WORD_RE.findall(cleaned)
    if strip_code:
        sw = TECH_STOPWORDS if not extra_stopwords else (TECH_STOPWORDS | extra_stopwords)
        en_words_list = [w for w in raw_words if w.lower() not in sw]
    else:
        en_words_list = raw_words
    en_words = len(en_words_list)
    en_alpha_chars = sum(len(w) for w in en_words_list)
    has_en_clause_marker = any(w.lower() in EN_CLAUSE_MARKERS for w in en_words_list)
    total_units = zh_chars + en_words
    total_chars = zh_chars + en_alpha_chars
    zh_unit_ratio = (zh_chars / total_units) if total_units > 0 else None
    en_unit_ratio = (en_words / total_units) if total_units > 0 else None
    zh_char_ratio = (zh_chars / total_chars) if total_chars > 0 else None
    en_char_ratio = (en_alpha_chars / total_chars) if total_chars > 0 else None
    return {
        "zh_chars": zh_chars,
        "en_words": en_words,
        "en_alpha_chars": en_alpha_chars,
        "has_en_clause_marker": has_en_clause_marker,
        "total_units": total_units,
        "total_lang_chars": total_chars,
        "zh_unit_ratio": round(zh_unit_ratio, 4) if zh_unit_ratio is not None else None,
        "en_unit_ratio": round(en_unit_ratio, 4) if en_unit_ratio is not None else None,
        "zh_char_ratio": round(zh_char_ratio, 4) if zh_char_ratio is not None else None,
        "en_char_ratio": round(en_char_ratio, 4) if en_char_ratio is not None else None,
    }


def classify_ratio(zh_ratio):
    if zh_ratio is None:
        return "none"
    if zh_ratio >= 0.70:
        return "zh"
    if zh_ratio <= 0.30:
        return "en"
    return "mixed"


def split_sentences_with_offsets(text: str):
    segs = []
    pos = 0
    for m in SENT_SPLIT_RE.finditer(text):
        seg_text = text[pos : m.start()]
        seg_start = pos
        pos = m.end()
        if seg_text.strip():
            segs.append((seg_start, seg_text.strip()))
    tail = text[pos:]
    if tail.strip():
        segs.append((pos, tail.strip()))
    return segs


def analyze_segments_and_drift(
    thinking: str,
    extra_stopwords: set = None,
    prompt_norm: str = "",
    prompt_ngrams: set = None,
    ans_norm: str = "",
    ans_ngrams: set = None,
):
    """
    Split thinking into natural-language segments and detect genuine EN<->ZH thinking drift.
    - Fix 1: Filters out Chinese segments overlapping task prompt or final_answer (quote/draft)
      when detecting en->zh drift.
    - Fix 2: Requires genuine English clause (>=4 non-whitelist words + >=1 English clause marker)
      when detecting zh->en drift so isolated technical terms/warnings never cause false positives.
    """
    empty_res = {
        "segment_count": 0,
        "zh_segments": 0,
        "en_segments": 0,
        "mixed_segments": 0,
        "zh_quote_or_draft_filtered": 0,
        "en_term_only_filtered": 0,
        "initial_cot_lang": "none",
        "zh_to_en_drift": False,
        "en_to_zh_drift": False,
        "any_drift": False,
        "first_drift_char_pos": None,
        "first_drift_ratio": None,
        "first_drift_excerpt": None,
    }
    if not thinking.strip():
        return empty_res

    segments = []
    zh_filtered = 0
    en_term_filtered = 0
    in_draft_zone = False
    consec_en_after_draft = 0
    last_draft_cue_char_pos = -1
    for seg_start, seg_text in split_sentences_with_offsets(thinking):
        # Track English-CoT drafting cues even on short transition lines
        if DRAFT_ENTRY_RE.search(seg_text):
            in_draft_zone = True
            consec_en_after_draft = 0
            last_draft_cue_char_pos = seg_start

        u = count_lang_units(seg_text, strip_code=True, extra_stopwords=extra_stopwords)
        if u["total_units"] < 3:
            continue
        raw_lang = classify_ratio(u["zh_char_ratio"])
        is_genuine_en_clause = (
            raw_lang == "en"
            and u["en_words"] >= 4
            and u["has_en_clause_marker"]
        )
        if raw_lang == "en" and not is_genuine_en_clause:
            en_term_filtered += 1

        if is_genuine_en_clause and not DRAFT_ENTRY_RE.search(seg_text):
            consec_en_after_draft += 1
            if consec_en_after_draft >= 2:
                in_draft_zone = False
        elif raw_lang == "zh":
            consec_en_after_draft = 0

        is_quote_draft = False
        overlap_reason = None
        if raw_lang == "zh":
            is_quote_draft, overlap_reason = is_quote_or_draft_overlap(
                seg_text, prompt_norm or "", prompt_ngrams or set(), ans_norm or "", ans_ngrams or set()
            )
            if not is_quote_draft and in_draft_zone:
                is_quote_draft = True
                overlap_reason = "draft_zone"
            if is_quote_draft:
                zh_filtered += 1

        segments.append({
            "start": seg_start,
            "text": seg_text,
            "lang": raw_lang,
            "is_genuine_en_clause": is_genuine_en_clause,
            "is_zh_quote_or_draft": is_quote_draft,
            "overlap_reason": overlap_reason,
            "zh_char_ratio": u["zh_char_ratio"],
        })

    if not segments:
        return empty_res

    zh_segs = sum(1 for s in segments if s["lang"] == "zh")
    en_segs = sum(1 for s in segments if s["lang"] == "en")
    mix_segs = sum(1 for s in segments if s["lang"] == "mixed")

    init_slice = segments[:3]
    init_zh = sum(1 for s in init_slice if s["lang"] == "zh" and not s["is_zh_quote_or_draft"])
    init_en = sum(1 for s in init_slice if s["is_genuine_en_clause"])
    if init_zh > init_en and init_zh >= 1:
        initial_lang = "zh"
    elif init_en > init_zh and init_en >= 1:
        initial_lang = "en"
    else:
        # Fallback to raw counts in init_slice
        raw_init_zh = sum(1 for s in init_slice if s["lang"] == "zh")
        raw_init_en = sum(1 for s in init_slice if s["lang"] == "en")
        if raw_init_zh > raw_init_en:
            initial_lang = "zh"
        elif raw_init_en > raw_init_zh:
            initial_lang = "en"
        else:
            initial_lang = init_slice[0]["lang"]

    def detect_switch(target_lang: str):
        consec = 0
        first_idx = None
        first_consec_idx = None
        target_count = 0
        eligible_total = 0
        for idx, s in enumerate(segments):
            if target_lang == "en":
                is_hit = s["is_genuine_en_clause"]
                eligible_total += 1
            else:
                # For en->zh drift, exclude prompt quotes & answer drafting segments (Fix 1)
                if s["is_zh_quote_or_draft"]:
                    continue
                eligible_total += 1
                is_hit = (s["lang"] == "zh")
            if is_hit:
                target_count += 1
                if first_idx is None:
                    first_idx = idx
                consec += 1
                if consec >= 2 and first_consec_idx is None:
                    first_consec_idx = idx - 1
            else:
                consec = 0
        denom = max(1, eligible_total)
        drifted = (first_consec_idx is not None) or (target_count >= 2 and (target_count / denom) >= 0.20)
        if not drifted:
            return False, None, None, None
        chosen_idx = first_consec_idx if first_consec_idx is not None else first_idx
        char_pos = segments[chosen_idx]["start"]

        # Stage-1 Audit Sec 4: For en->zh genuine thinking switch, require:
        # (a) occurs before the final drafting cue (if a drafting zone exists at the end), AND
        # (b) sustained Chinese share >= 50% among eligible non-draft segments from drift point onward.
        if target_lang == "zh":
            if last_draft_cue_char_pos >= 0 and char_pos >= last_draft_cue_char_pos:
                return False, None, None, None
            tail_eligible = [
                s for s in segments[chosen_idx:]
                if not s["is_zh_quote_or_draft"]
                and (last_draft_cue_char_pos < 0 or s["start"] < last_draft_cue_char_pos)
            ]
            if not tail_eligible:
                return False, None, None, None
            tail_zh = sum(1 for s in tail_eligible if s["lang"] == "zh")
            if (tail_zh / len(tail_eligible)) < 0.50:
                return False, None, None, None

        ratio = round(char_pos / max(1, len(thinking)), 4)
        ex_start = max(0, char_pos - 40)
        ex_end = min(len(thinking), char_pos + 120)
        excerpt = thinking[ex_start:ex_end].replace("\n", " ")
        return True, char_pos, ratio, excerpt

    zh_to_en = False
    en_to_zh = False
    drift_pos = None
    drift_ratio = None
    drift_excerpt = None

    if initial_lang == "zh":
        zh_to_en, drift_pos, drift_ratio, drift_excerpt = detect_switch("en")
    elif initial_lang == "en":
        en_to_zh, drift_pos, drift_ratio, drift_excerpt = detect_switch("zh")
    else:
        if en_segs >= 2 and zh_segs >= 2:
            zh_to_en, drift_pos, drift_ratio, drift_excerpt = detect_switch("en")

    return {
        "segment_count": len(segments),
        "zh_segments": zh_segs,
        "en_segments": en_segs,
        "mixed_segments": mix_segs,
        "zh_quote_or_draft_filtered": zh_filtered,
        "en_term_only_filtered": en_term_filtered,
        "initial_cot_lang": initial_lang,
        "zh_to_en_drift": zh_to_en,
        "en_to_zh_drift": en_to_zh,
        "any_drift": zh_to_en or en_to_zh,
        "first_drift_char_pos": drift_pos,
        "first_drift_ratio": drift_ratio,
        "first_drift_excerpt": drift_excerpt,
    }


def scan_patterns(text: str, patterns: list):
    matches = []
    for label, pat in patterns:
        for m in pat.finditer(text):
            s, e = m.start(), m.end()
            ctx_s = max(0, s - 25)
            ctx_e = min(len(text), e + 35)
            matches.append({
                "tag": label,
                "match": m.group(0).strip(),
                "pos": s,
                "context": text[ctx_s:ctx_e].replace("\n", " "),
            })
    matches.sort(key=lambda x: x["pos"])
    dedup = []
    last_end = -1
    for item in matches:
        end = item["pos"] + max(1, len(item["match"]))
        if item["pos"] >= last_end:
            dedup.append(item)
            last_end = end
    return dedup


def analyze_run(rec: dict, task_whitelists: dict, prompt_norms: dict, prompt_ngrams: dict) -> dict:
    thinking = rec.get("thinking") or ""
    answer = rec.get("final_answer") or ""
    tid = rec["task_id"]
    extra_sw = task_whitelists.get(tid, set())

    clean_lang = count_lang_units(thinking, strip_code=True, extra_stopwords=extra_sw)
    raw_lang = count_lang_units(thinking, strip_code=False)
    ans_lang = count_lang_units(answer, strip_code=True, extra_stopwords=extra_sw)

    dominant_cot_lang = classify_ratio(clean_lang["zh_char_ratio"])
    dominant_cot_lang_unit = classify_ratio(clean_lang["zh_unit_ratio"])

    ans_norm = normalize_for_overlap(answer)
    ans_ng = extract_ngrams(ans_norm, 4)
    drift = analyze_segments_and_drift(
        thinking,
        extra_stopwords=extra_sw,
        prompt_norm=prompt_norms.get(tid, ""),
        prompt_ngrams=prompt_ngrams.get(tid, set()),
        ans_norm=ans_norm,
        ans_ngrams=ans_ng,
    )

    has_rule = bool(rec.get("has_lang_rule"))
    zh_r = clean_lang["zh_char_ratio"] if clean_lang["zh_char_ratio"] is not None else 0.0
    if zh_r >= 0.80 and not drift["zh_to_en_drift"]:
        compliance = "full_zh"
    elif zh_r >= 0.50:
        compliance = "mostly_zh_with_drift" if drift["zh_to_en_drift"] else "mixed_zh_lean"
    elif zh_r >= 0.15:
        compliance = "mixed_en_lean"
    else:
        compliance = "pure_en"

    # Rule chatter at sentence granularity
    rule_hits = scan_patterns(thinking, RULE_CHATTER_PATTERNS)
    chatter_chars = 0
    if rule_hits and thinking:
        for _, seg_text in split_sentences_with_offsets(thinking):
            if any(p.search(seg_text) for _, p in RULE_CHATTER_PATTERNS):
                chatter_chars += len(seg_text)
    rule_chatter_char_ratio = round(chatter_chars / max(1, len(thinking)), 4)

    # Fix 3: Separate substantive self-correction from conversational filler ("But wait")
    thinking_no_code = FENCED_CODE_RE.sub(" ", thinking)
    thinking_no_code = INLINE_CODE_RE.sub(" ", thinking_no_code)
    substantive_hits = scan_patterns(thinking_no_code, SUBSTANTIVE_CORRECTION_PATTERNS)
    filler_hits = scan_patterns(thinking_no_code, FILLER_HESITATION_PATTERNS)
    verify_hits = scan_patterns(thinking_no_code, VERIFICATION_CHECK_PATTERNS)

    think_tok = rec.get("thinking_tokens")
    sub_per_1k = (
        round(len(substantive_hits) * 1000.0 / think_tok, 4)
        if isinstance(think_tok, (int, float)) and think_tok > 0
        else None
    )

    in_tot = rec.get("input_tokens_total") or 0
    cache_read = rec.get("cache_read_input_tokens") or 0
    cache_create = rec.get("cache_creation_input_tokens") or 0
    cache_hit_rate = round(cache_read / in_tot, 4) if in_tot > 0 else None

    return {
        "run_id": rec["run_id"],
        "model_key": rec.get("model_key") or rec.get("model"),
        "provider": rec.get("provider"),
        "model": rec.get("model"),
        "effort": rec.get("effort"),
        "task_id": tid,
        "track": rec.get("track"),
        "condition": rec["condition"],
        "prompt_lang": rec.get("prompt_lang"),
        "has_lang_rule": has_rule,
        "rule_position": rec.get("rule_position"),
        "uses_prime_turn": bool(rec.get("uses_prime_turn", False)),
        "rep": int(rec["rep"]),
        "ok": rec.get("ok", False),
        "stop_reason": rec.get("stop_reason"),
        "truncated": bool(rec.get("truncated", False)),
        "empty_answer": not bool(answer.strip()),
        "elapsed_s": rec.get("elapsed_s"),
        "input_tokens_total": in_tot,
        "cache_creation_input_tokens": cache_create,
        "cache_read_input_tokens": cache_read,
        "cache_hit_rate": cache_hit_rate,
        "thinking_tokens": think_tok,
        "output_tokens": rec.get("output_tokens"),
        "answer_tokens_est": rec.get("answer_tokens_est"),
        "thinking_chars": len(thinking),
        "answer_chars": len(answer),
        "cot_lang_clean": clean_lang,
        "cot_lang_raw": raw_lang,
        "answer_lang_clean": ans_lang,
        "dominant_cot_lang": dominant_cot_lang,
        "dominant_cot_lang_unit": dominant_cot_lang_unit,
        "cot_compliance_bucket": compliance,
        "drift": drift,
        "rule_chatter_count": len(rule_hits),
        "rule_chatter_chars": chatter_chars,
        "rule_chatter_char_ratio": rule_chatter_char_ratio,
        "rule_chatter_samples": rule_hits[:10],
        "substantive_correction_count": len(substantive_hits),
        "substantive_correction_per_1k_think_tok": sub_per_1k,
        "filler_hesitation_count": len(filler_hits),
        "verification_check_count": len(verify_hits),
        "substantive_correction_samples": substantive_hits[:10],
        "filler_hesitation_samples": filler_hits[:10],
        "verification_check_samples": verify_hits[:10],
    }


def mean_std(vals):
    clean = [v for v in vals if isinstance(v, (int, float)) and not math.isnan(v)]
    if not clean:
        return {"n": 0, "mean": None, "median": None, "std": None}
    return {
        "n": len(clean),
        "mean": round(statistics.mean(clean), 4),
        "median": round(statistics.median(clean), 4),
        "std": round(statistics.stdev(clean), 4) if len(clean) >= 2 else 0.0,
    }


def summarize_group(items: list) -> dict:
    n = len(items)
    trunc_n = sum(1 for x in items if x["truncated"])
    empty_n = sum(1 for x in items if x["empty_answer"])
    tot_in = sum(x["input_tokens_total"] or 0 for x in items)
    tot_cache_read = sum(x["cache_read_input_tokens"] or 0 for x in items)
    tot_cache_create = sum(x["cache_creation_input_tokens"] or 0 for x in items)
    tot_out = sum(x["output_tokens"] or 0 for x in items)
    tot_think = sum(x["thinking_tokens"] or 0 for x in items)
    return {
        "n": n,
        "truncated_count": trunc_n,
        "truncated_rate": round(trunc_n / max(1, n), 4),
        "empty_answer_count": empty_n,
        "empty_answer_rate": round(empty_n / max(1, n), 4),
        "zh_char_ratio_clean": mean_std([x["cot_lang_clean"]["zh_char_ratio"] for x in items]),
        "zh_unit_ratio_clean": mean_std([x["cot_lang_clean"]["zh_unit_ratio"] for x in items]),
        "dominant_lang_counts": {
            "zh": sum(1 for x in items if x["dominant_cot_lang"] == "zh"),
            "mixed": sum(1 for x in items if x["dominant_cot_lang"] == "mixed"),
            "en": sum(1 for x in items if x["dominant_cot_lang"] == "en"),
        },
        "dominant_lang_unit_counts": {
            "zh": sum(1 for x in items if x["dominant_cot_lang_unit"] == "zh"),
            "mixed": sum(1 for x in items if x["dominant_cot_lang_unit"] == "mixed"),
            "en": sum(1 for x in items if x["dominant_cot_lang_unit"] == "en"),
        },
        "initial_lang_counts": {
            "zh": sum(1 for x in items if x["drift"]["initial_cot_lang"] == "zh"),
            "mixed": sum(1 for x in items if x["drift"]["initial_cot_lang"] == "mixed"),
            "en": sum(1 for x in items if x["drift"]["initial_cot_lang"] == "en"),
            "none": sum(1 for x in items if x["drift"]["initial_cot_lang"] == "none"),
        },
        "compliance_counts": {
            "full_zh": sum(1 for x in items if x["cot_compliance_bucket"] == "full_zh"),
            "mostly_zh_with_drift": sum(1 for x in items if x["cot_compliance_bucket"] == "mostly_zh_with_drift"),
            "mixed_zh_lean": sum(1 for x in items if x["cot_compliance_bucket"] == "mixed_zh_lean"),
            "mixed_en_lean": sum(1 for x in items if x["cot_compliance_bucket"] == "mixed_en_lean"),
            "pure_en": sum(1 for x in items if x["cot_compliance_bucket"] == "pure_en"),
        },
        "zh_to_en_drift_rate": round(sum(1 for x in items if x["drift"]["zh_to_en_drift"]) / max(1, n), 4),
        "en_to_zh_drift_rate": round(sum(1 for x in items if x["drift"]["en_to_zh_drift"]) / max(1, n), 4),
        "zh_quote_or_draft_filtered_total": sum(x["drift"]["zh_quote_or_draft_filtered"] for x in items),
        "en_term_only_filtered_total": sum(x["drift"]["en_term_only_filtered"] for x in items),
        "rule_chatter_runs": sum(1 for x in items if x["rule_chatter_count"] > 0),
        "substantive_correction_count": mean_std([x["substantive_correction_count"] for x in items]),
        "substantive_correction_per_1k": mean_std([x["substantive_correction_per_1k_think_tok"] for x in items]),
        "filler_hesitation_count": mean_std([x["filler_hesitation_count"] for x in items]),
        "verification_check_count": mean_std([x["verification_check_count"] for x in items]),
        "thinking_tokens": mean_std([x["thinking_tokens"] for x in items]),
        "output_tokens": mean_std([x["output_tokens"] for x in items]),
        "elapsed_s": mean_std([x["elapsed_s"] for x in items]),
        "cache_accounting": {
            "input_tokens_total_sum": tot_in,
            "cache_creation_input_tokens_sum": tot_cache_create,
            "cache_read_input_tokens_sum": tot_cache_read,
            "cache_hit_rate_overall": round(tot_cache_read / tot_in, 4) if tot_in > 0 else None,
            "thinking_tokens_sum": tot_think,
            "output_tokens_sum": tot_out,
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Build Phase-2 double-blind eval pack & upgraded process metrics")
    parser.add_argument("--raw", default=DEFAULT_RAW_PATH)
    parser.add_argument("--tasks", default=DEFAULT_TASKS_PATH)
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    parser.add_argument("--seed", type=int, default=202612062)
    args = parser.parse_args()

    task_whitelists, prompt_norms, prompt_ngrams = build_task_maps(args.tasks)

    # H2 + Audit 3.2 fix: Keep FIRST terminal record (ok=True OR terminal=True timeout) per (model_key, task_id, condition, rep)
    completed = {}
    total_lines = 0
    api_failed_lines = 0
    with open(args.raw, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            total_lines += 1
            rec = json.loads(line)
            if rec.get("ok") or rec.get("terminal"):
                mkey = rec.get("model_key") or rec.get("model") or "unknown"
                key = (mkey, rec["task_id"], rec["condition"], int(rec["rep"]))
                if key not in completed:
                    completed[key] = rec
            else:
                api_failed_lines += 1

    records = [completed[k] for k in sorted(completed.keys())]
    if not records:
        raise RuntimeError(f"No valid ok records found in {args.raw}")

    # 1. FULL DOUBLE-BLIND shuffle: hides BOTH model AND condition
    rng = random.Random(args.seed)
    shuffled = list(records)
    rng.shuffle(shuffled)

    blinded_outputs = []
    blind_key = {}
    for idx, rec in enumerate(shuffled, 1):
        blind_id = f"B{idx:03d}"
        blinded_outputs.append({
            "blind_id": blind_id,
            "task_id": rec["task_id"],
            "final_answer": rec.get("final_answer") or "",
        })
        blind_key[blind_id] = {
            "run_id": rec["run_id"],
            "model_key": rec.get("model_key") or rec.get("model"),
            "provider": rec.get("provider"),
            "model": rec.get("model"),
            "effort": rec.get("effort"),
            "task_id": rec["task_id"],
            "track": rec.get("track"),
            "condition": rec["condition"],
            "prompt_lang": rec.get("prompt_lang"),
            "has_lang_rule": rec.get("has_lang_rule"),
            "rule_position": rec.get("rule_position"),
            "uses_prime_turn": bool(rec.get("uses_prime_turn", False)),
            "rep": int(rec["rep"]),
            "truncated": bool(rec.get("truncated", False)),
            "empty_answer": not bool((rec.get("final_answer") or "").strip()),
        }

    # Strict metadata leakage assertion
    allowed_keys = {"blind_id", "task_id", "final_answer"}
    for item in blinded_outputs:
        assert set(item.keys()) == allowed_keys, f"Unexpected keys in blinded item: {item.keys()}"

    # 1b. Independent-ID blinded_thinking.json (Audit Sec 4: decoupled random IDs T001..TNNN for blind True-Backtracking coding)
    rng_think = random.Random(args.seed ^ 0x5A5A5A5A)
    shuffled_think = list(records)
    rng_think.shuffle(shuffled_think)
    blinded_thinking = []
    blind_thinking_key = {}
    for idx, rec in enumerate(shuffled_think, 1):
        t_id = f"T{idx:03d}"
        blinded_thinking.append({
            "thinking_blind_id": t_id,
            "task_id": rec["task_id"],
            "thinking": rec.get("thinking") or "",
        })
        blind_thinking_key[t_id] = {
            "run_id": rec["run_id"],
            "model_key": rec.get("model_key") or rec.get("model"),
            "task_id": rec["task_id"],
            "condition": rec["condition"],
            "rep": int(rec["rep"]),
        }
    allowed_t_keys = {"thinking_blind_id", "task_id", "thinking"}
    for item in blinded_thinking:
        assert set(item.keys()) == allowed_t_keys, f"Unexpected keys in blinded_thinking item: {item.keys()}"

    # 2. Upgraded process metrics
    analyzed = [analyze_run(rec, task_whitelists, prompt_norms, prompt_ngrams) for rec in records]
    by_model = defaultdict(list)
    by_model_cond = defaultdict(list)
    by_model_task_cond = defaultdict(list)
    by_model_track_cond = defaultdict(list)
    for m in analyzed:
        mk = m["model_key"]
        by_model[mk].append(m)
        by_model_cond[f"{mk}__{m['condition']}"].append(m)
        by_model_task_cond[f"{mk}__{m['task_id']}__{m['condition']}"].append(m)
        by_model_track_cond[f"{mk}__{m['track']}__{m['condition']}"].append(m)

    metrics_payload = {
        "schema_version": 3,
        "methodology": {
            "double_blind": "blinded_outputs.json hides BOTH model (MiniMax-M4 vs DeepSeek) and condition; strictly {blind_id, task_id, final_answer}.",
            "h2_no_survivorship_bias": "Retains first ok=True run per (model_key, task_id, condition, rep) including max_tokens truncated/empty runs.",
            "fix1_en_to_zh_quote_draft_filter": "Excludes Chinese segments overlapping task prompt or final_answer (4-gram cov >= 0.30, >=5 4-gram hits, substring >= 5 norm chars, quotes, or explicit English drafting-zone blocks) from en->zh drift.",
            "fix2_zh_to_en_term_and_clause_guard": "Expanded CS/infra/audit/unit/error-class whitelist + requires >=4 non-whitelist EN words AND >=1 EN function/clause word for zh->en drift.",
            "fix3_substantive_vs_filler_correction": "Separates conversational fillers ('But wait', 'Wait,', '等等') from symmetric substantive CN/EN error-admission/refutation markers, with noun guards ('no wait', 'wait time').",
            "task_whitelist_sizes": {k: len(v) for k, v in sorted(task_whitelists.items())},
        },
        "total_raw_lines": total_lines,
        "api_failed_raw_lines": api_failed_lines,
        "valid_unique_runs": len(analyzed),
        "summary_by_model": {k: summarize_group(by_model[k]) for k in sorted(by_model.keys())},
        "summary_by_model_condition": {k: summarize_group(by_model_cond[k]) for k in sorted(by_model_cond.keys())},
        "summary_by_model_track_condition": {k: summarize_group(by_model_track_cond[k]) for k in sorted(by_model_track_cond.keys())},
        "summary_by_model_task_condition": {k: summarize_group(by_model_task_cond[k]) for k in sorted(by_model_task_cond.keys())},
        "runs": analyzed,
    }

    os.makedirs(args.out_dir, exist_ok=True)
    blind_path = os.path.join(args.out_dir, "blinded_outputs.json")
    key_path = os.path.join(args.out_dir, "blind_key.json")
    think_blind_path = os.path.join(args.out_dir, "blinded_thinking.json")
    think_key_path = os.path.join(args.out_dir, "blind_thinking_key.json")
    metrics_path = os.path.join(args.out_dir, "process_metrics.json")

    with open(blind_path, "w", encoding="utf-8") as f:
        json.dump(blinded_outputs, f, ensure_ascii=False, indent=2)
    with open(key_path, "w", encoding="utf-8") as f:
        json.dump(blind_key, f, ensure_ascii=False, indent=2)
    with open(think_blind_path, "w", encoding="utf-8") as f:
        json.dump(blinded_thinking, f, ensure_ascii=False, indent=2)
    with open(think_key_path, "w", encoding="utf-8") as f:
        json.dump(blind_thinking_key, f, ensure_ascii=False, indent=2)
    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump(metrics_payload, f, ensure_ascii=False, indent=2)

    print(
        json.dumps(
            {
                "valid_unique_runs": len(analyzed),
                "blinded_outputs": blind_path,
                "blind_key": key_path,
                "process_metrics": metrics_path,
                "summary_by_model_condition": {
                    k: {
                        "n": v["n"],
                        "truncated_rate": v["truncated_rate"],
                        "zh_char_ratio_mean": v["zh_char_ratio_clean"]["mean"],
                        "dominant_lang": v["dominant_lang_counts"],
                        "zh_to_en_drift_rate": v["zh_to_en_drift_rate"],
                        "en_to_zh_drift_rate": v["en_to_zh_drift_rate"],
                        "substantive_corr_mean": v["substantive_correction_count"]["mean"],
                        "filler_mean": v["filler_hesitation_count"]["mean"],
                        "cache_hit_rate": v["cache_accounting"]["cache_hit_rate_overall"],
                        "thinking_tokens_mean": v["thinking_tokens"]["mean"],
                    }
                    for k, v in metrics_payload["summary_by_model_condition"].items()
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
