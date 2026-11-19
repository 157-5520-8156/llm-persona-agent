from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
from typing import Iterable, Mapping, Sequence
_MAX_HABITS = 200
_MAX_JARGON = 200
_DEFAULT_MAX_ANCHORS = 3
_DEFAULT_MAX_JARGON = 5
_SLOP_PATTERN = re.compile(
    r"(?:不是.{0,28}而是|(?:^|[，,。！!？?\s])不是(?:说|指|因为|由于|故意|想要|刻意)"
    r"|之所以|综上所述|总而言之|值得一提的是|不可否认|不仅如此|话虽如此|换句话说)"
)
_META_PATTERN = re.compile(r"(?:(?<![A-Za-z0-9_])S\d{1,3}(?![A-Za-z0-9_])|https?://|[\{\}\[\]`#*▲▼←→■◆【】])")
_STAGE_ACTION_RE = re.compile(r"[（(][^（）()\n]{1,16}[）)]")
_TRANSITION_OPEN_RE = re.compile(r"^(?:不过|然而|此外|另外|与此同时|话说回来|不管怎么说)")
_SENTENCE_SPLIT_RE = re.compile(r"[\n。！？!?；;]+")
_CLAUSE_SPLIT_RE = re.compile(r"[，,、\s]+")
_MIXED_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,15}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,12}")
_PARTICLE_SPLIT_RE = re.compile(
    r"(?:我们|你们|他们|她们|它们|咱们|这个|那个|有个|没个|是个|有点|一点|这样|那样"
    r"|[的我你他她它啊呢吧吗嘛呀哦哈哇啦嘞了在有是真得很太就都也还把被给]+)"
)
_DANGLING_START = frozenset(
    "底们着了过的地得啥么吗呢吧啊呀哦哇啦嘞嘛哈被把让叫给对从自以因由为才刚又再也都还只点组群连比去来没不可太真好这么"
)
_DANGLING_END = frozenset(
    "不没别才刚最更挺较并倒却仍只又再正已曾将要能会敢肯想被把让叫给对朝向往按从自以因由为"
    "的地的着过了啊呀呢吧吗嘛啥么在是有到去来和跟与加改说问找看听全半点这那儿多少"
)
_DEMONSTRATIVE_TERM_RE = re.compile(r"^(?:这|那)[个组群天次会儿位件条种]")
_JARGON_FILLER_SUBSTR = (
    "这么",
    "那么",
    "这样",
    "那样",
    "怎么",
    "怎样",
    "什么",
    "哪个",
    "哪里",
    "为什么",
    "一直",
    "最后",
    "已经",
    "本来",
    "其实",
    "大概",
    "可能",
    "总不能",
    "可还行",
    "笑死",
    "服了",
    "今天",
    "明天",
    "昨天",
    "周末",
    "凌晨",
    "晚上",
    "早上",
    "下午",
    "咱俩",
    "到时候",
    "没关系",
)
_JARGON_STOPWORDS = frozenset(
    {
        "今天",
        "明天",
        "昨天",
        "前天",
        "后天",
        "现在",
        "刚才",
        "刚刚",
        "这几天",
        "这两天",
        "前几天",
        "的时候",
        "这边",
        "那边",
        "最后",
        "差不多",
        "时候",
        "东西",
        "事情",
        "问题",
        "什么",
        "怎么",
        "怎样",
        "为什么",
        "可以",
        "不能",
        "没有",
        "没啥",
        "觉得",
        "感觉",
        "知道",
        "觉得",
        "已经",
        "应该",
        "真的",
        "确实",
        "其实",
        "还是",
        "然后",
        "因为",
        "所以",
        "如果",
        "虽然",
        "但是",
        "不过",
        "而且",
        "自己",
        "我们",
        "你们",
        "他们",
        "她们",
        "这个",
        "那个",
        "这些",
        "那些",
        "一个",
        "一下",
        "一点",
        "一样",
        "这么",
        "那么",
        "晚上",
        "早上",
        "上午",
        "中午",
        "下午",
        "一直",
        "有点",
        "有些",
        "好吧",
        "行吧",
        "好的",
        "嗯嗯",
        "哈哈",
        "哈哈哈",
        "呜呜",
        "不是",
        "就是",
        "只是",
        "倒是",
        "好像",
        "应该",
        "准备",
        "打算",
        "可能",
        "稍微",
        "突然",
        "最近",
        "今天早",
        "明天早",
        "真是",
        "周末",
        "出门",
        "发消息",
        "收尾",
        "队友",
        "凌晨两点",
        "自然醒",
        "补个觉",
        "要命",
        "直接",
        "连环",
        "属于",
        "放松",
        "记得",
        "小猫咪",
        "熬夜",
    }
)
@dataclass(frozen=True)
class StyleMemoryAnchors:
    spoken_style_anchors: tuple[dict[str, str], ...] = ()
    recent_jargon: tuple[dict[str, object], ...] = ()
