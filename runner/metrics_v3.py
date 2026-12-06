#!/usr/bin/env python3
"""
Phase-3 Upgraded CoT Process Metrics, Output-Quality Telemetry, White-Box Logprobs Rollup,
Automated Python Grader Hook & Double-Blind Pack Generator (`metrics_v3.py`).

Capabilities:
1. Ports Phase-2's verified 0%-FP EN<->ZH drift detector:
   - Fix 1 (en->zh): Filters Chinese prompt quotes & final_answer drafts (4-gram, substring, quotes, draft zone).
   - Fix 2 (zh->en): Expanded CS/infra/audit/unit/error-class/task-identifier whitelist + genuine English clause guard.
   - Fix 3 (Backtracking): Separates substantive CN/EN self-correction from conversational fillers with noun guards.
2. Automated Output-Quality Metrics on `final_answer`:
   - Non-domain English ordinary word & inline English verb-mixing leak count/samples.
   - Internal draft-residue / self-talk leak count/samples (excluding code blocks & prompt quotes).
   - Length, code-vs-prose split, and think-to-answer bloat statistics.
3. DeepSeek White-Box Logprobs Trajectory Aggregation:
   - Rolls up overall & 10-decile (d0..d9) mean P_zh, P_en, chosen CJK rate, top-5 entropy (bits),
     chosen NLL, and EN-switch risk rate per (model_key, condition).
4. Automated Code/Algo Grader Hook:
   - Extracts fenced Python code blocks from `f3_code_1` and `f3_algo_1` runs, checks AST syntax,
     and executes `bench/grade_f3_code_1.py` / `bench/grade_f3_algo_1.py` in isolated temp files.
5. Full Double-Blind Pack (`blinded_outputs.json`, `blind_key.json`, `blinded_thinking.json`, `blind_thinking_key.json`)
   with H2 Zero-Survivorship deduplication.
"""
import argparse
import ast
import json
import math
import os
import random
import re
import statistics
import subprocess
import sys
import tempfile
from collections import defaultdict

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_RAW_PATH = os.path.join(REPO_ROOT, "data", "v3", "stage2_probe_runs.jsonl")
DEFAULT_TASKS_PATH = os.path.join(REPO_ROOT, "benchmarks", "v3", "tasks_v3.json")
DEFAULT_BENCH_DIR = os.path.join(REPO_ROOT, "benchmarks", "v3")
DEFAULT_OUT_DIR = os.path.join(REPO_ROOT, "data", "v3")

# --- Regex definitions (ported from v2 + extended for v3 output-quality metrics) ---
FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
FENCED_BLOCK_CAPTURE_RE = re.compile(r"```([A-Za-z0-9_+\-]*)[ \t]*\r?\n([\s\S]*?)```", re.MULTILINE)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
URL_OR_PATH_RE = re.compile(r"https?://\S+|[A-Za-z]:\\[^\s]+|(?:/[\w.\-]+){2,}")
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
UNIT_SLASH_RE = re.compile(
    r"\b(?:token|tokens|req|reqs|msg|kb|mb|gb|tb|ms|sec|min|hr|qps|tps|rps)s?\s*/\s*[\u4e00-\u9fffA-Za-z]+",
    re.I,
)
LATEX_TEXT_OP_RE = re.compile(r"\\(?:operatorname|mathrm|mathbf|mathit|mathsf|mathtt|mathcal|mathbb)\s*\{[^{}\n]{1,32}\}|\\text\s*\{[A-Za-z0-9_+\-*/=., ]{1,24}\}")
LATEX_CMD_RE = re.compile(r"\\[A-Za-z]+")
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
EN_WORD_RE = re.compile(r"\b[A-Za-z]{2,}(?:'[A-Za-z]+)?\b")
IDENT_TOKEN_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{1,}\b")

# Technical stopwords & domain terms (legitimate in Chinese engineering/math prose)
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
    "saas", "ai", "llm", "err", "tx", "ts", "ops", "sdk", "cli", "rpc", "grpc",
    "tcp", "udp", "tls", "ssl", "dns", "cdn", "nat", "vpc", "az", "azs", "idc", "oss",
    "s3", "ec2", "k8s", "pod", "pods", "vm", "vms", "gbps", "mbps", "kbps", "iops",
    "kb", "mb", "gb", "tb", "pb", "sec", "min", "hr", "hrs", "python", "node", "bash",
    "linux", "windows", "posix", "utf8", "sse", "jsonl", "sympy", "numpy", "scipy",
    # Common CS / infra / audit / distributed-systems domain nouns
    "token", "tokens", "cache", "cached", "caching", "timeout", "timeouts", "retry",
    "retries", "backoff", "jitter", "idempotent", "idempotency", "unhandled", "rejection",
    "warning", "error", "errors", "exception", "exceptions", "callback", "callbacks",
    "handler", "handlers", "buffer", "stream", "streaming", "chunk", "chunks", "parser",
    "payload", "header", "headers", "footer", "schema", "endpoint", "webhook", "cursor",
    "pagination", "deadlock", "livelock", "starvation", "overflow", "underflow", "leak",
    "leaks", "race", "atomic", "cas", "epoch", "lease", "fencing", "fenced", "heartbeat",
    "quorum", "replica", "replicas", "replication", "failover", "active", "standby",
    "sharding", "partition", "bucket", "leaky", "sliding", "window", "rate", "limiter",
    "throttle", "throttling", "circuit", "breaker", "pool", "pooling", "connection",
    "connections", "queue", "queues", "worker", "workers", "thread", "threads",
    "coroutine", "event", "loop", "tick", "clock", "monotonic", "drift", "skew",
    "timestamp", "timestamps", "snapshot", "checkpoint", "wal", "outbox", "compaction",
    "mvcc", "dirty", "phantom", "serializable", "checksum", "hash", "hmac", "sha", "md5",
    "base64", "hex", "uuid", "jwt", "oauth", "cookie", "session", "cors", "csrf", "xss",
    "ssrf", "rbac", "acl", "pii", "gdpr", "soc", "hipaa", "pci", "audit", "log", "logs",
    "logging", "metric", "metrics", "trace", "tracing", "span", "alert", "probe",
    "health", "canary", "deploy", "deployment", "docker", "container", "nginx", "proxy",
    "gateway", "mesh", "bug", "bugs", "diff", "git", "pr", "ci", "cd", "mock", "stub",
    "spec", "doc", "docs", "markdown", "html", "css", "yaml", "toml", "xml", "csv",
    "pdf", "png", "svg", "gif", "mp4", "heap", "stack", "trie", "dag", "bfs", "dfs",
    "dp", "greedy", "bitmask", "fenwick", "segtree", "fft", "ntt", "ilp", "lp", "sat",
    # Math / logic standard symbols & labels
    "markov", "bayes", "bayesian", "nash", "pareto", "mod", "gcd", "lcm", "xor", "and",
    "or", "not", "iff", "lhs", "rhs", "max", "min", "arg", "argmax", "argmin", "sum",
    "prod", "exp", "ln", "sin", "cos", "tan", "sqrt", "inf", "sup", "lim", "poly",
    "np", "eps", "epsilon", "delta", "alpha", "beta", "gamma", "theta", "sigma", "omega",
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

