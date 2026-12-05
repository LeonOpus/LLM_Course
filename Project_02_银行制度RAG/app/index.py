"""Build a versioned local corpus and rank only the caller's eligible evidence."""

from collections import Counter
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import struct
from typing import Callable
import unicodedata

Embed = Callable[[list[str]], list[list[float]]]
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_HEADING = re.compile(r"## ([a-z0-9][a-z0-9_-]*) \| (.+)")
_TOKEN = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[._/-][a-z0-9]+)*")
_BRANCHES = {"all", "sz", "gz"}
_ROLES = {"staff", "risk", "admin"}
_BATCH_SIZE = 16
_RRF_CONSTANT = 60

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS documents (
        doc_id TEXT PRIMARY KEY, doc_code TEXT NOT NULL, tenant TEXT NOT NULL,
        title TEXT NOT NULL, version TEXT NOT NULL, branch TEXT NOT NULL,
        valid_from TEXT NOT NULL, valid_until TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS policy_by_scope
       ON documents (tenant, branch, valid_from, valid_until)""",
    """CREATE TABLE IF NOT EXISTS audiences (
        doc_id TEXT NOT NULL REFERENCES documents(doc_id), role TEXT NOT NULL,
        PRIMARY KEY (doc_id, role)
    )""",
    """CREATE TABLE IF NOT EXISTS chunks (
        id TEXT PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(doc_id),
        topic TEXT NOT NULL, section TEXT NOT NULL, text TEXT NOT NULL, vector BLOB
    )""",
    """CREATE INDEX IF NOT EXISTS chunks_by_document ON chunks (doc_id)""",
    """CREATE TABLE IF NOT EXISTS index_meta (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        document_count INTEGER NOT NULL, chunk_count INTEGER NOT NULL,
        vector_dimensions INTEGER NOT NULL, fingerprint TEXT NOT NULL
    )""",
)
_COLUMNS = """c.id,c.topic,d.title,c.section,c.text,d.doc_id,d.doc_code,
              d.version,d.branch,d.valid_from,d.valid_until"""
_VISIBLE = """
FROM documents AS d JOIN chunks AS c ON d.doc_id = c.doc_id
WHERE d.tenant = :tenant AND d.branch IN ('all', :branch)
  AND d.valid_from <= :as_of AND (d.valid_until IS NULL OR :as_of < d.valid_until)
  AND EXISTS (SELECT 1 FROM audiences AS a WHERE a.doc_id = d.doc_id AND a.role = :role)
"""


def _text(value, name, max_length=160):
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise ValueError(f"{name} must be a nonempty string of at most {max_length} characters")
    return value.strip()


def _key(value, name):
    value = _text(value, name, max_length=80)
    if not _KEY.fullmatch(value):
        raise ValueError(f"{name} contains invalid characters")
    return value


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("date must use YYYY-MM-DD")
    return value


def _parse_sections(source: Path, doc_id: str):
    text = source.read_text(encoding="utf-8")
    if len(text) > 160_000:
        raise ValueError(f"{source.name}: source is too large")
    topics = set()
    title_line = None
    body = []
    for line in text.splitlines():
        if line.startswith("## "):
            if title_line:
                topic, title = title_line
                yield (f"{doc_id}:{topic}", doc_id, topic, title,
                       _text("\n".join(body), f"{doc_id}:{topic} text", max_length=6000))
            match = _HEADING.fullmatch(line)
            if not match:
                raise ValueError(f"{source.name}: expected '## topic_key | title'")
            topic, title = match.groups()
            if topic in topics:
                raise ValueError(f"{source.name}: duplicate topic {topic}")
            topics.add(topic)
            title_line = (topic, _text(title, "section"))
            body = []
        elif title_line:
            body.append(line)
    if not title_line:
        raise ValueError(f"{source.name}: no structured sections")
    topic, title = title_line
    yield (f"{doc_id}:{topic}", doc_id, topic, title,
           _text("\n".join(body), f"{doc_id}:{topic} text", max_length=6000))


def _read_corpus(data_dir: Path):
    root = data_dir.resolve()
    manifest = json.loads((root / "corpus.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, list) or not manifest or len(manifest) > 1000:
        raise ValueError("corpus.json must contain 1–1000 document records")
    documents, audiences, chunks = [], [], []
    seen = set()
    intervals = {}
    for record in manifest:
        if not isinstance(record, dict) or "valid_until" not in record:
            raise ValueError("invalid document record")
        doc_id = _key(record.get("id"), "document id")
        if doc_id in seen:
            raise ValueError(f"duplicate document id: {doc_id}")
        seen.add(doc_id)
        doc_code = _text(record.get("doc_code"), "document code")
        tenant = _key(record.get("tenant"), "tenant")
        title = _text(record.get("title"), "title")
        version = _text(record.get("version"), "version")
        branch = _text(record.get("branch"), "branch")
        if branch not in _BRANCHES:
            raise ValueError(f"{doc_id}: invalid branch")
        roles = record.get("roles")
        if (not isinstance(roles, list) or not roles
                or any(not isinstance(role, str) or role not in _ROLES for role in roles)
                or len(set(roles)) != len(roles)):
            raise ValueError(f"{doc_id}: invalid roles")
        start = _date(record.get("valid_from"))
        end = record["valid_until"]
        if end is not None and _date(end) <= start:
            raise ValueError(f"{doc_id}: empty or reversed effective interval")
        periods = intervals.setdefault((tenant, doc_code.casefold(), branch), [])
        if any((old_end is None or start < old_end) and (end is None or old_start < end)
               for old_start, old_end in periods):
            raise ValueError(f"{doc_id}: overlapping versions for {doc_code} and branch {branch}")
        periods.append((start, end))
        relative = Path(_text(record.get("file"), "file", max_length=500))
        source = (root / relative).resolve()
        if relative.is_absolute() or not source.is_relative_to(root) or source.suffix.lower() != ".md":
            raise ValueError(f"{doc_id}: source must be a Markdown file inside the corpus directory")
        documents.append((doc_id, doc_code, tenant, title, version, branch, start, end))
        audiences.extend((doc_id, role) for role in sorted(roles))
        chunks.extend(_parse_sections(source, doc_id))
    return documents, audiences, chunks


def _normalize(vector):
    if not isinstance(vector, (list, tuple)) or not 0 < len(vector) <= 8192:
        raise ValueError("embedding vector has invalid size")
    if any(not isinstance(number, (int, float)) or not math.isfinite(number) for number in vector):
        raise ValueError("embedding vector contains non-finite or non-numeric data")
    scale = max(abs(number) for number in vector)
    if not scale:
        raise ValueError("embedding vector is all-zero")
    scaled = [number / scale for number in vector]
    norm = math.hypot(*scaled)
    return [number / norm for number in scaled]


def _document_vectors(documents, chunks, embed):
    if embed is None:
        return [None] * len(chunks), 0
    labels = {doc_id: f"{doc_code} {title}" for doc_id, doc_code, _, title, *_ in documents}
    vectors = []
    dimensions = 0
    for offset in range(0, len(chunks), _BATCH_SIZE):
        batch = chunks[offset:offset + _BATCH_SIZE]
        texts = [f"{labels[doc_id]}\n{section}\n{text}" for _, doc_id, _, section, text in batch]
        outputs = embed(texts)
        if len(outputs) != len(batch):
            raise ValueError("embedding count does not match corpus batch")
        for output in outputs:
            vector = _normalize(output)
            dimensions = dimensions or len(vector)
            if dimensions != len(vector):
                raise ValueError("embedding dimensions changed during index build")
            vectors.append(struct.pack(f"<{dimensions}f", *vector))
    return vectors, dimensions


def _fingerprint(documents, audiences, chunks, vectors):
    metadata = json.dumps((documents, audiences, chunks), ensure_ascii=False, separators=(",", ":"))
    digest = sha256(metadata.encode("utf-8"))
    for vector in vectors:
        if vector is not None:
            digest.update(vector)
    return digest.hexdigest()


def build_index(db_path: Path, data_dir: Path, embed: Embed | None = None) -> dict:
    """Publish one complete index, preserving the prior snapshot on failure."""
    documents, audiences, chunks = _read_corpus(data_dir)
    vectors, dimensions = _document_vectors(documents, chunks, embed)
    summary = {
        "ready": True,
        "document_count": len(documents),
        "chunk_count": len(chunks),
        "vector_dimensions": dimensions,
        "fingerprint": _fingerprint(documents, audiences, chunks, vectors),
    }
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path, timeout=10)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        for statement in _SCHEMA:
            conn.execute(statement)
        previous = conn.execute("SELECT fingerprint FROM index_meta WHERE singleton=1").fetchone()
        if previous is not None and previous[0] == summary["fingerprint"]:
            return summary
        conn.execute("DELETE FROM audiences")
        conn.execute("DELETE FROM chunks")
        conn.execute("DELETE FROM documents")
        conn.executemany("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?)", documents)
        conn.executemany("INSERT INTO audiences VALUES (?,?)", audiences)
        conn.executemany(
            "INSERT INTO chunks VALUES (?,?,?,?,?,?)",
            ((*chunk, vector) for chunk, vector in zip(chunks, vectors, strict=True)),
        )
        conn.execute(
            "INSERT OR REPLACE INTO index_meta VALUES (1,?,?,?,?)",
            (len(documents), len(chunks), dimensions, summary["fingerprint"]),
        )
    return summary


def _reader(db_path: Path):
    if not db_path.is_file():
        raise FileNotFoundError("corpus index has not been built")
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def state(db_path: Path) -> dict:
    """Expose aggregate index state without document contents or access rules."""
    empty = {
        "ready": False, "document_count": 0, "chunk_count": 0,
        "vector_dimensions": 0, "fingerprint": None,
    }
    try:
        with closing(_reader(db_path)) as conn:
            present = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='index_meta'"
            ).fetchone()
            if not present:
                return empty
            meta = conn.execute(
                "SELECT document_count,chunk_count,vector_dimensions,fingerprint "
                "FROM index_meta WHERE singleton=1"
            ).fetchone()
            return {"ready": True, **dict(meta)} if meta is not None else empty
    except FileNotFoundError:
        return empty


def _scope(tenant, branch, role, as_of):
    branch = _text(branch, "branch")
    role = _text(role, "role")
    if branch not in _BRANCHES or role not in _ROLES:
        raise ValueError("invalid account scope")
    return {"tenant": _key(tenant, "tenant"), "branch": branch, "role": role, "as_of": _date(as_of)}


def get_chunk(db_path: Path, *, tenant: str, branch: str, role: str, as_of: str,
              chunk_id: str) -> dict | None:
    """Resolve a citation through the same identity and effective date filters."""
    params = {**_scope(tenant, branch, role, as_of), "id": chunk_id}
    with closing(_reader(db_path)) as conn:
        row = conn.execute(f"SELECT {_COLUMNS} {_VISIBLE} AND c.id=:id", params).fetchone()
        return dict(row) if row else None


def _tokens(text):
    for match in _TOKEN.finditer(unicodedata.normalize("NFKC", text).casefold()):
        word = match.group()
        if "\u3400" <= word[0] <= "\u9fff":
            if len(word) == 1:
                yield word
            else:
                yield from (word[i:i + 2] for i in range(len(word) - 1))
        else:
            yield word


def _bm25(rows, question):
    terms = set(_tokens(question))
    if not terms:
        return {}
    counts = [Counter(_tokens(f"{row['doc_code']} {row['title']} {row['section']} {row['text']}"))
              for row in rows]
    lengths = [counts_by_row.total() for counts_by_row in counts]
    average = sum(lengths) / len(rows) or 1.0
    weights = {}
    for term in sorted(terms):
        frequency = sum(term in row_counts for row_counts in counts)
        weights[term] = math.log1p((len(rows) - frequency + 0.5) / (frequency + 0.5))
    scores = {}
    for row, row_counts, length in zip(rows, counts, lengths, strict=True):
        denominator = 1.2 * (0.25 + 0.75 * length / average)
        score = math.fsum(
            weight * row_counts[term] * 2.2 / (row_counts[term] + denominator)
            for term, weight in weights.items() if row_counts[term]
        )
        if score > 0:
            scores[row["id"]] = score
    return scores


def _cosine(rows, question, embed, dimensions):
    outputs = embed([question])
    if len(outputs) != 1:
        raise ValueError("expected one query embedding")
    query = _normalize(outputs[0])
    if len(query) != dimensions:
        raise ValueError("query vector dimension differs from indexed vectors")
    scores = {}
    for row in rows:
        vector = struct.unpack(f"<{dimensions}f", row["vector"])
        score = math.fsum(a * b for a, b in zip(query, vector, strict=True))
        if score > 0:
            scores[row["id"]] = min(score, 1.0)
    return scores


def _top(scores, limit):
    return sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))[:limit]


def search(db_path: Path, *, tenant: str, branch: str, role: str, as_of: str,
           question: str, method: str = "hybrid", limit: int = 5,
           embed: Embed | None = None) -> list[dict]:
    """Rank eligible chunks with BM25, cosine similarity or reciprocal rank fusion."""
    if method not in {"lexical", "vector", "hybrid"}:
        raise ValueError("unknown retrieval method")
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    question = _text(question, "question", max_length=2000)
    params = _scope(tenant, branch, role, as_of)
    with closing(_reader(db_path)) as conn, conn:
        conn.execute("BEGIN")
        meta = conn.execute("SELECT vector_dimensions FROM index_meta WHERE singleton=1").fetchone()
        if meta is None:
            raise ValueError("index has no published snapshot")
        dimensions = meta["vector_dimensions"]
        use_vectors = bool(dimensions and embed and method != "lexical")
        if method == "vector" and not use_vectors:
            raise ValueError("vector retrieval is unavailable")
        vector_column = ", c.vector" if use_vectors else ""
        rows = conn.execute(f"SELECT {_COLUMNS}{vector_column} {_VISIBLE}", params).fetchall()
    if not rows:
        return []
    lexical = _bm25(rows, question) if method != "vector" else {}
    dense = _cosine(rows, question, embed, dimensions) if use_vectors else {}
    if method == "vector":
        scores = dense
    elif use_vectors:
        scores = Counter()
        depth = max(20, limit)
        for ranked in (lexical, dense):
            for rank, chunk_id in enumerate(_top(ranked, depth), start=1):
                scores[chunk_id] += 1 / (_RRF_CONSTANT + rank)
    else:
        scores = lexical
    by_id = {row["id"]: row for row in rows}
    results = []
    for chunk_id in _top(scores, limit):
        result = dict(by_id[chunk_id])
        result.pop("vector", None)
        result["score"] = scores[chunk_id]
        results.append(result)
    return results