def is_clean_style_habit(text: str) -> bool:
    cleaned = text.strip()
    if len(cleaned) < 2 or len(cleaned) > 28:
        return False
    if (
        _SLOP_PATTERN.search(cleaned)
        or _META_PATTERN.search(cleaned)
        or _STAGE_ACTION_RE.search(cleaned)
        or _TRANSITION_OPEN_RE.search(cleaned)
    ):
        return False
    return bool(re.search(r"[\u4e00-\u9fffA-Za-z0-9]", cleaned))
def extract_expression_habits(text: str, *, limit: int = 2) -> tuple[str, ...]:
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    if not normalized or _META_PATTERN.search(normalized):
        return ()
    candidates: list[str] = []
    seen: set[str] = set()
    for segment in _SENTENCE_SPLIT_RE.split(normalized):
        seg = segment.strip(" ，,、\"'“”‘’~")
        if not seg or _STAGE_ACTION_RE.search(seg):
            continue
        if len(seg) > 28:
            clauses = [c.strip() for c in seg.split("，") if c.strip()]
            seg = clauses[0] if clauses else seg[:28]
        if not is_clean_style_habit(seg):
            continue
        if seg not in seen:
            seen.add(seg)
            candidates.append(seg)
            if len(candidates) >= limit:
                break
    return tuple(candidates)
def _is_valid_jargon_term(term: str) -> bool:
    cleaned = str(term or "").strip()
    if not cleaned:
        return False
    if _MIXED_TOKEN_RE.fullmatch(cleaned):
        return cleaned.lower() not in {"http", "https", "json", "null", "true", "false"}
    if len(cleaned) < 2 or len(cleaned) > 4:
        return False
    if cleaned[0] in _DANGLING_START or cleaned[-1] in _DANGLING_END:
        return False
    if _DEMONSTRATIVE_TERM_RE.match(cleaned):
        return False
    if cleaned in _JARGON_STOPWORDS or len(set(cleaned)) == 1:
        return False
    return not any(filler in cleaned for filler in _JARGON_FILLER_SUBSTR)
def extract_jargon_candidates(text: str) -> tuple[tuple[str, str], ...]:
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    if not normalized or _META_PATTERN.search(normalized):
        return ()
    context_gloss = normalized[:60]
    found: list[str] = []
    seen: set[str] = set()
    for token in _MIXED_TOKEN_RE.findall(normalized):
        low = token.lower()
        if low in {"http", "https", "json", "null", "true", "false"}:
            continue
        if low not in seen:
            seen.add(low)
            found.append(token)
    def _push_cjk(term: str) -> None:
        if not _is_valid_jargon_term(term):
            return
        if term not in seen:
            seen.add(term)
            found.append(term)
    cjk_source = re.sub(
        r"([\u4e00-\u9fff]{2,})[加和跟与或配](?=[A-Za-z0-9])",
        r"\1 ",
        normalized,
    )
    for run in _CJK_RUN_RE.findall(cjk_source):
        for chunk in _PARTICLE_SPLIT_RE.split(run):
            term = chunk.strip()
            _push_cjk(term)
    return tuple((term, context_gloss) for term in found)