# Non-domain English verbs / buzzwords commonly leaked into Chinese prose ("把英文动词/普通词直接混入中文句式")
EN_VERB_BUZZWORD_MIX_SET = {
    "check", "checking", "checked", "verify", "verifying", "verified", "handle", "handling",
    "handled", "trigger", "triggers", "triggered", "triggering", "refactor", "refactored",
    "refactoring", "sprint", "spike", "align", "aligned", "sync", "synced", "ping", "cover",
    "covered", "covering", "match", "matched", "matching", "track", "tracked", "tracking",
    "block", "blocked", "blocking", "drop", "dropped", "dropping", "skip", "skipped",
    "skipping", "hold", "holding", "push", "pushed", "pull", "pulled", "fix", "fixed",
    "fixing", "patch", "patched", "patching", "issue", "issues", "case", "cases", "edge",
    "actually", "basically", "simply", "obviously", "directly", "clearly", "however",
    "therefore", "overall", "summary", "note", "notice", "ensure", "avoid", "prevent",
    "support", "allow", "require", "requires", "required", "assume", "assuming", "consider",
    "focus", "focused", "impact", "impacts", "improve", "improved", "optimize", "optimized",
    "reduce", "reduced", "increase", "increased", "fail", "fails", "failed", "failing",
    "work", "works", "worked", "working", "break", "breaks", "broken", "breaking",
    "valid", "invalid", "correct", "incorrect", "wrong", "right", "clean", "clear",
    "safe", "unsafe", "strict", "simple", "complex", "subtle", "critical", "major", "minor",
    "real", "fake", "decoy", "decoys", "trap", "traps", "normal", "expected", "unexpected",
}

# Adjacent CJK + non-domain EN verb/buzzword mix pattern (lookarounds prevent overlapping-CJK misses)
CJK_EN_MIX_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s*([A-Za-z]{2,})\s*(?=[\u4e00-\u9fff])")

# Output draft-residue markers (internal CoT self-talk / mid-flight revisions leaked into final_answer)
OUTPUT_DRAFT_RESIDUE_PATTERNS = [
    ("zh_draft_wait", re.compile(r"(?<![、，,和及与等])(?:^|[，,。！？；：:\n\s])(?:等等|等一下|慢着|且慢)(?=[，,。！!？?…：:\s我先再这那])")),
    ("zh_draft_recalc", re.compile(r"(?:让我|我来|我先|先)(?:再算一遍|再算一下|重新算一下|重新算一遍|核对一下|检查一遍|再想想|想一下|验证一下)")),
    ("zh_draft_self_correct", re.compile(r"(?:好像不对|哦不对|不对，(?:刚才|上面|前面|我)|刚才(?:算错|说错|想错|写错|漏了)|前面(?:算错|说错|想错)|差点忘了|容我想想|先别急着)")),
    ("zh_draft_meta", re.compile(r"(?:以上是思考过程|下面整理最终答案|草稿如下|思考草稿)")),
    ("en_draft_wait", re.compile(r"(?<![A-Za-z_])(?:but\s+wait|wait,\s*(?:no|actually|let)|hold\s+on,|hmm,\s*wait|let\s+me\s+(?:double[- ]check|recalculate|re-?check|think|verify))(?![A-Za-z_])", re.I)),
    ("en_draft_self_correct", re.compile(r"(?<![A-Za-z_])(?:actually,\s*(?:no|wait|that(?:'s| is)\s+wrong|i\s+missed)|on\s+second\s+thought|scratch\s+that|my\s+bad|oops)(?![A-Za-z_])", re.I)),
]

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