def _normalize_similarity_text(text: str) -> str:
    return re.sub(r"[\s，,。！？!?、~\"'“”‘’（）()]+", "", str(text or "").lower())
def compute_bigram_tf(text: str) -> Counter[str]:
    compact = _normalize_similarity_text(text)
    if not compact:
        return Counter()
    if len(compact) == 1:
        return Counter(compact)
    return Counter(compact[i : i + 2] for i in range(len(compact) - 1))
def sparse_cosine_similarity(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(val * b[key] for key, val in a.items() if key in b)
    if dot <= 0:
        return 0.0
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a <= 0 or norm_b <= 0:
        return 0.0
    return float(dot / (norm_a * norm_b))
def dense_cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b, strict=True))
    if dot <= 0.0:
        return 0.0
    norm_a = math.sqrt(sum(float(x) * float(x) for x in a))
    norm_b = math.sqrt(sum(float(y) * float(y) for y in b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return float(dot / (norm_a * norm_b))
def _resolve_sidecar_path(path: Path | str | None) -> str:
    if path is None or str(path) == ":memory:":
        return ":memory:"
    candidate = Path(path).expanduser().absolute()
    if candidate.name.endswith(".style_memory.sqlite"):
        return str(candidate)
    return str(candidate) + ".style_memory.sqlite"
class SQLiteStyleMemoryStore:
    def __init__(
        self,
        *,
        path: Path | str | None,
        world_id: str,
        semantic_embedding: object | None = None,
        enable_self_style_anchors: bool = True,
        ttl_days: int | None = 30,
    ) -> None:
        self._world_id = str(world_id or "world:default")
        self._semantic_embedding = semantic_embedding
        self._enable_self_style_anchors = bool(enable_self_style_anchors)
        self._ttl_days = int(ttl_days) if ttl_days is not None and ttl_days > 0 else None
        self._db_target = _resolve_sidecar_path(path)
        self._lock = threading.RLock()
        self._closed = False
        if self._db_target != ":memory:":
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            self._db_target,
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        with self._lock:
            if self._db_target != ":memory:":
                self._connection.execute("PRAGMA journal_mode=WAL")
                self._connection.execute("PRAGMA synchronous=NORMAL")
            self._init_schema()
    def _init_schema(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS style_ingested_turns (
                world_id TEXT NOT NULL,
                turn_key TEXT NOT NULL,
                ingested_at TEXT NOT NULL,
                PRIMARY KEY (world_id, turn_key)
            );
            CREATE TABLE IF NOT EXISTS style_expression_habits (
                world_id TEXT NOT NULL,
                situation_text TEXT NOT NULL,
                habit_text TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 1,
                embedding_json TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (world_id, habit_text)
            );
            CREATE TABLE IF NOT EXISTS counterpart_jargon (
                world_id TEXT NOT NULL,
                term TEXT NOT NULL,
                context_gloss TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (world_id, term)
            );
            """
        )
    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()
    def _safe_embed_one(self, text: str) -> tuple[float, ...] | None:
        embed_fn = getattr(self._semantic_embedding, "embed", None)
        cleaned = str(text or "").strip()
        if not callable(embed_fn) or not cleaned:
            return None
        try:
            vectors = embed_fn((cleaned,))
        except Exception:
            return None
        if not isinstance(vectors, Sequence) or len(vectors) != 1:
            return None
        vec = vectors[0]
        if not isinstance(vec, Sequence) or not vec:
            return None
        return tuple(float(v) for v in vec)
    def record_delivered_turn(
        self,
        *,
        situation_text: str,
        companion_texts: Sequence[str],
        counterpart_texts: Sequence[str] = (),
        turn_key: str | None = None,
        occurred_at: str | None = None,
    ) -> int:
        with self._lock:
            if self._closed:
                return 0
            now_iso = occurred_at or datetime.now(UTC).isoformat()
            if turn_key is not None:
                cur = self._connection.execute(
                    """
                    INSERT OR IGNORE INTO style_ingested_turns (world_id, turn_key, ingested_at)
                    VALUES (?, ?, ?)
                    """,
                    (self._world_id, turn_key, now_iso),
                )
                if cur.rowcount == 0:
                    return 0
            recorded = 0
            if self._enable_self_style_anchors:
                sit_clean = re.sub(r"\s+", " ", str(situation_text or "")).strip()[:120]
                habits: list[str] = []
                for item in companion_texts:
                    habits.extend(extract_expression_habits(str(item)))
                if habits and sit_clean:
                    vec = self._safe_embed_one(sit_clean)
                    emb_json = json.dumps(vec, separators=(",", ":")) if vec is not None else None
                    for habit in habits:
                        self._connection.execute(
                            """
                            INSERT INTO style_expression_habits (
                                world_id, situation_text, habit_text, hit_count, embedding_json, updated_at
                            ) VALUES (?, ?, ?, 1, ?, ?)
                            ON CONFLICT(world_id, habit_text) DO UPDATE SET
                                situation_text = excluded.situation_text,
                                hit_count = style_expression_habits.hit_count + 1,
                                embedding_json = COALESCE(excluded.embedding_json, style_expression_habits.embedding_json),
                                updated_at = excluded.updated_at
                            """,
                            (self._world_id, sit_clean, habit, emb_json, now_iso),
                        )
                        recorded += 1
            for source_text in counterpart_texts:
                for term, gloss in extract_jargon_candidates(str(source_text)):
                    self._connection.execute(
                        """
                        INSERT INTO counterpart_jargon (
                            world_id, term, context_gloss, hit_count, updated_at
                        ) VALUES (?, ?, ?, 1, ?)
                        ON CONFLICT(world_id, term) DO UPDATE SET
                            context_gloss = excluded.context_gloss,
                            hit_count = counterpart_jargon.hit_count + 1,
                            updated_at = excluded.updated_at
                        """,
                        (self._world_id, term, gloss, now_iso),
                    )
                    recorded += 1
            self._prune_excess_locked(reference_iso=now_iso)
            return recorded
    def _ttl_cutoff_iso(self, reference_iso: str | None) -> str | None:
        if self._ttl_days is None or not reference_iso:
            return None
        try:
            ref_dt = datetime.fromisoformat(str(reference_iso).replace("Z", "+00:00"))
        except ValueError:
            return None
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.replace(tzinfo=UTC)
        return (ref_dt - timedelta(days=self._ttl_days)).isoformat()
    def _prune_excess_locked(self, *, reference_iso: str | None = None) -> None:
        cutoff_iso = self._ttl_cutoff_iso(reference_iso)
        if cutoff_iso is not None:
            self._connection.execute(
                "DELETE FROM style_expression_habits WHERE world_id = ? AND updated_at < ?",
                (self._world_id, cutoff_iso),
            )
            self._connection.execute(
                "DELETE FROM counterpart_jargon WHERE world_id = ? AND updated_at < ?",
                (self._world_id, cutoff_iso),
            )
        self._connection.execute(
            """
            DELETE FROM style_expression_habits
            WHERE world_id = ?
              AND rowid NOT IN (
                  SELECT rowid FROM style_expression_habits
                  WHERE world_id = ?
                  ORDER BY updated_at DESC, hit_count DESC
                  LIMIT ?
              )
            """,
            (self._world_id, self._world_id, _MAX_HABITS),
        )
        self._connection.execute(
            """
            DELETE FROM counterpart_jargon
            WHERE world_id = ?
              AND rowid NOT IN (
                  SELECT rowid FROM counterpart_jargon
                  WHERE world_id = ?
                  ORDER BY hit_count DESC, updated_at DESC
                  LIMIT ?
              )
            """,
            (self._world_id, self._world_id, _MAX_JARGON),
        )
    def sync_from_dialogue(
        self,
        dialogue_rows: object,
        *,
        situation_label: str = "",
    ) -> int:
        rows = (
            dialogue_rows
            if isinstance(dialogue_rows, list)
            else dialogue_rows.get("stable_turns", [])
            if isinstance(dialogue_rows, Mapping)
            and isinstance(dialogue_rows.get("stable_turns"), list)
            else ()
        )
        if not rows:
            return 0
        total = 0
        last_counterpart = ""
        for idx, row in enumerate(rows):
            if not isinstance(row, Mapping):
                continue
            reasons = row.get("continuity_reasons") or ()
            if "current_turn" in reasons:
                continue
            text = str(row.get("text") or "").strip()
            if not text:
                continue
            speaker = str(row.get("speaker") or "")
            row_id = str(row.get("dialogue_id") or row.get("source_ref") or f"idx:{idx}")
            turn_key = hashlib.sha256(f"{row_id}:{speaker}:{text}".encode("utf-8")).hexdigest()
            occurred_at = (
                str(row.get("occurred_at"))
                if isinstance(row.get("occurred_at"), str)
                else None
            )
            if speaker == "counterpart":
                last_counterpart = text
                total += self.record_delivered_turn(
                    situation_text="",
                    companion_texts=(),
                    counterpart_texts=(text,),
                    turn_key=turn_key,
                    occurred_at=occurred_at,
                )
            elif speaker == "companion":
                sit = last_counterpart or situation_label or "日常闲聊"
                total += self.record_delivered_turn(
                    situation_text=sit,
                    companion_texts=(text,),
                    turn_key=turn_key,
                    occurred_at=occurred_at,
                )
        return total
    def retrieve_anchors(
        self,
        *,
        query_text: str,
        max_habits: int = _DEFAULT_MAX_ANCHORS,
        max_jargon: int = _DEFAULT_MAX_JARGON,
        exclude_habits: Sequence[str] = (),
        now: datetime | None = None,
    ) -> StyleMemoryAnchors:
        with self._lock:
            if self._closed:
                return StyleMemoryAnchors()
            ref_iso: str | None = now.isoformat() if now is not None else None
            if ref_iso is None and self._ttl_days is not None:
                latest_row = self._connection.execute(
                    """
                    SELECT MAX(ts) FROM (
                        SELECT MAX(updated_at) AS ts FROM counterpart_jargon WHERE world_id = ?
                        UNION ALL
                        SELECT MAX(updated_at) AS ts FROM style_expression_habits WHERE world_id = ?
                    )
                    """,
                    (self._world_id, self._world_id),
                ).fetchone()
                if latest_row and latest_row[0]:
                    ref_iso = str(latest_row[0])
            cutoff_iso = self._ttl_cutoff_iso(ref_iso)
            if self._enable_self_style_anchors and max_habits > 0:
                if cutoff_iso is not None:
                    habit_rows = self._connection.execute(
                        """
                        SELECT situation_text, habit_text, hit_count, embedding_json
                        FROM style_expression_habits
                        WHERE world_id = ? AND updated_at >= ?
                        ORDER BY updated_at DESC
                        LIMIT ?
                        """,
                        (self._world_id, cutoff_iso, _MAX_HABITS),
                    ).fetchall()
                else:
                    habit_rows = self._connection.execute(
                        """
                        SELECT situation_text, habit_text, hit_count, embedding_json
                        FROM style_expression_habits
                        WHERE world_id = ?
                        ORDER BY updated_at DESC
                        LIMIT ?
                        """,
                        (self._world_id, _MAX_HABITS),
                    ).fetchall()
            else:
                habit_rows = []
            if cutoff_iso is not None:
                jargon_rows = self._connection.execute(
                    """
                    SELECT term, context_gloss, hit_count
                    FROM counterpart_jargon
                    WHERE world_id = ? AND hit_count >= 2 AND updated_at >= ?
                    ORDER BY hit_count DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (self._world_id, cutoff_iso, max(20, max_jargon * 4)),
                ).fetchall()
            else:
                jargon_rows = self._connection.execute(
                    """
                    SELECT term, context_gloss, hit_count
                    FROM counterpart_jargon
                    WHERE world_id = ? AND hit_count >= 2
                    ORDER BY hit_count DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (self._world_id, max(20, max_jargon * 4)),
                ).fetchall()
        exclude_set: set[str] = set()
        for raw_item in exclude_habits:
            cleaned = re.sub(r"\s+", " ", str(raw_item or "")).strip()
            if not cleaned:
                continue
            exclude_set.add(cleaned)
            exclude_set.add(cleaned.strip(" ，,。！？!?、~\"'“”‘’"))
            exclude_set.update(extract_expression_habits(cleaned, limit=8))
        query_clean = str(query_text or "").strip()
        query_bigram = compute_bigram_tf(query_clean)
        query_vec = self._safe_embed_one(query_clean) if habit_rows else None
        scored_habits: list[tuple[float, str, str]] = []
        for idx, (sit_text, habit_text, hit_count, emb_json) in enumerate(habit_rows):
            if not is_clean_style_habit(habit_text):
                continue
            hab_clean = re.sub(r"\s+", " ", str(habit_text or "")).strip()
            if hab_clean in exclude_set or hab_clean.strip(" ，,。！？!?、~\"'“”‘’") in exclude_set:
                continue
            if query_clean and habit_text == query_clean:
                continue
            dense_sim = 0.0
            if query_vec is not None and isinstance(emb_json, str) and emb_json:
                try:
                    stored_vec = json.loads(emb_json)
                    if isinstance(stored_vec, list):
                        dense_sim = dense_cosine_similarity(query_vec, stored_vec)
                except (TypeError, ValueError):
                    dense_sim = 0.0
            bigram_sim = sparse_cosine_similarity(query_bigram, compute_bigram_tf(sit_text))
            if query_clean:
                if dense_sim > 0.0:
                    if dense_sim < 0.62 and bigram_sim < 0.25:
                        continue
                    sim = max(0.85 * dense_sim + 0.15 * bigram_sim, bigram_sim)
                else:
                    if bigram_sim < 0.15:
                        continue
                    sim = bigram_sim
            elif int(hit_count) < 2:
                continue
            else:
                sim = 0.0
            score = sim + 0.02 * min(int(hit_count), 5) - 0.0005 * idx
            scored_habits.append((score, str(sit_text), str(habit_text)))
        scored_habits.sort(key=lambda item: item[0], reverse=True)
        selected_habits_list: list[dict[str, str]] = []
        seen_situations: set[str] = set()
        limit_habits = max(0, max_habits)
        for _score, sit, hab in scored_habits:
            sit_key = re.sub(r"\s+", " ", sit).strip()
            if sit_key in seen_situations:
                continue
            seen_situations.add(sit_key)
            selected_habits_list.append({"situation": sit, "habit": hab})
            if len(selected_habits_list) >= limit_habits:
                break
        selected_habits = tuple(selected_habits_list)
        query_lower = query_clean.lower()
        scored_jargon: list[tuple[float, str, str, int]] = []
        for term, gloss, hit_count in jargon_rows:
            if not _is_valid_jargon_term(str(term)):
                continue
            in_query = 1.0 if term.lower() in query_lower else 0.0
            j_score = in_query * 10.0 + min(int(hit_count), 20)
            scored_jargon.append((j_score, str(term), str(gloss), int(hit_count)))
        scored_jargon.sort(key=lambda item: item[0], reverse=True)
        selected_jargon = tuple(
            {"term": term, "context": gloss, "count": count}
            for _s, term, gloss, count in scored_jargon[: max(0, max_jargon)]
        )
        return StyleMemoryAnchors(
            spoken_style_anchors=selected_habits,
            recent_jargon=selected_jargon,
        )