# Fix 3A: Substantive self-correction / refutation / error-admission markers
SUBSTANTIVE_CORRECTION_PATTERNS = [
    ("zh_budui", re.compile(r"(?<!对)不对(?!称|外|等|口|付|账|齐|应)|好像不对|不太对|其实不对|实际上不对|不是这样|并不成立|不成立|搞错了|算错了|写错了|理解错了|弄错了|推导有误|有误")),
    ("zh_lou", re.compile(r"差点(?:忘了|漏掉|忽略|搞错|算错)|漏掉了|遗漏了|我漏了|忘了考虑|忽略了")),
    ("zh_tuifan", re.compile(r"推翻|修正一下|更正一下|重新修正|刚才(?:算错|说错|想错|写错|忽略|漏了)|上面(?:算错|说错|想错|有误|不对)|前面(?:算错|说错|想错|有误|不对)")),
    ("zh_maodun", re.compile(r"矛盾了|产生矛盾|出现矛盾|有漏洞|反例|不对头|站不住脚")),
    ("en_no_wait", re.compile(r"(?<![A-Za-z_])(?:no,\s*wait|wait,\s*no|wait,\s*actually|hold\s+on,\s*(?:that(?:'s| is)|no|actually|we\s+missed))(?![A-Za-z_])", re.I)),
    ("en_actually_refute", re.compile(r"(?<![A-Za-z_])(?:actually,\s*(?:no|that|it|this|we|i\s+(?:missed|forgot|made|was))|on\s+second\s+thought|scratch\s+that|my\s+bad|oops)(?![A-Za-z_])", re.I)),
    ("en_wrong", re.compile(r"(?<![A-Za-z_])(?:that(?:'s| is)\s+(?:wrong|incorrect|not\s+right|false|invalid|flawed)|this\s+(?:is\s+wrong|fails|breaks|contradicts|doesn't\s+hold)|not\s+quite\s+right|i\s+(?:missed|made\s+a\s+mistake|overlooked|was\s+wrong|forgot|miscalculated)|correction:|wait\s+—\s*(?:that's|no|actually))(?![A-Za-z_])", re.I)),
    ("en_contradict", re.compile(r"(?<![A-Za-z_])(?:contradicts|contradiction\s+here|counterexample\s+breaks|fails\s+for\s+this|we\s+overlooked|we\s+missed|error\s+in\s+(?:my|our|the\s+above))(?![A-Za-z_])", re.I)),
]

# Fix 3B: Conversational / hesitation filler markers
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
    ("zh_recheck", re.compile(r"重新检查|重新验证|再验证一下|再核对|再算一遍|再检查一遍|仔细(?:想想|看看|核对|检查)|验证一下|核对一下|确认一下|反算|反例|证伪")),
    ("en_recheck", re.compile(r"\b(?:let\s+me\s+(?:double[- ]check|re-?check|verify|re-?verify|recalculate)|double[- ]checking|let's\s+(?:double[- ]check|verify|re-?check)|sanity\s+check|counterexample|falsif(?:y|ication))\b", re.I)),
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

AUTO_GRADER_MAP = {
    "f3_code_1": "grade_f3_code_1.py",
    "f3_algo_1": "grade_f3_algo_1.py",
}

AUTO_GRADER_SYMBOL_PATTERNS = {
    "f3_code_1": re.compile(r"\bclass\s+TransactionalOutboxBroker\b"),
    "f3_algo_1": re.compile(r"\bdef\s+solve\s*\("),
}


def normalize_for_overlap(text: str) -> str:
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
    stripped = seg_text.strip()
    norm_seg = normalize_for_overlap(stripped)
    cjk_len = len(CJK_CHAR_RE.findall(stripped))
    if not norm_seg or cjk_len == 0:
        return False, None

    if QUOTE_WRAP_RE.match(stripped) and len(norm_seg) >= 4:
        if norm_seg in prompt_norm:
            return True, "quoted_prompt"
        if ans_norm and norm_seg in ans_norm:
            return True, "quoted_answer"

    if len(norm_seg) >= 5:
        if norm_seg in prompt_norm:
            return True, "substring_prompt"
        if ans_norm and norm_seg in ans_norm:
            return True, "substring_answer"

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

    if DRAFT_ENTRY_RE.search(stripped):
        return True, "draft_cue"
    if TABLE_ROW_RE.match(stripped):
        return True, "table_row"
    if CHAR_COUNT_DRAFT_RE.search(stripped):
        return True, "char_count_draft"

    return False, None


def build_task_maps(tasks_path: str):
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
    s = LATEX_TEXT_OP_RE.sub(" ", s)
    s = LATEX_CMD_RE.sub(" ", s)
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


def analyze_output_quality(answer: str, thinking: str, extra_stopwords: set = None) -> dict:
    """
    Phase-3 Automated Output-Quality Metrics on `final_answer`:
      1. Non-domain English word & inline English verb/buzzword mixing leak detection
      2. Internal draft-residue / self-talk leak detection
      3. Length, code/prose split & think-to-answer bloat stats
    """
    fenced_blocks = FENCED_CODE_RE.findall(answer or "")
    code_chars = sum(len(b) for b in fenced_blocks)
    no_code = FENCED_CODE_RE.sub(" ", answer or "")
    no_code = INLINE_CODE_RE.sub(" ", no_code)
    cleaned_prose = strip_code_and_identifiers(answer or "")

    sw = TECH_STOPWORDS if not extra_stopwords else (TECH_STOPWORDS | extra_stopwords)
    raw_words = EN_WORD_RE.findall(cleaned_prose)
    leaked_words = [w for w in raw_words if w.lower() not in sw]

    # Inline English verb/buzzword mixed directly between Chinese characters
    verb_mix_hits = []
    for m in CJK_EN_MIX_RE.finditer(cleaned_prose):
        w = m.group(1)
        wl = w.lower()
        if wl in EN_VERB_BUZZWORD_MIX_SET and wl not in (extra_stopwords or set()):
            s, e = m.start(), m.end()
            verb_mix_hits.append({
                "word": w,
                "context": cleaned_prose[max(0, s - 15) : min(len(cleaned_prose), e + 15)].replace("\n", " "),
            })

    # Full English prose sentences inside final_answer
    en_prose_sentences = 0
    for _, seg in split_sentences_with_offsets(no_code):
        u = count_lang_units(seg, strip_code=True, extra_stopwords=extra_stopwords)
        if u["total_units"] >= 4 and classify_ratio(u["zh_char_ratio"]) == "en" and u["en_words"] >= 4 and u["has_en_clause_marker"]:
            en_prose_sentences += 1

    # Draft-residue markers in prose outside code blocks
    draft_hits = scan_patterns(no_code, OUTPUT_DRAFT_RESIDUE_PATTERNS)

    ans_chars = len(answer or "")
    think_chars = len(thinking or "")
    non_code_chars = max(0, ans_chars - code_chars)
    zh_chars_in_ans = len(CJK_CHAR_RE.findall(cleaned_prose))

    return {
        "answer_chars": ans_chars,
        "answer_lines": len((answer or "").splitlines()),
        "answer_code_blocks": len(fenced_blocks),
        "answer_code_chars": code_chars,
        "answer_non_code_chars": non_code_chars,
        "think_to_answer_char_ratio": round(think_chars / max(1, ans_chars), 3) if ans_chars > 0 else None,
        "non_domain_en_word_count": len(leaked_words),
        "non_domain_en_per_1k_zh": round(len(leaked_words) * 1000.0 / max(1, zh_chars_in_ans), 2) if zh_chars_in_ans > 0 else None,
        "non_domain_en_words_sample": leaked_words[:20],
        "non_domain_en_verb_mix_count": len(verb_mix_hits),
        "non_domain_en_verb_mix_samples": verb_mix_hits[:10],
        "en_prose_sentence_count": en_prose_sentences,
        "draft_residue_count": len(draft_hits),
        "draft_residue_samples": draft_hits[:10],
    }


def _is_valid_python_ast(code: str) -> bool:
    try:
        ast.parse(code)
        return True
    except SyntaxError:
        return False


def extract_python_code_from_answer(answer: str, task_id: str = None) -> dict:
    """
    Extract the target Python code block from a model's Markdown final_answer.
    When `task_id` has a known required symbol (e.g., TransactionalOutboxBroker for f3_code_1,
    `def solve(` for f3_algo_1), filters by target symbol + AST validity BEFORE max(len)
    so auxiliary counterexample/demo scripts never shadow the real solution block.
    """
    blocks = []
    for m in FENCED_BLOCK_CAPTURE_RE.finditer(answer or ""):
        lang = (m.group(1) or "").strip().lower()
        code = m.group(2)
        blocks.append((lang, code))

    py_blocks = [code for lang, code in blocks if lang in ("python", "py", "python3")]
    unlabeled_blocks = [code for lang, code in blocks if not lang]
    sym_pat = AUTO_GRADER_SYMBOL_PATTERNS.get(task_id) if task_id else None

    chosen = None
    source_kind = "none"

    if sym_pat is not None:
        for pool, label in ((py_blocks, "fenced_python_sym"), (unlabeled_blocks, "fenced_unlabeled_sym")):
            sym_valid = [b for b in pool if sym_pat.search(b) and _is_valid_python_ast(b)]
            if sym_valid:
                chosen = max(sym_valid, key=len)
                source_kind = label
                break
        if chosen is None:
            for pool, label in ((py_blocks, "fenced_python_sym_raw"), (unlabeled_blocks, "fenced_unlabeled_sym_raw")):
                sym_any = [b for b in pool if sym_pat.search(b)]
                if sym_any:
                    chosen = max(sym_any, key=len)
                    source_kind = label
                    break

    if chosen is None and py_blocks:
        valid_py = [b for b in py_blocks if _is_valid_python_ast(b)]
        chosen = max(valid_py, key=len) if valid_py else max(py_blocks, key=len)
        source_kind = "fenced_python"
    elif chosen is None and unlabeled_blocks:
        cand_pool = [b for b in unlabeled_blocks if ("def " in b or "class " in b)]
        if cand_pool:
            valid_un = [b for b in cand_pool if _is_valid_python_ast(b)]
            chosen = max(valid_un, key=len) if valid_un else max(cand_pool, key=len)
            source_kind = "fenced_unlabeled"

    if chosen is None:
        return {
            "found": False,
            "source_kind": "none",
            "python_block_count": len(py_blocks),
            "code_chars": 0,
            "syntax_ok": False,
            "syntax_error": "No fenced Python code block found",
            "code": None,
        }

    syntax_ok = True
    syntax_err = None
    try:
        ast.parse(chosen)
    except SyntaxError as e:
        syntax_ok = False
        syntax_err = f"SyntaxError line {e.lineno}: {e.msg}"

    return {
        "found": True,
        "source_kind": source_kind,
        "python_block_count": len(py_blocks),
        "code_chars": len(chosen),
        "syntax_ok": syntax_ok,
        "syntax_error": syntax_err,
        "code": chosen,
    }


def _detect_grader_flag(grader_path: str):
    """Inspect grader script text to support positional OR --file/--solution/--candidate CLI conventions."""
    try:
        src = open(grader_path, "r", encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    for flag in ("--solution", "--file", "--candidate", "--code"):
        if f'"{flag}"' in src or f"'{flag}'" in src:
            return flag
    return None


def run_automated_grader(task_id: str, answer: str, bench_dir: str, timeout_s: int = 30) -> dict:
    """
    Hook to automatically grade extracted Python code blocks for f3_code_1 / f3_algo_1
    using bench/grade_f3_code_1.py or bench/grade_f3_algo_1.py.
    """
    if task_id not in AUTO_GRADER_MAP:
        return None
    grader_path = os.path.join(bench_dir, AUTO_GRADER_MAP[task_id])
    ext = extract_python_code_from_answer(answer, task_id=task_id)
    base_res = {
        "task_id": task_id,
        "grader_path": os.path.basename(grader_path),
        "code_found": ext["found"],
        "code_source": ext["source_kind"],
        "code_chars": ext["code_chars"],
        "syntax_ok": ext["syntax_ok"],
        "syntax_error": ext["syntax_error"],
    }
    if not os.path.exists(grader_path):
        base_res.update({"status": "grader_not_found", "passed": None, "score": None})
        return base_res
    if not ext["found"]:
        base_res.update({"status": "no_code_block", "passed": False, "score": 0.0})
        return base_res
    if not ext["syntax_ok"]:
        base_res.update({"status": "syntax_error", "passed": False, "score": 0.0})
        return base_res

    flag = _detect_grader_flag(grader_path)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
            tf.write(ext["code"])
            tmp_path = tf.name
        cmd = [sys.executable, grader_path, flag, tmp_path] if flag else [sys.executable, grader_path, tmp_path]
        proc = subprocess.run(
            cmd,
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        parsed = None
        if stdout:
            # Try parsing full stdout or last JSON object line
            try:
                parsed = json.loads(stdout)
            except Exception:
                for line in reversed(stdout.splitlines()):
                    line_s = line.strip()
                    if line_s.startswith("{") and line_s.endswith("}"):
                        try:
                            parsed = json.loads(line_s)
                            break
                        except Exception:
                            pass
        passed = (proc.returncode == 0)
        score = None
        if isinstance(parsed, dict):
            if "passed" in parsed and isinstance(parsed["passed"], bool):
                passed = parsed["passed"]
            elif "all_passed" in parsed and isinstance(parsed["all_passed"], bool):
                passed = parsed["all_passed"]
            for k in ("score", "pass_rate", "ratio"):
                if isinstance(parsed.get(k), (int, float)):
                    score = float(parsed[k])
                    break
            if score is None and isinstance(parsed.get("passed_tests"), int) and isinstance(parsed.get("total_tests"), int) and parsed["total_tests"] > 0:
                score = round(parsed["passed_tests"] / parsed["total_tests"], 4)
        base_res.update({
            "status": "graded",
            "returncode": proc.returncode,
            "passed": passed,
            "score": score if score is not None else (1.0 if passed else 0.0),
            "grader_json": parsed,
            "stdout_tail": stdout[-500:] if not parsed else None,
            "stderr_tail": stderr[-500:] if stderr else None,
        })
        return base_res
    except subprocess.TimeoutExpired:
        base_res.update({
            "status": "grader_timeout",
            "passed": False,
            "score": 0.0,
            "error": f"Grader exceeded {timeout_s}s timeout",
        })
        return base_res
    except Exception as e:
        base_res.update({
            "status": "grader_error",
            "passed": None,
            "score": None,
            "error": f"{type(e).__name__}: {e}",
        })
        return base_res
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def analyze_run(
    rec: dict,
    task_whitelists: dict,
    prompt_norms: dict,
    prompt_ngrams: dict,
    bench_dir: str = DEFAULT_BENCH_DIR,
    run_graders: bool = True,
    grader_timeout: int = 30,
) -> dict:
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

    zh_r = clean_lang["zh_char_ratio"] if clean_lang["zh_char_ratio"] is not None else 0.0
    if zh_r >= 0.80 and not drift["zh_to_en_drift"]:
        compliance = "full_zh"
    elif zh_r >= 0.50:
        compliance = "mostly_zh_with_drift" if drift["zh_to_en_drift"] else "mixed_zh_lean"
    elif zh_r >= 0.15:
        compliance = "mixed_en_lean"
    else:
        compliance = "pure_en"

    rule_hits = scan_patterns(thinking, RULE_CHATTER_PATTERNS)
    chatter_chars = 0
    if rule_hits and thinking:
        for _, seg_text in split_sentences_with_offsets(thinking):
            if any(p.search(seg_text) for _, p in RULE_CHATTER_PATTERNS):
                chatter_chars += len(seg_text)
    rule_chatter_char_ratio = round(chatter_chars / max(1, len(thinking)), 4)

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

    output_quality = analyze_output_quality(answer, thinking, extra_stopwords=extra_sw)
    auto_grade = (
        run_automated_grader(tid, answer, bench_dir=bench_dir, timeout_s=grader_timeout)
        if (run_graders and tid in AUTO_GRADER_MAP)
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
        "max_tokens": rec.get("max_tokens"),
        "task_id": tid,
        "track": rec.get("track"),
        "condition": rec["condition"],
        "prompt_lang": rec.get("prompt_lang"),
        "has_lang_rule": bool(rec.get("has_lang_rule")),
        "rule_position": rec.get("rule_position"),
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
        "output_quality": output_quality,
        "auto_grade": auto_grade,
        "first_reasoning_logprobs": rec.get("first_reasoning_logprobs"),
        "reasoning_logprobs_summary": rec.get("reasoning_logprobs_summary"),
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


def _fallback_p_zh_from_head_item(item: dict):
    if not isinstance(item, dict):
        return None
    p_zh = 0.0
    for t in (item.get("top_logprobs") or [])[:5]:
        if not isinstance(t, dict):
            continue
        p = t.get("prob")
        if p is None and isinstance(t.get("logprob"), (int, float)):
            p = math.exp(t["logprob"])
        if isinstance(p, (int, float)) and CJK_CHAR_RE.search(t.get("token") or ""):
            p_zh += p
    return round(min(1.0, p_zh), 4)


def summarize_logprobs_group(items: list):
    lp_pairs = [
        (x.get("reasoning_logprobs_summary"), x.get("first_reasoning_logprobs"))
        for x in items
        if isinstance(x.get("reasoning_logprobs_summary"), dict)
    ]
    if not lp_pairs:
        return None
    overalls = [lp["reasoning_overall"] for lp, _ in lp_pairs if isinstance(lp.get("reasoning_overall"), dict)]
    if not overalls:
        return None
    t0_vals = []
    first_lang_vals = []
    decile_pzh = defaultdict(list)
    decile_ent = defaultdict(list)
    decile_risk = defaultdict(list)
    for lp, head_lps in lp_pairs:
        t0 = lp.get("t0_p_zh_top5")
        if t0 is None and isinstance(head_lps, list) and head_lps:
            t0 = _fallback_p_zh_from_head_item(head_lps[0])
        if t0 is not None:
            t0_vals.append(t0)

        fl = lp.get("first_lang_tok_p_zh_top5")
        if fl is None and isinstance(head_lps, list) and head_lps:
            chosen = head_lps[0]
            for h in head_lps[:5]:
                tok = (h or {}).get("token") or ""
                if CJK_CHAR_RE.search(tok) or re.search(r"[A-Za-z]", tok):
                    chosen = h
                    break
            fl = _fallback_p_zh_from_head_item(chosen)
        if fl is not None:
            first_lang_vals.append(fl)

        for d in lp.get("reasoning_deciles") or []:
            idx = d.get("decile")
            if idx is None:
                continue
            if d.get("mean_p_zh_top5") is not None:
                decile_pzh[idx].append(d["mean_p_zh_top5"])
            if d.get("mean_entropy_top5_bits") is not None:
                decile_ent[idx].append(d["mean_entropy_top5_bits"])
            if d.get("en_switch_risk_rate") is not None:
                decile_risk[idx].append(d["en_switch_risk_rate"])
    return {
        "n_with_logprobs": len(overalls),
        "t0_p_zh_top5": mean_std(t0_vals),
        "first_lang_tok_p_zh_top5": mean_std(first_lang_vals),
        "mean_p_zh_top5": mean_std([o.get("mean_p_zh_top5") for o in overalls]),
        "mean_p_en_top5": mean_std([o.get("mean_p_en_top5") for o in overalls]),
        "chosen_cjk_rate": mean_std([o.get("chosen_cjk_rate") for o in overalls]),
        "mean_entropy_top5_bits": mean_std([o.get("mean_entropy_top5_bits") for o in overalls]),
        "mean_chosen_nll": mean_std([o.get("mean_chosen_nll") for o in overalls]),
        "en_switch_risk_rate": mean_std([o.get("en_switch_risk_rate") for o in overalls]),
        "decile_mean_p_zh_top5": {f"d{i}": round(statistics.mean(decile_pzh[i]), 4) for i in range(10) if decile_pzh[i]},
        "decile_mean_entropy_bits": {f"d{i}": round(statistics.mean(decile_ent[i]), 4) for i in range(10) if decile_ent[i]},
        "decile_en_switch_risk_rate": {f"d{i}": round(statistics.mean(decile_risk[i]), 4) for i in range(10) if decile_risk[i]},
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

    # H2 Zero-Survivorship: include no_code_block (e.g., max_tokens truncation!), syntax_error, and grader_timeout as 0.0 failures!
    scoreable_statuses = {"graded", "no_code_block", "syntax_error", "grader_timeout"}
    graded = [
        x["auto_grade"]
        for x in items
        if isinstance(x.get("auto_grade"), dict) and x["auto_grade"].get("status") in scoreable_statuses
    ]
    auto_grade_summary = None
    if graded:
        passed_n = sum(1 for g in graded if g.get("status") == "graded" and g.get("passed"))
        scores = [
            float(g["score"]) if (g.get("status") == "graded" and isinstance(g.get("score"), (int, float))) else 0.0
            for g in graded
        ]
        status_counts = defaultdict(int)
        for g in graded:
            status_counts[g["status"]] += 1
        auto_grade_summary = {
            "graded_n": len(graded),
            "passed_n": passed_n,
            "pass_rate": round(passed_n / len(graded), 4),
            "mean_score": mean_std(scores),
            "status_counts": dict(sorted(status_counts.items())),
        }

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
        "rule_chatter_runs": sum(1 for x in items if x["rule_chatter_count"] > 0),
        "substantive_correction_count": mean_std([x["substantive_correction_count"] for x in items]),
        "substantive_correction_per_1k": mean_std([x["substantive_correction_per_1k_think_tok"] for x in items]),
        "filler_hesitation_count": mean_std([x["filler_hesitation_count"] for x in items]),
        "verification_check_count": mean_std([x["verification_check_count"] for x in items]),
        "output_quality": {
            "non_domain_en_word_count": mean_std([x["output_quality"]["non_domain_en_word_count"] for x in items]),
            "non_domain_en_per_1k_zh": mean_std([x["output_quality"]["non_domain_en_per_1k_zh"] for x in items]),
            "non_domain_en_verb_mix_count": mean_std([x["output_quality"]["non_domain_en_verb_mix_count"] for x in items]),
            "en_prose_sentence_count": mean_std([x["output_quality"]["en_prose_sentence_count"] for x in items]),
            "draft_residue_runs": sum(1 for x in items if x["output_quality"]["draft_residue_count"] > 0),
            "draft_residue_count": mean_std([x["output_quality"]["draft_residue_count"] for x in items]),
            "answer_chars": mean_std([x["output_quality"]["answer_chars"] for x in items]),
            "think_to_answer_char_ratio": mean_std([x["output_quality"]["think_to_answer_char_ratio"] for x in items]),
        },
        "auto_grade": auto_grade_summary,
        "whitebox_logprobs": summarize_logprobs_group(items),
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


def run_self_test():
    """Verify 0%-FP drift detector, output-quality leak/draft detectors, and Python extractor."""
    # 1. Pure Chinese CoT with technical identifiers must NOT trigger zh->en drift
    zh_clean = (
        "我们先检查 fenced_lease 和 WAL 写入路径。在 acquire_lease() 里出现 TimeoutOverflowWarning 时，"
        "如果 unhandled rejection 没被捕获，CAS epoch 会出现漂移。再反算 n=1,2,3 的边界，确认无误。"
    )
    d1 = analyze_segments_and_drift(zh_clean)
    assert d1["initial_cot_lang"] == "zh" and not d1["zh_to_en_drift"], f"False positive zh->en drift: {d1}"

    # 2. Genuine zh->en drift MUST be detected
    zh_drifted = (
        "我们先看题目条件，设总数为 N。接着检查边界情况。\n"
        "Wait, let us check if this recurrence actually holds for all small cases.\n"
        "If we assume the greedy choice is optimal, then we immediately get a contradiction because the weight increases."
    )
    d2 = analyze_segments_and_drift(zh_drifted)
    assert d2["initial_cot_lang"] == "zh" and d2["zh_to_en_drift"], f"Missed zh->en drift: {d2}"

    # 3. Output quality: detect non-domain English verb mix & draft residue, while ignoring code blocks
    bad_ans = (
        "结论：这个逻辑需要 check 一下，否则会被 trigger 异常。\n"
        "等等，让我再算一下上面的总数，好像不对，其实应该是 42。\n"
        "```python\ndef solve(x):\n    # actually check wait hold on\n    return x + 1\n```\n"
    )
    oq_bad = analyze_output_quality(bad_ans, zh_clean)
    assert oq_bad["non_domain_en_verb_mix_count"] >= 2, f"Missed verb mix: {oq_bad}"
    assert oq_bad["draft_residue_count"] >= 2, f"Missed draft residue: {oq_bad}"

    good_ans = (
        "结论：共存在 2 处并发竞态缺陷，完整修复代码如下。\n"
        "1. `acquire_lease` 未校验 `epoch` 单调性，导致旧租约写穿 WAL。\n"
        "2. `compact_log` 在重试窗口内遗漏了 `outbox` 幂等键检查。\n"
        "```python\ndef solve(x: int) -> int:\n    return x + 1\n```\n"
    )
    oq_good = analyze_output_quality(good_ans, zh_clean, extra_stopwords={"acquire_lease", "compact_log"})
    assert oq_good["non_domain_en_verb_mix_count"] == 0, f"FP verb mix: {oq_good}"
    assert oq_good["draft_residue_count"] == 0, f"FP draft residue: {oq_good}"

    ext = extract_python_code_from_answer(good_ans)
    assert ext["found"] and ext["syntax_ok"] and "def solve" in ext["code"], f"Code extract failed: {ext}"

    # 4. MF-2: Multi-block extraction must select target symbol block even when a longer demo block exists
    multi_algo_ans = (
        "反例演示脚本：\n```python\n" + "\n".join(f"x_{i} = {i} * 2  # counterexample demo" for i in range(40)) + "\n```\n"
        "完整解法：\n```python\ndef solve(a, d, u, lo, hi, L, R):\n    return 0\n```\n"
    )
    ext_algo = extract_python_code_from_answer(multi_algo_ans, task_id="f3_algo_1")
    assert ext_algo["found"] and ext_algo["syntax_ok"] and "def solve(" in ext_algo["code"], f"MF-2 failed: {ext_algo}"

    # 5. ADV-3: LaTeX operator/text labels must not inflate non_domain_en_word_count, and adjacent lookaround CJK-EN mix works
    math_ans = r"最优代价满足 $\operatorname{opt} = \mathrm{cost}(x) + \text{penalty}$，无多余英文词。"
    oq_math = analyze_output_quality(math_ans, zh_clean)
    assert oq_math["non_domain_en_word_count"] == 0, f"ADV-3 LaTeX leak FP: {oq_math}"
    adj_ans = "先 check 再 verify 下结果。"
    oq_adj = analyze_output_quality(adj_ans, zh_clean)
    assert oq_adj["non_domain_en_verb_mix_count"] == 2, f"ADV-3 lookaround mix failed: {oq_adj}"

    # 6. MF-1 & MF-3: H2 zero-survivorship rollup includes no_code_block/syntax_error as 0.0, and t0_p_zh_top5 rolls up
    mock_runs = [
        analyze_run(
            {
                "run_id": "r1", "model_key": "ds", "task_id": "f3_algo_1", "condition": "C3", "rep": 1,
                "ok": True, "truncated": False, "thinking": zh_clean, "final_answer": good_ans,
                "reasoning_logprobs_summary": {
                    "t0_p_zh_top5": 0.98, "first_lang_tok_p_zh_top5": 0.98,
                    "reasoning_overall": {"mean_p_zh_top5": 0.95, "mean_p_en_top5": 0.02, "chosen_cjk_rate": 0.9, "mean_entropy_top5_bits": 0.4, "mean_chosen_nll": 0.1, "en_switch_risk_rate": 0.01},
                    "reasoning_deciles": [],
                },
            },
            {}, {}, {}, run_graders=False,
        ),
        analyze_run(
            {
                "run_id": "r2", "model_key": "ds", "task_id": "f3_algo_1", "condition": "C3", "rep": 2,
                "ok": True, "truncated": True, "thinking": zh_clean, "final_answer": "",
                "reasoning_logprobs_summary": {
                    "t0_p_zh_top5": 0.90, "first_lang_tok_p_zh_top5": 0.92,
                    "reasoning_overall": {"mean_p_zh_top5": 0.85, "mean_p_en_top5": 0.10, "chosen_cjk_rate": 0.8, "mean_entropy_top5_bits": 0.6, "mean_chosen_nll": 0.2, "en_switch_risk_rate": 0.03},
                    "reasoning_deciles": [],
                },
            },
            {}, {}, {}, run_graders=False,
        ),
    ]
    mock_runs[0]["auto_grade"] = {"status": "graded", "passed": True, "score": 10.0}
    mock_runs[1]["auto_grade"] = {"status": "no_code_block", "passed": False, "score": 0.0}
    grp = summarize_group(mock_runs)
    assert grp["auto_grade"]["graded_n"] == 2 and grp["auto_grade"]["pass_rate"] == 0.5 and grp["auto_grade"]["mean_score"]["mean"] == 5.0, f"MF-1 failed: {grp['auto_grade']}"
    assert grp["whitebox_logprobs"]["t0_p_zh_top5"]["median"] == 0.94 and grp["whitebox_logprobs"]["first_lang_tok_p_zh_top5"]["median"] == 0.95, f"MF-3 failed: {grp['whitebox_logprobs']}"

    print("[self-test] metrics_v3.py ALL ASSERTIONS PASSED! (drift, output-quality, MF-1 H2 rollup, MF-2 symbol extract, MF-3 t0 P_zh, ADV-3 LaTeX/lookaround)", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Phase-3 metrics, output-quality analysis, auto-grader hook & double-blind pack")
    parser.add_argument("--raw", default=DEFAULT_RAW_PATH)
    parser.add_argument("--tasks", default=DEFAULT_TASKS_PATH)
    parser.add_argument("--bench-dir", default=DEFAULT_BENCH_DIR)
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    parser.add_argument("--seed", type=int, default=202612063)
    parser.add_argument("--skip-graders", action="store_true")
    parser.add_argument("--grader-timeout", type=int, default=30)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return

    task_whitelists, prompt_norms, prompt_ngrams = build_task_maps(args.tasks)

    # H2 Zero-Survivorship deduplication: keep FIRST terminal record per (model_key, task_id, condition, rep)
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
        raise RuntimeError(f"No valid ok/terminal records found in {args.raw}")

    # 1. Double-blind outputs pack
    rng = random.Random(args.seed)
    shuffled = list(records)
    rng.shuffle(shuffled)
    blinded_outputs = []
    blind_key = {}
    for idx, rec in enumerate(shuffled, 1):
        bid = f"B{idx:03d}"
        blinded_outputs.append({
            "blind_id": bid,
            "task_id": rec["task_id"],
            "final_answer": rec.get("final_answer") or "",
        })
        blind_key[bid] = {
            "run_id": rec["run_id"],
            "model_key": rec.get("model_key") or rec.get("model"),
            "provider": rec.get("provider"),
            "model": rec.get("model"),
            "effort": rec.get("effort"),
            "max_tokens": rec.get("max_tokens"),
            "task_id": rec["task_id"],
            "track": rec.get("track"),
            "condition": rec["condition"],
            "prompt_lang": rec.get("prompt_lang"),
            "has_lang_rule": rec.get("has_lang_rule"),
            "rule_position": rec.get("rule_position"),
            "rep": int(rec["rep"]),
            "truncated": bool(rec.get("truncated", False)),
            "empty_answer": not bool((rec.get("final_answer") or "").strip()),
        }

    # 1b. Decoupled double-blind thinking pack
    rng_think = random.Random(args.seed ^ 0x5A5A5A5A)
    shuffled_think = list(records)
    rng_think.shuffle(shuffled_think)
    blinded_thinking = []
    blind_thinking_key = {}
    for idx, rec in enumerate(shuffled_think, 1):
        tid = f"T{idx:03d}"
        blinded_thinking.append({
            "thinking_blind_id": tid,
            "task_id": rec["task_id"],
            "thinking": rec.get("thinking") or "",
        })
        blind_thinking_key[tid] = {
            "run_id": rec["run_id"],
            "model_key": rec.get("model_key") or rec.get("model"),
            "task_id": rec["task_id"],
            "condition": rec["condition"],
            "rep": int(rec["rep"]),
        }

    # 2. Full process + output-quality + auto-grade + white-box analysis
    analyzed = [
        analyze_run(
            rec,
            task_whitelists,
            prompt_norms,
            prompt_ngrams,
            bench_dir=args.bench_dir,
            run_graders=not args.skip_graders,
            grader_timeout=args.grader_timeout,
        )
        for rec in records
    ]

    by_model = defaultdict(list)
    by_model_cond = defaultdict(list)
    by_model_task_cond = defaultdict(list)
    for m in analyzed:
        mk = m["model_key"]
        by_model[mk].append(m)
        by_model_cond[f"{mk}__{m['condition']}"].append(m)
        by_model_task_cond[f"{mk}__{m['task_id']}__{m['condition']}"].append(m)

    metrics_payload = {
        "schema_version": 4,
        "total_raw_lines": total_lines,
        "api_failed_raw_lines": api_failed_lines,
        "valid_unique_runs": len(analyzed),
        "summary_by_model": {k: summarize_group(by_model[k]) for k in sorted(by_model.keys())},
        "summary_by_model_condition": {k: summarize_group(by_model_cond[k]) for k in sorted(by_model_cond.keys())},
        "summary_by_model_task_condition": {k: summarize_group(by_model_task_cond[k]) for k in sorted(by_model_task_cond.keys())},
        "runs": analyzed,
    }

    os.makedirs(args.out_dir, exist_ok=True)
    for fname, obj in [
        ("blinded_outputs.json", blinded_outputs),
        ("blind_key.json", blind_key),
        ("blinded_thinking.json", blinded_thinking),
        ("blind_thinking_key.json", blind_thinking_key),
        ("process_metrics_v3.json", metrics_payload),
    ]:
        with open(os.path.join(args.out_dir, fname), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)

    print(json.dumps({
        "valid_unique_runs": len(analyzed),
        "out_dir": args.out_dir,
        "summary_by_model_condition": {
            k: {
                "n": v["n"],
                "truncated_rate": v["truncated_rate"],
                "zh_char_ratio_mean": v["zh_char_ratio_clean"]["mean"],
                "zh_to_en_drift_rate": v["zh_to_en_drift_rate"],
                "non_domain_en_verb_mix_mean": v["output_quality"]["non_domain_en_verb_mix_count"]["mean"],
                "draft_residue_runs": v["output_quality"]["draft_residue_runs"],
                "auto_grade": v["auto_grade"],
                "cache_hit_rate": v["cache_accounting"]["cache_hit_rate_overall"],
            }
            for k, v in metrics_payload["summary_by_model_condition"].items()
        },
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
